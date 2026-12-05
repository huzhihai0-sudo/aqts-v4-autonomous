"""Negative & positive security tests verifying closure of all 3 order bypass paths (#4, #5, #6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_broker.contracts import (
    BrokerAuthorizationError,
    MockLongbridgePaperTransport,
    PaperAccountProof,
    PaperOrderRequest,
    PaperRunAuthorization,
)
from aqts_core.mode_manager import ModeIsolatedRuntimeManager
from aqts_core.runtime_mode import RuntimeMode
from aqts_core.types import Market, Side
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    SafetyGatekeeper,
    SafetyPolicyConfig,
)
from tests.unit.test_sidecar_paper_guard import _load_sidecar_module

_TEST_SIGNING_KEY = "test-only-hmac-signing-key-not-a-real-secret"


def _make_approved_token(
    gk: SafetyGatekeeper,
    *,
    symbol: str = "AAPL.US",
    side: ProposalAction = ProposalAction.BUY,
    qty: int = 1,
    price: Decimal = Decimal("50.00"),
    coid: str = "ORD-BYPASS-TEST-1",
    now_ep: float = 1_776_300_000.0,
    ttl_seconds: int = 60,
):
    prop = OrderProposal(
        symbol=symbol,
        market=Market.US,
        action=side,
        quantity=qty,
        order_price=price,
        client_order_id=coid,
    )
    res = gk.evaluate_proposal(
        prop,
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
        now_epoch=now_ep,
    )
    tok = gk.issue_approval_token(
        prop, res, ttl_seconds=ttl_seconds, signing_key=_TEST_SIGNING_KEY, now_epoch=now_ep
    )
    return tok


def test_bypass_4_legacy_paper_auto_write_routes_disabled_by_default(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)

    for path, body in (
        ("/api/paper-auto/config", {"strategy_id": "sma_crossover"}),
        ("/api/paper-auto/sync-holdings", {}),
        ("/api/paper-auto/arm", {"confirm_paper_only": True}),
        ("/api/paper-auto/tick", {"dry_run": False}),
    ):
        resp = client.post(path, json=body)
        assert resp.status_code == 403, f"Expected 403 on {path}, got {resp.status_code}"
        assert "已禁用" in resp.json()["detail"]

    # Read-only status & emergency disarm remain accessible
    assert client.get("/api/paper-auto/status").status_code == 200
    assert client.post("/api/paper-auto/disarm", json={"reason": "check"}).status_code == 200


def test_bypass_4_enabling_legacy_paper_auto_logs_audit_and_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AQTS_ENABLE_LEGACY_PAPER_AUTO", "1")
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)
    audit = client.get("/api/v4/safety/audit?severity=ALERT").json()
    ev_types = [e["event_type"] for e in audit["events"]]
    assert "LEGACY_PAPER_AUTO_ENABLED" in ev_types


def test_bypass_5_submit_broker_paper_order_blocks_missing_expired_replayed_and_tampered_tokens(
    tmp_path: Path,
) -> None:
    mgr = ModeIsolatedRuntimeManager(tmp_path / "modes", initial_mode=RuntimeMode.BROKER_PAPER)
    gk = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US", "MSFT.US")),
        env_trading_mode="paper",
    )
    now = datetime(2026, 4, 15, 15, 0, tzinfo=UTC)
    now_ep = now.timestamp()
    proof = PaperAccountProof(
        provider="LONGBRIDGE",
        masked_account_id="lb_papertrading_****6299",
        region="HK",
        paper_header_enforced=True,
        server_verified_paper_token=True,
        verified_at_utc=now - timedelta(seconds=10),
        proof_source="broker_paper_account_api",
    )
    auth = PaperRunAuthorization(
        approved=True,
        allowed_symbols=("AAPL.US", "MSFT.US"),
        valid_from_utc=now - timedelta(minutes=5),
        valid_until_utc=now + timedelta(minutes=10),
        max_order_notional=Decimal("500.00"),
        max_cumulative_notional=Decimal("1000.00"),
        max_quantity=5,
        max_attempts=5,
        max_open_orders=5,
        max_daily_loss_pct=Decimal("0.05"),
        max_drawdown_pct=Decimal("0.10"),
        max_requests_per_minute=10,
    )
    transport = MockLongbridgePaperTransport(account_proof=proof)
    base_req = PaperOrderRequest(
        intent_id="B5-001",
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        order_type="LIMIT",
        quantity=1,
        limit_price=Decimal("50.00"),
        quote_timestamp_utc=now - timedelta(seconds=5),
        data_version="v1",
        origin_mode=RuntimeMode.BROKER_PAPER,
    )

    # 1) Missing token -> REJECT
    with pytest.raises(BrokerAuthorizationError, match="bypass protection"):
        mgr.submit_broker_paper_order(
            base_req, authorization=auth, transport=transport, account_proof=proof, now_utc=now
        )

    # 2) Expired token -> REJECT
    expired_tok = _make_approved_token(gk, coid="B5-EXP", now_ep=now_ep - 120, ttl_seconds=60)
    with pytest.raises(BrokerAuthorizationError, match="expired"):
        mgr.submit_broker_paper_order(
            base_req,
            authorization=auth,
            transport=transport,
            account_proof=proof,
            now_utc=now,
            gatekeeper=gk,
            approval_token=expired_tok,
            signing_key=_TEST_SIGNING_KEY,
        )

    # 3) Tampered order fields (symbol / quantity / price) reusing valid token -> REJECT
    valid_tok = _make_approved_token(gk, coid="B5-VALID", now_ep=now_ep, ttl_seconds=60)
    for mutated in (
        PaperOrderRequest(
            **{**base_req.__dict__, "symbol": "MSFT.US", "intent_id": "B5-MUT-SYM"}
        ),
        PaperOrderRequest(
            **{**base_req.__dict__, "quantity": 2, "intent_id": "B5-MUT-QTY"}
        ),
        PaperOrderRequest(
            **{**base_req.__dict__, "limit_price": Decimal("51.00"), "intent_id": "B5-MUT-PX"}
        ),
    ):
        with pytest.raises(BrokerAuthorizationError, match="mismatch"):
            mgr.submit_broker_paper_order(
                mutated,
                authorization=auth,
                transport=transport,
                account_proof=proof,
                now_utc=now,
                gatekeeper=gk,
                approval_token=valid_tok,
                signing_key=_TEST_SIGNING_KEY,
            )

    # 4) Valid single-use token -> SUCCEEDS ONCE
    st = mgr.submit_broker_paper_order(
        base_req,
        authorization=auth,
        transport=transport,
        account_proof=proof,
        now_utc=now,
        gatekeeper=gk,
        approval_token=valid_tok,
        signing_key=_TEST_SIGNING_KEY,
    )
    assert st.is_paper is True
    assert transport.submitted_calls == 1

    # 5) Replay of same token -> REJECT
    replay_req = PaperOrderRequest(**{**base_req.__dict__, "intent_id": "B5-REPLAY"})
    with pytest.raises(BrokerAuthorizationError, match="replay"):
        mgr.submit_broker_paper_order(
            replay_req,
            authorization=auth,
            transport=transport,
            account_proof=proof,
            now_utc=now,
            gatekeeper=gk,
            approval_token=valid_tok,
            signing_key=_TEST_SIGNING_KEY,
        )
    assert transport.submitted_calls == 1


def test_bypass_6_sidecar_submit_requires_valid_single_use_hmac_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_sidecar_module()
    gk = SafetyGatekeeper(
        tmp_path / "sidecar_tok.db",
        initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
        env_trading_mode="paper",
    )
    now_ep = 1_776_300_000.0
    req = mod.PaperOrderSubmitIn(
        intent_id="SID-001",
        symbol="AAPL.US",
        side="BUY",
        order_type="LIMIT",
        quantity=1,
        limit_price="50.00",
    )

    # 1) Missing signing key in sidecar env -> fail-closed 403
    monkeypatch.delenv("AQTS_GATEKEEPER_SIGNING_KEY", raising=False)
    with pytest.raises(HTTPException) as exc1:
        mod.verify_sidecar_gatekeeper_token("anything", req, now_epoch=now_ep)
    assert exc1.value.status_code == 403

    monkeypatch.setenv("AQTS_GATEKEEPER_SIGNING_KEY", _TEST_SIGNING_KEY)

    # 2) Missing header -> 403
    with pytest.raises(HTTPException) as exc2:
        mod.verify_sidecar_gatekeeper_token(None, req, now_epoch=now_ep)
    assert exc2.value.status_code == 403

    # 3) Expired token -> 403
    exp_tok = _make_approved_token(gk, coid="SID-EXP", now_ep=now_ep - 120, ttl_seconds=60)
    with pytest.raises(HTTPException) as exc3:
        mod.verify_sidecar_gatekeeper_token(exp_tok.to_header_value(), req, now_epoch=now_ep)
    assert exc3.value.status_code == 403

    # 4) Tampered quantity -> 403
    good_tok = _make_approved_token(gk, coid="SID-GOOD", now_ep=now_ep, ttl_seconds=60)
    bad_qty_req = mod.PaperOrderSubmitIn(
        intent_id="SID-002", symbol="AAPL.US", side="BUY", order_type="LIMIT", quantity=2, limit_price="50.00"
    )
    with pytest.raises(HTTPException) as exc4:
        mod.verify_sidecar_gatekeeper_token(good_tok.to_header_value(), bad_qty_req, now_epoch=now_ep)
    assert exc4.value.status_code == 403

    # 5) Valid token passes once, replay is rejected with 403
    ok = mod.verify_sidecar_gatekeeper_token(
        good_tok.to_header_value(), req, now_epoch=now_ep, started_at_epoch=int(now_ep) - 10
    )
    assert ok["token_id"] == good_tok.token_id
    with pytest.raises(HTTPException) as exc5:
        mod.verify_sidecar_gatekeeper_token(
            good_tok.to_header_value(), req, now_epoch=now_ep, started_at_epoch=int(now_ep) - 10
        )
    assert exc5.value.status_code == 403
    assert "replay" in exc5.value.detail.lower()

    # 6) Restart anti-replay: sidecar restarts (in-memory set cleared, started_at_epoch advances by 5s within 60s TTL)
    #    Pre-restart token MUST be rejected!
    mod._USED_GATEKEEPER_TOKEN_IDS.clear()
    with pytest.raises(HTTPException) as exc6:
        mod.verify_sidecar_gatekeeper_token(
            good_tok.to_header_value(),
            req,
            now_epoch=now_ep + 10,
            started_at_epoch=int(now_ep) + 5,
        )
    assert exc6.value.status_code == 403
    assert "before sidecar startup" in exc6.value.detail.lower()


def test_full_chain_web_to_transport_to_sidecar_stub_once_succeeds_replay_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full chain: SafetyGatekeeper issues token -> ModeManager consumes on Web -> HttpTransport sends header -> Sidecar verifies & consumes once -> replay rejected on BOTH Web and Sidecar."""
    from aqts_broker.paper_sidecar_transport import HttpLongbridgePaperTransport

    sidecar_mod = _load_sidecar_module()
    monkeypatch.setenv("AQTS_GATEKEEPER_SIGNING_KEY", _TEST_SIGNING_KEY)
    now = datetime.now(UTC)
    now_ep = now.timestamp()

    stub_submit_calls = {"count": 0}

    def _stub_submit_limit_order(req_in):
        stub_submit_calls["count"] += 1
        return {
            "broker_order_id": f"STUB-ORD-{stub_submit_calls['count']}",
            "client_order_id": req_in.intent_id,
            "symbol": req_in.symbol,
            "side": req_in.side,
            "status": "SUBMITTED",
            "filled_quantity": 0,
            "average_fill_price": None,
            "submitted_at_utc": now.isoformat(),
            "updated_at_utc": now.isoformat(),
            "is_paper": True,
            "message": "stubbed sidecar accept",
        }

    def _stub_account_proof():
        return {
            "provider": "LONGBRIDGE",
            "masked_account_id": "lb_papertrading_****6299",
            "region": "HK",
            "paper_header_enforced": True,
            "server_verified_paper_token": True,
            "verified_at_utc": now.isoformat(),
            "proof_source": "stub_sidecar",
        }

    monkeypatch.setattr(sidecar_mod.manager, "submit_limit_order", _stub_submit_limit_order)
    monkeypatch.setattr(sidecar_mod.manager, "account_proof", _stub_account_proof)
    monkeypatch.setattr(sidecar_mod.manager, "find_order_by_intent", lambda _iid: None)
    sidecar_client = TestClient(sidecar_mod.app)

    # Bridge HttpLongbridgePaperTransport directly to the real Sidecar FastAPI app via TestClient
    tx = HttpLongbridgePaperTransport(base_url="http://127.0.0.1:8013")

    def _bridge_request_json(method: str, path: str, payload=None, extra_headers=None):
        headers = dict(extra_headers or {})
        resp = sidecar_client.request(method, path, json=payload, headers=headers)
        if resp.status_code >= 400:
            raise BrokerAuthorizationError(f"HTTP {resp.status_code}: {resp.text}")
        return resp.json()

    monkeypatch.setattr(tx, "_request_json", _bridge_request_json)

    mgr = ModeIsolatedRuntimeManager(tmp_path / "modes", initial_mode=RuntimeMode.BROKER_PAPER)
    gk = SafetyGatekeeper(
        tmp_path / "safety_chain.db",
        initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
        env_trading_mode="paper",
    )
    tok = _make_approved_token(gk, coid="CHAIN-001", now_ep=now_ep, ttl_seconds=60)
    auth = PaperRunAuthorization(
        approved=True,
        allowed_symbols=("AAPL.US",),
        valid_from_utc=now - timedelta(minutes=5),
        valid_until_utc=now + timedelta(minutes=10),
        max_order_notional=Decimal("500.00"),
        max_cumulative_notional=Decimal("1000.00"),
        max_quantity=5,
        max_attempts=5,
        max_open_orders=5,
        max_daily_loss_pct=Decimal("0.05"),
        max_drawdown_pct=Decimal("0.10"),
        max_requests_per_minute=10,
    )
    req = PaperOrderRequest(
        intent_id="CHAIN-001",
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        order_type="LIMIT",
        quantity=1,
        limit_price=Decimal("50.00"),
        quote_timestamp_utc=now - timedelta(seconds=5),
        data_version="v1",
        origin_mode=RuntimeMode.BROKER_PAPER,
    )

    # 1) First full-chain call: Web consumes once -> HTTP header sent -> Sidecar verifies & consumes once -> SUCCEEDS!
    status = mgr.submit_broker_paper_order(
        req,
        authorization=auth,
        transport=tx,
        now_utc=now,
        gatekeeper=gk,
        approval_token=tok,
        signing_key=_TEST_SIGNING_KEY,
    )
    assert status.broker_order_id == "STUB-ORD-1"
    assert stub_submit_calls["count"] == 1

    # 2a) Replay through Web -> REJECTED by Web's used_approval_tokens
    req2 = PaperOrderRequest(**{**req.__dict__, "intent_id": "CHAIN-002"})
    with pytest.raises(BrokerAuthorizationError, match="replay"):
        mgr.submit_broker_paper_order(
            req2,
            authorization=auth,
            transport=tx,
            now_utc=now,
            gatekeeper=gk,
            approval_token=tok,
            signing_key=_TEST_SIGNING_KEY,
        )

    # 2b) Replay directly against Sidecar HTTP endpoint -> REJECTED with 403 by Sidecar's replay set!
    r_direct = sidecar_client.post(
        "/v1/paper/orders/submit",
        json={
            "intent_id": "CHAIN-DIRECT-REPLAY",
            "symbol": "AAPL.US",
            "side": "BUY",
            "order_type": "LIMIT",
            "quantity": 1,
            "limit_price": "50.00",
        },
        headers={"X-AQTS-Gatekeeper-Token": tok.to_header_value()},
    )
    assert r_direct.status_code == 403
    assert "replay" in r_direct.json()["detail"].lower()
    assert stub_submit_calls["count"] == 1


def test_web_pre_http_token_consumed_on_timeout_blocks_replay_and_counts_rate_limit(
    tmp_path: Path,
) -> None:
    """When HTTP transport times out after Web consumes token, token cannot be replayed, duplicate client_order_id is blocked, and rate limit counts the attempt."""
    mgr = ModeIsolatedRuntimeManager(tmp_path / "modes_to", initial_mode=RuntimeMode.BROKER_PAPER)
    gk = SafetyGatekeeper(
        tmp_path / "safety_to.db",
        initial_policy=SafetyPolicyConfig(
            dry_run=False, allowed_symbols=("AAPL.US",), max_orders_per_minute=2
        ),
        env_trading_mode="paper",
    )
    now = datetime(2026, 4, 15, 16, 0, tzinfo=UTC)
    now_ep = now.timestamp()
    proof = PaperAccountProof(
        provider="LONGBRIDGE",
        masked_account_id="lb_papertrading_****6299",
        region="HK",
        paper_header_enforced=True,
        server_verified_paper_token=True,
        verified_at_utc=now - timedelta(seconds=5),
        proof_source="broker_paper_account_api",
    )
    auth = PaperRunAuthorization(
        approved=True,
        allowed_symbols=("AAPL.US",),
        valid_from_utc=now - timedelta(minutes=5),
        valid_until_utc=now + timedelta(minutes=10),
        max_order_notional=Decimal("500.00"),
        max_cumulative_notional=Decimal("1000.00"),
        max_quantity=5,
        max_attempts=5,
        max_open_orders=5,
        max_daily_loss_pct=Decimal("0.05"),
        max_drawdown_pct=Decimal("0.10"),
        max_requests_per_minute=10,
    )

    class _TimeoutTransport(MockLongbridgePaperTransport):
        def submit_limit_order(self, req, auth_proof):
            raise TimeoutError("simulated sidecar HTTP timeout")

    tok = _make_approved_token(gk, coid="TO-001", now_ep=now_ep, ttl_seconds=60)
    req = PaperOrderRequest(
        intent_id="TO-001",
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        order_type="LIMIT",
        quantity=1,
        limit_price=Decimal("50.00"),
        quote_timestamp_utc=now - timedelta(seconds=5),
        data_version="v1",
        origin_mode=RuntimeMode.BROKER_PAPER,
    )

    # First call consumes token on Web, then times out during HTTP submit -> Gateway raises unknown_frozen (blind retry forbidden)
    with pytest.raises(BrokerAuthorizationError, match="unknown_frozen"):
        mgr.submit_broker_paper_order(
            req,
            authorization=auth,
            transport=_TimeoutTransport(account_proof=proof),
            account_proof=proof,
            now_utc=now,
            gatekeeper=gk,
            approval_token=tok,
            signing_key=_TEST_SIGNING_KEY,
        )

    # Reusing the same token is immediately rejected (already consumed before HTTP!)
    with pytest.raises(BrokerAuthorizationError, match="replay"):
        mgr.submit_broker_paper_order(
            req,
            authorization=auth,
            transport=MockLongbridgePaperTransport(account_proof=proof),
            account_proof=proof,
            now_utc=now,
            gatekeeper=gk,
            approval_token=tok,
            signing_key=_TEST_SIGNING_KEY,
        )

    # Re-evaluating same client_order_id is blocked by idempotency (prevents blind double-order before reconciliation)
    dup_eval = gk.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("50.00"), client_order_id="TO-001"),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
        now_epoch=now_ep + 1.0,
    )
    assert dup_eval.decision.value == "REJECT"
    assert any("DUPLICATE_CLIENT_ORDER_ID" in r for r in dup_eval.reasons)

    # A new client_order_id succeeds (2nd slot of 2/min), and a 3rd hits rate limit (proving 1st attempt counted)
    e2 = gk.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("50.00"), client_order_id="TO-002"),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
        now_epoch=now_ep + 2.0,
    )
    assert e2.decision.value == "APPROVE"
    e3 = gk.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("50.00"), client_order_id="TO-003"),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
        now_epoch=now_ep + 3.0,
    )
    assert e3.decision.value == "REJECT"
    assert any("ORDER_RATE_LIMIT_EXCEEDED" in r for r in e3.reasons)

