"""V0.1 non-executing router stub. No broker writes and no LLM imports allowed."""

from __future__ import annotations

from aqts_risk.guard import ReadonlyPermissionError


class DisabledExecutionRouter:
    """Explicitly refuses all order submission or cancellation in V0.1."""

    def submit_order(self, *args: object, **kwargs: object) -> None:
        raise ReadonlyPermissionError("Order submission is physically disabled in V0.1.")

    def cancel_order(self, *args: object, **kwargs: object) -> None:
        raise ReadonlyPermissionError("Order cancellation is physically disabled in V0.1.")
