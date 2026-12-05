"""Point-in-Time bar session finality & completeness assessment for US/HK daily bars."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from aqts_core.types import Market

_US_TZ = ZoneInfo("America/New_York")
_HK_TZ = ZoneInfo("Asia/Hong_Kong")


@dataclass(frozen=True, slots=True)
class BarFinalityAssessment:
    finality: str  # "FINAL_EOD" | "PROVISIONAL_INTRADAY"
    is_complete_session: bool
    expected_close_utc: datetime
    observed_at_utc: datetime
    reason: str


def expected_session_close_utc(market: Market, market_date: date) -> datetime:
    """Return regular market close timestamp converted to UTC (handles US DST)."""
    tz = _HK_TZ if market == Market.HK else _US_TZ
    local_close = datetime.combine(market_date, time(16, 0, 0), tzinfo=tz)
    return local_close.astimezone(UTC)


def assess_bar_finality(
    market: Market,
    market_date: date,
    available_at_utc: datetime,
    ingested_at_utc: datetime | None = None,
) -> BarFinalityAssessment:
    """Classify a daily bar as FINAL_EOD or PROVISIONAL_INTRADAY from timestamps."""
    exp_close = expected_session_close_utc(market, market_date)
    avail = (
        available_at_utc.astimezone(UTC)
        if available_at_utc.tzinfo
        else available_at_utc.replace(tzinfo=UTC)
    )
    ing = (
        (
            ingested_at_utc.astimezone(UTC)
            if ingested_at_utc.tzinfo
            else ingested_at_utc.replace(tzinfo=UTC)
        )
        if ingested_at_utc is not None
        else avail
    )
    observed = min(avail, ing)
    if avail >= exp_close and ing >= exp_close:
        return BarFinalityAssessment(
            finality="FINAL_EOD",
            is_complete_session=True,
            expected_close_utc=exp_close,
            observed_at_utc=max(avail, ing),
            reason="COMPLETE_REGULAR_SESSION",
        )
    return BarFinalityAssessment(
        finality="PROVISIONAL_INTRADAY",
        is_complete_session=False,
        expected_close_utc=exp_close,
        observed_at_utc=observed,
        reason="CAPTURED_BEFORE_REGULAR_CLOSE",
    )
