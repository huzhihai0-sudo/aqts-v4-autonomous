"""Extended V0.1 financial data models (building on aqts_core.types)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from aqts_core.types import Currency, Market, require_decimal, require_tz_aware


class BarInterval(StrEnum):
    D1 = "1d"
    H1 = "1h"
    M15 = "15m"
    M5 = "5m"
    M1 = "1m"


class DataOriginTag(StrEnum):
    SYNTHETIC = "SYNTHETIC"
    HISTORICAL_SAMPLE = "HISTORICAL_SAMPLE"
    PUBLIC_DATA = "PUBLIC_DATA"
    LICENSED_DATA = "LICENSED_DATA"


class QualityStatus(StrEnum):
    CLEAN = "CLEAN"
    WARNING = "WARNING"
    QUARANTINED = "QUARANTINED"
    CORRUPTED = "CORRUPTED"


class QualityIssueCode(StrEnum):
    DUPLICATE_BAR = "DUPLICATE_BAR"
    OUT_OF_ORDER_TIMESTAMP = "OUT_OF_ORDER_TIMESTAMP"
    MISSING_TRADING_DAY = "MISSING_TRADING_DAY"
    UNCLOSED_BAR = "UNCLOSED_BAR"
    OHLC_RELATION_ERROR = "OHLC_RELATION_ERROR"
    NON_POSITIVE_PRICE = "NON_POSITIVE_PRICE"
    NEGATIVE_VOLUME = "NEGATIVE_VOLUME"
    ABNORMAL_PRICE_JUMP = "ABNORMAL_PRICE_JUMP"
    TIMEZONE_ERROR = "TIMEZONE_ERROR"
    MARKET_DATE_MISMATCH = "MARKET_DATE_MISMATCH"
    MISSING_PROVIDER = "MISSING_PROVIDER"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    ADJUSTMENT_ANOMALY = "ADJUSTMENT_ANOMALY"
    SUSPECTED_SPLIT = "SUSPECTED_SPLIT"
    FILE_CORRUPTION = "FILE_CORRUPTION"
    NON_TRADING_DAY_BAR = "NON_TRADING_DAY_BAR"


@dataclass(frozen=True)
class NormalizedBar:
    """Canonical PIT-safe OHLCV bar with UTC timestamps and local market date."""

    instrument_uid: str
    symbol: str
    market: Market
    currency: Currency
    interval: BarInterval
    provider: str
    origin_tag: DataOriginTag
    timestamp_utc: datetime
    market_date: date
    exchange_tz: str
    ingested_at_utc: datetime
    available_at_utc: datetime
    data_version: str
    open_raw: Decimal
    high_raw: Decimal
    low_raw: Decimal
    close_raw: Decimal
    volume: int
    adj_factor: Decimal = Decimal("1.000000")
    close_adj: Decimal | None = None
    tick_size: Decimal = Decimal("0.01")
    is_closed: bool = True
    quality_status: QualityStatus = QualityStatus.CLEAN

    def __post_init__(self) -> None:
        require_tz_aware(self.timestamp_utc, "timestamp_utc")
        require_tz_aware(self.ingested_at_utc, "ingested_at_utc")
        require_tz_aware(self.available_at_utc, "available_at_utc")
        if self.timestamp_utc.utcoffset() != UTC.utcoffset(self.timestamp_utc):
            raise ValueError("timestamp_utc must be normalized to UTC")
        for name, val in (
            ("open_raw", self.open_raw),
            ("high_raw", self.high_raw),
            ("low_raw", self.low_raw),
            ("close_raw", self.close_raw),
            ("adj_factor", self.adj_factor),
            ("tick_size", self.tick_size),
        ):
            require_decimal(val, name)
        if self.close_adj is not None:
            require_decimal(self.close_adj, "close_adj")


@dataclass(frozen=True)
class QualityIssue:
    code: QualityIssueCode
    severity: str
    symbol: str
    market_date: str
    message: str
    raw_record: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class QualityReport:
    total_records: int
    clean_records: int
    quarantined_records: int
    quality_score: Decimal
    issues: tuple[QualityIssue, ...]
    issue_counts: dict[str, int]
