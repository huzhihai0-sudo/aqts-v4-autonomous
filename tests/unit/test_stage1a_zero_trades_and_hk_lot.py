"""Stage 1a tests: zero-trade dash metrics, legacy normalization, and HK board-lot handling."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from aqts_api.app import _normalize_backtest_record
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_strategy.builtins import build_default_registry
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata


def _make_hk_bars(symbol: str, prices: list[str]) -> tuple[NormalizedBar, ...]:
    start = date(2026, 1, 2)
    bars: list[NormalizedBar] = []
    for i, px in enumerate(prices):
        d = start + timedelta(days=i)
        ts = datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC)
        avail = datetime(d.year, d.month, d.day, 8, 5, tzinfo=UTC)
        p = Decimal(px)
        bars.append(
            NormalizedBar(
                symbol=symbol,
                instrument_uid=f"HK:{symbol}",
                market=Market.HK,
                interval=BarInterval.D1,
                market_date=d,
                timestamp_utc=ts,
                available_at_utc=avail,
                exchange_tz="Asia/Hong_Kong",
                currency=Currency.HKD,
                open_raw=p,
                high_raw=p + Decimal("2"),
                low_raw=p - Decimal("2"),
                close_raw=p,
                volume=10_000_000,
                provider="test_fixture",
                origin_tag=DataOriginTag.LICENSED_DATA,
                data_version="test-v1",
                ingested_at_utc=avail,
            )
        )
    return tuple(bars)


class _AlwaysBuyOnce:
    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            strategy_id="test_buy_once",
            version="1.0",
            name="Test Buy Once",
            warmup_bars=1,
            required_fields=("close_raw",),
            markets=(Market.HK,),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.CANDIDATE,
            params={},
        )

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in visible_bars_by_symbol.items():
            if len(bars) == 2:
                out.append(
                    Signal(
                        symbol=sym,
                        market=Market.HK,
                        side=Side.BUY,
                        decision_time=as_of_utc,
                        effective_after=as_of_utc,
                        strategy_version="1.0",
                        reason="test_buy",
                    )
                )
        return tuple(out)


def test_zero_filled_trades_marks_return_drawdown_excess_as_none() -> None:
    # Single symbol passed to pairs_trading_zscore produces 0 orders -> all headline ratios None
    bars = _make_hk_bars("700.HK", ["612.0", "580.0", "540.0", "500.0", "450.0", "400.0", "334.4"] * 4)
    eng = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(mode=CostMode.BASE),
        lot_sizes={"700.HK": 100},
    )
    strat = build_default_registry().get_class("pairs_trading_zscore")()
    out = eng.run(
        bars_by_symbol={"700.HK": bars},
        strategy=strat,
        initial_cash_by_currency={Currency.HKD: Decimal("100000.00")},
        base_currency=Currency.HKD,
        benchmark_symbol="700.HK",
    )
    m = out.metrics
    assert m.filled_orders_count == 0
    assert m.cumulative_return_pct is None
    assert m.max_drawdown_pct is None
    assert m.excess_return_pct is None
    assert m.benchmark_return_pct is not None
    assert any("ZERO_FILLED_TRADES" in w for w in m.warnings)


def test_hk_insufficient_funds_for_1_lot_explicitly_marked_and_metrics_dash() -> None:
    # 700.HK at 610 HKD, 1 lot = 100 shares = 61,000 HKD; 20,000 HKD is below 1 lot
    bars = _make_hk_bars("700.HK", ["610.0", "610.0", "600.0", "580.0", "550.0"])
    eng = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(mode=CostMode.BASE),
        lot_sizes={"700.HK": 100},
    )
    out = eng.run(
        bars_by_symbol={"700.HK": bars},
        strategy=_AlwaysBuyOnce(),
        initial_cash_by_currency={Currency.HKD: Decimal("20000.00")},
        base_currency=Currency.HKD,
        benchmark_symbol="700.HK",
    )
    assert out.metrics.filled_orders_count == 0
    assert out.metrics.rejected_lot_count == 1
    assert out.orders[0].status == "REJECTED_LOT"
    assert out.metrics.cumulative_return_pct is None
    assert out.metrics.excess_return_pct is None
    assert out.metrics.max_drawdown_pct is None
    assert any("INSUFFICIENT_FUNDS_FOR_LOT" in w for w in out.metrics.warnings)


def test_hk_board_lot_rounds_down_to_whole_lot() -> None:
    # 700.HK at 400 HKD, 1 lot = 100 shares (40,000 HKD). 100,000 * 0.95 = 95,000 -> rounds down to 200 shares
    bars = _make_hk_bars("700.HK", ["400.0", "400.0", "400.0", "420.0", "430.0"])
    eng = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(mode=CostMode.BASE),
        lot_sizes={"700.HK": 100},
    )
    out = eng.run(
        bars_by_symbol={"700.HK": bars},
        strategy=_AlwaysBuyOnce(),
        initial_cash_by_currency={Currency.HKD: Decimal("100000.00")},
        base_currency=Currency.HKD,
        benchmark_symbol="700.HK",
    )
    assert out.metrics.filled_orders_count == 1
    assert out.orders[0].status == "FILLED"
    assert out.orders[0].quantity == 200
    assert out.orders[0].quantity % 100 == 0
    assert out.metrics.cumulative_return_pct is not None


def test_legacy_zero_trade_db_record_normalizes_to_dash() -> None:
    legacy = {
        "run_id": "RUN-LEGACY-007",
        "strategy_id": "custom:cs-test",
        "symbols": ["700.HK"],
        "orders": [
            {"status": "REJECTED_LOT", "quantity": 0},
            {"status": "SKIPPED_NO_POSITION", "quantity": 0},
        ],
        "metrics": {
            "cumulative_return_pct": "0.0000",
            "max_drawdown_pct": "0.0000",
            "excess_return_pct": "45.3595",
            "benchmark_return_pct": "-45.3595",
            "warnings": [],
        },
    }
    norm = _normalize_backtest_record(legacy)
    assert norm["metrics"]["filled_orders_count"] == 0
    assert norm["metrics"]["rejected_lot_count"] == 1
    assert norm["metrics"]["cumulative_return_pct"] == "—"
    assert norm["metrics"]["max_drawdown_pct"] == "—"
    assert norm["metrics"]["excess_return_pct"] == "—"
    assert norm["metrics"]["benchmark_return_pct"] == "-45.3595"
