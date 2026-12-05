"""Comprehensive V2 unit & API tests for backtest engine, strategies, factor lab & QA."""

from __future__ import annotations

import importlib
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aqts_api.routes_research_v2 import create_research_v2_router
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.cross_validation import run_sma_cross_validation
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_backtest.independent_verifier import verify_backtest_output_independently
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.corporate_actions import ActionKind, CorporateActionEvent
from aqts_data.importers import generate_synthetic_bars
from aqts_data.market_rules import MarketCalendarService
from aqts_data.parquet_lake import ParquetDataLake
from aqts_portfolio.multi_currency_ledger import FxRateQuote, PitFxRateTable
from aqts_research.autonomous_workflow import (
    AutonomousResearchWorkflow,
    AutonomousStrategyState,
    instantiate_safe_proposal,
)
from aqts_research.factor_analysis import (
    build_factor_and_forward_returns_from_bars,
    compute_factor_tearsheet,
)
from aqts_research.model_provider import ModelProvider, ModelResponse
from aqts_research.multi_agent_lab import (
    PART9_AGENT_ROLES,
    LabExperimentStore,
    MultiAgentResearchLab,
)
from aqts_strategy.builtins import (
    BuyAndHoldStrategy,
    DonchianBreakoutStrategy,
    build_default_registry,
)
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata


def _mk_bar(
    sym: str,
    mkt: Market,
    d: date,
    px: str,
    vol: int = 100_000,
    open_px: str | None = None,
    high_px: str | None = None,
    low_px: str | None = None,
) -> NormalizedBar:
    ccy = Currency.USD if mkt == Market.US else Currency.HKD
    tz = "America/New_York" if mkt == Market.US else "Asia/Hong_Kong"
    open_utc = (
        datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC)
    )
    av_utc = (
        datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC)
    )
    o_val = Decimal(open_px or px)
    c_val = Decimal(px)
    h_val = Decimal(high_px) if high_px else max(o_val, c_val) + Decimal("0.50")
    l_val = Decimal(low_px) if low_px else max(Decimal("0.01"), min(o_val, c_val) - Decimal("0.50"))
    return NormalizedBar(
        instrument_uid=f"{mkt.value}:{sym}",
        symbol=sym,
        market=mkt,
        currency=ccy,
        interval=BarInterval.D1,
        provider="V2_TEST",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=open_utc,
        market_date=d,
        exchange_tz=tz,
        ingested_at_utc=av_utc,
        available_at_utc=av_utc,
        data_version="v1",
        open_raw=o_val,
        high_raw=h_val,
        low_raw=l_val,
        close_raw=c_val,
        volume=vol,
    )


def _trading_bars(
    sym: str,
    mkt: Market,
    start: date,
    n_days: int,
    prices: list[Decimal] | None = None,
    vol: int = 100_000,
) -> tuple[NormalizedBar, ...]:
    cal = MarketCalendarService()
    days: list[date] = []
    cur = start
    while len(days) < n_days:
        if cal.is_trading_day(mkt, cur):
            days.append(cur)
        cur += timedelta(days=1)
    out: list[NormalizedBar] = []
    for i, d in enumerate(days):
        px = prices[i] if prices is not None else Decimal("100.00") + Decimal(i)
        out.append(_mk_bar(sym, mkt, d, str(px.quantize(Decimal("0.01"))), vol=vol))
    return tuple(out)


class _ScriptedStrategy:
    def __init__(self, sched: dict[date, list[tuple[str, Market, Side]]]) -> None:
        self._sched = sched

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            "SCRIPTED_V2",
            "1.0",
            "Scripted V2",
            0,
            (),
            (Market.US, Market.HK),
            (BarInterval.D1,),
            StrategyLifecycle.DRAFT,
            {},
        )

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        newest = max(b.market_date for bs in visible_bars_by_symbol.values() for b in bs)
        return tuple(
            Signal(s, m, side, as_of_utc, as_of_utc, "1.0", "script")
            for s, m, side in self._sched.get(newest, [])
        )


def test_bug_bt_01_multisymbol_nav_weight_symmetry_and_prorata() -> None:
    syms = [f"SYM{i}.US" for i in range(1, 6)]
    bars = {
        s: _trading_bars(s, Market.US, date(2026, 1, 5), 6, [Decimal("100.00")] * 6) for s in syms
    }
    eng = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE))
    out = eng.run(
        bars_by_symbol=bars,
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={Currency.USD: Decimal("100000.00")},
        base_currency=Currency.USD,
        run_id="BT-SYM-01",
    )
    filled = [o for o in out.orders if o.status == "FILLED"]
    assert len(filled) == 5
    qtys = {o.symbol: o.quantity for o in filled}
    # All 5 equal-price symbols receive identical allocation (~19% each, no geometric decay)
    assert len(set(qtys.values())) == 1
    assert next(iter(qtys.values())) == 189
    assert Decimal(out.ledger_cash_final["USD"]) < Decimal("6000.00")
    assert out.dataset_sha256 != ""
    assert out.commission_total > Decimal("0.00")
    assert out.slippage_total > Decimal("0.00")

    # Pro-rata scaling when simultaneous buys exceed available cash (already 70% invested in SYM1)
    sched = _ScriptedStrategy(
        {
            date(2026, 1, 5): [("SYM1.US", Market.US, Side.BUY)],
            date(2026, 1, 7): [
                ("SYM2.US", Market.US, Side.BUY),
                ("SYM3.US", Market.US, Side.BUY),
                ("SYM4.US", Market.US, Side.BUY),
                ("SYM5.US", Market.US, Side.BUY),
            ],
        }
    )
    out_prorata = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        max_position_weight=Decimal("0.80"),
    ).run(
        bars_by_symbol=bars,
        strategy=sched,
        initial_cash_by_currency={Currency.USD: Decimal("100000.00")},
        base_currency=Currency.USD,
        run_id="BT-PRORATA",
    )
    later_fills = [o for o in out_prorata.orders if o.symbol != "SYM1.US" and o.status == "FILLED"]
    assert len(later_fills) == 4
    # Simultaneous 4 buys must share remaining cash symmetrically, not decay
    assert len({o.quantity for o in later_fills}) == 1
    assert all(s.accounting_error == Decimal("0.00") for s in out_prorata.daily_snapshots)


def test_bug_bt_02_partial_fill_volume_participation_cap() -> None:
    # Day 2 open has volume=1000; 10% participation caps fill to 100 shares (US) / 100 (HK)
    bars = _trading_bars(
        "ILLIQ.US", Market.US, date(2026, 1, 5), 6, [Decimal("50.00")] * 6, vol=1_000
    )
    sched = _ScriptedStrategy(
        {
            date(2026, 1, 5): [("ILLIQ.US", Market.US, Side.BUY)],
            date(2026, 1, 7): [("ILLIQ.US", Market.US, Side.SELL)],
        }
    )
    eng = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.BASE),
        max_volume_participation=Decimal("0.10"),
    )
    out = eng.run(
        bars_by_symbol={"ILLIQ.US": bars},
        strategy=sched,
        initial_cash_by_currency={Currency.USD: Decimal("100000.00")},
        base_currency=Currency.USD,
        run_id="BT-PARTIAL",
    )
    buy_ord = next(o for o in out.orders if o.side == Side.BUY)
    assert buy_ord.status == "PARTIALLY_FILLED"
    assert buy_ord.quantity == 100
    assert buy_ord.requested_quantity is not None and buy_ord.requested_quantity > 100

    # Backwards-compatible default (None) fills full requested quantity
    out_full = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE)).run(
        bars_by_symbol={"ILLIQ.US": bars},
        strategy=sched,
        initial_cash_by_currency={Currency.USD: Decimal("100000.00")},
        base_currency=Currency.USD,
        run_id="BT-FULL",
    )
    assert next(o for o in out_full.orders if o.side == Side.BUY).status == "FILLED"


def test_bug_bt_05_2027_cost_model_and_calendar_carry_forward() -> None:
    cm = VersionedCostModel(CostMode.BASE)
    us_2027 = cm.calculate(Market.US, Side.SELL, Decimal("100.00"), 100, date(2027, 1, 4))
    hk_2027 = cm.calculate(Market.HK, Side.BUY, Decimal("50.00"), 100, date(2027, 6, 15))
    assert "ASSUMPTION_CARRY_FORWARD" in us_2027.rule_version
    assert "ASSUMPTION_CARRY_FORWARD" in hk_2027.rule_version
    assert us_2027.regulatory_fee > Decimal("0.00")
    assert hk_2027.stamp_duty > Decimal("0.00")

    # 2025-2026 SEC periods remain exact
    sec_zero = cm.calculate(Market.US, Side.SELL, Decimal("100.00"), 10000, date(2026, 4, 3))
    assert sec_zero.regulatory_fee == Decimal("0.00")

    # Pre-2018 still fails closed (2018-2024 supported for 5Y+ historical backtests)
    with pytest.raises(ValueError, match="PENDING"):
        cm.calculate(Market.US, Side.BUY, Decimal("100.00"), 10, date(2017, 12, 31))

    cal = MarketCalendarService()
    assert cal.is_trading_day(Market.US, date(2027, 1, 1)) is False
    assert cal.is_trading_day(Market.US, date(2027, 1, 4)) is True
    assert cal.is_trading_day(Market.HK, date(2027, 1, 4)) is True
    sess_us = cal.get_session(Market.US, date(2027, 1, 4))
    assert sess_us.market_date == date(2027, 1, 4)
    with pytest.raises(ValueError, match="PENDING"):
        cal.get_session(Market.US, date(2027, 1, 1))


def test_bug_bt_06_hk_autonomous_workflow_uses_hkd_and_rejects_zero_trades() -> None:
    prices = [
        Decimal("300") + Decimal(str((i % 7) * 5)) + Decimal(i) * Decimal("0.5") for i in range(60)
    ]
    hk_bars = _trading_bars("0700.HK", Market.HK, date(2026, 1, 2), 60, prices)
    split_d = hk_bars[35].market_date

    class _HkProvider(ModelProvider):
        provider_name: str = "mock_hk"

        def generate_structured(self, role: str, prompt: str) -> ModelResponse:
            return ModelResponse(
                provider="MOCK",
                model_name="mock-hk",
                content="ok",
                structured_json={
                    "proposals": [
                        {"strategy_id": "buy_and_hold", "params": {}},
                        {"strategy_id": "multifactor_fundamental", "params": {}},
                    ]
                },
                tokens_used=10,
                is_mock=True,
            )

    wf = AutonomousResearchWorkflow(_HkProvider())
    outcome = wf.run_cycle("WF-HK-01", "0700.HK", hk_bars, split_date=split_d)
    assert outcome.lifecycle_state == AutonomousStrategyState.VALIDATED
    assert outcome.selected_strategy_id == "buy_and_hold"
    by_id = {c.strategy_id: c for c in outcome.candidates_evaluated}
    assert by_id["buy_and_hold"].trades_executed > 0
    assert by_id["multifactor_fundamental"].passed_risk_gate is False
    assert "NO_TRADES_EXECUTED" in by_id["multifactor_fundamental"].rejection_reason


def test_independent_verifier_exact_zero_diff_and_no_agpl_backtesting() -> None:
    # Ensure AGPL `backtesting` module is NOT imported by cross_validation
    if "backtesting" in sys.modules:
        del sys.modules["backtesting"]
    import aqts_backtest.cross_validation as xval_mod

    importlib.reload(xval_mod)
    assert "backtesting" not in sys.modules

    osc = [
        Decimal("100") + Decimal(str(round(12.0 * ((i % 10) - 4.5) / 4.5, 2))) for i in range(55)
    ]
    us_bars = _trading_bars("XVAL.US", Market.US, date(2026, 1, 2), 55, osc)
    xrep = run_sma_cross_validation(us_bars, fast=4, slow=10, initial_cash=Decimal("100000.00"))
    assert xrep.nav_diff_pct == Decimal("0.0000")
    assert xrep.independent_ledger_passed is True
    assert xrep.independent_max_nav_diff == Decimal("0.00")

    # Multi-currency + corporate action split + BASE costs independent verification
    hk_bars = _trading_bars("0700.HK", Market.HK, date(2026, 1, 2), 30, [Decimal("100.00")] * 30)
    us_sub = _trading_bars("AAPL.US", Market.US, date(2026, 1, 2), 30, [Decimal("150.00")] * 30)
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128205"),
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                "PIT_TEST_FX",
            ),
            FxRateQuote(
                Currency.USD,
                Currency.HKD,
                Decimal("7.800000"),
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                "PIT_TEST_FX",
            ),
        )
    )
    split_ev = CorporateActionEvent(
        instrument_uid=us_sub[0].instrument_uid,
        symbol="AAPL.US",
        kind=ActionKind.SPLIT,
        ex_date=us_sub[10].market_date,
        available_at_utc=datetime(2026, 1, 5, 0, 0, tzinfo=UTC),
        value=Decimal("2"),
    )
    cm = VersionedCostModel(CostMode.BASE)
    sched = _ScriptedStrategy(
        {
            us_sub[1].market_date: [
                ("AAPL.US", Market.US, Side.BUY),
                ("0700.HK", Market.HK, Side.BUY),
            ],
            us_sub[20].market_date: [
                ("AAPL.US", Market.US, Side.SELL),
                ("0700.HK", Market.HK, Side.SELL),
            ],
        }
    )
    init_cash = {Currency.USD: Decimal("50000.00"), Currency.HKD: Decimal("200000.00")}
    out = EventDrivenBacktestEngine(cost_model=cm).run(
        bars_by_symbol={"AAPL.US": us_sub, "0700.HK": hk_bars},
        strategy=sched,
        initial_cash_by_currency=init_cash,
        base_currency=Currency.USD,
        fx_table=fx,
        corporate_actions=(split_ev,),
        benchmark_symbol="0700.HK",
        run_id="BT-INDEP-MULTI",
    )
    ver = verify_backtest_output_independently(
        output=out,
        bars_by_symbol={"AAPL.US": us_sub, "0700.HK": hk_bars},
        initial_cash_by_currency=init_cash,
        base_currency=Currency.USD,
        fx_table=fx,
        cost_model=cm,
        corporate_actions=(split_ev,),
    )
    assert ver.passed is True
    assert ver.max_nav_diff == Decimal("0.00")
    assert ver.cash_diff == Decimal("0.00")
    assert ver.pos_diff == 0
    # BUG-BT-08: benchmark converted via PIT FX (constant 100 HKD * 0.128205 -> 0% return)
    assert out.metrics.benchmark_return_pct == Decimal("0.0000")


def test_bug_bt_08_benchmark_fx_conversion_changes_with_fx() -> None:
    us_bars = _trading_bars("AAPL.US", Market.US, date(2026, 1, 5), 4, [Decimal("100.00")] * 4)
    hk_bars = _trading_bars("0700.HK", Market.HK, date(2026, 1, 5), 4, [Decimal("100.00")] * 4)
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.120000"),
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                "FX_1",
            ),
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.132000"),
                hk_bars[-1].available_at_utc,
                "FX_2",
            ),
        )
    )
    out = EventDrivenBacktestEngine().run(
        bars_by_symbol={"AAPL.US": us_bars, "0700.HK": hk_bars},
        strategy=_ScriptedStrategy({}),
        initial_cash_by_currency={Currency.USD: Decimal("10000.00")},
        base_currency=Currency.USD,
        fx_table=fx,
        benchmark_symbol="0700.HK",
    )
    # 100 HKD went from 12.00 USD to 13.20 USD -> +10.0000% USD-translated benchmark return
    assert out.metrics.benchmark_return_pct == Decimal("10.0000")


def test_strategies_part10_buy_and_hold_retry_and_lookahead_guard() -> None:
    reg = build_default_registry()
    ids = reg.list_ids()
    assert len(ids) == 16
    assert {"ema_crossover", "bollinger_reversion", "linear_alpha_model"}.issubset(set(ids))

    # All 16 strategies instantiate with custom params via instantiate_safe_proposal
    for sid in ids:
        st = instantiate_safe_proposal(sid, {})
        assert st.metadata.strategy_id == sid

    # BuyAndHold retries BUY if day 2 had 0 volume (skipped/halted)
    b_list = list(_trading_bars("BH.US", Market.US, date(2026, 1, 5), 5, [Decimal("100")] * 5))
    b_list[1] = replace(b_list[1], volume=0)
    bh_out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.ZERO)).run(
        bars_by_symbol={"BH.US": tuple(b_list)},
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={Currency.USD: Decimal("10000.00")},
    )
    assert any(o.status == "SKIPPED_HALTED" for o in bh_out.orders)
    assert any(o.status == "FILLED" and o.fill_date == b_list[2].market_date for o in bh_out.orders)

    # LinearAlphaModel causality & look-ahead rejection
    trend_prices = [Decimal("100") + Decimal(i) * Decimal("0.8") for i in range(45)]
    t_bars = _trading_bars("LIN.US", Market.US, date(2026, 1, 2), 45, trend_prices)
    lin = instantiate_safe_proposal("linear_alpha_model", {"train_window": 15})
    as_of_35 = t_bars[34].available_at_utc
    sig_35 = lin.generate_signals({"LIN.US": t_bars[:35]}, as_of_35)
    assert len(sig_35) == 1
    with pytest.raises(ValueError, match="Look-ahead"):
        lin.generate_signals({"LIN.US": t_bars[:36]}, as_of_35)

    # Donchian adjusted basis consistency under 2:1 split
    pre_split = [Decimal("100.00")] * 22
    post_split = [Decimal("50.00")] * 5
    raw_split_bars = _trading_bars(
        "SPL.US", Market.US, date(2026, 1, 2), 27, pre_split + post_split
    )
    split_ev = CorporateActionEvent(
        instrument_uid=raw_split_bars[0].instrument_uid,
        symbol="SPL.US",
        kind=ActionKind.SPLIT,
        ex_date=raw_split_bars[22].market_date,
        available_at_utc=datetime(2026, 1, 10, 0, 0, tzinfo=UTC),
        value=Decimal("2"),
    )
    don_out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.ZERO)).run(
        bars_by_symbol={"SPL.US": raw_split_bars},
        strategy=DonchianBreakoutStrategy(entry_period=10, exit_period=5),
        initial_cash_by_currency={Currency.USD: Decimal("10000.00")},
        corporate_actions=(split_ev,),
    )
    assert don_out.price_basis == "PIT_CA_ADJUSTED_RESEARCH_RAW_FILL"


def test_factor_analysis_ic_rank_ic_quantiles_turnover_and_stability() -> None:
    # Construct 6 symbols with monotonic factor alpha -> positive IC, Rank IC, Q5 > Q1 spread
    syms = [f"F{i}.US" for i in range(1, 7)]
    dates = [date(2026, 2, 2) + timedelta(days=i) for i in range(12)]
    factor_by_date: dict[date, dict[str, Decimal]] = {}
    fwd_by_date: dict[date, dict[str, Decimal]] = {}
    for di, d in enumerate(dates):
        factor_by_date[d] = {}
        fwd_by_date[d] = {}
        for si, s in enumerate(syms):
            score = Decimal(si + 1) + Decimal(di % 2) * Decimal("0.05")
            fwd = Decimal(si + 1) * Decimal("0.01")
            factor_by_date[d][s] = score
            fwd_by_date[d][s] = fwd

    ts = compute_factor_tearsheet(
        factor_by_date, fwd_by_date, n_quantiles=5, factor_name="alpha_demo"
    )
    assert ts.mean_ic > Decimal("0.9000")
    assert ts.mean_rank_ic > Decimal("0.9000")
    assert ts.q5_minus_q1_spread > Decimal("0.000000")
    assert ts.ic_sign_consistent is True
    assert ts.stability_score > Decimal("0.9000")
    payload = ts.to_dict()
    assert payload["factor_name"] == "alpha_demo"
    assert "Q5" in payload["quantile_returns"]

    # Also test bar-based factor builder
    bars_map = {
        s: generate_synthetic_bars(s, Market.US, date(2026, 1, 2), 35, Decimal(50 + idx * 10))
        for idx, s in enumerate(syms)
    }
    f_map, r_map = build_factor_and_forward_returns_from_bars(
        bars_map, factor_kind="composite", lookback=8, forward_horizon=3
    )
    ts_bars = compute_factor_tearsheet(f_map, r_map, n_quantiles=5, factor_name="composite_8")
    assert ts_bars.n_dates > 5


def test_six_agent_research_lab_winning_losing_overfit_and_v2_routes(tmp_path: Path) -> None:
    # Upward trend with mild oscillation so buy_and_hold wins, while losing/no-trade/invalid fail
    up_prices = [Decimal("100.00") + Decimal(i) * Decimal("1.50") for i in range(60)]
    bars = _trading_bars("LAB.US", Market.US, date(2026, 1, 2), 60, up_prices)
    split_d = bars[35].market_date

    store = LabExperimentStore(tmp_path / "lab.db")
    lab = MultiAgentResearchLab(store=store)
    candidates: list[dict[str, object]] = [
        {"strategy_id": "buy_and_hold", "params": {}},
        {"strategy_id": "multifactor_fundamental", "params": {}},
        {
            "strategy_id": "rsi_mean_reversion",
            "params": {"period": 14, "oversold": 20, "overbought": 80},
        },
    ]
    outcome = lab.run_experiment(
        workflow_id="LAB-TEST-01",
        symbol="LAB.US",
        bars=bars,
        split_date=split_d,
        candidates=candidates,
        min_oos_return_pct=Decimal("1.00"),
    )
    assert outcome.roles_executed == PART9_AGENT_ROLES
    assert outcome.verdict == "APPROVED_FOR_SIM_INTENT"
    assert outcome.selected_strategy_id == "buy_and_hold"
    assert outcome.research_intent is not None
    assert outcome.research_intent.runtime_mode == "OFFLINE_REPLAY"
    assert outcome.qa_report is not None
    assert outcome.qa_report.passed is True
    assert outcome.qa_report.max_nav_diff == Decimal("0.00")
    assert outcome.qa_report.lookahead_clean is True

    # ALL experiments (winning AND losing/rejected) recorded in SQLite with PART 10 metadata
    saved = store.list_records(workflow_id="LAB-TEST-01")
    assert len(saved) == 3
    statuses = {r["strategy_id"]: r["outcome_status"] for r in saved}
    assert statuses["buy_and_hold"] == "APPROVED"
    assert statuses["multifactor_fundamental"] == "REJECTED_NO_TRADES"
    assert statuses["rsi_mean_reversion"] in ("REJECTED_NO_TRADES", "REJECTED_LOSING")
    for rec in saved:
        assert rec["dataset_sha256"] == outcome.dataset_sha256
        assert rec["backtest_id"]
        assert rec["experiment_id"]
        assert isinstance(rec["logs"], list) and len(rec["logs"]) >= 2

    # Losing / overfit rejection scenario (downtrending prices)
    down_prices = [Decimal("200.00") - Decimal(i) * Decimal("1.50") for i in range(60)]
    down_bars = _trading_bars("BEAR.US", Market.US, date(2026, 1, 2), 60, down_prices)
    lose_out = lab.run_experiment(
        workflow_id="LAB-TEST-LOSE",
        symbol="BEAR.US",
        bars=down_bars,
        split_date=down_bars[35].market_date,
        candidates=[{"strategy_id": "buy_and_hold", "params": {}}],
        min_oos_return_pct=Decimal("0.00"),
    )
    assert lose_out.verdict == "REJECTED_NO_VALID_CANDIDATE"
    assert lose_out.research_intent is None
    assert lose_out.experiments[0].outcome_status == "REJECTED_LOSING"

    # Mountable FastAPI routes_research_v2 over local ParquetDataLake
    lake_dir = tmp_path / "lake"
    lake = ParquetDataLake(lake_dir)
    lake.write_normalized_incremental(bars)
    for i in range(1, 6):
        sym_f = f"FA{i}.US"
        fb = _trading_bars(
            sym_f,
            Market.US,
            date(2026, 1, 2),
            40,
            [Decimal(40 + i * 5) + Decimal(j) * Decimal(i) * Decimal("0.2") for j in range(40)],
        )
        lake.write_normalized_incremental(fb)

    app = FastAPI()
    app.include_router(create_research_v2_router(state_dir=tmp_path, lake_dir=lake_dir))
    client = TestClient(app)

    r_lab = client.post(
        "/api/research/multi-agent",
        json={
            "symbol": "LAB.US",
            "candidates": [{"strategy_id": "buy_and_hold", "params": {}}],
        },
    )
    assert r_lab.status_code == 200
    assert r_lab.json()["verdict"] == "APPROVED_FOR_SIM_INTENT"
    assert r_lab.json()["research_intent"]["symbol"] == "LAB.US"

    r_fa = client.post(
        "/api/research/factor-analysis",
        json={
            "symbols": [f"FA{i}.US" for i in range(1, 6)],
            "factor_kind": "momentum",
            "lookback": 5,
            "forward_horizon": 3,
            "n_quantiles": 5,
        },
    )
    assert r_fa.status_code == 200
    assert "ic_summary" in r_fa.json()
    assert "quantile_returns" in r_fa.json()

    r_missing = client.post(
        "/api/research/multi-agent",
        json={"symbol": "MISSING.US"},
    )
    assert r_missing.status_code == 404
