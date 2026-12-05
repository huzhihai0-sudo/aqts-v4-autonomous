"""Post-cutover PIT FX data remediation, timezone, staleness, and look-ahead tests."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import _load_pit_fx_table, create_app
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side
from aqts_data.market_rules import MarketCalendarService
from aqts_portfolio.multi_currency_ledger import (
    MissingFxRateError,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
    PitFxUnverifiedError,
    StaleFxRateError,
)
from aqts_strategy.builtins import BuyAndHoldStrategy

REPO_ROOT = Path(__file__).resolve().parents[2]
ECB_FX_PATH = REPO_ROOT / "data" / "fx" / "usdhkd_pit.json"


def _make_bars(symbol: str, market: Market, start: date, n: int) -> tuple[NormalizedBar, ...]:
    cal = MarketCalendarService()
    ccy = Currency.USD if market == Market.US else Currency.HKD
    tz = "America/New_York" if market == Market.US else "Asia/Hong_Kong"
    out: list[NormalizedBar] = []
    cur = start
    while len(out) < n:
        if cal.is_trading_day(market, cur):
            sess = cal.get_session(market, cur)
            px = Decimal("100.00") + Decimal(len(out)) * Decimal("0.50")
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
                    data_version="v2-pit-fx-test",
                    open_raw=px,
                    high_raw=px + Decimal("1.00"),
                    low_raw=px - Decimal("1.00"),
                    close_raw=px,
                    volume=500_000,
                )
            )
        cur += timedelta(days=1)
    return tuple(out)


def test_ecb_dataset_provenance_coverage_and_direction(tmp_path: Path) -> None:
    assert ECB_FX_PATH.exists(), f"Missing remediated ECB FX dataset at {ECB_FX_PATH}"
    raw = json.loads(ECB_FX_PATH.read_text(encoding="utf-8"))
    assert raw["schema_version"] == "aqts-pit-fx-v2"
    assert raw["source_name"] == "ECB_EUROFXREF_HIST"
    assert raw["pit_verification_level"] == "SCHEDULE_DERIVED_CONSERVATIVE"
    assert raw["record_count"] >= 490
    assert raw["first_observation_date"] <= "2024-12-20"
    assert raw["last_observation_date"] == "2026-12-04"

    lake_fx = tmp_path / "fx" / "usdhkd_pit.json"
    lake_fx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ECB_FX_PATH, lake_fx)

    fx_table, source = _load_pit_fx_table(tmp_path, strict_pit=True)
    assert source == "ECB_EUROFXREF_HIST"
    assert fx_table.pit_verification_level == "SCHEDULE_DERIVED_CONSERVATIVE"
    assert fx_table.max_staleness == timedelta(hours=168)

    # Quote direction correctness: USD->HKD > 7.70 and HKD->USD < 0.14
    as_of = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
    q_usd_hkd = fx_table.get_quote(Currency.USD, Currency.HKD, as_of)
    q_hkd_usd = fx_table.get_quote(Currency.HKD, Currency.USD, as_of)
    assert Decimal("7.70") <= q_usd_hkd.rate <= Decimal("7.90")
    assert Decimal("0.12") <= q_hkd_usd.rate <= Decimal("0.14")
    assert abs(q_usd_hkd.rate * q_hkd_usd.rate - Decimal("1")) < Decimal("0.0001")

    # Inverted USD/HKD rate must be rejected loudly
    bad_payload = json.loads(json.dumps(raw))
    bad_payload["records_sha256"] = ""
    bad_payload["records"] = [
        {
            **bad_payload["records"][0],
            "rate": "0.128205",  # inverted!
        }
    ]
    bad_fx = tmp_path / "fx_bad" / "fx" / "usdhkd_pit.json"
    bad_fx.parent.mkdir(parents=True, exist_ok=True)
    bad_fx.write_text(json.dumps(bad_payload), encoding="utf-8")
    with pytest.raises(ValueError, match="inverted"):
        _load_pit_fx_table(tmp_path / "fx_bad", strict_pit=True)


def test_date_timezone_dst_and_available_at_utc_lookahead(tmp_path: Path) -> None:
    lake_fx = tmp_path / "fx" / "usdhkd_pit.json"
    lake_fx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ECB_FX_PATH, lake_fx)

    fx_table, _ = _load_pit_fx_table(tmp_path, strict_pit=True)

    # Winter CET (+01:00): 16:15 CET -> 15:15Z
    q_winter = fx_table.get_quote(
        Currency.USD, Currency.HKD, datetime(2026, 1, 5, 21, 0, tzinfo=UTC)
    )
    assert q_winter.observation_date == date(2026, 1, 5)
    assert q_winter.available_at_utc == datetime(2026, 1, 5, 15, 15, tzinfo=UTC)

    # Summer CEST (+02:00): 16:15 CEST -> 14:15Z
    q_summer = fx_table.get_quote(
        Currency.USD, Currency.HKD, datetime(2026, 7, 6, 20, 0, tzinfo=UTC)
    )
    assert q_summer.observation_date == date(2026, 7, 6)
    assert q_summer.available_at_utc == datetime(2026, 7, 6, 14, 15, tzinfo=UTC)

    # Strict PIT Look-ahead check at HK market close (16:00 HKT = 08:00Z on 2026-12-04):
    # ECB 2026-12-04 rate is only available at 15:15Z, so 08:00Z MUST see 2026-12-03 rate!
    hk_close_utc = datetime(2026, 12, 4, 16, 0, tzinfo=ZoneInfo("Asia/Hong_Kong")).astimezone(UTC)
    assert hk_close_utc == datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
    q_at_hk_close = fx_table.get_quote(Currency.USD, Currency.HKD, hk_close_utc)
    assert q_at_hk_close.observation_date == date(2026, 12, 3)
    assert q_at_hk_close.available_at_utc <= hk_close_utc

    # At US close (16:00 ET = 21:00Z on 2026-12-04), same-day ECB 15:15Z rate IS visible
    us_close_utc = datetime(2026, 12, 4, 16, 0, tzinfo=ZoneInfo("America/New_York")).astimezone(UTC)
    q_at_us_close = fx_table.get_quote(Currency.USD, Currency.HKD, us_close_utc)
    assert q_at_us_close.observation_date == date(2026, 12, 4)


def test_stale_missing_weekend_holiday_and_unverified_fx_guards(tmp_path: Path) -> None:
    lake_fx = tmp_path / "fx" / "usdhkd_pit.json"
    lake_fx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ECB_FX_PATH, lake_fx)
    fx_table, _ = _load_pit_fx_table(tmp_path, max_staleness_hours=168, strict_pit=True)

    # Weekend & Easter holiday (Good Friday 2026-04-03 + Easter Monday 2026-04-06 = 120h gap):
    # Easter Sunday 2026-04-05 20:00Z is <= 168h after Apr 02 14:15Z -> uses Apr 02 rate.
    q_easter = fx_table.get_quote(
        Currency.USD, Currency.HKD, datetime(2026, 4, 5, 20, 0, tzinfo=UTC)
    )
    assert q_easter.observation_date == date(2026, 4, 2)

    # 8+ days after last quote (2026-12-04T15:15Z + 8 days) -> StaleFxRateError!
    with pytest.raises(StaleFxRateError, match="exceeds max_staleness"):
        fx_table.get_quote(Currency.USD, Currency.HKD, datetime(2026, 12, 13, 0, 0, tzinfo=UTC))

    # Missing FX before first available quote -> MissingFxRateError (never 1:1 fallback)
    with pytest.raises(MissingFxRateError):
        fx_table.get_quote(Currency.USD, Currency.HKD, datetime(2024, 1, 1, 0, 0, tzinfo=UTC))

    # Empty PitFxRateTable -> MissingFxRateError
    empty = PitFxRateTable()
    with pytest.raises(MissingFxRateError):
        empty.get_rate(Currency.HKD, Currency.USD, datetime(2026, 1, 5, 12, 0, tzinfo=UTC))

    # Legacy v1 unverified file (no available_at_utc) -> rejected under strict_pit=True
    legacy_dir = tmp_path / "legacy_fx"
    (legacy_dir / "fx").mkdir(parents=True, exist_ok=True)
    (legacy_dir / "fx" / "usdhkd_pit.json").write_text(
        json.dumps(
            {
                "source": "PIT_FX_LAKE",
                "rates": [
                    {"date": "2025-01-02", "usdhkd": "7.7685"},
                    {"date": "2025-03-03", "usdhkd": "7.7740"},
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(PitFxUnverifiedError):
        _load_pit_fx_table(legacy_dir, strict_pit=True)

    # Legacy v1 with max_staleness_hours=168 fails StaleFxRateError on sparse multi-month gap
    legacy_stale, _ = _load_pit_fx_table(legacy_dir, max_staleness_hours=168, strict_pit=False)
    assert legacy_stale.pit_verification_level == "PIT_UNVERIFIED"
    with pytest.raises(StaleFxRateError):
        legacy_stale.get_quote(Currency.HKD, Currency.USD, datetime(2025, 2, 15, 0, 0, tzinfo=UTC))


def test_multicurrency_valuation_and_reproducible_backtest(tmp_path: Path) -> None:
    lake_fx = tmp_path / "fx" / "usdhkd_pit.json"
    lake_fx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ECB_FX_PATH, lake_fx)
    fx_table, source = _load_pit_fx_table(tmp_path, strict_pit=True)

    # 1. Multi-currency portfolio valuation conservation
    ledger = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
    ledger.deposit(Currency.USD, Decimal("100000.00"))
    ledger.deposit(Currency.HKD, Decimal("500000.00"))
    ledger.apply_fill(
        symbol="700.HK",
        market=Market.HK,
        currency=Currency.HKD,
        side=Side.BUY,
        quantity=100,
        fill_price=Decimal("334.40"),
        explicit_fees=Decimal("45.00"),
    )
    as_of = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
    snap = ledger.snapshot(as_of, date(2026, 12, 4), {"700.HK": Decimal("340.00")}, fx_table)
    assert snap.fx_sources_by_pair["HKD->USD"] == source
    assert snap.accounting_error <= Decimal("0.02")

    # 2. Historical backtest reproducibility under strict ECB PIT FX
    us_bars = _make_bars("NVDA.US", Market.US, date(2026, 1, 2), 60)
    hk_bars = _make_bars("700.HK", Market.HK, date(2026, 1, 2), 60)
    eng = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(mode=CostMode.BASE, include_us_taf_cat=True),
        lot_sizes={"NVDA.US": 1, "700.HK": 100},
    )
    out1 = eng.run(
        bars_by_symbol={"NVDA.US": us_bars, "700.HK": hk_bars},
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={
            Currency.USD: Decimal("100000.00"),
            Currency.HKD: Decimal("500000.00"),
        },
        base_currency=Currency.USD,
        fx_table=fx_table,
    )
    out2 = eng.run(
        bars_by_symbol={"NVDA.US": us_bars, "700.HK": hk_bars},
        strategy=BuyAndHoldStrategy(),
        initial_cash_by_currency={
            Currency.USD: Decimal("100000.00"),
            Currency.HKD: Decimal("500000.00"),
        },
        base_currency=Currency.USD,
        fx_table=fx_table,
    )
    assert out1.metrics.final_nav == out2.metrics.final_nav
    assert out1.dataset_sha256 == out2.dataset_sha256
    assert out1.fx_source == "ECB_EUROFXREF_HIST"

    # 3. API rejects stale/unverified legacy FX when strict_pit_fx=True (422)
    api_dir = tmp_path / "api_state"
    (api_dir / "parquet_lake" / "fx").mkdir(parents=True, exist_ok=True)
    (api_dir / "parquet_lake" / "fx" / "usdhkd_pit.json").write_text(
        json.dumps(
            {
                "source": "PIT_FX_LAKE",
                "rates": [
                    {"date": "2026-01-02", "usdhkd": "7.7765"},
                    {"date": "2026-03-02", "usdhkd": "7.8240"},
                ],
            }
        ),
        encoding="utf-8",
    )
    client = TestClient(create_app(state_dir=api_dir))
    bad_bt = client.post(
        "/api/backtests/run",
        json={
            "symbols": ["SYN_AAPL.US", "SYN_0700.HK"],
            "strategy_id": "buy_and_hold",
            "start_date": "2026-01-02",
            "end_date": "2026-04-01",
            "strict_pit_fx": True,
        },
    )
    assert bad_bt.status_code == 422
    assert "PIT_UNVERIFIED" in bad_bt.json()["detail"] or "PIT FX" in bad_bt.json()["detail"]
