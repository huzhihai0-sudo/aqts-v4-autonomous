"""STEP 02 targeted PIT revision, local-date corporate action, pay_date, and blocker tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.corporate_actions import (
    ActionKind,
    CorporateActionEvent,
    CorporateActionProcessor,
    UnsupportedCorporateActionError,
    assert_supported_corporate_action,
)
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.parquet_lake import ParquetDataLake


def test_pit_query_returns_pre_revision_version_only(tmp_path: Path) -> None:
    lake = ParquetDataLake(tmp_path / "rev_lake")
    ts = datetime(2026, 3, 2, 14, 30, tzinfo=UTC)
    v1 = NormalizedBar(
        instrument_uid="US:REV",
        symbol="REV.US",
        market=Market.US,
        currency=Currency.USD,
        interval=BarInterval.D1,
        provider="TEST",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=ts,
        market_date=date(2026, 3, 2),
        exchange_tz="America/New_York",
        ingested_at_utc=datetime(2026, 3, 2, 21, 0, tzinfo=UTC),
        available_at_utc=datetime(2026, 3, 2, 21, 0, tzinfo=UTC),
        data_version="v1",
        open_raw=Decimal("100.00"),
        high_raw=Decimal("102.00"),
        low_raw=Decimal("99.00"),
        close_raw=Decimal("101.00"),
        volume=1000,
    )
    v2_revised = NormalizedBar(
        instrument_uid="US:REV",
        symbol="REV.US",
        market=Market.US,
        currency=Currency.USD,
        interval=BarInterval.D1,
        provider="TEST",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=ts,
        market_date=date(2026, 3, 2),
        exchange_tz="America/New_York",
        ingested_at_utc=datetime(2026, 3, 5, 21, 0, tzinfo=UTC),
        available_at_utc=datetime(2026, 3, 5, 21, 0, tzinfo=UTC),
        data_version="v2_revised",
        open_raw=Decimal("100.00"),
        high_raw=Decimal("102.00"),
        low_raw=Decimal("99.00"),
        close_raw=Decimal("101.50"),
        volume=1050,
    )
    lake.write_normalized_incremental((v1, v2_revised))
    db = DuckDBAnalyticsEngine(tmp_path / "rev_lake")
    pre = db.query_pit_bars(as_of_utc=datetime(2026, 3, 3, 0, 0, tzinfo=UTC), symbols=("REV.US",))
    assert len(pre) == 1
    assert pre[0]["data_version"] == "v1"
    assert pre[0]["close_raw"] == 101.0
    db.close()


def test_corporate_action_uses_exchange_local_date_and_ex_vs_pay_date() -> None:
    proc = CorporateActionProcessor()
    # 2026-03-05 01:00 UTC is still 2026-03-04 20:00 in America/New_York!
    act = CorporateActionEvent(
        instrument_uid="US:LOC",
        symbol="LOC.US",
        kind=ActionKind.CASH_DIVIDEND,
        ex_date=date(2026, 3, 5),
        pay_date=date(2026, 3, 15),
        available_at_utc=datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
        value=Decimal("1.00"),
        exchange_tz="America/New_York",
    )
    assert proc.is_action_effective_at(act, datetime(2026, 3, 5, 1, 0, tzinfo=UTC)) is False
    assert proc.is_action_effective_at(act, datetime(2026, 3, 5, 15, 0, tzinfo=UTC)) is True

    # On ex_date (before pay_date) -> receivable only, 0 cash paid yet
    on_ex = proc.compute_position_impact(100, act, on_local_date=date(2026, 3, 5))
    assert on_ex.cash_dividend_credited == Decimal("0.00")
    assert on_ex.dividend_receivable == Decimal("100.00")

    # On pay_date -> cash credited
    on_pay = proc.compute_position_impact(100, act, on_local_date=date(2026, 3, 15))
    assert on_pay.cash_dividend_credited == Decimal("100.00")
    assert on_pay.dividend_receivable == Decimal("0.00")


def test_unsupported_corporate_action_blocks_execution() -> None:
    with pytest.raises(UnsupportedCorporateActionError):
        assert_supported_corporate_action("RIGHTS_ISSUE")
