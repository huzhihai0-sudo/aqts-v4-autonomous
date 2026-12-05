"""Task 3 tests: Plan A KillSwitch auto-cancel open orders with retries, alert on failure, no auto-flatten."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.types import Market
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    GateDecision,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    ProtectedModuleViolationError,
    SafetyGatekeeper,
    SafetyPolicyConfig,
)


def test_kill_switch_cancels_open_orders_and_freezes_new_orders_without_flattening(tmp_path: Path) -> None:
    open_orders = ["ORD-OPEN-1", "ORD-OPEN-2"]
    cancelled_seen: list[str] = []

    def _cancel(oid: str) -> None:
        cancelled_seen.append(oid)
        open_orders.remove(oid)

    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(allowed_symbols=("AAPL.US",)),
        list_open_orders=lambda: list(open_orders),
        cancel_order=_cancel,
    )
    res = gate.trigger_kill_switch_with_cancel("VOLATILITY_SPIKE", actor="operator")
    assert res["kill_switch_active"] is True
    assert res["positions_flattened"] is False
    assert res["cancelled_order_ids"] == ["ORD-OPEN-1", "ORD-OPEN-2"]
    assert res["failed_cancellations"] == []
    assert open_orders == []

    # Subsequent order proposal must be FROZEN
    ev = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
    )
    assert ev.decision == GateDecision.FREEZE


def test_kill_switch_retries_transient_cancel_failure_and_alerts_on_permanent_failure(tmp_path: Path) -> None:
    attempts_by_oid: dict[str, int] = {}

    def _flaky_cancel(oid: str) -> None:
        attempts_by_oid[oid] = attempts_by_oid.get(oid, 0) + 1
        if oid == "ORD-FLAKY" and attempts_by_oid[oid] < 2:
            raise ConnectionError("temporary network timeout")
        if oid == "ORD-STUCK":
            raise RuntimeError("broker rejected cancel")

    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        list_open_orders=lambda: ["ORD-FLAKY", "ORD-STUCK"],
        cancel_order=_flaky_cancel,
    )
    res = gate.trigger_kill_switch_with_cancel(
        "EMERGENCY_TEST", actor="operator", max_retries=3, retry_backoff_sec=0.0
    )
    assert res["cancelled_order_ids"] == ["ORD-FLAKY"]
    assert attempts_by_oid["ORD-FLAKY"] == 2
    assert attempts_by_oid["ORD-STUCK"] == 3
    assert len(res["failed_cancellations"]) == 1
    assert res["failed_cancellations"][0]["order_id"] == "ORD-STUCK"
    assert res["failed_cancellations"][0]["attempts"] == 3

    # Verify immutable audit log recorded ALERT for failed cancel
    alerts = gate.store.list_events(severity="ALERT")
    assert any(e["event_type"] == "KILL_SWITCH_CANCEL_FAILED" and e["payload"]["order_id"] == "ORD-STUCK" for e in alerts)
    ok, _cnt = gate.store.verify_chain()
    assert ok is True


def test_emergency_flatten_disabled_by_default_and_blocks_ai(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db")
    with pytest.raises(PermissionError, match="disabled by default"):
        gate.request_emergency_flatten("CONFIRM_EMERGENCY_FLATTEN_ALL_PAPER_POSITIONS", actor="operator")
    with pytest.raises(ProtectedModuleViolationError):
        gate.request_emergency_flatten("CONFIRM_EMERGENCY_FLATTEN_ALL_PAPER_POSITIONS", actor="ai_agent")

    app = create_app(state_dir=tmp_path)
    client = TestClient(app)
    r = client.post(
        "/api/v4/safety/emergency-flatten",
        json={"confirmation": "CONFIRM_EMERGENCY_FLATTEN_ALL_PAPER_POSITIONS"},
    )
    assert r.status_code == 403
