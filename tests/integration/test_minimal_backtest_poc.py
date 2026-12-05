"""STEP 09 minimal runnable verification reproducing the 6-bar synthetic PoC ($9,721.70)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from aqts_backtest.state_machine import DecimalStateMachineBacktestEngine
from aqts_core.types import Side
from aqts_data.fixture_provider import JsonFixtureDataProvider
from aqts_strategy.deterministic_signal import ScheduleSignalStrategy


def test_poc_6bar_exact_reproduction_and_determinism() -> None:
    provider = JsonFixtureDataProvider("tests/fixtures/poc_6bars_us.json")
    bars = provider.read_bars("SYNUS.US", as_of=datetime(2026, 12, 31, tzinfo=UTC))
    assert len(bars) == 6

    strategy = ScheduleSignalStrategy(
        signal_by_date={"2026-01-05": Side.BUY, "2026-01-07": Side.SELL}
    )
    engine = DecimalStateMachineBacktestEngine()

    res1 = engine.run(bars=bars, strategy=strategy, initial_cash=Decimal("10000.00"))
    res2 = engine.run(bars=bars, strategy=strategy, initial_cash=Decimal("10000.00"))

    # Exact match with COMPATIBILITY_POC.md verified fixture
    assert res1.final_cash == Decimal("9721.70")
    assert res1.final_nav == Decimal("9721.70")
    assert res1.final_positions == {}
    assert res1.max_accounting_error == Decimal("0.00")
    assert len(res1.trades) == 2

    # Verify T-close signal -> T+1 open execution
    buy_trade, sell_trade = res1.trades
    assert buy_trade.signal_time.date().isoformat() == "2026-01-05"
    assert buy_trade.fill_time.date().isoformat() == "2026-01-06"
    assert buy_trade.quantity == 89
    assert buy_trade.fill_price_raw == Decimal("106.0530")
    assert buy_trade.commission == Decimal("1.00")

    assert sell_trade.signal_time.date().isoformat() == "2026-01-07"
    assert sell_trade.fill_time.date().isoformat() == "2026-01-08"
    assert sell_trade.quantity == 89
    assert sell_trade.fill_price_raw == Decimal("102.9485")
    assert sell_trade.commission == Decimal("1.00")

    # Deterministic repeat runs
    assert res1 == res2


def test_prefix_truncation_invariance_no_lookahead() -> None:
    provider = JsonFixtureDataProvider("tests/fixtures/poc_6bars_us.json")
    full_bars = provider.read_bars("SYNUS.US", as_of=datetime(2026, 12, 31, tzinfo=UTC))
    prefix_bars = provider.read_bars("SYNUS.US", as_of=datetime(2026, 1, 6, 21, 0, tzinfo=UTC))
    assert len(prefix_bars) == 3

    strategy = ScheduleSignalStrategy(
        signal_by_date={"2026-01-05": Side.BUY, "2026-01-07": Side.SELL}
    )
    engine = DecimalStateMachineBacktestEngine()

    res_full = engine.run(bars=full_bars, strategy=strategy, initial_cash=Decimal("10000.00"))
    res_prefix = engine.run(bars=prefix_bars, strategy=strategy, initial_cash=Decimal("10000.00"))

    assert res_prefix.daily_states == res_full.daily_states[:3]
    assert res_prefix.trades == res_full.trades[:1]


def test_strategy_rejects_future_bar_injection() -> None:
    provider = JsonFixtureDataProvider("tests/fixtures/poc_6bars_us.json")
    bars = provider.read_bars("SYNUS.US", as_of=datetime(2026, 12, 31, tzinfo=UTC))
    strategy = ScheduleSignalStrategy({})
    with pytest.raises(ValueError, match="Look-ahead violation"):
        strategy.evaluate(visible_bars=bars, as_of=datetime(2026, 1, 5, 21, 0, tzinfo=UTC))
