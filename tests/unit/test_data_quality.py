"""Unit tests covering anomaly detection and non-destructive quarantine."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar, QualityIssueCode
from aqts_core.types import Currency, Market
from aqts_data.importers import generate_synthetic_bars
from aqts_data.quality import DataQualityValidator


def test_quality_validator_detects_and_quarantines_anomalies() -> None:
    base = generate_synthetic_bars(
        symbol="SYN_QA.US",
        market=Market.US,
        start_date=date(2026, 3, 2),
        num_days=4,
        base_price=Decimal("100.00"),
    )
    # Create intentional anomalies: duplicate, negative volume, OHLC error, unclosed bar
    bad_ohlc = NormalizedBar(
        instrument_uid=base[1].instrument_uid,
        symbol=base[1].symbol,
        market=Market.US,
        currency=Currency.USD,
        interval=BarInterval.D1,
        provider="LOCAL_SYNTHETIC_GENERATOR",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=base[1].timestamp_utc,
        market_date=base[1].market_date,
        exchange_tz="America/New_York",
        ingested_at_utc=base[1].ingested_at_utc,
        available_at_utc=base[1].available_at_utc,
        data_version="syn-v1",
        open_raw=Decimal("100.00"),
        high_raw=Decimal("90.00"),
        low_raw=Decimal("105.00"),
        close_raw=Decimal("100.00"),
        volume=-5,
        is_closed=False,
    )
    validator = DataQualityValidator()
    clean, quarantined, report = validator.validate(
        (base[0], bad_ohlc, base[0], base[2], base[3]),
        expected_version="syn-v1",
    )
    assert len(clean) == 3
    assert len(quarantined) == 2
    assert report.quality_score == Decimal("60.00")
    assert QualityIssueCode.OHLC_RELATION_ERROR.value in report.issue_counts
    assert QualityIssueCode.NEGATIVE_VOLUME.value in report.issue_counts
    assert QualityIssueCode.UNCLOSED_BAR.value in report.issue_counts
    assert QualityIssueCode.DUPLICATE_BAR.value in report.issue_counts
    # Missing base[1] trading day should be flagged as WARNING
    assert QualityIssueCode.MISSING_TRADING_DAY.value in report.issue_counts
