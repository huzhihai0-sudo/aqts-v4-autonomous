"""Task 7: Risk-based position sizing (default 1% NAV per trade, per-strategy overrideable)
and configurable stop-loss evaluation with explicit gap/halt execution limitation handling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class StrategyRiskOverride:
    risk_per_trade_pct: Decimal | None = None
    stop_loss_pct: Decimal | None = None


@dataclass(frozen=True)
class RiskSizingConfig:
    default_risk_per_trade_pct: Decimal = Decimal("0.01")  # Default: 1% NAV max risk per trade
    default_stop_loss_pct: Decimal = Decimal("0.05")  # Configurable; never hardcoded in callers
    max_single_symbol_weight: Decimal = Decimal("0.25")
    strategy_overrides: dict[str, StrategyRiskOverride] = field(default_factory=dict)

    def resolve_for_strategy(self, strategy_id: str) -> tuple[Decimal, Decimal]:
        ov = self.strategy_overrides.get(strategy_id)
        risk_pct = (
            ov.risk_per_trade_pct
            if (ov is not None and ov.risk_per_trade_pct is not None)
            else self.default_risk_per_trade_pct
        )
        sl_pct = (
            ov.stop_loss_pct
            if (ov is not None and ov.stop_loss_pct is not None)
            else self.default_stop_loss_pct
        )
        if not (Decimal("0") < risk_pct <= Decimal("0.10")):
            raise ValueError(f"risk_per_trade_pct must be in (0, 0.10], got {risk_pct}")
        if not (Decimal("0") < sl_pct < Decimal("1")):
            raise ValueError(f"stop_loss_pct must be in (0, 1), got {sl_pct}")
        return risk_pct, sl_pct


@dataclass(frozen=True)
class RiskSizingResult:
    quantity: int
    entry_price: Decimal
    stop_price: Decimal
    risk_budget: Decimal
    actual_worst_case_loss: Decimal
    actual_risk_pct: Decimal
    capped_by_symbol_weight: bool
    reason: str


@dataclass(frozen=True)
class StopLossEvaluation:
    triggered: bool
    executable: bool
    status: str  # NOT_TRIGGERED | EXECUTABLE_AT_STOP | GAP_SLIPPAGE_BELOW_STOP | DEFERRED_HALTED
    stop_price: Decimal
    expected_exit_price: Decimal | None
    gap_slippage_occurred: bool
    limitation_note: str


def compute_risk_sized_quantity(
    *,
    account_nav: Decimal,
    entry_price: Decimal,
    strategy_id: str,
    config: RiskSizingConfig,
    lot_size: int = 1,
    explicit_stop_price: Decimal | None = None,
) -> RiskSizingResult:
    """Size position so worst-case loss at stop_price <= account_nav * risk_per_trade_pct."""
    if account_nav <= Decimal("0") or entry_price <= Decimal("0") or lot_size <= 0:
        raise ValueError("account_nav, entry_price, and lot_size must be positive")

    risk_pct, sl_pct = config.resolve_for_strategy(strategy_id)
    stop_price = (
        explicit_stop_price
        if explicit_stop_price is not None
        else (entry_price * (Decimal("1") - sl_pct)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    )
    risk_per_share = abs(entry_price - stop_price)
    if risk_per_share <= Decimal("0"):
        raise ValueError("stop_price must differ from entry_price")

    risk_budget = (account_nav * risk_pct).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    raw_by_risk = int((risk_budget / risk_per_share).to_integral_value(rounding=ROUND_DOWN))
    max_by_weight = int(
        ((account_nav * config.max_single_symbol_weight) / entry_price).to_integral_value(
            rounding=ROUND_DOWN
        )
    )
    capped = raw_by_risk > max_by_weight
    chosen = min(raw_by_risk, max_by_weight)
    qty = (chosen // lot_size) * lot_size

    actual_loss = (Decimal(qty) * risk_per_share).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    actual_risk_pct = (actual_loss / account_nav).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    reason = (
        f"risk_budget={risk_budget}({risk_pct*100:.2f}% NAV), stop={stop_price}, "
        f"{'capped_by_25pct_symbol_limit' if capped else 'sized_by_risk'}"
        + (f", below_1_lot_{lot_size}" if qty == 0 else "")
    )
    return RiskSizingResult(
        quantity=qty,
        entry_price=entry_price,
        stop_price=stop_price,
        risk_budget=risk_budget,
        actual_worst_case_loss=actual_loss,
        actual_risk_pct=actual_risk_pct,
        capped_by_symbol_weight=capped,
        reason=reason,
    )


def evaluate_stop_loss_trigger(
    *,
    stop_price: Decimal,
    bar_open: Decimal,
    bar_low: Decimal,
    is_halted: bool = False,
    volume: int = 1000,
) -> StopLossEvaluation:
    """Evaluate stop-loss execution with explicit gap-down & trading-halt limitations."""
    if is_halted or volume <= 0:
        return StopLossEvaluation(
            triggered=True if bar_low <= stop_price else False,
            executable=False,
            status="DEFERRED_HALTED",
            stop_price=stop_price,
            expected_exit_price=None,
            gap_slippage_occurred=False,
            limitation_note=(
                "标的停牌或成交量为 0，止损单无法成交；系统仅能标记顺延至复牌后首个有效交易时段，"
                "停牌期间的跳空亏损不受止损价保护。"
            ),
        )
    if bar_open < stop_price:
        return StopLossEvaluation(
            triggered=True,
            executable=True,
            status="GAP_SLIPPAGE_BELOW_STOP",
            stop_price=stop_price,
            expected_exit_price=bar_open,
            gap_slippage_occurred=True,
            limitation_note=(
                f"开盘价 {bar_open} 直接跳空低于止损价 {stop_price}，无法按止损价成交，"
                "只能按开盘/恢复流动性后的更差价格离场，实际单笔亏损将大于预设的 1% 净值上限。"
            ),
        )
    if bar_low <= stop_price:
        return StopLossEvaluation(
            triggered=True,
            executable=True,
            status="EXECUTABLE_AT_STOP",
            stop_price=stop_price,
            expected_exit_price=stop_price,
            gap_slippage_occurred=False,
            limitation_note="",
        )
    return StopLossEvaluation(
        triggered=False,
        executable=False,
        status="NOT_TRIGGERED",
        stop_price=stop_price,
        expected_exit_price=None,
        gap_slippage_occurred=False,
        limitation_note="",
    )
