"""Integration tests for event backtester, cross-validation, experiment ledger, and HTML."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.cross_validation import run_sma_cross_validation
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.types import Currency, Market
from aqts_data.corporate_actions import (
    ActionKind,
    CorporateActionEvent,
    UnsupportedCorporateActionError,
)
from aqts_data.importers import generate_synthetic_bars
from aqts_portfolio.multi_currency_ledger import FxRateQuote, PitFxRateTable
from aqts_research.experiment import ExperimentLedger, ExperimentVerdict, ResearchExperimentConfig
from aqts_strategy.builtins import BuyAndHoldStrategy


def test_multi_market_backtest_with_split_halted_day_and_repeatability() -> None:
    us = generate_synthetic_bars("SYN_U.US", Market.US, date(2026, 1, 2), 25, Decimal("100.00"))
    hk = generate_synthetic_bars("SYN_H.HK", Market.HK, date(2026, 1, 2), 25, Decimal("50.00"))
    # Drop 2nd US bar to simulate halted/missing session carryover
    us_with_gap = (us[0], *us[2:])
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128205"),
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                "SYN_FX",
            ),
        )
    )
    split = CorporateActionEvent(
        instrument_uid=us[0].instrument_uid,
        symbol="SYN_U.US",
        kind=ActionKind.SPLIT,
        ex_date=us[10].market_date,
        available_at_utc=datetime(2026, 1, 5, 0, 0, tzinfo=UTC),
        value=Decimal("2"),
    )
    engine = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.BASE),
        lot_sizes={"SYN_U.US": 1, "SYN_H.HK": 100},
    )
    out1 = engine.run(
        bars_by_symbol={"SYN_U.US": us_with_gap, "SYN_H.HK": hk},
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={
            Currency.USD: Decimal("20000.00"),
            Currency.HKD: Decimal("50000.00"),
        },
        base_currency=Currency.USD,
        fx_table=fx,
        corporate_actions=(split,),
        benchmark_symbol="SYN_U.US",
    )
    out2 = engine.run(
        bars_by_symbol={"SYN_U.US": us_with_gap, "SYN_H.HK": hk},
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={
            Currency.USD: Decimal("20000.00"),
            Currency.HKD: Decimal("50000.00"),
        },
        base_currency=Currency.USD,
        fx_table=fx,
        corporate_actions=(split,),
        benchmark_symbol="SYN_U.US",
    )
    assert out1 == out2
    assert any(o.status == "SKIPPED_HALTED" for o in out1.orders)
    assert all(s.accounting_error == Decimal("0.00") for s in out1.daily_snapshots)
    # Unsupported complex corporate action blocks backtest
    with pytest.raises(UnsupportedCorporateActionError):
        engine.run(
            bars_by_symbol={"SYN_U.US": us},
            strategy=BuyAndHoldStrategy(),
            initial_cash_by_currency={Currency.USD: Decimal("10000.00")},
            unsupported_action_tags=("SPIN_OFF",),
        )


def test_independent_cross_validation_with_backtesting_py() -> None:
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_backtest_demo

    bars = run_backtest_demo.generate_oscillating_synthetic_bars(
        "SYN_XV.US", Market.US, date(2026, 1, 2), 60, Decimal("200.00")
    )
    xval = run_sma_cross_validation(bars, fast=5, slow=12, initial_cash=Decimal("100000.00"))
    assert xval.aqts_final_nav > Decimal("0")
    assert xval.bt_final_nav > Decimal("0")
    assert xval.nav_diff_pct < Decimal("5.0000")
    assert len(xval.non_equivalent_notes) >= 2


def test_experiment_ledger_budget_and_html_report_matches_ledger(tmp_path: Path) -> None:
    cfg = ResearchExperimentConfig(
        experiment_id="EXP-001",
        strategy_id="sma_crossover",
        strategy_version="1.0.0",
        universe=("SYN_DEMO.US",),
        data_snapshot_id="DEMO_SNAP_001",
        start_date=date(2026, 1, 2),
        end_date=date(2026, 5, 15),
        in_sample_end=date(2026, 3, 31),
        out_of_sample_start=date(2026, 4, 1),
        initial_cash=Decimal("100000.00"),
        strategy_params={"fast": 5, "slow": 15},
        cost_model_mode="BASE",
        random_seed=42,
        benchmark_symbol="SYN_DEMO.US",
    )
    ledger = ExperimentLedger(max_trials_budget=1)
    ledger.record_trial(
        cfg,
        Decimal("2.50"),
        Decimal("-0.40"),
        ExperimentVerdict.INCONCLUSIVE_INSUFFICIENT_EVIDENCE,
        "Synthetic demo only",
    )
    with pytest.raises(RuntimeError, match="budget exhausted"):
        ledger.record_trial(cfg, Decimal("1.0"), None, ExperimentVerdict.REJECTED_NO_EDGE)

    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_backtest_demo

    html_out = tmp_path / "demo.html"
    payload = run_backtest_demo.build_report(
        symbol="SYN_DEMO.US",
        strategy_id="sma_crossover",
        initial_cash=Decimal("100000.00"),
        fast=5,
        slow=15,
        cost_mode=CostMode.BASE,
        output_html=html_out,
    )
    html_text = html_out.read_text(encoding="utf-8")
    assert "SYNTHETIC" in html_text
    assert str(payload["final_nav"]) in html_text
    saved_json = json.loads(html_out.with_suffix(".json").read_text(encoding="utf-8"))
    assert saved_json["final_nav"] == payload["final_nav"]
