"""US & HK market rules, trading calendars, DST handling, and versioned sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from aqts_core.types import Market


@dataclass(frozen=True)
class MarketRuleVersion:
    market: Market
    rule_version: str
    effective_from: date
    effective_to: date | None
    exchange_tz: str
    verification_status: str  # VERIFIED | PENDING
    notes: str


@dataclass(frozen=True)
class TradingSession:
    market: Market
    market_date: date
    open_utc: datetime
    close_utc: datetime
    is_half_day: bool = False
    lunch_start_utc: datetime | None = None
    lunch_end_utc: datetime | None = None


# 2025-2026 major US (NYSE/NASDAQ) holidays & early closes (13:00 ET)
US_HOLIDAYS_2025_2026: frozenset[date] = frozenset(
    {
        date(2025, 1, 1),
        date(2025, 1, 20),
        date(2025, 2, 17),
        date(2025, 4, 18),
        date(2025, 5, 26),
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    }
)
US_EARLY_CLOSE_2025_2026: frozenset[date] = frozenset(
    {
        date(2025, 7, 3),
        date(2025, 11, 28),
        date(2025, 12, 24),
        date(2026, 11, 27),
        date(2026, 12, 24),
    }
)
US_HOLIDAYS_2027_CARRY_FORWARD: frozenset[date] = frozenset(
    {
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
    }
)
US_EARLY_CLOSE_2027_CARRY_FORWARD: frozenset[date] = frozenset(
    {
        date(2027, 11, 26),
    }
)

# 2025-2026 major HKEX holidays & half-day eves (12:00 HKT close)
HK_HOLIDAYS_2025_2026: frozenset[date] = frozenset(
    {
        date(2025, 1, 1),
        date(2025, 1, 29),
        date(2025, 1, 30),
        date(2025, 1, 31),
        date(2025, 4, 4),
        date(2025, 4, 18),
        date(2025, 4, 21),
        date(2025, 5, 1),
        date(2025, 5, 5),
        date(2025, 7, 1),
        date(2025, 10, 1),
        date(2025, 10, 7),
        date(2025, 10, 29),
        date(2025, 12, 25),
        date(2025, 12, 26),
        date(2026, 1, 1),
        date(2026, 2, 17),
        date(2026, 2, 18),
        date(2026, 2, 19),
        date(2026, 4, 3),
        date(2026, 4, 6),
        date(2026, 4, 7),
        date(2026, 5, 1),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 1),
        date(2026, 9, 26),
        date(2026, 10, 1),
        date(2026, 10, 19),
        date(2026, 12, 25),
    }
)
HK_HALF_DAY_2025_2026: frozenset[date] = frozenset(
    {
        date(2025, 1, 28),
        date(2025, 12, 24),
        date(2025, 12, 31),
        date(2026, 2, 16),
        date(2026, 12, 24),
        date(2026, 12, 31),
    }
)
HK_HOLIDAYS_2027_CARRY_FORWARD: frozenset[date] = frozenset(
    {
        date(2027, 1, 1),
        date(2027, 2, 8),
        date(2027, 2, 9),
        date(2027, 3, 26),
        date(2027, 3, 29),
        date(2027, 4, 5),
        date(2027, 5, 13),
        date(2027, 6, 9),
        date(2027, 7, 1),
        date(2027, 9, 16),
        date(2027, 10, 1),
        date(2027, 10, 8),
        date(2027, 12, 27),
    }
)
HK_HALF_DAY_2027_CARRY_FORWARD: frozenset[date] = frozenset(
    {
        date(2027, 2, 5),
        date(2027, 12, 24),
        date(2027, 12, 31),
    }
)


class MarketCalendarService:
    """Versioned US/HK trading calendar with DST, lunch break, half-day, and lot rules."""

    US_TZ = ZoneInfo("America/New_York")
    HK_TZ = ZoneInfo("Asia/Hong_Kong")

    RULE_VERSIONS: tuple[MarketRuleVersion, ...] = (
        MarketRuleVersion(
            market=Market.US,
            rule_version="US-EQ-2025-2026-v1",
            effective_from=date(2025, 1, 1),
            effective_to=date(2026, 12, 31),
            exchange_tz="America/New_York",
            verification_status="VERIFIED",
            notes="NYSE/NASDAQ 09:30-16:00 ET, 13:00 ET early close; historical pre-2025 PENDING",
        ),
        MarketRuleVersion(
            market=Market.US,
            rule_version="US-EQ-2027-PLUS-ASSUMPTION-v1",
            effective_from=date(2027, 1, 1),
            effective_to=None,
            exchange_tz="America/New_York",
            verification_status="ASSUMPTION_CARRY_FORWARD",
            notes=(
                "Post-2026 NYSE/NASDAQ weekday + 2027 holiday carry-forward schedule; "
                "official exchange holiday calendar ASSUMPTION_CARRY_FORWARD"
            ),
        ),
        MarketRuleVersion(
            market=Market.US,
            rule_version="US-EQ-2018-2024-ASSUMPTION-v1",
            effective_from=date(2018, 1, 1),
            effective_to=date(2024, 12, 31),
            exchange_tz="America/New_York",
            verification_status="ASSUMPTION_HISTORICAL",
            notes="2018-2024 NYSE/NASDAQ weekday schedule for 5Y+ historical backtests",
        ),
        MarketRuleVersion(
            market=Market.HK,
            rule_version="HK-EQ-2018-2024-ASSUMPTION-v1",
            effective_from=date(2018, 1, 1),
            effective_to=date(2024, 12, 31),
            exchange_tz="Asia/Hong_Kong",
            verification_status="ASSUMPTION_HISTORICAL",
            notes="2018-2024 HKEX weekday schedule for 5Y+ historical backtests",
        ),
        MarketRuleVersion(
            market=Market.HK,
            rule_version="HK-EQ-2025-2026-v1",
            effective_from=date(2025, 1, 1),
            effective_to=date(2026, 12, 31),
            exchange_tz="Asia/Hong_Kong",
            verification_status="VERIFIED",
            notes="HKEX 09:30-12:00 & 13:00-16:00 HKT, 12:00 HKT half-day; tick ladder PENDING",
        ),
        MarketRuleVersion(
            market=Market.HK,
            rule_version="HK-EQ-2027-PLUS-ASSUMPTION-v1",
            effective_from=date(2027, 1, 1),
            effective_to=None,
            exchange_tz="Asia/Hong_Kong",
            verification_status="ASSUMPTION_CARRY_FORWARD",
            notes=(
                "Post-2026 HKEX weekday + 2027 holiday carry-forward schedule; "
                "official exchange holiday calendar ASSUMPTION_CARRY_FORWARD"
            ),
        ),
    )

    def get_rule_version(self, market: Market, on_date: date) -> MarketRuleVersion:
        for rv in self.RULE_VERSIONS:
            if rv.market == market and rv.effective_from <= on_date:
                if rv.effective_to is None or on_date <= rv.effective_to:
                    return rv
        raise ValueError(f"No verified rule version for {market} on {on_date} (historical PENDING)")

    def is_trading_day(self, market: Market, day: date) -> bool:
        self.get_rule_version(market, day)
        if day.weekday() >= 5:
            return False
        if market == Market.US:
            return day not in US_HOLIDAYS_2025_2026 and day not in US_HOLIDAYS_2027_CARRY_FORWARD
        return day not in HK_HOLIDAYS_2025_2026 and day not in HK_HOLIDAYS_2027_CARRY_FORWARD

    def next_trading_day(self, market: Market, day: date) -> date:
        cur = day + timedelta(days=1)
        while not self.is_trading_day(market, cur):
            cur += timedelta(days=1)
        return cur

    def trading_days_between(self, market: Market, start: date, end: date) -> tuple[date, ...]:
        days: list[date] = []
        cur = start
        while cur <= end:
            if self.is_trading_day(market, cur):
                days.append(cur)
            cur += timedelta(days=1)
        return tuple(days)

    def get_session(self, market: Market, day: date) -> TradingSession:
        if not self.is_trading_day(market, day):
            if day > date(2026, 12, 31):
                raise ValueError(
                    f"{day} is not a trading day for {market} "
                    "(post-2026 holiday confirmation PENDING)"
                )
            raise ValueError(f"{day} is not a trading day for {market}")
        if market == Market.US:
            is_early = day in US_EARLY_CLOSE_2025_2026 or day in US_EARLY_CLOSE_2027_CARRY_FORWARD
            open_local = datetime.combine(day, time(9, 30), tzinfo=self.US_TZ)
            close_local = datetime.combine(
                day, time(13, 0) if is_early else time(16, 0), tzinfo=self.US_TZ
            )
            return TradingSession(
                market=Market.US,
                market_date=day,
                open_utc=open_local.astimezone(UTC),
                close_utc=close_local.astimezone(UTC),
                is_half_day=is_early,
            )
        # HKEX
        is_half = day in HK_HALF_DAY_2025_2026 or day in HK_HALF_DAY_2027_CARRY_FORWARD
        open_local = datetime.combine(day, time(9, 30), tzinfo=self.HK_TZ)
        if is_half:
            close_local = datetime.combine(day, time(12, 0), tzinfo=self.HK_TZ)
            return TradingSession(
                market=Market.HK,
                market_date=day,
                open_utc=open_local.astimezone(UTC),
                close_utc=close_local.astimezone(UTC),
                is_half_day=True,
            )
        lunch_start = datetime.combine(day, time(12, 0), tzinfo=self.HK_TZ)
        lunch_end = datetime.combine(day, time(13, 0), tzinfo=self.HK_TZ)
        close_local = datetime.combine(day, time(16, 0), tzinfo=self.HK_TZ)
        return TradingSession(
            market=Market.HK,
            market_date=day,
            open_utc=open_local.astimezone(UTC),
            close_utc=close_local.astimezone(UTC),
            is_half_day=False,
            lunch_start_utc=lunch_start.astimezone(UTC),
            lunch_end_utc=lunch_end.astimezone(UTC),
        )

    def map_utc_to_market_date(self, ts_utc: datetime, market: Market) -> date:
        tz = self.US_TZ if market == Market.US else self.HK_TZ
        return ts_utc.astimezone(tz).date()

    @staticmethod
    def round_to_lot(desired_shares: int, lot_size: int) -> int:
        if lot_size <= 0:
            raise ValueError("lot_size must be positive")
        if desired_shares <= 0:
            return 0
        return (desired_shares // lot_size) * lot_size

    @staticmethod
    def default_tick_size(market: Market, price: Decimal) -> Decimal:
        if market == Market.US:
            return Decimal("0.01") if price >= Decimal("1.00") else Decimal("0.0001")
        # HKEX simplified reference tiers (full HKEX spread table versioned separately)
        if price < Decimal("10.00"):
            return Decimal("0.01")
        if price < Decimal("100.00"):
            return Decimal("0.05")
        if price < Decimal("500.00"):
            return Decimal("0.20")
        return Decimal("0.50")
