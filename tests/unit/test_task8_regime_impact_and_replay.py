"""Task 8 tests: regime-segmented performance, square-root market impact, and end-to-end daily replay parity."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_backtest.regime_and_impact import (
    compute_regime_performance,
    compute_square_root_market_impact_bps,
)
from aqts_core.types import Currency, Side
from aqts_data.parquet_lake import ParquetDataLake
from aqts_strategy.builtins import SmaCrossoverStrategy


def test_square_root_market_impact_monotonic_with_size_and_vol() -> None:
    small = compute_square_root_market_impact_bps(
        order_qty=100, adv_shares=1_000_000, daily_volatility=Decimal("0.02")
    )
    large = compute_square_root_market_impact_bps(
        order_qty=50_000, adv_shares=1_000_000, daily_volatility=Decimal("0.02")
    )
    high_vol = compute_square_root_market_impact_bps(
        order_qty=50_000, adv_shares=1_000_000, daily_volatility=Decimal("0.05")
    )
    assert Decimal("0") < small < large < high_vol


def test_regime_performance_and_daily_replay_parity_on_real_nvda_data() -> None:
    lake_dir = Path("/var/lib/aqts/parquet_lake")
    if not (lake_dir / "normalized").exists():
        pytest.skip("Real parquet_lake not present")

    lake = ParquetDataLake(lake_dir)
    bars = tuple(b for b in lake.read_normalized("NVDA.US") if b.market_date >= date(2024, 1, 1))
    strat = SmaCrossoverStrategy()
    eng = EventDrivenBacktestEngine(cost_model=VersionedCostModel(mode=CostMode.BASE))
    bt_out = eng.run(
        bars_by_symbol={"NVDA.US": bars},
        strategy=strat,
        initial_cash_by_currency={Currency.USD: Decimal("100000")},
        base_currency=Currency.USD,
        benchmark_symbol="NVDA.US",
    )

    # 1. Regime breakdown covers BULL, BEAR, and SIDEWAYS
    bench_closes = tuple(b.close_adj or b.close_raw for b in bars)
    regimes = compute_regime_performance(bt_out.daily_snapshots, bench_closes)
    assert set(regimes.keys()) == {"BULL", "BEAR", "SIDEWAYS"}
    assert regimes["BULL"].days > 20
    assert regimes["BEAR"].days > 20
    assert regimes["SIDEWAYS"].days > 20

    # 2. End-to-end daily replay parity: feeding bars day-by-day produces identical BUY/SELL signal dates
    replay_signals: list[tuple[date, Side]] = []
    for idx in range(len(bars)):
        vis = bars[: idx + 1]
        sigs = strat.generate_signals({"NVDA.US": vis}, vis[-1].available_at_utc)
        for s in sigs:
            if s.side in (Side.BUY, Side.SELL):
                replay_signals.append((vis[-1].market_date, s.side))

    bt_signals = [(o.signal_date, o.side) for o in bt_out.orders]
    assert replay_signals == bt_signals
