"""Independent third-round checks on synthetic data and in-process public APIs."""

import csv
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_audit_second_001 import _mk_bar, _ScriptedStrategy

from aqts_api.app import create_app
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventBacktestOutput, EventDrivenBacktestEngine, _is_on_time
from aqts_core.types import Currency, Market, Side
from aqts_data.corporate_actions import ActionKind, CorporateActionEvent
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.market_rules import MarketCalendarService
from aqts_data.parquet_lake import ParquetDataLake, _safe_segment
from aqts_portfolio.multi_currency_ledger import (
    FxRateQuote,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
)
from aqts_research.optimizer import run_grid_search, run_walk_forward
from aqts_strategy.advanced_strategies import PairsTradingResearchStrategy
from aqts_strategy.builtins import MaMacdStrategy, build_default_registry
from aqts_trading.local_oms import LocalSimulationAccount


@pytest.mark.parametrize("label", ["v2_revised", "poc-6bar-v1", "2026-03-v3"])
def test_opaque_tie_requires_version_pin(tmp_path: Path, label: str) -> None:
    d = date(2026, 1, 5)
    lake = ParquetDataLake(tmp_path)
    lake.write_normalized_incremental(
        tuple(
            _mk_bar("T.US", Market.US, d, "10", "12", "9", price, version=v)
            for v, price in [(label, "10"), ("v10", "11")]
        )
    )
    db = DuckDBAnalyticsEngine(tmp_path)
    try:
        asof = datetime(2026, 1, 6, tzinfo=UTC)
        assert db.query_pit_bars(asof, data_version=label)[0]["close_raw"] == 10
        with pytest.raises(duckdb.InvalidInputException, match="VERSION_CONFLICT"):
            db.query_pit_bars(asof)
    finally:
        db.close()


@pytest.mark.parametrize(
    "market,day,hour",
    [
        (Market.US, "2026-01-05", 19),
        (Market.US, "2026-07-06", 19),
        (Market.US, "2026-03-08", 19),
        (Market.US, "2026-11-01", 19),
        (Market.HK, "2026-03-02", 22),
        (Market.HK, "2026-03-02", 24),
        (Market.US, "2026-03-09", 24),
    ],
)
def test_local_publication_boundary(market: Market, day: str, hour: int) -> None:
    d = date.fromisoformat(day)
    pub = datetime(
        d.year,
        d.month,
        d.day + hour // 24,
        hour % 24,
        tzinfo=ZoneInfo("America/New_York" if market == Market.US else "Asia/Hong_Kong"),
    )
    b = _mk_bar("T", market, d, "10", "10", "10", "10", avail=pub.astimezone(UTC))
    assert _is_on_time(b) == (hour < 24)


@pytest.mark.parametrize("case", ["cash", "qty", "basis", "offset"])
def test_independent_position_checks(case: str) -> None:
    ledger = MultiCurrencyPortfolioLedger()
    ledger.deposit(Currency.USD, Decimal("2000"))
    ledger.apply_fill("A", Market.US, Currency.USD, Side.BUY, 10, Decimal(100), Decimal(0))
    if case == "cash":
        ledger.cash[Currency.USD] += 500
    if case in {"qty", "offset"}:
        ledger.positions["A"].quantity += 1
    if case == "offset":
        ledger.cash[Currency.USD] -= 100
    if case == "basis":
        ledger.positions["A"].avg_cost += 1
    with pytest.raises(AssertionError):
        ledger.snapshot(
            datetime(2026, 1, 5, tzinfo=UTC),
            date(2026, 1, 5),
            {"A": Decimal(100)},
            PitFxRateTable(),
        )


@pytest.mark.parametrize("market", [Market.US, Market.HK])
def test_calendar_refuses_unsupported_session(market: Market) -> None:
    with pytest.raises(ValueError, match="PENDING"):
        MarketCalendarService().get_session(market, date(2027, 1, 1))


@pytest.mark.parametrize(
    "day,fee",
    [("2025-05-13", "27.78"), ("2025-05-14", "0"), ("2026-04-03", "0"), ("2026-04-04", "20.59")],
)
def test_sec_on_covered_sale(day: str, fee: str) -> None:
    # 10,000 shares at effective sell price 99.93 -> 999,300 USD.
    cost = VersionedCostModel().calculate(
        Market.US, Side.SELL, Decimal(100), 10000, date.fromisoformat(day)
    )
    assert cost.regulatory_fee == Decimal(fee)


@pytest.mark.parametrize("fast,slow", [(0, 1), (-1, 10), (20, 10)])
def test_invalid_ma(fast: int, slow: int) -> None:
    with pytest.raises(ValueError):
        MaMacdStrategy(fast_ma=fast, slow_ma=slow)


def test_large_window_stays_in_warmup() -> None:
    b = _mk_bar("T", Market.US, date(2026, 1, 5), "10", "10", "10", "10")
    s = MaMacdStrategy(fast_ma=2, slow_ma=10**9)
    assert s.generate_signals({"T": (b,)}, b.available_at_utc)[0].side == Side.HOLD


def test_exported_orders_retain_origin_and_status(tmp_path: Path) -> None:
    with TestClient(create_app(state_dir=tmp_path)) as client:
        data = client.post(
            "/api/backtests/run",
            json={
                "symbols": ["SYN_AAPL.US"],
                "market": "US",
                "strategy_id": "buy_and_hold",
                "params": {},
                "start_date": "2026-01-05",
                "end_date": "2026-03-06",
            },
        ).json()
        run = data["run_id"]
        assert "SYNTHETIC" in data["origin_tag"]
        assert data["origin_tag"] in client.get(f"/api/reports/{run}").text
        rows = list(
            csv.DictReader(client.get(f"/api/reports/{run}/export?fmt=csv").text.splitlines())
        )
        assert len(rows) == len(data["orders"]) > 0
        for row, order in zip(rows, data["orders"], strict=True):
            assert (row["origin_tag"], row["status"]) == (data["origin_tag"], order["status"])


def test_split_round_trip_with_two_entries() -> None:
    ledger = MultiCurrencyPortfolioLedger()
    ledger.deposit(Currency.USD, Decimal(2000))
    for qty, price in [(10, 50), (10, 70)]:
        ledger.apply_fill("A", Market.US, Currency.USD, Side.BUY, qty, Decimal(price), Decimal(1))
    ledger.apply_split("A", Decimal(2))
    rpnl = ledger.apply_fill("A", Market.US, Currency.USD, Side.SELL, 40, Decimal(35), Decimal(2))
    assert rpnl - 2 == ledger.cash[Currency.USD] - 2000 == Decimal(196)


def test_nonfills_do_not_change_trade_statistics() -> None:
    days = [date(2026, 1, i) for i in range(5, 9)]
    bars = tuple(_mk_bar("A", Market.US, d, "10", "10", "10", "10") for d in days)

    def replay(sides: list[Side | None]) -> EventBacktestOutput:
        schedule = {
            d: [("A", Market.US, side)] for d, side in zip(days, sides, strict=True) if side
        }
        return EventDrivenBacktestEngine().run(
            {"A": bars}, _ScriptedStrategy(schedule), {Currency.USD: Decimal(1000)}
        )

    fills = replay([None, Side.BUY, None, None])
    all_signals = replay([Side.SELL, Side.BUY, Side.BUY, Side.SELL])
    assert len(all_signals.orders) == 4 and len(fills.orders) == 1
    assert all_signals.metrics == fills.metrics


@pytest.mark.parametrize("kind", ["duplicate", "late"])
def test_dividend_identity_and_publication(kind: str) -> None:
    days = [date(2026, 1, i) for i in range(5, 9)]
    bars = tuple(_mk_bar("A", Market.US, d, "10", "10", "10", "10") for d in days)
    event = CorporateActionEvent(
        "US:A",
        "A",
        ActionKind.CASH_DIVIDEND,
        days[2],
        datetime(2026, 1, 8 if kind == "late" else 5, tzinfo=UTC),
        Decimal(1),
        pay_date=days[3],
    )
    engine = EventDrivenBacktestEngine()
    strategy = _ScriptedStrategy({days[0]: [("A", Market.US, Side.BUY)]})
    if kind == "late":
        with pytest.raises(ValueError, match="unavailable"):
            engine.run(
                {"A": bars}, strategy, {Currency.USD: Decimal(1000)}, corporate_actions=(event,)
            )
    else:
        once = engine.run(
            {"A": bars}, strategy, {Currency.USD: Decimal(1000)}, corporate_actions=(event,)
        )
        twice = engine.run(
            {"A": bars}, strategy, {Currency.USD: Decimal(1000)}, corporate_actions=(event, event)
        )
        assert once.daily_snapshots == twice.daily_snapshots


def test_pairs_warmup_with_empty_leg() -> None:
    b = _mk_bar("B", Market.US, date(2026, 1, 5), "10", "10", "10", "10")
    result = PairsTradingResearchStrategy().generate_signals(
        {"A": (), "B": (b,)}, b.available_at_utc
    )
    assert all(s.side == Side.HOLD for s in result)


def test_walk_forward_rejects_zero_step_before_evaluation() -> None:
    def unexpected(start: int, end: int, params: dict[str, int]) -> Decimal:
        raise AssertionError("window validation must precede evaluation")

    with pytest.raises(ValueError, match="positive"):
        run_walk_forward(10, 3, 0, [{}], unexpected)


def test_hkd_fx_translation_is_separate_from_trade_profit() -> None:
    d = [date(2026, 1, i) for i in range(5, 9)]
    fx = PitFxRateTable(
        tuple(
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal(rate),
                datetime(2026, 1, day, tzinfo=UTC),
                "SYNTHETIC",
            )
            for day, rate in [(1, "0.12"), (8, "0.13")]
        )
    )
    bars = tuple(_mk_bar("A", Market.HK, day, "10", "10", "10", "10") for day in d)
    out = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        lot_sizes={"A": 100},
    ).run(
        {"A": bars},
        _ScriptedStrategy(
            {d[0]: [("A", Market.HK, Side.BUY)], d[2]: [("A", Market.HK, Side.SELL)]}
        ),
        {Currency.HKD: Decimal(10000)},
        fx_table=fx,
    )
    assert sum(o.realized_pnl for o in out.orders) == 0
    assert out.metrics.final_nav - out.metrics.initial_capital == Decimal(100)


def test_grid_budget_precedes_enumeration(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: object) -> None:
        raise AssertionError("oversized grid enumerated")

    monkeypatch.setattr("aqts_research.optimizer.itertools.product", unexpected)
    with pytest.raises(ValueError, match="budget"):
        run_grid_search({"n": [1, 2]}, lambda p: Decimal(1), max_budget=1)


@pytest.mark.parametrize("label", ["batch_id", "snapshot_id", "symbol"])
@pytest.mark.parametrize("segment", ["", "x" * 300, "／", "／research", "資料"])
def test_lake_segment_policy(label: str, segment: str) -> None:
    if segment == "資料":
        assert _safe_segment(segment, label) == segment
    else:
        with pytest.raises(ValueError):
            _safe_segment(segment, label)


def test_local_lake_requires_real_directory(tmp_path: Path) -> None:
    root = tmp_path / "lake"
    root.mkdir()
    alias = root / "alias"
    alias.mkdir()
    (root / "normalized").symlink_to(alias, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        ParquetDataLake(root)


def test_hk_open_preceding_us_publication_cannot_fill() -> None:
    dates = [date(2026, 1, i) for i in (5, 6, 7)]
    hk = tuple(_mk_bar("H", Market.HK, d, "10", "10", "10", "10") for d in dates)
    us = _mk_bar(
        "U",
        Market.US,
        dates[0],
        "10",
        "10",
        "10",
        "10",
        avail=datetime(2026, 1, 6, 4, 0, tzinfo=UTC),
    )
    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.12"),
                datetime(2026, 1, 1, tzinfo=UTC),
                "SYNTHETIC",
            ),
        )
    )
    out = EventDrivenBacktestEngine(lot_sizes={"H": 100, "U": 1}).run(
        {"H": hk, "U": (us,)},
        _ScriptedStrategy({dates[0]: [("H", Market.HK, Side.BUY)]}),
        {Currency.HKD: Decimal(10000)},
        fx_table=fx,
    )
    assert [o.fill_date for o in out.orders if o.status == "FILLED"] == [dates[2]]


def test_event_input_requires_single_daily_revision() -> None:
    d = date(2026, 1, 5)
    rows = tuple(
        _mk_bar("A", Market.US, d, "10", "11", "9", p, version=v)
        for p, v in [("10", "v1"), ("11", "v2")]
    )
    with pytest.raises(ValueError, match="VERSION_CONFLICT"):
        EventDrivenBacktestEngine().run(
            {"A": rows}, _ScriptedStrategy({}), {Currency.USD: Decimal(100)}
        )


@pytest.mark.parametrize(
    "strategy,expected",
    [
        ("etf_rotation", Side.BUY),
        ("risk_adjusted_momentum", Side.BUY),
        ("volatility_targeting", Side.BUY),
        ("multi_timeframe_trend", Side.BUY),
        ("market_regime_filter", Side.BUY),
        ("pairs_trading_zscore", Side.SELL),
        ("multifactor_fundamental", Side.HOLD),
    ],
)
def test_advanced_trending_fixture(strategy: str, expected: Side) -> None:
    # Linear A vs constant B: 15-bar ratio endpoint z = 7/sqrt(20) > 1.5.
    dates = [date(2026, 1, i) for i in range(1, 29)]
    a = tuple(
        _mk_bar("A", Market.US, d, str(100 + i), str(100 + i), str(100 + i), str(100 + i))
        for i, d in enumerate(dates)
    )
    b = tuple(_mk_bar("B", Market.US, d, "100", "100", "100", "100") for d in dates)
    instance = build_default_registry().get_class(strategy)()
    signals = instance.generate_signals({"A": a, "B": b}, a[-1].available_at_utc)
    assert next(s.side for s in signals if s.symbol == "A") == expected


@pytest.mark.parametrize("scenario", ["range", "mixed", "unknown"])
def test_imported_data_contract(tmp_path: Path, scenario: str) -> None:
    with TestClient(create_app(state_dir=tmp_path)) as client:
        for day, origin in [(5, "HISTORICAL_SAMPLE"), (6, "SYNTHETIC")]:
            r = client.post(
                "/api/data/import",
                json={
                    "symbol": "A.US",
                    "market": "US",
                    "format": "csv",
                    "origin_tag": "UNRECOGNIZED" if scenario == "unknown" else origin,
                    "dry_run": False,
                    "content": (
                        f"date,open,high,low,close,volume\n2026-01-{day:02d},10,11,9,10,5000"
                    ),
                },
            )
            if scenario == "unknown":
                assert r.status_code == 400
                return
            assert r.status_code == 200
        params = {
            "symbol": "A.US",
            "start_date": "2026-02-01" if scenario == "range" else "2026-01-01",
            "end_date": "2026-02-28",
        }
        bars = client.get("/api/market-data/bars", params=params)
        if scenario == "range":
            assert bars.status_code == 404
        else:
            assert set(bars.json()["origin_tag"].split("+")) == {"SYNTHETIC", "HISTORICAL_SAMPLE"}


def test_average_cost_display_rounding_preserves_closed_pnl() -> None:
    ledger = MultiCurrencyPortfolioLedger()
    ledger.deposit(Currency.USD, Decimal(20000))
    for quantity, price in [(10000, "1"), (1, "1.50")]:
        ledger.apply_fill(
            "A", Market.US, Currency.USD, Side.BUY, quantity, Decimal(price), Decimal(0)
        )
    pnl = ledger.apply_fill("A", Market.US, Currency.USD, Side.SELL, 10001, Decimal(1), Decimal(0))
    assert pnl == ledger.cash[Currency.USD] - 20000 == Decimal("-0.50")


def test_fractional_basis_survives_local_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.db"
    account = LocalSimulationAccount(db_path=path, initial_usd=Decimal(20000))
    try:
        for qty, price in [(10000, "1"), (1, "1.50")]:
            account.ledger.apply_fill(
                "A", Market.US, Currency.USD, Side.BUY, qty, Decimal(price), Decimal(0)
            )
        account._persist_account_and_positions()
    finally:
        account.close()
    restored = LocalSimulationAccount(db_path=path)
    try:
        restored.ledger.snapshot(
            datetime(2026, 1, 5, tzinfo=UTC), date(2026, 1, 5), {"A": Decimal(1)}, PitFxRateTable()
        )
        pnl = restored.ledger.apply_fill(
            "A", Market.US, Currency.USD, Side.SELL, 10001, Decimal(1), Decimal(0)
        )
        assert pnl == Decimal("-0.50")
    finally:
        restored.close()
