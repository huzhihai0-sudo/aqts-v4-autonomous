"""Independent audit tests (CLAUDE-AUDIT): PIT revision selection and engine clock look-ahead.

These tests were written to FAIL on v3.0.0-rc1 if the defect exists.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Signal
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.importers import generate_synthetic_bars
from aqts_data.parquet_lake import ParquetDataLake
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata


def _bar(day: int, close: str, version: str, avail: datetime) -> NormalizedBar:
    return NormalizedBar(
        instrument_uid="US:REV",
        symbol="REV.US",
        market=Market.US,
        currency=Currency.USD,
        interval=BarInterval.D1,
        provider="TEST",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=datetime(2026, 3, day, 21, 0, tzinfo=UTC),
        market_date=date(2026, 3, day),
        exchange_tz="America/New_York",
        ingested_at_utc=avail,
        available_at_utc=avail,
        data_version=version,
        open_raw=Decimal("100.00"),
        high_raw=Decimal("110.00"),
        low_raw=Decimal("90.00"),
        close_raw=Decimal(close),
        volume=1000,
    )


def _lake_with_revision(tmp_path: Path) -> DuckDBAnalyticsEngine:
    lake = ParquetDataLake(tmp_path / "lake")
    d2 = datetime(2026, 3, 2, 21, 0, tzinfo=UTC)
    d3 = datetime(2026, 3, 3, 21, 0, tzinfo=UTC)
    rev = datetime(2026, 3, 5, 21, 0, tzinfo=UTC)
    lake.write_normalized_incremental(
        (
            _bar(2, "101.00", "v1", d2),
            _bar(3, "103.00", "v1", d3),
            _bar(2, "150.00", "v2_revised", rev),  # revision of 03-02, published 03-05
        )
    )
    return DuckDBAnalyticsEngine(tmp_path / "lake")


def test_pit_after_revision_returns_one_latest_visible_version_per_bar(tmp_path: Path) -> None:
    db = _lake_with_revision(tmp_path)
    rows = db.query_pit_bars(as_of_utc=datetime(2026, 3, 6, tzinfo=UTC), symbols=("REV.US",))
    db.close()
    dates = [r["market_date"] for r in rows]
    assert dates == ["2026-03-02", "2026-03-03"], f"duplicate versions leaked: {rows}"
    assert rows[0]["data_version"] == "v2_revised"


def test_pit_before_revision_still_hides_revised_values(tmp_path: Path) -> None:
    db = _lake_with_revision(tmp_path)
    rows = db.query_pit_bars(as_of_utc=datetime(2026, 3, 4, tzinfo=UTC), symbols=("REV.US",))
    db.close()
    assert [(r["market_date"], r["data_version"]) for r in rows] == [
        ("2026-03-02", "v1"),
        ("2026-03-03", "v1"),
    ]


def test_rolling_stats_do_not_double_count_revised_bars(tmp_path: Path) -> None:
    db = _lake_with_revision(tmp_path)
    rows = db.query_rolling_stats("REV.US", datetime(2026, 3, 6, tzinfo=UTC), window=5)
    db.close()
    assert len(rows) == 2, f"expected 1 row per market_date, got {len(rows)}"


class _Recorder:
    """Strategy that records the newest market_date it is allowed to see on each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[datetime, date]] = []

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            "REC",
            "1",
            "rec",
            0,
            (),
            (Market.US,),
            (BarInterval.D1,),
            StrategyLifecycle.DRAFT,
            {},
        )

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        newest = max(b.market_date for bs in visible_bars_by_symbol.values() for b in bs)
        self.calls.append((as_of_utc, newest))
        return ()


def test_engine_clock_not_driven_by_late_available_bar() -> None:
    bars = list(generate_synthetic_bars("LATE.US", Market.US, date(2026, 1, 5), 6, Decimal("100")))
    # Bar #2 is published 3 days late (e.g. a revision). Strategy on day #2 must NOT see #3..#5.
    late = replace(bars[1], available_at_utc=bars[4].available_at_utc)
    bars[1] = late
    rec = _Recorder()
    EventDrivenBacktestEngine().run(
        bars_by_symbol={"LATE.US": tuple(bars)},
        strategy=rec,
        initial_cash_by_currency={Currency.USD: Decimal("10000")},
    )
    for (_, newest), b in zip(rec.calls, sorted(bars, key=lambda x: x.market_date), strict=True):
        assert newest <= b.market_date, f"look-ahead: on {b.market_date} saw bar of {newest}"


# ---------------------------------------------------------------- ledger / PnL / PoC (independent)
import pytest  # noqa: E402

from aqts_backtest.cost_model import CostMode, VersionedCostModel  # noqa: E402
from aqts_core.types import Side  # noqa: E402
from aqts_portfolio.multi_currency_ledger import MultiCurrencyPortfolioLedger  # noqa: E402


def _daybar(d: int, o: str) -> NormalizedBar:
    ts = datetime(2026, 1, d, 14, 30, tzinfo=UTC)
    av = datetime(2026, 1, d, 21, 0, tzinfo=UTC)
    return NormalizedBar(
        "U",
        "T.US",
        Market.US,
        Currency.USD,
        BarInterval.D1,
        "T",
        DataOriginTag.SYNTHETIC,
        ts,
        date(2026, 1, d),
        "America/New_York",
        av,
        av,
        "v1",
        Decimal(o),
        Decimal(o),
        Decimal(o),
        Decimal(o),
        1_000_000,
    )


class _Sched:
    def __init__(self, m: dict[str, Side]) -> None:
        self.m = m

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            "S", "1", "s", 0, (), (Market.US,), (BarInterval.D1,), StrategyLifecycle.DRAFT, {}
        )

    def generate_signals(
        self, vis: dict[str, tuple[NormalizedBar, ...]], asof: datetime
    ) -> tuple[Signal, ...]:
        side = self.m.get(asof.date().isoformat())
        return (Signal("T.US", Market.US, side, asof, asof, "1"),) if side else ()


def test_closed_trade_pnl_reconciles_with_nav_change_including_buy_fees() -> None:
    bars = tuple(
        _daybar(d, o) for d, o in ((5, "100"), (6, "100"), (7, "100"), (8, "100.20"), (9, "100.20"))
    )
    out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE)).run(
        bars_by_symbol={"T.US": bars},
        strategy=_Sched({"2026-01-05": Side.BUY, "2026-01-07": Side.SELL}),
        initial_cash_by_currency={Currency.USD: Decimal("100000")},
    )
    nav_delta = out.metrics.final_nav - out.metrics.initial_capital
    sell = [o for o in out.orders if o.side == Side.SELL and o.status == "FILLED"][0]
    assert out.ledger_positions_final.get("T.US", 0) == 0
    assert abs(sell.realized_pnl - nav_delta) <= Decimal("0.02"), (sell.realized_pnl, nav_delta)


def test_order_replay_matches_ledger_cash_independently() -> None:
    """Rebuild cash purely from filled orders (not via ledger code) and compare."""
    bars = tuple(
        _daybar(d, o) for d, o in ((5, "100"), (6, "100"), (7, "100"), (8, "100.20"), (9, "100.20"))
    )
    out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE)).run(
        bars_by_symbol={"T.US": bars},
        strategy=_Sched({"2026-01-05": Side.BUY, "2026-01-07": Side.SELL}),
        initial_cash_by_currency={Currency.USD: Decimal("100000")},
    )
    cash = Decimal("100000")
    n = 0
    for o in out.orders:
        if o.status != "FILLED":
            continue
        assert o.fill_price is not None and o.cost_breakdown is not None
        gross = Decimal(o.quantity) * o.fill_price
        fees = o.cost_breakdown.total_explicit_fees
        cash += (-gross - fees) if o.side == Side.BUY else (gross - fees)
        n += 1
    assert abs(cash - Decimal(out.ledger_cash_final["USD"])) <= Decimal("0.01") * n


def test_poc_six_bar_result_hand_derivation() -> None:
    """9721.70 derived by hand: buy 89 @106.00*1.0005, sell 89 @103.00*0.9995, $1 min fee each."""
    buy_px = Decimal("106.00") * Decimal("1.0005")  # 106.0530
    sell_px = Decimal("103.00") * Decimal("0.9995")  # 102.9485
    qty = int((Decimal("10000") * Decimal("0.95")) // buy_px)
    assert qty == 89
    cash = Decimal("10000") - (qty * buy_px).quantize(Decimal("0.01")) - Decimal("1.00")
    assert cash == Decimal("560.28")
    cash += (qty * sell_px).quantize(Decimal("0.01")) - Decimal("1.00")
    assert cash == Decimal("9721.70")


def test_split_with_fractional_result_fails_closed() -> None:
    led = MultiCurrencyPortfolioLedger()
    led.deposit(Currency.USD, Decimal("10000"))
    led.apply_fill("T.US", Market.US, Currency.USD, Side.BUY, 5, Decimal("10"), Decimal("0"))
    with pytest.raises(ValueError, match="Fractional shares"):
        led.apply_split("T.US", Decimal("0.5"))  # 2.5 shares: must not round to 3
    assert led.positions["T.US"].quantity == 5


def test_split_integer_result_scales_cost_basis_exactly() -> None:
    led = MultiCurrencyPortfolioLedger()
    led.deposit(Currency.USD, Decimal("10000"))
    led.apply_fill("T.US", Market.US, Currency.USD, Side.BUY, 10, Decimal("10"), Decimal("0"))
    led.apply_split("T.US", Decimal("2"))
    lot = led.positions["T.US"]
    assert lot.quantity == 20 and lot.avg_cost == Decimal("5.0000")
