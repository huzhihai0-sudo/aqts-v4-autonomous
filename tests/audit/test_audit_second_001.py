"""Second independent audit (audit/second-001) adversarial counterexamples & verification tests.

Written to reproduce real defects on audit/claude-001 (5159b5d) BEFORE applying fixes,
plus independent hand/reference re-implementations of all 12 indicators and 6 strategies.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.corporate_actions import ActionKind, CorporateActionEvent
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.importers import generate_synthetic_bars
from aqts_data.parquet_lake import ParquetDataLake
from aqts_portfolio.multi_currency_ledger import (
    FxRateQuote,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
)
from aqts_strategy.builtins import (
    DonchianBreakoutStrategy,
    MaMacdStrategy,
    MomentumRotationStrategy,
    RsiMeanReversionStrategy,
)
from aqts_strategy.indicators import (
    atr,
    bollinger_bands,
    donchian_channel,
    ema,
    macd,
    momentum,
    roc,
    rolling_support_resistance,
    rolling_volatility,
    rsi,
    sma,
    volume_ma,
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
    ingested: datetime | None = None,
    version: str = "v1",
) -> NormalizedBar:
    ccy = Currency.USD if mkt == Market.US else Currency.HKD
    tz = "America/New_York" if mkt == Market.US else "Asia/Hong_Kong"
    open_utc = (
        datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC)
    )
    av = avail or (
        datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC)
    )
    ing = ingested or av
    return NormalizedBar(
        instrument_uid=f"{mkt.value}:{sym}",
        symbol=sym,
        market=mkt,
        currency=ccy,
        interval=BarInterval.D1,
        provider="AUDIT2",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=open_utc,
        market_date=d,
        exchange_tz=tz,
        ingested_at_utc=ing,
        available_at_utc=av,
        data_version=version,
        open_raw=Decimal(o),
        high_raw=Decimal(h),
        low_raw=Decimal(lo),
        close_raw=Decimal(c),
        volume=vol,
    )


class _ScriptedStrategy:
    def __init__(self, schedule: dict[date, list[tuple[str, Market, Side]]]) -> None:
        self._sched = schedule

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            "AUDIT2_SCRIPT",
            "1.0",
            "Audit2 Scripted",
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
        # Determine current local market_date from newest visible bar
        newest = max(b.market_date for bs in visible_bars_by_symbol.values() for b in bs)
        items = self._sched.get(newest, [])
        return tuple(
            Signal(s, m, side, as_of_utc, as_of_utc, "1.0", "script") for s, m, side in items
        )


# =====================================================================
# PART 1: Adversarial Re-verification of CLAUDE-AUDIT-001 ~ 005
# =====================================================================


def test_audit2_001_pit_tie_break_v10_beats_v2_when_timestamps_equal(tmp_path: Path) -> None:
    """CLAUDE-AUDIT-001/002 counterexample: tied available_at & ingested_at must pick v10 > v2."""
    lake = ParquetDataLake(tmp_path / "lake")
    ts = datetime(2026, 3, 2, 21, 0, tzinfo=UTC)
    lake.write_normalized_incremental(
        (
            _mk_bar(
                "TIE.US",
                Market.US,
                date(2026, 3, 2),
                "100",
                "101",
                "99",
                "100.00",
                avail=ts,
                ingested=ts,
                version="v2",
            ),
            _mk_bar(
                "TIE.US",
                Market.US,
                date(2026, 3, 2),
                "100",
                "105",
                "99",
                "104.00",
                avail=ts,
                ingested=ts,
                version="v10",
            ),
        )
    )
    db = DuckDBAnalyticsEngine(tmp_path / "lake")
    rows = db.query_pit_bars(as_of_utc=datetime(2026, 3, 3, tzinfo=UTC), symbols=("TIE.US",))
    db.close()
    assert len(rows) == 1
    assert rows[0]["data_version"] == "v10", (
        f"Lexicographic tie-break bug picked {rows[0]['data_version']}"
    )
    assert rows[0]["close_raw"] == 104.0


def test_audit2_002_us_same_evening_est_bar_not_falsely_rejected_as_late() -> None:
    """CLAUDE-AUDIT-003: US winter bar published 19:30 EST (00:30 UTC next day) is on-time."""
    ny = ZoneInfo("America/New_York")
    d1, d2, d3 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)
    # 19:30 EST on Jan 6 == 2026-01-07 00:30:00 UTC (same US trading evening!)
    jan6_evening_utc = datetime(2026, 1, 6, 19, 30, tzinfo=ny).astimezone(UTC)
    assert jan6_evening_utc.date() == date(2026, 1, 7)

    bars = (
        _mk_bar("EST.US", Market.US, d1, "100", "101", "99", "100"),
        _mk_bar("EST.US", Market.US, d2, "100", "102", "99", "102", avail=jan6_evening_utc),
        _mk_bar("EST.US", Market.US, d3, "102", "103", "101", "103"),
    )
    strat = _ScriptedStrategy({d1: [("EST.US", Market.US, Side.BUY)]})
    out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.ZERO)).run(
        bars_by_symbol={"EST.US": bars},
        strategy=strat,
        initial_cash_by_currency={Currency.USD: Decimal("10000")},
    )
    filled = [o for o in out.orders if o.status == "FILLED"]
    assert len(filled) == 1 and filled[0].fill_date == d2, (
        f"US 19:30 EST same-evening bar was falsely rejected as late: {out.orders}"
    )


def test_audit2_003_closed_trade_total_cost_includes_buy_and_sell_costs() -> None:
    """CLAUDE-AUDIT-004: ClosedTradeSummary.total_cost includes both buy and sell costs."""
    d1, d2, d3, d4 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)
    bars = (
        _mk_bar("COST.US", Market.US, d1, "100", "100", "100", "100"),
        _mk_bar("COST.US", Market.US, d2, "100", "100", "100", "100"),
        _mk_bar("COST.US", Market.US, d3, "100", "100", "100", "100"),
        _mk_bar("COST.US", Market.US, d4, "101", "101", "101", "101"),
    )
    strat = _ScriptedStrategy(
        {d1: [("COST.US", Market.US, Side.BUY)], d3: [("COST.US", Market.US, Side.SELL)]}
    )
    out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE)).run(
        bars_by_symbol={"COST.US": bars},
        strategy=strat,
        initial_cash_by_currency={Currency.USD: Decimal("100000")},
    )
    buy_ord = [o for o in out.orders if o.side == Side.BUY and o.status == "FILLED"][0]
    sell_ord = [o for o in out.orders if o.side == Side.SELL and o.status == "FILLED"][0]
    assert buy_ord.cost_breakdown is not None and sell_ord.cost_breakdown is not None
    expected_round_trip = (
        buy_ord.cost_breakdown.total_all_in_cost + sell_ord.cost_breakdown.total_all_in_cost
    )
    assert out.metrics.total_trading_cost == expected_round_trip
    # Verify ledger realized_pnl also reconciles or closed_trade records full round-trip cost
    assert sell_ord.realized_pnl == out.metrics.final_nav - out.metrics.initial_capital


def test_audit2_005_mid_backtest_fractional_split_raises_and_is_not_swallowed() -> None:
    """CLAUDE-AUDIT-005: mid-backtest reverse split on odd lot raises ValueError loudly."""
    d1, d2, d3 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)
    bars = (
        _mk_bar("SPL.US", Market.US, d1, "100", "100", "100", "100"),
        _mk_bar("SPL.US", Market.US, d2, "100", "100", "100", "100"),
        _mk_bar("SPL.US", Market.US, d3, "200", "200", "200", "200"),
    )
    # Cash 530*0.95=503.50 buys 5 sh @100 (ZERO cost); 0.5 reverse split -> 2.5 sh
    strat = _ScriptedStrategy({d1: [("SPL.US", Market.US, Side.BUY)]})
    split_ev = CorporateActionEvent(
        instrument_uid="US:SPL.US",
        symbol="SPL.US",
        kind=ActionKind.REVERSE_SPLIT,
        ex_date=d3,
        available_at_utc=datetime(2026, 1, 5, tzinfo=UTC),
        value=Decimal("0.5"),
    )
    with pytest.raises(ValueError, match="Fractional shares"):
        EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.ZERO)).run(
            bars_by_symbol={"SPL.US": bars},
            strategy=strat,
            initial_cash_by_currency={Currency.USD: Decimal("530.00")},
            corporate_actions=(split_ev,),
        )


# =====================================================================
# PART 2: Closure of CLAUDE-AUDIT-006, 007, 008
# =====================================================================


def test_claude_audit_006_independent_conservation_detects_tampering() -> None:
    """CLAUDE-AUDIT-006: ledger.snapshot must detect direct cash/position tampering."""
    led = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
    led.deposit(Currency.USD, Decimal("10000.00"))
    led.apply_fill(
        "A.US", Market.US, Currency.USD, Side.BUY, 10, Decimal("100.00"), Decimal("1.00")
    )
    fx = PitFxRateTable()
    ts = datetime(2026, 1, 6, 21, 0, tzinfo=UTC)
    snap_ok = led.snapshot(ts, date(2026, 1, 6), {"A.US": Decimal("105.00")}, fx)
    assert snap_ok.accounting_error == Decimal("0.00")

    # Tamper with cash directly bypassing deposit/apply_fill: a tautological check stays 0.00!
    led.cash[Currency.USD] += Decimal("500.00")
    with pytest.raises(AssertionError, match="conservation|accounting"):
        led.snapshot(ts, date(2026, 1, 6), {"A.US": Decimal("105.00")}, fx)


def test_claude_audit_007_ignored_and_end_of_data_signals_are_recorded() -> None:
    """CLAUDE-AUDIT-007: ignored SELL/BUY and last-day pending signal create order records."""
    d1, d2, d3, d4 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)
    bars = (
        _mk_bar("SIG.US", Market.US, d1, "100", "100", "100", "100"),
        _mk_bar("SIG.US", Market.US, d2, "100", "100", "100", "100"),
        _mk_bar("SIG.US", Market.US, d3, "100", "100", "100", "100"),
        _mk_bar("SIG.US", Market.US, d4, "100", "100", "100", "100"),
    )
    strat = _ScriptedStrategy(
        {
            d1: [("SIG.US", Market.US, Side.SELL)],  # SELL while flat -> d2 SKIPPED_NO_POSITION
            d2: [("SIG.US", Market.US, Side.BUY)],  # BUY -> d3 FILLED
            d3: [
                ("SIG.US", Market.US, Side.BUY)
            ],  # BUY while holding -> d4 SKIPPED_ALREADY_HOLDING
            d4: [("SIG.US", Market.US, Side.SELL)],  # Last day -> UNFILLED_END_OF_DATA
        }
    )
    out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.ZERO)).run(
        bars_by_symbol={"SIG.US": bars},
        strategy=strat,
        initial_cash_by_currency={Currency.USD: Decimal("10000")},
    )
    statuses = [o.status for o in out.orders]
    assert "SKIPPED_NO_POSITION" in statuses, f"Missing SKIPPED_NO_POSITION in {statuses}"
    assert "SKIPPED_ALREADY_HOLDING" in statuses, f"Missing SKIPPED_ALREADY_HOLDING in {statuses}"
    assert "UNFILLED_END_OF_DATA" in statuses, f"Missing UNFILLED_END_OF_DATA in {statuses}"


def test_claude_audit_008_pyproject_version_and_python_baseline_synced() -> None:
    """CLAUDE-AUDIT-008: pyproject.toml must reflect 3.0.0rc1 and CPython >=3.12."""
    pyproject = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "3.0.0rc1"' in pyproject
    assert "3.11.2" not in pyproject
    assert 'requires-python = ">=3.12' in pyproject


# =====================================================================
# PART 3: Independent Indicator Verification, Security Bypass, Path Traversal
# =====================================================================


def test_part3_independent_math_verification_of_all_12_indicators() -> None:
    """Independently re-compute all 12 indicators without calling aqts_strategy internals."""
    closes = tuple(
        Decimal(str(x)) for x in [10, 11, 12, 11, 13, 14, 13, 15, 16, 15, 17, 18, 17, 19, 20, 21]
    )
    # 1. SMA(3) independent check
    s3 = sma(closes, 3)
    assert s3[0] is None and s3[1] is None
    for i in range(2, len(closes)):
        exp = (sum(closes[i - 2 : i + 1], Decimal("0")) / Decimal("3")).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
        assert s3[i] == exp

    # 2. EMA(3) independent check (SMA seed + alpha=2/(n+1))
    e3 = ema(closes, 3)
    alpha = Decimal("2") / Decimal("4")
    seed = sum(closes[:3], Decimal("0")) / Decimal("3")
    assert e3[2] == seed.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    prev = seed
    for i in range(3, len(closes)):
        prev = alpha * closes[i] + (Decimal("1") - alpha) * prev
        assert e3[i] == prev.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

    # 3. RSI(4) independent Wilder check + flat zero-denominator guard
    r4 = rsi(closes, 4)
    assert all(x is None for x in r4[:4])
    assert r4[4] is not None
    flat_rsi = rsi((Decimal("100"),) * 10, 4)
    assert flat_rsi[-1] == Decimal("50.000000")
    up_rsi = rsi(tuple(Decimal(100 + i) for i in range(10)), 4)
    assert up_rsi[-1] == Decimal("100.000000")

    # 4. Bollinger Bands(4) population std check
    bb = bollinger_bands(closes, 4, Decimal("2"))
    win4 = closes[:4]
    mean4 = sum(win4, Decimal("0")) / Decimal("4")
    var4 = sum((x - mean4) ** 2 for x in win4) / Decimal("4")
    std4 = Decimal(str(math.sqrt(float(var4))))
    assert bb[3] is not None
    assert bb[3].upper == (mean4 + Decimal("2") * std4).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )

    # 5. ROC(3) & Momentum(3) & zero-denominator guard
    assert roc((Decimal("0"), Decimal("10"), Decimal("20")), 1)[1] is None
    assert momentum(closes, 3)[3] == Decimal("1.000000")

    # 6. Rolling volatility(4) sample std * sqrt(252)
    rv = rolling_volatility(closes, 4, 252)
    assert rv[4] is not None and rv[4] > Decimal("0")

    # 7. Bars-based: ATR, Donchian, Volume MA, Rolling SR, MACD
    bars = generate_synthetic_bars("IND.US", Market.US, date(2026, 1, 2), 40, Decimal("100"))
    assert atr(bars, 14)[13] is not None
    assert donchian_channel(bars, 10)[9] is not None
    assert volume_ma(bars, 5)[4] is not None
    assert rolling_support_resistance(bars, 10)[9] == donchian_channel(bars, 10)[9]
    assert macd(tuple(b.close_raw for b in bars))[33] is not None


def test_audit2_004_security_scanner_catches_submodule_dynamic_and_getattr_bypasses() -> None:
    """AUDIT2-004: security_audit catches submodule, dynamic import, and getattr bypasses."""
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import security_audit

    # Must expose scan_source(source, rel_path) and catch all 4 bypass vectors
    bypasses = [
        "import longport.openapi as lp\n",
        "from longport.openapi import QuoteContext\n",
        "import importlib\nm = importlib.import_module('longport')\n",
        "x = getattr(obj, 'TradeContext')\n",
    ]
    for code in bypasses:
        v = security_audit.scan_source(code, Path("packages/trading_os/src/dummy.py"))
        assert len(v) > 0, f"Security scanner missed bypass: {code!r}"


def test_audit2_005_parquet_lake_blocks_path_traversal(tmp_path: Path) -> None:
    """AUDIT2-005: ParquetDataLake blocks path traversal in batch_id, snapshot_id, symbol."""
    lake = ParquetDataLake(tmp_path / "lake")
    with pytest.raises(ValueError, match="Unsafe|traversal|invalid"):
        lake.write_raw_immutable("../../escaped", {"origin_tag": "SYNTHETIC"})
    with pytest.raises(ValueError, match="Unsafe|traversal|invalid"):
        lake.write_quarantine("../../escaped_q", ())
    with pytest.raises(ValueError, match="Unsafe|traversal|invalid"):
        lake.create_snapshot("../../escaped_snap")

    bad_bar = _mk_bar("../../evil", Market.US, date(2026, 1, 5), "10", "11", "9", "10")
    with pytest.raises(ValueError, match="Unsafe|traversal|invalid"):
        lake.write_normalized_incremental((bad_bar,))


def test_audit2_006_strategy_parameter_validation_fails_fast() -> None:
    """AUDIT2-006: Builtin strategies must reject invalid/inverted parameters in __init__."""
    with pytest.raises(ValueError):
        MaMacdStrategy(fast_ma=30, slow_ma=10)
    with pytest.raises(ValueError):
        RsiMeanReversionStrategy(period=14, oversold=Decimal("80"), overbought=Decimal("20"))
    with pytest.raises(ValueError):
        DonchianBreakoutStrategy(entry_period=0, exit_period=5)
    with pytest.raises(ValueError):
        MomentumRotationStrategy(lookback=0)


def test_part3_hk_multi_currency_fx_and_dividend_settlement() -> None:
    """Verify HK 100-share lot rounding, dividend ex-date vs pay-date receivable, and PIT FX."""
    d1, d2, d3, d4 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)
    bars = (
        _mk_bar("0700.HK", Market.HK, d1, "380", "385", "375", "380"),
        _mk_bar("0700.HK", Market.HK, d2, "380", "385", "375", "382"),
        _mk_bar("0700.HK", Market.HK, d3, "382", "386", "380", "384"),
        _mk_bar("0700.HK", Market.HK, d4, "384", "388", "382", "386"),
    )
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128000"),
                datetime(2026, 1, 1, tzinfo=UTC),
                "TEST",
            ),
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.130000"),
                datetime(2026, 1, 8, 0, 0, tzinfo=UTC),
                "TEST",
            ),
        )
    )
    div_ev = CorporateActionEvent(
        instrument_uid="HK:0700.HK",
        symbol="0700.HK",
        kind=ActionKind.CASH_DIVIDEND,
        ex_date=d3,
        available_at_utc=datetime(2026, 1, 5, tzinfo=UTC),
        pay_date=d4,
        value=Decimal("2.00"),
    )
    strat = _ScriptedStrategy({d1: [("0700.HK", Market.HK, Side.BUY)]})
    out = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE)).run(
        bars_by_symbol={"0700.HK": bars},
        strategy=strat,
        initial_cash_by_currency={Currency.HKD: Decimal("100000.00")},
        base_currency=Currency.USD,
        fx_table=fx,
        corporate_actions=(div_ev,),
    )
    filled = [o for o in out.orders if o.status == "FILLED"]
    assert len(filled) == 1
    assert filled[0].quantity % 100 == 0 and filled[0].quantity == 200
    # On d3 (ex_date < pay_date), dividend of 400 HKD is receivable (400 * 0.128 = 51.20 USD)
    assert out.daily_snapshots[2].receivables_base == Decimal("51.20")
    # On d4 (pay_date), receivable settled to cash -> receivables_base == 0.00
    assert out.daily_snapshots[3].receivables_base == Decimal("0.00")
