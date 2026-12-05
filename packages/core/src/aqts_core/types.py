"""Strict Decimal and timezone-aware domain models for AQTS V0.1."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum


def require_tz_aware(dt: datetime, field_name: str) -> None:
    """Ensure every timestamp carries an explicit timezone."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (got naive datetime: {dt!r})")


def require_decimal(value: Decimal, field_name: str) -> None:
    """Ensure financial values are exact Decimal instances, never float."""
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be Decimal, got {type(value).__name__}")
    if value.is_nan() or value.is_infinite():
        raise ValueError(f"{field_name} must be finite Decimal, got {value!r}")


class Market(StrEnum):
    US = "US"
    HK = "HK"


class Currency(StrEnum):
    USD = "USD"
    HKD = "HKD"


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class CorporateActionType(StrEnum):
    SPLIT = "SPLIT"
    DIVIDEND = "DIVIDEND"
    DELISTING = "DELISTING"


class RiskAction(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    FREEZE = "FREEZE"


@dataclass(frozen=True)
class DataLineage:
    source: str
    data_version: str
    snapshot_sha256: str


@dataclass(frozen=True)
class Instrument:
    symbol: str
    market: Market
    currency: Currency
    lot_size: int = 1
    exchange_tz: str = "America/New_York"
    stamp_exempt: bool = False

    def __post_init__(self) -> None:
        if not self.symbol or "." not in self.symbol:
            raise ValueError(f"Instrument symbol must include market suffix, got {self.symbol!r}")
        if self.lot_size <= 0:
            raise ValueError(f"lot_size must be positive, got {self.lot_size}")


@dataclass(frozen=True)
class MarketBar:
    instrument: Instrument
    timestamp: datetime
    available_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    lineage: DataLineage
    price_basis: str = "RAW_UNADJUSTED"

    def __post_init__(self) -> None:
        require_tz_aware(self.timestamp, "timestamp")
        require_tz_aware(self.available_at, "available_at")
        for name, val in (
            ("open", self.open),
            ("high", self.high),
            ("low", self.low),
            ("close", self.close),
        ):
            require_decimal(val, name)
            if val <= Decimal("0"):
                raise ValueError(f"{name} must be > 0, got {val}")
        if self.low > self.high:
            raise ValueError(f"low ({self.low}) cannot exceed high ({self.high})")
        if self.volume < 0:
            raise ValueError(f"volume cannot be negative, got {self.volume}")


@dataclass(frozen=True)
class MarketCalendar:
    market: Market
    exchange_tz: str
    trading_dates: tuple[date, ...]

    def is_trading_day(self, day: date) -> bool:
        return day in self.trading_dates

    def next_trading_day(self, day: date) -> date | None:
        for d in self.trading_dates:
            if d > day:
                return d
        return None


@dataclass(frozen=True)
class CorporateAction:
    instrument: Instrument
    action_type: CorporateActionType
    ex_date: date
    available_at: datetime
    ratio_or_amount: Decimal
    lineage: DataLineage

    def __post_init__(self) -> None:
        require_tz_aware(self.available_at, "available_at")
        require_decimal(self.ratio_or_amount, "ratio_or_amount")


@dataclass(frozen=True)
class Signal:
    symbol: str
    market: Market
    side: Side
    decision_time: datetime
    effective_after: datetime
    strategy_version: str
    reason: str = ""

    def __post_init__(self) -> None:
        require_tz_aware(self.decision_time, "decision_time")
        require_tz_aware(self.effective_after, "effective_after")
        if self.effective_after < self.decision_time:
            raise ValueError("effective_after cannot precede decision_time")


@dataclass(frozen=True)
class TradeRecord:
    trade_id: str
    symbol: str
    market: Market
    currency: Currency
    side: Side
    signal_time: datetime
    fill_time: datetime
    quantity: int
    fill_price_raw: Decimal
    commission: Decimal
    slippage_cost: Decimal
    cash_after: Decimal

    def __post_init__(self) -> None:
        require_tz_aware(self.signal_time, "signal_time")
        require_tz_aware(self.fill_time, "fill_time")
        if self.fill_time <= self.signal_time:
            raise ValueError("fill_time must be strictly after signal_time (no same-bar lookahead)")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        for name, val in (
            ("fill_price_raw", self.fill_price_raw),
            ("commission", self.commission),
            ("slippage_cost", self.slippage_cost),
            ("cash_after", self.cash_after),
        ):
            require_decimal(val, name)


@dataclass(frozen=True)
class PortfolioState:
    as_of: datetime
    base_currency: Currency
    cash: Decimal
    positions: dict[str, int] = field(default_factory=dict)
    market_value: Decimal = Decimal("0.00")
    nav: Decimal = Decimal("0.00")

    def __post_init__(self) -> None:
        require_tz_aware(self.as_of, "as_of")
        require_decimal(self.cash, "cash")
        require_decimal(self.market_value, "market_value")
        require_decimal(self.nav, "nav")

    def accounting_identity_error(self) -> Decimal:
        return abs((self.cash + self.market_value) - self.nav)


@dataclass(frozen=True)
class RiskDecision:
    action: RiskAction
    decided_at: datetime
    policy_version: str
    reason: str

    def __post_init__(self) -> None:
        require_tz_aware(self.decided_at, "decided_at")


@dataclass(frozen=True)
class BacktestResult:
    run_id: str
    strategy_version: str
    execution_policy: str
    initial_cash: Decimal
    final_cash: Decimal
    final_nav: Decimal
    final_positions: dict[str, int]
    trades: tuple[TradeRecord, ...]
    daily_states: tuple[PortfolioState, ...]
    max_accounting_error: Decimal

    def __post_init__(self) -> None:
        require_decimal(self.initial_cash, "initial_cash")
        require_decimal(self.final_cash, "final_cash")
        require_decimal(self.final_nav, "final_nav")
        require_decimal(self.max_accounting_error, "max_accounting_error")
