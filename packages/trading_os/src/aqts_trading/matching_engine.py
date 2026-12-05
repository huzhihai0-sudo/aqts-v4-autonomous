"""Deterministic local simulation matching engine with HK lot rounding & itemized fees."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from aqts_core.types import Currency, Market, Side

if TYPE_CHECKING:
    from aqts_backtest.cost_model import CostBreakdown, VersionedCostModel

HK_DEFAULT_LOT_SIZE = 100
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")


def _is_positive_finite_decimal(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > Decimal("0")


class OrderType(StrEnum):
    """Supported local simulation order types."""

    MARKET = "MARKET"
    LIMIT = "LIMIT"


@dataclass(frozen=True)
class QuoteTick:
    """Normalized market quote input for deterministic local matching."""

    symbol: str
    market: Market
    currency: Currency
    bid: Decimal | None = None
    ask: Decimal | None = None
    last_price: Decimal | None = None
    available_volume: int | None = None
    quote_ts_utc: datetime | None = None
    price_source: str = "LOCAL_QUOTE"
    lot_size: int | None = None
    stamp_exempt: bool = False


@dataclass(frozen=True)
class MatchResult:
    """Deterministic match outcome with itemized VersionedCostModel fees."""

    matched: bool
    fill_qty: int
    remaining_qty: int
    raw_fill_price: Decimal
    effective_fill_price: Decimal
    commission: Decimal
    fixed_fee: Decimal
    exchange_fee: Decimal
    settlement_fee: Decimal
    regulatory_fee: Decimal
    stamp_duty: Decimal
    fx_conversion_fee: Decimal
    slippage: Decimal
    total_explicit_fee: Decimal
    total_all_in_cost: Decimal
    price_source: str
    reason: str


def _zero_unmatched(remaining_qty: int, price_source: str, reason: str) -> MatchResult:
    zero2 = Decimal("0.00")
    zero4 = Decimal("0.0000")
    return MatchResult(
        matched=False,
        fill_qty=0,
        remaining_qty=remaining_qty,
        raw_fill_price=zero4,
        effective_fill_price=zero4,
        commission=zero2,
        fixed_fee=zero2,
        exchange_fee=zero2,
        settlement_fee=zero2,
        regulatory_fee=zero2,
        stamp_duty=zero2,
        fx_conversion_fee=zero2,
        slippage=zero2,
        total_explicit_fee=zero2,
        total_all_in_cost=zero2,
        price_source=price_source,
        reason=reason,
    )


class DeterministicMatchingEngine:
    """Deterministic MARKET/LIMIT matching with HK lot rounding and CostMode.BASE fees."""

    def __init__(self, cost_model: VersionedCostModel | None = None) -> None:
        self._cost_model: VersionedCostModel | None = cost_model

    def _get_cost_model(self) -> VersionedCostModel:
        if self._cost_model is None:
            try:
                from aqts_backtest.cost_model import CostMode, VersionedCostModel
            except ModuleNotFoundError:
                bt_src = str(Path(__file__).resolve().parents[3] / "backtest_engine" / "src")
                if bt_src not in sys.path:
                    sys.path.insert(0, bt_src)
                from aqts_backtest.cost_model import CostMode, VersionedCostModel
            self._cost_model = VersionedCostModel(CostMode.BASE)
        return self._cost_model

    @property
    def cost_model(self) -> VersionedCostModel:
        return self._get_cost_model()

    @staticmethod
    def lot_size_for(market: Market, lot_size: int | None = None) -> int:
        if lot_size is not None and not isinstance(lot_size, bool) and lot_size > 0:
            return lot_size
        return HK_DEFAULT_LOT_SIZE if market == Market.HK else 1

    @classmethod
    def round_fill_qty(
        cls,
        market: Market,
        desired_qty: int,
        available_volume: int | None,
        lot_size: int | None = None,
    ) -> int:
        if desired_qty <= 0:
            return 0
        cap = desired_qty
        if available_volume is not None:
            if available_volume <= 0:
                return 0
            cap = min(desired_qty, available_volume)
        lot = cls.lot_size_for(market, lot_size)
        return (cap // lot) * lot

    @staticmethod
    def resolve_reference_price(side: Side, quote: QuoteTick) -> tuple[Decimal | None, str]:
        """Select bid/ask/last reference price according to order side."""
        if side == Side.BUY:
            candidates = (quote.ask, quote.last_price, quote.bid)
        elif side == Side.SELL:
            candidates = (quote.bid, quote.last_price, quote.ask)
        else:
            return None, quote.price_source
        for px in candidates:
            if _is_positive_finite_decimal(px):
                return px, quote.price_source
        return None, quote.price_source

    @staticmethod
    def can_match_limit(side: Side, limit_price: Decimal, ref_price: Decimal) -> bool:
        if side == Side.BUY:
            return ref_price <= limit_price
        if side == Side.SELL:
            return ref_price >= limit_price
        return False

    def estimate_order_fees(
        self,
        *,
        market: Market,
        side: Side,
        price: Decimal,
        quantity: int,
        trade_date: date | None = None,
        stamp_exempt: bool = False,
    ) -> CostBreakdown:
        """Estimate itemized explicit fees and slippage via VersionedCostModel."""
        td = trade_date or datetime.now(UTC).date()
        return self._get_cost_model().calculate(
            market=market,
            side=side,
            raw_price=price,
            quantity=quantity,
            trade_date=td,
            stamp_exempt=stamp_exempt,
        )

    def match_order(
        self,
        *,
        symbol: str,
        market: Market,
        side: Side,
        order_type: OrderType,
        remaining_qty: int,
        limit_or_ref_price: Decimal,
        quote: QuoteTick,
        trade_date: date | None = None,
    ) -> MatchResult:
        """Attempt deterministic fill of a MARKET or LIMIT order against a market quote."""
        if side not in (Side.BUY, Side.SELL) or remaining_qty <= 0:
            return _zero_unmatched(max(0, remaining_qty), quote.price_source, "INVALID_ORDER")
        if not _is_positive_finite_decimal(limit_or_ref_price):
            return _zero_unmatched(remaining_qty, quote.price_source, "INVALID_PRICE")
        if quote.symbol and quote.symbol != symbol:
            return _zero_unmatched(remaining_qty, quote.price_source, "SYMBOL_MISMATCH")

        ref_px, src = self.resolve_reference_price(side, quote)
        if ref_px is None:
            return _zero_unmatched(remaining_qty, src, "NO_REFERENCE_PRICE")

        if order_type == OrderType.LIMIT and not self.can_match_limit(
            side, limit_or_ref_price, ref_px
        ):
            return _zero_unmatched(remaining_qty, src, "LIMIT_NOT_CROSSED")

        fill_qty = self.round_fill_qty(
            market=market,
            desired_qty=remaining_qty,
            available_volume=quote.available_volume,
            lot_size=quote.lot_size,
        )
        if fill_qty <= 0:
            return _zero_unmatched(remaining_qty, src, "INSUFFICIENT_VOLUME_OR_LOT")

        td = trade_date or (
            quote.quote_ts_utc.astimezone(UTC).date()
            if quote.quote_ts_utc is not None and quote.quote_ts_utc.tzinfo is not None
            else datetime.now(UTC).date()
        )
        breakdown = self._get_cost_model().calculate(
            market=market,
            side=side,
            raw_price=ref_px,
            quantity=fill_qty,
            trade_date=td,
            stamp_exempt=quote.stamp_exempt,
        )

        if order_type == OrderType.LIMIT:
            q_limit = limit_or_ref_price.quantize(_Q4, rounding=ROUND_HALF_UP)
            if side == Side.BUY:
                exec_px = min(q_limit, breakdown.effective_fill_price)
            else:
                exec_px = max(q_limit, breakdown.effective_fill_price)
            slippage = (Decimal(fill_qty) * abs(exec_px - ref_px)).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
        else:
            exec_px = breakdown.effective_fill_price
            slippage = breakdown.slippage_and_spread_cost

        total_explicit = breakdown.total_explicit_fees
        total_all_in = (total_explicit + slippage).quantize(_Q2, rounding=ROUND_HALF_UP)

        return MatchResult(
            matched=True,
            fill_qty=fill_qty,
            remaining_qty=remaining_qty - fill_qty,
            raw_fill_price=ref_px.quantize(_Q4, rounding=ROUND_HALF_UP),
            effective_fill_price=exec_px,
            commission=breakdown.commission,
            fixed_fee=breakdown.fixed_fee,
            exchange_fee=breakdown.exchange_fee,
            settlement_fee=breakdown.settlement_fee,
            regulatory_fee=breakdown.regulatory_fee,
            stamp_duty=breakdown.stamp_duty,
            fx_conversion_fee=breakdown.fx_conversion_fee,
            slippage=slippage,
            total_explicit_fee=total_explicit,
            total_all_in_cost=total_all_in,
            price_source=src,
            reason="MATCHED",
        )
