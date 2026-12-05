"""Phase 2 specialized remediation tests (open chronology, volume cap, PIT FX, DuckDB 152, UI)."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import APP_VERSION, _load_pit_fx_table, create_app
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.runtime_mode import RuntimeMode
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.market_rules import MarketCalendarService
from aqts_data.parquet_lake import ParquetDataLake
from aqts_portfolio.multi_currency_ledger import (
    FxRateQuote,
    PitFxRateTable,
    PitFxUnverifiedError,
    StaleFxRateError,
)
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata

REPO_ROOT = Path(__file__).resolve().parents[2]
ECB_FX_PATH = REPO_ROOT / "data" / "fx" / "usdhkd_pit.json"
STATIC_DIR = REPO_ROOT / "apps" / "web" / "static"


def _mk_bar(
    sym: str,
    mkt: Market,
    d: date,
    close_px: str,
    *,
    open_px: str | None = None,
    open_utc: datetime | None = None,
    available_utc: datetime | None = None,
    volume: int = 100_000,
) -> NormalizedBar:
    ccy = Currency.USD if mkt == Market.US else Currency.HKD
    tz = "America/New_York" if mkt == Market.US else "Asia/Hong_Kong"
    default_open = (
        datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC)
    )
    default_avail = (
        datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC)
    )
    o_val = Decimal(open_px or close_px)
    c_val = Decimal(close_px)
    return NormalizedBar(
        instrument_uid=f"{mkt.value}:{sym}",
        symbol=sym,
        market=mkt,
        currency=ccy,
        interval=BarInterval.D1,
        provider="PHASE2_TEST",
        origin_tag=DataOriginTag.LICENSED_DATA,
        timestamp_utc=open_utc or default_open,
        market_date=d,
        exchange_tz=tz,
        ingested_at_utc=available_utc or default_avail,
        available_at_utc=available_utc or default_avail,
        data_version="v2-phase2",
        open_raw=o_val,
        high_raw=max(o_val, c_val) + Decimal("0.50"),
        low_raw=max(Decimal("0.01"), min(o_val, c_val) - Decimal("0.50")),
        close_raw=c_val,
        volume=volume,
    )


def _trading_bars(
    sym: str,
    mkt: Market,
    start: date,
    n_days: int,
    px: str = "50.00",
    volume: int = 1_000,
) -> tuple[NormalizedBar, ...]:
    cal = MarketCalendarService()
    out: list[NormalizedBar] = []
    cur = start
    while len(out) < n_days:
        if cal.is_trading_day(mkt, cur):
            out.append(_mk_bar(sym, mkt, cur, px, volume=volume))
        cur += timedelta(days=1)
    return tuple(out)


class _ScriptStrategy:
    def __init__(self, schedule: dict[date, list[tuple[str, Market, Side]]]) -> None:
        self._schedule = schedule

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            strategy_id="PHASE2_SCRIPT",
            version="1.0",
            name="Phase 2 Script",
            warmup_bars=0,
            required_fields=(),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.DRAFT,
            params={},
        )

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        dates = [b.market_date for bs in visible_bars_by_symbol.values() for b in bs]
        if not dates:
            return ()
        newest = max(dates)
        return tuple(
            Signal(sym, mkt, side, as_of_utc, as_of_utc, "1.0", "phase2_script")
            for sym, mkt, side in self._schedule.get(newest, [])
        )


def test_hk_open_cannot_use_later_same_day_us_open_proceeds_or_price() -> None:
    """1. Cross-market open chronology: 01:30Z open cannot use 14:30Z sell cash or price."""
    d0, d1, d2, d3 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)
    early_sym, late_sym = "EARLY_USD.US", "LATE_USD.US"

    def _same_ccy_run(late_sell_at_hour: int) -> list[tuple[str, date | None, str, int]]:
        bars = {
            early_sym: tuple(
                _mk_bar(
                    early_sym,
                    Market.US,
                    d,
                    "10.00",
                    open_utc=datetime(d.year, d.month, d.day, 10, 0, tzinfo=UTC),
                    available_utc=datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC),
                )
                for d in (d0, d1, d2, d3)
            ),
            # LATE fills BUY at d1 open ($10) then closes d1 at $15 so NAV budget = $586.62 > $530.
            late_sym: tuple(
                _mk_bar(
                    late_sym,
                    Market.US,
                    d,
                    "15.00" if d >= d1 else "10.00",
                    open_px="10.00" if d <= d1 else "15.00",
                    open_utc=datetime(d.year, d.month, d.day, late_sell_at_hour, 0, tzinfo=UTC),
                    available_utc=datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC),
                )
                for d in (d0, d1, d2, d3)
            ),
        }
        strat = _ScriptStrategy(
            {
                d0: [(late_sym, Market.US, Side.BUY)],
                d1: [(late_sym, Market.US, Side.SELL), (early_sym, Market.US, Side.BUY)],
            }
        )
        out = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.ZERO),
            max_position_weight=Decimal("0.95"),
        ).run(bars, strat, {Currency.USD: Decimal("1000.00")}, base_currency=Currency.USD)
        assert all(s.accounting_error == Decimal("0.00") for s in out.daily_snapshots)
        return [(o.symbol, o.fill_date, o.status, o.quantity) for o in out.orders]

    # When SELL is at 15:00Z (after BUY at 10:00Z), early BUY can only spend residual $530 cash.
    early_before_sell = _same_ccy_run(15)
    # When SELL is at 08:00Z (before BUY at 10:00Z), SELL proceeds ($705) lift cash & allow 58 sh.
    sell_before_buy = _same_ccy_run(8)
    qty_when_sell_later = next(
        q for s, fd, _, q in early_before_sell if s == early_sym and fd == d2
    )
    qty_when_sell_earlier = next(
        q for s, fd, _, q in sell_before_buy if s == early_sym and fd == d2
    )
    assert qty_when_sell_later == 53
    assert qty_when_sell_earlier == 58

    # Cross-market HK (01:30Z) vs US (14:30Z): HK NAV sizing must NOT peek at US same-day open.
    hk, us = "700.HK", "NVDA.US"
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.125"),
                datetime(2026, 1, 4, 15, 15, tzinfo=UTC),
                "FIXTURE_ECB",
            ),
        )
    )

    def _run_hk_us(us_d2_open: str) -> int:
        hk_bars = tuple(_mk_bar(hk, Market.HK, d, "100.00") for d in (d0, d1, d2, d3))
        us_bars = (
            _mk_bar(us, Market.US, d0, "100.00"),
            _mk_bar(us, Market.US, d1, "100.00"),
            _mk_bar(us, Market.US, d2, "100.00", open_px=us_d2_open),
            _mk_bar(us, Market.US, d3, "100.00"),
        )
        strat = _ScriptStrategy(
            {
                d0: [(us, Market.US, Side.BUY)],
                d1: [(us, Market.US, Side.SELL), (hk, Market.HK, Side.BUY)],
            }
        )
        out = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.ZERO),
            lot_sizes={us: 1, hk: 100},
        ).run(
            {us: us_bars, hk: hk_bars},
            strat,
            {Currency.USD: Decimal("50000.00"), Currency.HKD: Decimal("400000.00")},
            base_currency=Currency.USD,
            fx_table=fx,
        )
        hk_ord = next(o for o in out.orders if o.symbol == hk and o.side == Side.BUY)
        return hk_ord.quantity

    assert _run_hk_us("100.00") == _run_hk_us("140.00")


def test_opening_volume_cap_never_reads_same_day_full_volume() -> None:
    """2. Opening volume cap uses only PIT-visible prior session volume, never same-day."""
    sym = "ILLIQ.US"
    bars = _trading_bars(sym, Market.US, date(2026, 1, 5), 6, px="50.00", volume=1_000)
    # Inflate day 1 and day 3 volumes (not yet known at open) and shrink day 2 prior bar.
    bars = (
        bars[0],
        replace(bars[1], volume=90_000),  # BUY fill day: must use day 0 volume=1000 -> cap 100
        replace(bars[2], volume=400),  # Prior to day 3 sell -> cap 40
        replace(bars[3], volume=90_000),  # SELL fill day: must use day 2 volume=400 -> cap 40
        replace(bars[4], volume=10_000),  # Next day remaining SELL (60 shares) fills completely
        bars[5],
    )
    strat = _ScriptStrategy(
        {
            bars[0].market_date: [(sym, Market.US, Side.BUY)],
            bars[2].market_date: [(sym, Market.US, Side.SELL)],
        }
    )
    out = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        max_volume_participation=Decimal("0.10"),
    ).run({sym: bars}, strat, {Currency.USD: Decimal("100000.00")})
    fills = [(o.fill_date, o.side, o.status, o.quantity) for o in out.orders if o.fill_date]
    assert fills == [
        (bars[1].market_date, Side.BUY, "PARTIALLY_FILLED", 100),
        (bars[3].market_date, Side.SELL, "PARTIALLY_FILLED", 40),
        (bars[4].market_date, Side.SELL, "FILLED", 60),
    ]

    # Also verify late-published prior bar (available_at_utc > fill open) is skipped,
    # falling back to earlier visible bar (200 -> cap 20) instead of late bar (90_000).
    visible_prior = replace(bars[0], volume=200)
    late_prior = replace(
        bars[1],
        volume=90_000,
        available_at_utc=bars[2].timestamp_utc + timedelta(hours=1),
    )
    out_skip_late = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        max_volume_participation=Decimal("0.10"),
    ).run(
        {sym: (visible_prior, late_prior, replace(bars[2], volume=90_000))},
        _ScriptStrategy({bars[0].market_date: [(sym, Market.US, Side.BUY)]}),
        {Currency.USD: Decimal("100000.00")},
    )
    # bars[1] is skipped at open because late available_at_utc > open (not on time),
    # so fill occurs on bars[2] using visible_prior volume=200 -> cap 20 (NOT 9000!).
    buy_fill = next(o for o in out_skip_late.orders if o.fill_date is not None)
    assert buy_fill.fill_date == bars[2].market_date
    assert buy_fill.quantity == 20


def test_ecb_499_pit_fx_and_168h_staleness_with_cross_market_open(tmp_path: Path) -> None:
    """3. Integrate 499-row ECB PIT FX & 168h staleness guard with UTC open batching."""
    raw_fx = json.loads(ECB_FX_PATH.read_text(encoding="utf-8"))
    assert raw_fx["record_count"] >= 499
    lake_fx = tmp_path / "fx" / "usdhkd_pit.json"
    lake_fx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ECB_FX_PATH, lake_fx)

    fx_table, source = _load_pit_fx_table(tmp_path, max_staleness_hours=168, strict_pit=True)
    assert source == "ECB_EUROFXREF_HIST"

    # HK open (01:30Z = 09:30 HKT) on 2026-12-04 must see 2026-12-03 ECB rate, not 15:15Z.
    hk_open_utc = datetime(2026, 12, 4, 9, 30, tzinfo=ZoneInfo("Asia/Hong_Kong")).astimezone(UTC)
    assert hk_open_utc == datetime(2026, 12, 4, 1, 30, tzinfo=UTC)
    hk_open_fx = fx_table.get_quote(Currency.HKD, Currency.USD, hk_open_utc)
    assert hk_open_fx.observation_date == date(2026, 12, 3)

    # Full US + HK run on valid ECB dates succeeds deterministically.
    us_bars = _trading_bars("NVDA.US", Market.US, date(2026, 11, 20), 6, px="120.00")
    hk_bars = _trading_bars("700.HK", Market.HK, date(2026, 11, 20), 6, px="400.00")
    strat = _ScriptStrategy(
        {
            us_bars[0].market_date: [
                ("NVDA.US", Market.US, Side.BUY),
                ("700.HK", Market.HK, Side.BUY),
            ]
        }
    )
    out = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.BASE),
        lot_sizes={"NVDA.US": 1, "700.HK": 100},
    ).run(
        {"NVDA.US": us_bars, "700.HK": hk_bars},
        strat,
        {Currency.USD: Decimal("50000.00"), Currency.HKD: Decimal("400000.00")},
        base_currency=Currency.USD,
        fx_table=fx_table,
    )
    assert out.fx_source == "ECB_EUROFXREF_HIST"
    assert all(s.accounting_error <= Decimal("0.02") for s in out.daily_snapshots)

    # Extending bars past 2026-12-04 + 168h triggers StaleFxRateError inside engine.
    stale_us = _trading_bars("NVDA.US", Market.US, date(2026, 12, 14), 3, px="120.00")
    stale_hk = _trading_bars("700.HK", Market.HK, date(2026, 12, 14), 3, px="400.00")
    with pytest.raises(StaleFxRateError, match="exceeds max_staleness"):
        EventDrivenBacktestEngine().run(
            {"NVDA.US": stale_us, "700.HK": stale_hk},
            _ScriptStrategy({}),
            {Currency.USD: Decimal("50000.00"), Currency.HKD: Decimal("400000.00")},
            base_currency=Currency.USD,
            fx_table=fx_table,
        )

    # Legacy v1 unverified table fails PitFxUnverifiedError in strict_pit mode.
    legacy_dir = tmp_path / "legacy"
    (legacy_dir / "fx").mkdir(parents=True, exist_ok=True)
    (legacy_dir / "fx" / "usdhkd_pit.json").write_text(
        json.dumps({"source": "PIT_FX_LAKE", "rates": [{"date": "2026-12-04", "usdhkd": "7.78"}]}),
        encoding="utf-8",
    )
    with pytest.raises(PitFxUnverifiedError):
        _load_pit_fx_table(legacy_dir, strict_pit=True)


def test_duckdb_152_symbol_catalog_and_api(tmp_path: Path) -> None:
    """4. DuckDB lake catalog returns all 152 symbols without truncation."""
    state_dir = tmp_path / "state_152"
    lake = ParquetDataLake(state_dir / "parquet_lake")

    hk_syms = [f"{700 + i}.HK" for i in range(5)]
    us_syms = [f"SYM{i:03d}.US" for i in range(147)]
    assert len(hk_syms) + len(us_syms) == 152

    all_bars: list[NormalizedBar] = []
    for sym in hk_syms:
        all_bars.extend(_trading_bars(sym, Market.HK, date(2026, 1, 5), 2, px="100.00"))
    for sym in us_syms:
        all_bars.extend(_trading_bars(sym, Market.US, date(2026, 1, 5), 2, px="50.00"))
    lake.write_normalized_incremental(tuple(all_bars))

    with DuckDBAnalyticsEngine(lake.root) as eng:
        catalog = eng.query_symbol_catalog()
    assert len(catalog) == 152
    assert catalog[0]["row_count"] == 2
    assert catalog[0]["start_date"] == "2026-01-05"

    app = create_app(state_dir=state_dir, runtime_mode=RuntimeMode.OFFLINE_REPLAY)
    with TestClient(app) as client:
        r_lake = client.get("/api/data/lake/symbols")
        assert r_lake.status_code == 200
        body = r_lake.json()
        assert body["integrity_ok"] is True
        assert body["total_symbols"] == 152
        assert body["catalog_engine"] == "duckdb"
        assert len(body["symbols"]) == 152

        r_status = client.get("/api/status")
        assert r_status.status_code == 200
        st = r_status.json()
        assert st["lake_symbols_count"] == 152
        assert st["version"] == APP_VERSION


def test_frontend_version_and_symbol_persistence_contract(tmp_path: Path) -> None:
    """5. Frontend version alignment & localStorage symbol persistence contract."""
    app = create_app(state_dir=tmp_path / "ui_state", runtime_mode=RuntimeMode.OFFLINE_REPLAY)
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        status = client.get("/api/status").json()
        tasks = client.get("/api/tasks").json()
        assert health["version"] == APP_VERSION == "3.2.0-v2"
        assert status["version"] == APP_VERSION
        assert tasks["baseline_version"] == APP_VERSION

    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    core_js = (STATIC_DIR / "core.js").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    market_js = (STATIC_DIR / "pages" / "page_market.js").read_text(encoding="utf-8")
    workspace_js = (STATIC_DIR / "workspace.js").read_text(encoding="utf-8")
    research_js = (STATIC_DIR / "pages" / "page_research.js").read_text(encoding="utf-8")
    ui_js = (STATIC_DIR / "ui.js").read_text(encoding="utf-8")

    assert "v3.0.0-rc1" not in index_html
    assert "v3.2.0-v2-staging" not in core_js
    assert "aqts_selected_symbol" in core_js
    assert "selectSymbol: selectSymbol" in core_js
    assert "document.title =" in core_js
    assert "A.selectSymbol(" in app_js
    assert "A.selectSymbol(sym)" in market_js
    assert "AQTS.selectSymbol(sym)" in workspace_js
    assert "lake-sym-search" in research_js
    assert 'data-no-paginate="1"' in research_js
    assert "noPaginate" in ui_js
