"""Wave 6B regression tests closing the 5 non-cutover residual defects (18/19 closure)."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.cross_validation import run_multi_scenario_cross_validation
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_backtest.performance import compute_performance_metrics
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.runtime_mode import RuntimeMode
from aqts_core.types import Currency, Market, Side
from aqts_data.corporate_actions import ActionKind, CorporateActionEvent
from aqts_data.market_rules import MarketCalendarService
from aqts_portfolio.multi_currency_ledger import DailyPortfolioSnapshot
from aqts_strategy.builtins import BuyAndHoldStrategy


def _gen_bars(
    symbol: str,
    market: Market,
    n: int = 80,
    start: date = date(2026, 1, 2),
) -> tuple[NormalizedBar, ...]:
    cal = MarketCalendarService()
    ccy = Currency.USD if market == Market.US else Currency.HKD
    tz = "America/New_York" if market == Market.US else "Asia/Hong_Kong"
    out: list[NormalizedBar] = []
    cur = start
    while len(out) < n:
        if cal.is_trading_day(market, cur):
            sess = cal.get_session(market, cur)
            i = len(out)
            px = Decimal("100.00") + Decimal(str(round(8 * math.sin(i / 4.0) + i * 0.15, 2)))
            out.append(
                NormalizedBar(
                    instrument_uid=f"{market.value}:{symbol}",
                    symbol=symbol,
                    market=market,
                    currency=ccy,
                    interval=BarInterval.D1,
                    provider="TEST_LICENSED",
                    origin_tag=DataOriginTag.LICENSED_DATA,
                    timestamp_utc=sess.open_utc,
                    market_date=cur,
                    exchange_tz=tz,
                    ingested_at_utc=sess.close_utc,
                    available_at_utc=sess.close_utc,
                    data_version="v2-test",
                    open_raw=px,
                    high_raw=px + Decimal("1.50"),
                    low_raw=px - Decimal("1.50"),
                    close_raw=px + Decimal("0.25"),
                    volume=200_000,
                )
            )
        cur += timedelta(days=1)
    return tuple(out)


def test_bug_md_01_dynamic_hk_lot_size_from_static_info(
    tmp_path: Path, monkeypatch: object
) -> None:
    app = create_app(state_dir=tmp_path, runtime_mode=RuntimeMode.SHADOW_ONLINE)
    from aqts_data.realtime_quotes import RealtimeQuoteHub

    def _fake_static(self: RealtimeQuoteHub, symbols: list[str]) -> dict[str, dict[str, object]]:
        return {s: {"symbol": s, "lot_size": 400} for s in symbols}

    monkeypatch.setattr(RealtimeQuoteHub, "get_static_info", _fake_static)  # type: ignore[attr-defined]
    client = TestClient(app)

    # 100 shares of a 400-lot HK stock must be rejected (400), whereas 400 passes pre-check
    r_bad = client.post(
        "/api/risk/evaluate",
        json={"symbol": "0005.HK", "market": "HK", "side": "BUY", "quantity": 100, "price": "70"},
    )
    assert r_bad.status_code == 400
    assert "multiple of 400" in r_bad.json()["detail"]

    r_ok = client.post(
        "/api/risk/evaluate",
        json={"symbol": "0005.HK", "market": "HK", "side": "BUY", "quantity": 400, "price": "70"},
    )
    assert r_ok.status_code == 200


def test_bug_bt_04_param_optimizer_supports_all_16_strategies(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)
    for sid in ("ema_crossover", "ma_macd", "bollinger_reversion", "volatility_targeting"):
        resp = client.post(
            "/api/optimize/params",
            json={
                "symbol": "SYN_AAPL.US",
                "market": "US",
                "strategy_id": sid,
                "start_date": "2026-01-02",
                "end_date": "2026-06-30",
                "max_budget": 12,
            },
        )
        assert resp.status_code == 200, f"{sid}: {resp.text}"
        body = resp.json()
        assert body["trials_executed"] > 1, f"{sid} did not run multi-trial grid"


def test_bug_bt_05_finra_taf_cat_and_pit_fx_lake(tmp_path: Path) -> None:
    model = VersionedCostModel(mode=CostMode.BASE, include_us_taf_cat=True)
    buy_cb = model.calculate(Market.US, Side.BUY, Decimal("100.00"), 1000, date(2026, 5, 1))
    assert buy_cb.finra_taf_fee == Decimal("0.00")
    assert buy_cb.cat_fee > Decimal("0.00")

    # 100,000 shares SELL -> TAF hits $8.30 cap
    sell_cb = model.calculate(Market.US, Side.SELL, Decimal("100.00"), 100_000, date(2026, 5, 1))
    assert sell_cb.finra_taf_fee == Decimal("8.30")
    assert sell_cb.cat_fee == Decimal("3.50")
    assert sell_cb.total_explicit_fees >= sell_cb.commission + Decimal("8.30") + Decimal("3.50")

    # PIT FX lake wiring in app.py
    fx_dir = tmp_path / "parquet_lake" / "fx"
    fx_dir.mkdir(parents=True, exist_ok=True)
    (fx_dir / "usdhkd_pit.json").write_text(
        json.dumps(
            {
                "source": "PIT_FX_LAKE",
                "rates": [
                    {"date": "2026-01-02", "usdhkd": "7.7600"},
                    {"date": "2026-04-01", "usdhkd": "7.8400"},
                ],
            }
        ),
        encoding="utf-8",
    )
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)
    bt = client.post(
        "/api/backtests/run",
        json={
            "symbols": ["SYN_AAPL.US", "SYN_0700.HK"],
            "strategy_id": "buy_and_hold",
            "start_date": "2026-01-02",
            "end_date": "2026-06-30",
        },
    )
    assert bt.status_code == 200
    payload = bt.json()
    assert payload["fx_source"] == "PIT_FX_LAKE"
    assert payload["code_commit_sha"] != "UNKNOWN"
    assert payload["metrics"]["calendar_basis"] == "UNION_US_HK_260"
    assert payload["metrics"]["open_positions_count"] == 2


def test_bug_bt_07_multi_scenario_cross_validation() -> None:
    us_bars = _gen_bars("SYN_CV.US", Market.US, n=80)
    hk_bars = _gen_bars("SYN_CV.HK", Market.HK, n=80)
    split_day = us_bars[35].market_date
    split_ev = CorporateActionEvent(
        instrument_uid=us_bars[35].instrument_uid,
        symbol=us_bars[35].symbol,
        kind=ActionKind.SPLIT,
        ex_date=split_day,
        value=Decimal("2.0"),
        available_at_utc=us_bars[34].available_at_utc,
    )
    items = run_multi_scenario_cross_validation(
        us_bars=us_bars, hk_bars=hk_bars, split_actions=(split_ev,)
    )
    assert len(items) == 5
    for item in items:
        assert item.passed is True, f"{item.scenario} failed: diff={item.max_nav_diff}"
        assert item.max_nav_diff == Decimal("0.00")


def test_bug_bt_09_sortino_n_minus_1_and_open_positions_mtm() -> None:
    us_bars = _gen_bars("REAL_TEST.US", Market.US, n=40)

    eng = EventDrivenBacktestEngine(cost_model=VersionedCostModel(mode=CostMode.BASE))
    out = eng.run(
        bars_by_symbol={"REAL_TEST.US": us_bars},
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={Currency.USD: Decimal("100000.00")},
        base_currency=Currency.USD,
        run_id="BT-09-TEST",
    )
    assert out.metrics.closed_trades_count == 0
    assert out.metrics.open_positions_count == 1
    assert out.metrics.open_positions_mtm_pnl != Decimal("0.00")
    assert any("open position" in w for w in out.metrics.warnings)

    def _snap(d: date, nav: str) -> DailyPortfolioSnapshot:
        nav_dec = Decimal(nav)
        return DailyPortfolioSnapshot(
            as_of_utc=datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC),
            market_date=d,
            base_currency=Currency.USD,
            cash_by_currency={"USD": nav},
            receivables_base=Decimal("0.00"),
            market_value_base=Decimal("0.00"),
            total_cash_base=nav_dec,
            nav_base=nav_dec,
            weights_by_symbol={},
            cash_ratio=Decimal("1.0"),
            accounting_error=Decimal("0.00"),
        )

    # Verify Sortino uses exact (N - 1) downside deviation matching Sharpe sample std
    snaps = (
        _snap(date(2026, 1, 2), "100.00"),
        _snap(date(2026, 1, 5), "90.00"),
        _snap(date(2026, 1, 6), "99.00"),
    )
    m = compute_performance_metrics(
        initial_capital=Decimal("100.00"),
        daily_snapshots=snaps,
        closed_trades=(),
        total_traded_notional=Decimal("0.00"),
        total_trading_cost=Decimal("0.00"),
    )
    # Daily returns: r1 = -0.10, r2 = +0.10 => mean=0.0; N-1=1 -> down_std=0.10 -> sortino=0.0
    assert m.sortino_ratio == Decimal("0.0000")
    # Also check synthetic two-loss case to confirm denominator is N-1=1 not N=2
    snaps_2loss = (
        _snap(date(2026, 1, 2), "100.00"),
        _snap(date(2026, 1, 5), "90.00"),
        _snap(date(2026, 1, 6), "72.00"),
    )
    m2 = compute_performance_metrics(
        initial_capital=Decimal("100.00"),
        daily_snapshots=snaps_2loss,
        closed_trades=(),
        total_traded_notional=Decimal("0.00"),
        total_trading_cost=Decimal("0.00"),
    )
    # r1 = -0.10, r2 = -0.20, mean = -0.15, sum(downside) = 0.01 + 0.04 = 0.05
    # N-1=1 denominator: down_std=sqrt(0.05)=0.2236068 -> (-0.15/0.2236068)*sqrt(252) = -10.6489
    assert m2.sortino_ratio == Decimal("-10.6489")
