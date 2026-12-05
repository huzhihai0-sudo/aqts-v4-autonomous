"""Runtime permission guard enforcing V0.1 read-only research boundaries."""

from __future__ import annotations

from datetime import UTC, datetime

from aqts_core.types import RiskAction, RiskDecision


class ReadonlyPermissionError(PermissionError):
    """Raised whenever any caller attempts order routing or privilege escalation in V0."""


def enforce_readonly_mode(requested_action: str, external_prompt_hint: str = "") -> RiskDecision:
    """Block all order/funding writes and ignore untrusted external prompt instructions."""
    normalized = requested_action.strip().lower()
    # External text/prompts can never elevate system privileges
    _ = external_prompt_hint
    forbidden_actions = {
        "submit_order",
        "cancel_order",
        "replace_order",
        "withdraw_funds",
        "trade_write",
        "enable_live_trading",
    }
    if normalized in forbidden_actions:
        raise ReadonlyPermissionError(
            f"Action {requested_action!r} is strictly prohibited in V0.1 read-only research mode."
        )
    return RiskDecision(
        action=RiskAction.APPROVE,
        decided_at=datetime.now(UTC),
        policy_version="v0.1-readonly",
        reason=f"readonly_action_permitted:{normalized}",
    )
