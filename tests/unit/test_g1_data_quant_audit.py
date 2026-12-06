"""Stage G1 Data & Quant Financial Audit regression and edge-case tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_backtest.performance import ClosedTradeSummary, compute_performance_metrics
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar, QualityIssueCode
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.importers import generate_synthetic_bars
from aqts_data.parquet_lake import ParquetDataLake
from aqts_data.quality import DataQualityValidator
from aqts_portfolio.multi_currency_ledger import (
    DailyPortfolioSnapshot,
    FxRateQuote,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
)
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata


def _mk_bar(
    sym: str,
    mkt: Market,
    d: date,
    o: str,
    h: str,
    lo: str,
    c: str,
    vol: int = 100_000,
    avail: datetime | None = None,
    ts_utc: datetime | None = None,
    tz: str | None = None,
    version: str = "v1",
    uid: str | None = None,
) -> NormalizedBar:
    ccy = Currency.USD if mkt == Market.US else Currency.HKD
    ex_tz = tz or ("America/New_York" if mkt == Market.US else "Asia/Hong_Kong")
    open_utc = ts_utc or (
        datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC)
    )
    av = avail or (
        datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC)
    )
    return NormalizedBar(
        instrument_uid=uid or f"{mkt.value}:{sym}",
        symbol=sym,
        market=mkt,
        currency=ccy,
        interval=BarInterval.D1,
        provider="G1_TEST",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=open_utc,
        market_date=d,
        exchange_tz=ex_tz,
        ingested_at_utc=av,
        available_at_utc=av,
        data_version=version,
        open_raw=Decimal(o),
        high_raw=Decimal(h),
        low_raw=Decimal(lo),
        close_raw=Decimal(c),
        volume=vol,
    )


class _ScheduleMultiStrategy:
    def __init__(self, schedule: dict[date, list[tuple[str, Market, Side]]]) -> None:
        self._schedule = schedule
        self.seen_dates_by_call: list[tuple[date, dict[str, tuple[date, ...]]]] = []

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            "G1_MULTI_STRAT",
            "1.0",
            "G1 Multi Strat",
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
        self.seen_dates_by_call.append(
            (
                newest,
                {
                    sym: tuple(b.market_date for b in bs)
                    for sym, bs in visible_bars_by_symbol.items()
                },
            )
        )
        items = self._schedule.get(newest, [])
        return tuple(
            Signal(sym, mkt, side, as_of_utc, as_of_utc, "1.0", "g1_test")
            for sym, mkt, side in items
        )


def _snap(nav: str, d: date = date(2026, 1, 5)) -> DailyPortfolioSnapshot:
    return DailyPortfolioSnapshot(
        as_of_utc=datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC),
        market_date=d,
        base_currency=Currency.USD,
        cash_by_currency={"USD": nav, "HKD": "0.00"},
        receivables_base=Decimal("0.00"),
        market_value_base=Decimal("0.00"),
        total_cash_base=Decimal(nav),
        nav_base=Decimal(nav),
        weights_by_symbol={},
        cash_ratio=Decimal("1.000000"),
        accounting_error=Decimal("0.00"),
    )


# ---------------------------------------------------------------------------
# 1. Strict Multi-Currency FX & Cross-Market Alignment
# ---------------------------------------------------------------------------


def test_missing_fx_fails_closed_for_cash_position_and_receivable() -> None:
    ts = datetime(2026, 1, 5, 21, 0, tzinfo=UTC)
    empty_fx = PitFxRateTable()

    # Non-zero non-base cash without FX raises KeyError & ValueError
    led_cash = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
    led_cash.deposit(Currency.HKD, Decimal("1000.00"))
    with pytest.raises(ValueError, match="1:1 conversion is prohibited"):
        led_cash.snapshot(ts, date(2026, 1, 5), {}, empty_fx)
    with pytest.raises(KeyError):
        led_cash.snapshot(ts, date(2026, 1, 5), {}, empty_fx)

    # Non-zero non-base position even when HKD cash is 0.00 without FX at snapshot time
    fx_only_t0 = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128205"),
                datetime(2026, 1, 5, 1, 0, tzinfo=UTC),
                "FRED:DEXHKUS",
            ),
        )
    )
    led_pos = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
    led_pos.deposit(Currency.HKD, Decimal("10000.00"))
    led_pos.apply_fill(
        "0700.HK", Market.HK, Currency.HKD, Side.BUY, 100, Decimal("100.00"), Decimal("0.00")
    )
    assert led_pos.cash[Currency.HKD] == Decimal("0.00")
    with pytest.raises(ValueError, match="1:1 conversion is prohibited"):
        led_pos.snapshot(ts, date(2026, 1, 5), {"0700.HK": Decimal("101.00")}, empty_fx)

    # Snapshot with valid PIT FX records provenance
    snap = led_pos.snapshot(ts, date(2026, 1, 5), {"0700.HK": Decimal("101.00")}, fx_only_t0)
    assert snap.fx_source == "FRED:DEXHKUS"
    assert snap.fx_rates_used == {"HKD->USD": "0.128205"}
    assert snap.fx_sources_by_pair == {"HKD->USD": "FRED:DEXHKUS"}
    assert snap.accounting_error == Decimal("0.00")

    # Future FX quote must not be visible before its available_at_utc
    with pytest.raises(LookupError):
        fx_only_t0.get_rate(Currency.HKD, Currency.USD, datetime(2026, 1, 5, 0, 59, tzinfo=UTC))

    # Non-base dividend receivable with 0 cash and future-only FX fails closed
    led_div = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
    led_div.deposit(Currency.HKD, Decimal("10000.00"))
    led_div.apply_fill(
        "0700.HK", Market.HK, Currency.HKD, Side.BUY, 100, Decimal("100.00"), Decimal("0.00")
    )
    led_div.record_dividend_ex_date("0700.HK", Decimal("1.00"), date(2026, 1, 5), date(2026, 1, 10))
    with pytest.raises(KeyError):
        led_div.snapshot(ts, date(2026, 1, 5), {"0700.HK": Decimal("100.00")}, empty_fx)


def test_event_engine_missing_fx_fails_closed_and_base_only_provenance() -> None:
    us = generate_synthetic_bars("AAPL.US", Market.US, date(2026, 1, 5), 4, Decimal("100.00"))
    hk = generate_synthetic_bars("0700.HK", Market.HK, date(2026, 1, 5), 4, Decimal("50.00"))

    with pytest.raises(ValueError, match="1:1 conversion is prohibited"):
        EventDrivenBacktestEngine().run(
            bars_by_symbol={"AAPL.US": us, "0700.HK": hk},
            strategy=_ScheduleMultiStrategy({}),
            initial_cash_by_currency={
                Currency.USD: Decimal("10000.00"),
                Currency.HKD: Decimal("10000.00"),
            },
            base_currency=Currency.USD,
            fx_table=None,
        )

    out_us = EventDrivenBacktestEngine().run(
        bars_by_symbol={"AAPL.US": us},
        strategy=_ScheduleMultiStrategy({}),
        initial_cash_by_currency={Currency.USD: Decimal("10000.00")},
        base_currency=Currency.USD,
    )
    assert out_us.base_currency == Currency.USD
    assert out_us.fx_source == "BASE_CURRENCY_ONLY"
    assert all(s.fx_source == "BASE_CURRENCY_ONLY" for s in out_us.daily_snapshots)


def test_cross_market_holiday_mtm_uses_prior_close_without_dropping_dates_or_lookahead() -> None:
    # 2026-01-19 is MLK Day (US holiday); HK trades on 01-15, 01-16, 01-19, 01-20
    d1, d2, d_hol, d4 = date(2026, 1, 15), date(2026, 1, 16), date(2026, 1, 19), date(2026, 1, 20)
    us_bars = (
        _mk_bar("US1.US", Market.US, d1, "100", "101", "99", "100"),
        _mk_bar("US1.US", Market.US, d2, "100", "106", "100", "105"),
        _mk_bar("US1.US", Market.US, d4, "110", "112", "109", "110"),
    )
    hk_bars = (
        _mk_bar("HK1.HK", Market.HK, d1, "50", "51", "49", "50"),
        _mk_bar("HK1.HK", Market.HK, d2, "50", "52", "50", "52"),
        _mk_bar("HK1.HK", Market.HK, d_hol, "52", "55", "52", "54"),
        _mk_bar("HK1.HK", Market.HK, d4, "54", "56", "53", "55"),
    )
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128000"),
                datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
                "SYNTHETIC_FX",
            ),
        )
    )
    strat = _ScheduleMultiStrategy(
        {
            d1: [("US1.US", Market.US, Side.BUY), ("HK1.HK", Market.HK, Side.BUY)],
        }
    )
    out = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        lot_sizes={"US1.US": 1, "HK1.HK": 100},
    ).run(
        bars_by_symbol={"US1.US": us_bars, "HK1.HK": hk_bars},
        strategy=strat,
        initial_cash_by_currency={
            Currency.USD: Decimal("10000.00"),
            Currency.HKD: Decimal("50000.00"),
        },
        base_currency=Currency.USD,
        fx_table=fx,
        benchmark_symbol="US1.US",
    )
    assert out.fx_source == "SYNTHETIC_FX"
    assert [s.market_date for s in out.daily_snapshots] == [d1, d2, d_hol, d4]
    # On d_hol (US holiday), US1.US must be marked at d2 close (105), NOT d4 close (110)
    # and HK1.HK must be marked at d_hol close (54).
    us_buy = next(o for o in out.orders if o.symbol == "US1.US" and o.status == "FILLED")
    hk_buy = next(o for o in out.orders if o.symbol == "HK1.HK" and o.status == "FILLED")
    us_mv_hol = Decimal(us_buy.quantity) * Decimal("105.00")
    hk_mv_hol = (Decimal(hk_buy.quantity) * Decimal("54.00") * Decimal("0.128000")).quantize(
        Decimal("0.01")
    )
    snap_hol = out.daily_snapshots[2]
    assert snap_hol.market_value_base == us_mv_hol + hk_mv_hol
    assert snap_hol.accounting_error == Decimal("0.00")
    # Strategy on d_hol saw US bars only up to d2 (no lookahead to d4)
    _, vis_on_hol = strat.seen_dates_by_call[2]
    assert vis_on_hol["US1.US"] == (d1, d2)
    assert vis_on_hol["HK1.HK"] == (d1, d2, d_hol)
    # Benchmark (US1.US) return = (110 - 100) / 100 * 100 = 10.0000%
    assert out.metrics.benchmark_return_pct == Decimal("10.0000")


# ---------------------------------------------------------------------------
# 2. Insufficient-Sample / Null vs Zero Performance Metrics
# ---------------------------------------------------------------------------


def test_performance_null_vs_genuine_zero_distinctions() -> None:
    # A. Single bar (< 2 return periods): annualized/risk ratios must be None; cum_ret/dd are 0.0000
    m1 = compute_performance_metrics(
        initial_capital=Decimal("10000.00"),
        daily_snapshots=(_snap("10000.00", date(2026, 1, 5)),),
        closed_trades=(),
        total_traded_notional=Decimal("0.00"),
        total_trading_cost=Decimal("0.00"),
    )
    assert m1.cumulative_return_pct == Decimal("0.0000")
    assert m1.max_drawdown_pct == Decimal("0.0000")
    assert m1.annualized_return_pct is None
    assert m1.annualized_volatility_pct is None
    assert m1.sharpe_ratio is None
    assert m1.sortino_ratio is None
    assert m1.calmar_ratio is None
    assert m1.win_rate_pct is None
    assert m1.payoff_ratio is None
    assert m1.profit_factor is None

    # B. Two bars (1 return period, flat): still <2 return periods -> annualized/ratios None
    m2 = compute_performance_metrics(
        initial_capital=Decimal("10000.00"),
        daily_snapshots=(
            _snap("10000.00", date(2026, 1, 5)),
            _snap("10000.00", date(2026, 1, 6)),
        ),
        closed_trades=(),
        total_traded_notional=Decimal("0.00"),
        total_trading_cost=Decimal("0.00"),
    )
    assert m2.cumulative_return_pct == Decimal("0.0000")
    assert m2.max_drawdown_pct == Decimal("0.0000")
    assert m2.annualized_return_pct is None
    assert m2.annualized_volatility_pct is None
    assert m2.sharpe_ratio is None
    assert m2.sortino_ratio is None
    assert m2.calmar_ratio is None

    # C. Three flat bars (>=2 return periods): genuine 0 return/vol/dd, None for ratios
    m3_flat = compute_performance_metrics(
        initial_capital=Decimal("10000.00"),
        daily_snapshots=(
            _snap("10000.00", date(2026, 1, 5)),
            _snap("10000.00", date(2026, 1, 6)),
            _snap("10000.00", date(2026, 1, 7)),
        ),
        closed_trades=(),
        total_traded_notional=Decimal("0.00"),
        total_trading_cost=Decimal("0.00"),
    )
    assert m3_flat.cumulative_return_pct == Decimal("0.0000")
    assert m3_flat.annualized_return_pct == Decimal("0.0000")
    assert m3_flat.annualized_volatility_pct == Decimal("0.0000")
    assert m3_flat.max_drawdown_pct == Decimal("0.0000")
    assert m3_flat.sharpe_ratio is None
    assert m3_flat.sortino_ratio is None
    assert m3_flat.calmar_ratio is None

    # D. Strictly rising NAV (non-zero vol, 0 downside vol, 0 drawdown): Sortino & Calmar None
    m_up = compute_performance_metrics(
        initial_capital=Decimal("10000.00"),
        daily_snapshots=(
            _snap("10000.00", date(2026, 1, 5)),
            _snap("10100.00", date(2026, 1, 6)),
            _snap("10300.00", date(2026, 1, 7)),
        ),
        closed_trades=(
            ClosedTradeSummary(
                "A.US", "2026-01-05", "2026-01-07", 10, Decimal("300.00"), Decimal("2.00")
            ),
        ),
        total_traded_notional=Decimal("10000.00"),
        total_trading_cost=Decimal("2.00"),
    )
    assert m_up.annualized_volatility_pct is not None
    assert m_up.annualized_volatility_pct > Decimal("0")
    assert m_up.sharpe_ratio is not None and m_up.sharpe_ratio > Decimal("0")
    assert m_up.sortino_ratio is None
    assert m_up.calmar_ratio is None
    assert m_up.win_rate_pct == Decimal("100.0000")
    assert m_up.avg_win == Decimal("300.00")
    assert m_up.avg_loss is None
    assert m_up.payoff_ratio is None
    assert m_up.profit_factor is None

    # E. All losing trades + drawdown back to initial capital (0% return, 0% win rate, 0 PF)
    m_loss = compute_performance_metrics(
        initial_capital=Decimal("10000.00"),
        daily_snapshots=(
            _snap("10000.00", date(2026, 1, 5)),
            _snap("9500.00", date(2026, 1, 6)),
            _snap("10000.00", date(2026, 1, 7)),
        ),
        closed_trades=(
            ClosedTradeSummary(
                "A.US", "2026-01-05", "2026-01-06", 10, Decimal("-500.00"), Decimal("2.00")
            ),
        ),
        total_traded_notional=Decimal("10000.00"),
        total_trading_cost=Decimal("2.00"),
    )
    assert m_loss.cumulative_return_pct == Decimal("0.0000")
    assert m_loss.annualized_return_pct == Decimal("0.0000")
    assert m_loss.calmar_ratio == Decimal("0.0000")
    assert m_loss.win_rate_pct == Decimal("0.0000")
    assert m_loss.avg_win is None
    assert m_loss.avg_loss == Decimal("-500.00")
    assert m_loss.payoff_ratio is None
    assert m_loss.profit_factor == Decimal("0.0000")


# ---------------------------------------------------------------------------
# 3. Data Quality & DuckDB PIT Analytics Audit
# ---------------------------------------------------------------------------


def test_quality_validator_catches_daily_duplicates_microsecond_order_and_tz() -> None:
    d1, d2 = date(2026, 3, 2), date(2026, 3, 3)
    b1 = _mk_bar(
        "QA.US",
        Market.US,
        d1,
        "100",
        "102",
        "99",
        "101",
        ts_utc=datetime(2026, 3, 2, 14, 30, 0, tzinfo=UTC),
    )
    # Same (symbol, market_date) with different timestamp_utc and different uid -> DUPLICATE_BAR
    b1_dup_same_day = _mk_bar(
        "QA.US",
        Market.US,
        d1,
        "100",
        "102",
        "99",
        "101",
        ts_utc=datetime(2026, 3, 2, 15, 0, 0, tzinfo=UTC),
        uid="US:QA.US:ALT",
    )
    # Subsequent bar with microseconds at 14:30:00.500000 on d2 must NOT be flagged out-of-order
    b2_micro = _mk_bar(
        "QA.US",
        Market.US,
        d2,
        "101",
        "103",
        "100",
        "102",
        ts_utc=datetime(2026, 3, 3, 14, 30, 0, 500000, tzinfo=UTC),
    )
    # Genuine out-of-order bar (d1 after d2) -> OUT_OF_ORDER_TIMESTAMP
    b_ooo = _mk_bar("QA.US", Market.US, d1, "100", "102", "99", "101")
    # Zero price + bad timezone
    b_zero_tz = _mk_bar("QA2.US", Market.US, d1, "0", "10", "0", "5", tz="Asia/Hong_Kong")

    clean, quarantined, report = DataQualityValidator().validate(
        (b1, b1_dup_same_day, b2_micro, b_ooo, b_zero_tz), expected_version="v1"
    )
    assert clean == (b1, b2_micro)
    assert len(quarantined) == 3
    assert QualityIssueCode.DUPLICATE_BAR.value in report.issue_counts
    assert QualityIssueCode.OUT_OF_ORDER_TIMESTAMP.value in report.issue_counts
    assert QualityIssueCode.NON_POSITIVE_PRICE.value in report.issue_counts
    assert QualityIssueCode.TIMEZONE_ERROR.value in report.issue_counts


def test_quality_microsecond_ordering_on_same_second_intraday_bars() -> None:
    d1 = date(2026, 3, 2)
    b1 = replace(
        _mk_bar(
            "M1.US",
            Market.US,
            d1,
            "10",
            "11",
            "9",
            "10",
            ts_utc=datetime(2026, 3, 2, 14, 30, 0, tzinfo=UTC),
        ),
        interval=BarInterval.M1,
    )
    b2 = replace(
        _mk_bar(
            "M1.US",
            Market.US,
            d1,
            "10",
            "11",
            "9",
            "10",
            ts_utc=datetime(2026, 3, 2, 14, 30, 0, 500000, tzinfo=UTC),
        ),
        interval=BarInterval.M1,
    )
    clean, quarantined, report = DataQualityValidator().validate(
        (b1, b2), expected_version="v1", check_missing_days=False
    )
    assert len(clean) == 2
    assert len(quarantined) == 0
    assert QualityIssueCode.OUT_OF_ORDER_TIMESTAMP.value not in report.issue_counts


def test_duckdb_analytics_safety_empty_lake_and_symbol_isolation(tmp_path: Path) -> None:
    # Reject path traversal and symlinks
    with pytest.raises(ValueError, match="traversal"):
        DuckDBAnalyticsEngine(tmp_path / ".." / "escape")

    sym_root = tmp_path / "sym_lake"
    sym_root.mkdir()
    alias = tmp_path / "alias"
    alias.mkdir()
    (sym_root / "normalized").symlink_to(alias, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        DuckDBAnalyticsEngine(sym_root)

    # Empty lake returns [] cleanly without IOException
    empty_lake = ParquetDataLake(tmp_path / "empty_lake")
    with DuckDBAnalyticsEngine(empty_lake.root) as db_empty:
        asof = datetime(2026, 3, 10, tzinfo=UTC)
        assert db_empty.query_pit_bars(asof) == []
        assert db_empty.query_cross_market_alignment("A.US", "B.HK", asof) == []
        assert db_empty.query_rolling_stats("A.US", asof, window=5) == []
        assert db_empty.query_quality_summary() == []
        with pytest.raises(ValueError, match="window must be positive"):
            db_empty.query_rolling_stats("A.US", asof, window=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            db_empty.query_pit_bars(asof, start_date="not-a-date")

    # Unrelated symbol with ambiguous version conflict must not break clean symbol queries
    lake = ParquetDataLake(tmp_path / "mixed_lake")
    d1 = date(2026, 3, 2)
    clean_us = _mk_bar("CLEAN.US", Market.US, d1, "100", "101", "99", "100", version="v1")
    clean_hk = _mk_bar("CLEAN.HK", Market.HK, d1, "50", "51", "49", "50", version="v1")
    bad_a = _mk_bar("CONFLICT.US", Market.US, d1, "10", "11", "9", "10", version="alt_a")
    bad_b = _mk_bar("CONFLICT.US", Market.US, d1, "10", "11", "9", "11", version="alt_b")
    lake.write_normalized_incremental((clean_us, clean_hk, bad_a, bad_b))

    with DuckDBAnalyticsEngine(lake.root) as db:
        asof = datetime(2026, 3, 3, tzinfo=UTC)
        # SQL-injection-like string is safely bound as parameter
        assert db.query_pit_bars(asof, symbols=("CLEAN.US' OR 1=1 --",)) == []
        rows = db.query_pit_bars(asof, symbols=("CLEAN.US",))
        assert len(rows) == 1 and rows[0]["close_raw"] == 100.0
        aligned = db.query_cross_market_alignment("CLEAN.US", "CLEAN.HK", asof)
        assert aligned == [{"aligned_date": "2026-03-02", "us_close": 100.0, "hk_close": 50.0}]
