"""Task 2 tests: persistent order idempotency (client_order_id) and per-minute rate limiting."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.types import Market
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    GateDecision,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    SafetyGatekeeper,
    SafetyPolicyConfig,
)


def _snap() -> AccountRiskSnapshot:
    return AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000"))


def test_duplicate_client_order_id_rejected_across_restart(tmp_path: Path) -> None:
    db = tmp_path / "safety.db"
    policy = SafetyPolicyConfig(allowed_symbols=("AAPL.US",), max_orders_per_minute=10)
    g1 = SafetyGatekeeper(db, initial_policy=policy)
    acct = PaperAccountIdentity()

    p1 = OrderProposal(
        "AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100"), client_order_id="ORD-IDEM-001"
    )
    r1 = g1.evaluate_proposal(p1, _snap(), acct, now_epoch=1000.0)
    assert r1.decision == GateDecision.DRY_RUN_RECORDED
    assert r1.approved_quantity == 10

    # Immediate duplicate in same process -> REJECT
    r2 = g1.evaluate_proposal(p1, _snap(), acct, now_epoch=1001.0)
    assert r2.decision == GateDecision.REJECT
    assert r2.approved_quantity == 0
    assert any("DUPLICATE_CLIENT_ORDER_ID:ORD-IDEM-001" in x for x in r2.reasons)

    # Restart simulation (re-instantiate SafetyGatekeeper on same SQLite DB) -> still REJECT
    g2 = SafetyGatekeeper(db)
    r3 = g2.evaluate_proposal(p1, _snap(), acct, now_epoch=1002.0)
    assert r3.decision == GateDecision.REJECT
    assert any("DUPLICATE_CLIENT_ORDER_ID:ORD-IDEM-001" in x for x in r3.reasons)

    # New client_order_id succeeds
    p_new = OrderProposal(
        "AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100"), client_order_id="ORD-IDEM-002"
    )
    r4 = g2.evaluate_proposal(p_new, _snap(), acct, now_epoch=1003.0)
    assert r4.decision == GateDecision.DRY_RUN_RECORDED


def test_per_minute_rate_limit_blocks_burst_and_recovers_after_window(tmp_path: Path) -> None:
    db = tmp_path / "safety.db"
    policy = SafetyPolicyConfig(allowed_symbols=("AAPL.US",), max_orders_per_minute=3)
    gate = SafetyGatekeeper(db, initial_policy=policy)
    acct = PaperAccountIdentity()

    for i in range(3):
        r = gate.evaluate_proposal(
            OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 5, Decimal("100"), client_order_id=f"RL-{i}"),
            _snap(),
            acct,
            now_epoch=2000.0 + i,
        )
        assert r.decision == GateDecision.DRY_RUN_RECORDED

    # 4th order within 60s -> REJECT + ALERT
    r_block = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 5, Decimal("100"), client_order_id="RL-3"),
        _snap(),
        acct,
        now_epoch=2010.0,
    )
    assert r_block.decision == GateDecision.REJECT
    assert r_block.alert_triggered is True
    assert any("ORDER_RATE_LIMIT_EXCEEDED:3/3_per_min" in x for x in r_block.reasons)

    # After 60s sliding window expires -> allowed again
    r_after = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 5, Decimal("100"), client_order_id="RL-4"),
        _snap(),
        acct,
        now_epoch=2065.0,
    )
    assert r_after.decision == GateDecision.DRY_RUN_RECORDED


def test_api_idempotency_and_rate_limit_end_to_end(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)

    client.put("/api/v4/safety/policy", json={"max_orders_per_minute": 2})

    r1 = client.post(
        "/api/v4/safety/evaluate-proposal",
        json={"symbol": "AAPL.US", "action": "BUY", "quantity": 5, "order_price": "100", "client_order_id": "API-001"},
    )
    assert r1.status_code == 200
    assert r1.json()["decision"] == "DRY_RUN_RECORDED"

    # Same client_order_id -> REJECT
    r_dup = client.post(
        "/api/v4/safety/evaluate-proposal",
        json={"symbol": "AAPL.US", "action": "BUY", "quantity": 5, "order_price": "100", "client_order_id": "API-001"},
    )
    assert r_dup.json()["decision"] == "REJECT"
    assert any("DUPLICATE_CLIENT_ORDER_ID" in x for x in r_dup.json()["reasons"])

    # Second distinct order -> OK
    r2 = client.post(
        "/api/v4/safety/evaluate-proposal",
        json={"symbol": "AAPL.US", "action": "BUY", "quantity": 5, "order_price": "100", "client_order_id": "API-002"},
    )
    assert r2.json()["decision"] == "DRY_RUN_RECORDED"

    # Third distinct order within same minute -> RATE LIMITED
    r3 = client.post(
        "/api/v4/safety/evaluate-proposal",
        json={"symbol": "AAPL.US", "action": "BUY", "quantity": 5, "order_price": "100", "client_order_id": "API-003"},
    )
    assert r3.json()["decision"] == "REJECT"
    assert r3.json()["alert_triggered"] is True
    assert any("ORDER_RATE_LIMIT_EXCEEDED" in x for x in r3.json()["reasons"])


def test_missing_or_blank_client_order_id_auto_generated_and_blocks_duplicate(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(allowed_symbols=("AAPL.US",), max_orders_per_minute=10),
    )
    acct = PaperAccountIdentity()
    # First unnamed proposal -> system generates & persists AUTO:<hash> key
    r1 = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 5, Decimal("100"), client_order_id=None),
        _snap(),
        acct,
        now_epoch=3000.0,
    )
    assert r1.decision == GateDecision.DRY_RUN_RECORDED
    events = gate.store.list_events(limit=1)
    gen_id = events[0]["payload"]["client_order_id"]
    assert isinstance(gen_id, str) and gen_id.startswith("AUTO:")

    # Second identical proposal with blank/whitespace client_order_id -> same AUTO key -> REJECTED!
    for bad_id in (None, "", "   "):
        r_dup = gate.evaluate_proposal(
            OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 5, Decimal("100"), client_order_id=bad_id),
            _snap(),
            acct,
            now_epoch=3001.0,
        )
        assert r_dup.decision == GateDecision.REJECT
        assert r_dup.approved_quantity == 0
        assert any(f"DUPLICATE_CLIENT_ORDER_ID:{gen_id}" in x for x in r_dup.reasons)


def test_auto_idempotency_allows_same_order_on_different_dates(tmp_path: Path) -> None:
    """Same (strategy, symbol, action, qty, price) on a different date produces a distinct AUTO:<hash> and succeeds."""
    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(allowed_symbols=("AAPL.US",), max_orders_per_minute=10),
    )
    acct = PaperAccountIdentity()
    prop = OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 5, Decimal("100"), client_order_id=None)

    snap_day1 = AccountRiskSnapshot(
        account_nav=Decimal("100000"), available_cash=Decimal("50000"), as_of_date=date(2026, 4, 15)
    )
    snap_day2 = AccountRiskSnapshot(
        account_nav=Decimal("100000"), available_cash=Decimal("50000"), as_of_date=date(2026, 4, 16)
    )

    r1 = gate.evaluate_proposal(prop, snap_day1, acct, now_epoch=4000.0)
    assert r1.decision == GateDecision.DRY_RUN_RECORDED
    r2 = gate.evaluate_proposal(prop, snap_day2, acct, now_epoch=4005.0)
    assert r2.decision == GateDecision.DRY_RUN_RECORDED
    assert r2.approved_quantity == 5
