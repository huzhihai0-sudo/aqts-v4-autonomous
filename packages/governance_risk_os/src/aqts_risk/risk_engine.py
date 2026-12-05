"""Independent hard risk engine with persistent KillSwitch (non-bypassable by AI/strategies)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from aqts_core.types import Market, RiskAction, RiskDecision, Side, require_tz_aware


def _is_finite_decimal(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite()


@dataclass(frozen=True)
class HardRiskLimits:
    """Immutable hard risk caps; AI and strategy modules cannot mutate these."""

    max_single_order_notional_pct: Decimal = Decimal("0.25")
    max_single_symbol_weight: Decimal = Decimal("0.35")
    max_total_exposure_weight: Decimal = Decimal("0.95")
    max_drawdown_pct: Decimal = Decimal("0.15")
    max_daily_loss_pct: Decimal = Decimal("0.05")
    max_price_deviation_pct: Decimal = Decimal("0.10")
    max_quote_age_seconds: int = 300


@dataclass(frozen=True)
class OrderRiskContext:
    symbol: str
    market: Market
    side: Side
    quantity: int
    order_price: Decimal
    reference_price: Decimal
    quote_timestamp_utc: datetime
    now_utc: datetime
    account_nav: Decimal
    current_symbol_mv: Decimal
    current_total_mv: Decimal
    current_drawdown_pct: Decimal
    current_daily_loss_pct: Decimal
    strategy_id: str
    available_cash: Decimal | None = None
    estimated_order_total: Decimal | None = None
    available_position_qty: int | None = None


@dataclass
class IndependentRiskEngine:
    """Auditable pre-trade risk engine with KillSwitch and market/strategy halts."""

    limits: HardRiskLimits = field(default_factory=HardRiskLimits)
    kill_switch_active: bool = False
    kill_switch_reason: str = ""
    halted_markets: set[Market] = field(default_factory=set)
    halted_strategies: set[str] = field(default_factory=set)

    def trigger_kill_switch(self, reason: str) -> None:
        self.kill_switch_active = True
        self.kill_switch_reason = reason

    def reset_kill_switch_manual(self, operator_confirmation: str) -> None:
        if operator_confirmation != "CONFIRM_MANUAL_RESUME":
            raise PermissionError("Manual operator confirmation token required to resume.")
        self.kill_switch_active = False
        self.kill_switch_reason = ""

    def evaluate_order(self, ctx: OrderRiskContext) -> RiskDecision:
        require_tz_aware(ctx.now_utc, "now_utc")
        now = ctx.now_utc
        if self.kill_switch_active:
            return RiskDecision(
                RiskAction.FREEZE,
                now,
                "risk-v1.0",
                f"KILL_SWITCH_ACTIVE:{self.kill_switch_reason}",
            )
        if ctx.market in self.halted_markets:
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", f"MARKET_HALTED:{ctx.market}")
        if ctx.strategy_id in self.halted_strategies:
            return RiskDecision(
                RiskAction.REJECT, now, "risk-v1.0", f"STRATEGY_HALTED:{ctx.strategy_id}"
            )
        if (
            not isinstance(ctx.quantity, int)
            or isinstance(ctx.quantity, bool)
            or ctx.quantity <= 0
            or ctx.side not in (Side.BUY, Side.SELL)
        ):
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_ORDER")
        if ctx.quote_timestamp_utc.tzinfo is None or ctx.quote_timestamp_utc.utcoffset() is None:
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_QUOTE_TIMESTAMP")
        if ctx.quote_timestamp_utc > ctx.now_utc:
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "FUTURE_QUOTE_TIMESTAMP")
        if ctx.now_utc - ctx.quote_timestamp_utc > timedelta(
            seconds=self.limits.max_quote_age_seconds
        ):
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "STALE_MARKET_DATA")
        if (
            not _is_finite_decimal(ctx.reference_price)
            or not _is_finite_decimal(ctx.order_price)
            or ctx.reference_price <= Decimal("0")
            or ctx.order_price <= Decimal("0")
        ):
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_PRICE")
        if (
            not _is_finite_decimal(ctx.account_nav)
            or not _is_finite_decimal(ctx.current_symbol_mv)
            or not _is_finite_decimal(ctx.current_total_mv)
            or not _is_finite_decimal(ctx.current_drawdown_pct)
            or not _is_finite_decimal(ctx.current_daily_loss_pct)
            or ctx.current_symbol_mv < Decimal("0")
            or ctx.current_total_mv < Decimal("0")
            or ctx.current_drawdown_pct < Decimal("0")
            or ctx.current_daily_loss_pct < Decimal("0")
        ):
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_RISK_METRICS")
        dev = abs(ctx.order_price - ctx.reference_price) / ctx.reference_price
        if dev > self.limits.max_price_deviation_pct:
            return RiskDecision(
                RiskAction.REJECT, now, "risk-v1.0", f"ABNORMAL_PRICE_DEVIATION:{dev:.4f}"
            )
        if ctx.current_drawdown_pct >= self.limits.max_drawdown_pct:
            self.trigger_kill_switch("MAX_DRAWDOWN_BREACHED")
            return RiskDecision(RiskAction.FREEZE, now, "risk-v1.0", "MAX_DRAWDOWN_BREACHED")
        if ctx.current_daily_loss_pct >= self.limits.max_daily_loss_pct:
            return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "DAILY_LOSS_LIMIT_BREACHED")

        if ctx.side == Side.BUY:
            if ctx.account_nav <= Decimal("0"):
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INSUFFICIENT_NAV")
            order_val = Decimal(ctx.quantity) * ctx.order_price
            if order_val / ctx.account_nav > self.limits.max_single_order_notional_pct:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "SINGLE_ORDER_LIMIT")
            if (
                ctx.current_symbol_mv + order_val
            ) / ctx.account_nav > self.limits.max_single_symbol_weight:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "SINGLE_SYMBOL_CAP")
            if (
                ctx.current_total_mv + order_val
            ) / ctx.account_nav > self.limits.max_total_exposure_weight:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "TOTAL_EXPOSURE_CAP")
            if ctx.available_cash is not None:
                if not _is_finite_decimal(ctx.available_cash) or ctx.available_cash < Decimal("0"):
                    return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_RISK_METRICS")
                needed = (
                    ctx.estimated_order_total
                    if ctx.estimated_order_total is not None
                    else order_val
                )
                if not _is_finite_decimal(needed) or needed < Decimal("0"):
                    return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_RISK_METRICS")
                if ctx.available_cash < needed:
                    return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INSUFFICIENT_CASH")
        elif ctx.side == Side.SELL and ctx.available_position_qty is not None:
            if (
                isinstance(ctx.available_position_qty, bool)
                or not isinstance(ctx.available_position_qty, int)
                or ctx.available_position_qty < 0
            ):
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_RISK_METRICS")
            if ctx.available_position_qty < ctx.quantity:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INSUFFICIENT_POSITION")

        return RiskDecision(
            RiskAction.APPROVE,
            datetime.now(UTC),
            "risk-v1.0",
            "APPROVED_LOCAL_SIMULATION_ONLY",
        )
