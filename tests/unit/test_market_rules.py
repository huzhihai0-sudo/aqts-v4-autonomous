"""Unit tests for US/HK market rules, DST transitions, half-days, lunch break, and lots."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from aqts_core.types import Market
from aqts_data.market_rules import MarketCalendarService


def test_us_dst_transition_and_early_close() -> None:
    cal = MarketCalendarService()
    # 2026-03-06 is EST (UTC-5), 2026-03-09 is EDT (UTC-4) after US DST spring forward
    s_winter = cal.get_session(Market.US, date(2026, 3, 6))
    s_summer = cal.get_session(Market.US, date(2026, 3, 9))
    assert s_winter.open_utc.hour == 14 and s_winter.open_utc.minute == 30
    assert s_summer.open_utc.hour == 13 and s_summer.open_utc.minute == 30

    # Day after Thanksgiving 2026-11-27 is 13:00 ET early close (18:00 UTC in EST)
    early = cal.get_session(Market.US, date(2026, 11, 27))
    assert early.is_half_day is True
    assert early.close_utc.hour == 18


def test_hk_lunch_break_half_day_and_lot_rounding() -> None:
    cal = MarketCalendarService()
    normal = cal.get_session(Market.HK, date(2026, 3, 2))
    assert normal.is_half_day is False
    assert normal.lunch_start_utc is not None and normal.lunch_end_utc is not None
    # 12:00-13:00 HKT == 04:00-05:00 UTC
    assert normal.lunch_start_utc.hour == 4
    assert normal.lunch_end_utc.hour == 5

    half = cal.get_session(Market.HK, date(2026, 12, 24))
    assert half.is_half_day is True
    assert half.close_utc.hour == 4  # 12:00 HKT

    assert cal.round_to_lot(350, 100) == 300
    assert cal.round_to_lot(50, 100) == 0


def test_cross_market_date_mapping_and_next_trading_day() -> None:
    cal = MarketCalendarService()
    # 2026-01-01 is holiday; next US trading day is 2026-01-02
    assert cal.is_trading_day(Market.US, date(2026, 1, 1)) is False
    assert cal.next_trading_day(Market.US, date(2026, 1, 1)) == date(2026, 1, 2)
    # 2026-03-02 22:00 UTC is 2026-03-02 in NY but 2026-03-03 in HK
    ts = datetime(2026, 3, 2, 22, 0, tzinfo=ZoneInfo("UTC"))
    assert cal.map_utc_to_market_date(ts, Market.US) == date(2026, 3, 2)
    assert cal.map_utc_to_market_date(ts, Market.HK) == date(2026, 3, 3)

    with pytest.raises(ValueError, match="PENDING"):
        cal.get_rule_version(Market.US, date(2020, 1, 2))
