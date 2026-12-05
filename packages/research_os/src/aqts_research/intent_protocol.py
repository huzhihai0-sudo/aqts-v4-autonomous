"""Isolated research-to-simulation intent protocol (zero trading/broker imports)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from aqts_core.types import Market, require_decimal, require_tz_aware

VALID_INTENT_SIDES: frozenset[str] = frozenset({"BUY", "SELL", "HOLD"})


@dataclass(frozen=True)
class ResearchIntent:
    """Immutable, validated research intent emitted by research_os."""

    intent_id: str
    research_id: str
    strategy_id: str
    strategy_version: str
    symbol: str
    market: Market
    side: str
    quantity: int
    limit_price: Decimal | None
    timestamp_utc: datetime
    data_version: str
    rationale: str
    runtime_mode: str = "OFFLINE_REPLAY"

    def __post_init__(self) -> None:
        for field_name, val in (
            ("intent_id", self.intent_id),
            ("research_id", self.research_id),
            ("strategy_id", self.strategy_id),
            ("strategy_version", self.strategy_version),
            ("symbol", self.symbol),
            ("data_version", self.data_version),
            ("rationale", self.rationale),
            ("runtime_mode", self.runtime_mode),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"{field_name} must be a non-empty string, got {val!r}")

        if not isinstance(self.market, Market):
            raise TypeError(f"market must be Market enum, got {type(self.market).__name__}")

        require_tz_aware(self.timestamp_utc, "timestamp_utc")

        if self.side not in VALID_INTENT_SIDES:
            raise ValueError(f"side must be one of {sorted(VALID_INTENT_SIDES)}, got {self.side!r}")

        if (
            isinstance(self.quantity, bool)
            or not isinstance(self.quantity, int)
            or self.quantity < 0
        ):
            raise ValueError(
                f"quantity must be a non-negative integer (not bool/float), got {self.quantity!r}"
            )

        if self.side == "HOLD" and self.quantity != 0:
            raise ValueError(f"HOLD intent must have quantity == 0, got {self.quantity}")

        if self.side in ("BUY", "SELL") and self.quantity <= 0:
            raise ValueError(f"{self.side} intent must have quantity > 0, got {self.quantity}")

        if self.limit_price is not None:
            require_decimal(self.limit_price, "limit_price")
            if self.limit_price <= Decimal("0"):
                raise ValueError(f"limit_price must be > 0 when provided, got {self.limit_price}")
