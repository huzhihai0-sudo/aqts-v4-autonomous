"""Task 5 tests: broker reconciliation tolerances, 2-consecutive-mismatch KillSwitch, and full audit logging."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from aqts_risk.safety_foundation import SafetyGatekeeper
from aqts_trading.reconciler import BrokerReconciler, ReconciliationConfig


def test_reconciler_respects_tolerances_and_logs_both_sides(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db")
    rec = BrokerReconciler(
        gate,
        config=ReconciliationConfig(qty_tolerance_shares=0, cash_tolerance_abs=Decimal("10.00"), consecutive_mismatches_to_halt=2),
    )
    # Cash diff = $5.50 <= $10.00 tolerance -> MATCHED
    r = rec.reconcile_once(
        local_positions={"NVDA.US": 100},
        broker_positions={"NVDA.US": 100},
        local_cash={"USD": Decimal("50000.00")},
        broker_cash={"USD": Decimal("50005.50")},
    )
    assert r.matched is True
    assert r.consecutive_mismatches == 0
    assert r.kill_switch_triggered is False
    assert gate.get_status()["kill_switch_active"] is False

    # Audit log contains both sides' exact values
    events = gate.store.list_events(event_type="BROKER_RECONCILIATION")
    assert len(events) == 1
    p = events[0]["payload"]
    assert p["local_positions"] == {"NVDA.US": 100}
    assert p["broker_positions"] == {"NVDA.US": 100}
    assert p["local_cash"] == {"USD": "50000.00"}
    assert p["broker_cash"] == {"USD": "50005.50"}


def test_single_mismatch_does_not_halt_and_recovery_resets_counter(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db")
    rec = BrokerReconciler(gate, config=ReconciliationConfig(consecutive_mismatches_to_halt=2))

    # 1st mismatch (e.g. transient fill delay) -> NO KillSwitch
    r1 = rec.reconcile_once(
        local_positions={"NVDA.US": 100},
        broker_positions={"NVDA.US": 90},
        local_cash={"USD": Decimal("50000.00")},
        broker_cash={"USD": Decimal("50000.00")},
    )
    assert r1.matched is False
    assert r1.consecutive_mismatches == 1
    assert r1.kill_switch_triggered is False
    assert gate.get_status()["kill_switch_active"] is False

    # Next check matches -> counter resets to 0
    r2 = rec.reconcile_once(
        local_positions={"NVDA.US": 90},
        broker_positions={"NVDA.US": 90},
        local_cash={"USD": Decimal("50000.00")},
        broker_cash={"USD": Decimal("50000.00")},
    )
    assert r2.matched is True
    assert r2.consecutive_mismatches == 0
    assert gate.get_status()["kill_switch_active"] is False


def test_two_consecutive_mismatches_trigger_kill_switch_and_cancel_open_orders(tmp_path: Path) -> None:
    cancelled: list[str] = []
    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        list_open_orders=lambda: ["OPEN-1"],
        cancel_order=lambda oid: cancelled.append(oid),
    )
    rec = BrokerReconciler(
        gate,
        config=ReconciliationConfig(qty_tolerance_shares=0, cash_tolerance_abs=Decimal("10.00"), consecutive_mismatches_to_halt=2),
    )
    r1 = rec.reconcile_once(
        local_positions={"AAPL.US": 50},
        broker_positions={"AAPL.US": 50},
        local_cash={"USD": Decimal("50000.00")},
        broker_cash={"USD": Decimal("49000.00")},  # $1000 diff > $10 tolerance
    )
    assert r1.kill_switch_triggered is False
    assert r1.consecutive_mismatches == 1

    r2 = rec.reconcile_once(
        local_positions={"AAPL.US": 50},
        broker_positions={"AAPL.US": 50},
        local_cash={"USD": Decimal("50000.00")},
        broker_cash={"USD": Decimal("49000.00")},
    )
    assert r2.kill_switch_triggered is True
    assert r2.consecutive_mismatches == 2
    assert gate.get_status()["kill_switch_active"] is True
    assert cancelled == ["OPEN-1"]
