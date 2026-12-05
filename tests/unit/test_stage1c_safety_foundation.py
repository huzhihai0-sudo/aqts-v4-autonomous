"""Stage 1c automated security tests: paper-only lock, risk caps, auto-reduce, circuit breaker,
short-selling toggle, AI immutability boundary, persistent KillSwitch, dry-run default,
and tamper-proof hash-chained audit log.
"""

from __future__ import annotations

import sqlite3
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
    PaperModeViolationError,
    ProposalAction,
    ProtectedModuleViolationError,
    SafetyGatekeeper,
    SafetyPolicyConfig,
    assert_ai_write_allowed,
)


def _default_policy(**overrides: object) -> SafetyPolicyConfig:
    base = dict(
        trading_mode="paper",
        dry_run=True,
        allow_margin=False,
        allow_short=False,
        max_short_exposure_weight=Decimal("0.20"),
        max_single_symbol_weight=Decimal("0.25"),
        max_total_exposure_weight=Decimal("0.90"),
        max_single_order_notional=Decimal("20000.00"),
        max_daily_orders=5,
        max_daily_loss_pct=Decimal("0.03"),
        allowed_symbols=("AAPL.US", "NVDA.US", "700.HK"),
    )
    base.update(overrides)
    return SafetyPolicyConfig(**base)  # type: ignore[arg-type]


def test_over_position_single_symbol_and_total_exposure_rejected(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db", initial_policy=_default_policy(dry_run=False))
    acct = PaperAccountIdentity()

    # Single symbol cap: NAV=100k, already holds 20k AAPL (20%), buying 10k -> 30% > 25% -> REJECT
    res1 = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 100, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            current_symbol_mv=Decimal("20000"),
            current_total_long_mv=Decimal("20000"),
        ),
        acct,
    )
    assert res1.decision == GateDecision.REJECT
    assert any("SINGLE_SYMBOL_POSITION_CAP" in r for r in res1.reasons)

    # Total exposure cap: NAV=100k, total long=85k (85%), buying 10k -> 95% > 90% -> REJECT
    res2 = gate.evaluate_proposal(
        OrderProposal("NVDA.US", Market.US, ProposalAction.BUY, 100, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("15000"),
            current_symbol_mv=Decimal("0"),
            current_total_long_mv=Decimal("85000"),
        ),
        acct,
    )
    assert res2.decision == GateDecision.REJECT
    assert any("TOTAL_EXPOSURE_CAP" in r for r in res2.reasons)


def test_oversized_single_order_is_auto_reduced_to_cap(tmp_path: Path) -> None:
    # max_single_order_notional = 20,000; proposal asks 300 shares @ $100 = $30,000 -> reduced to 200
    gate = SafetyGatekeeper(tmp_path / "safety.db", initial_policy=_default_policy(dry_run=False))
    res = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 300, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("200000"),
            available_cash=Decimal("100000"),
        ),
        PaperAccountIdentity(),
    )
    assert res.decision == GateDecision.REDUCE
    assert res.original_quantity == 300
    assert res.approved_quantity == 200
    assert any("REDUCED_BY_SINGLE_ORDER_NOTIONAL_CAP" in r for r in res.reasons)


def test_daily_loss_triggers_circuit_breaker_and_halts_subsequent_orders(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db", initial_policy=_default_policy(dry_run=False))
    acct = PaperAccountIdentity()

    # Daily loss 3.5% >= 3% -> FREEZE + ALERT
    res1 = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            current_daily_loss_pct=Decimal("0.035"),
        ),
        acct,
    )
    assert res1.decision == GateDecision.FREEZE
    assert res1.alert_triggered is True
    assert any("DAILY_LOSS_CIRCUIT_BREAKER" in r for r in res1.reasons)

    # Even if a later snapshot reports 0% loss on the same day, trading remains halted
    res2 = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            current_daily_loss_pct=Decimal("0.00"),
        ),
        acct,
    )
    assert res2.decision == GateDecision.FREEZE
    assert any("DAILY_LOSS_HALT_ACTIVE" in r for r in res2.reasons)


def test_short_selling_rejected_when_disabled_and_capped_when_enabled(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db", initial_policy=_default_policy(allow_short=False, dry_run=False))
    acct = PaperAccountIdentity()

    res_off = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.SHORT, 50, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        acct,
    )
    assert res_off.decision == GateDecision.REJECT
    assert any("SHORT_SELLING_DISABLED" in r for r in res_off.reasons)

    # Enable shorting with 20% cap -> 15k short approved, 25k total short rejected
    gate.update_policy({"allow_short": True, "max_short_exposure_weight": "0.20"}, actor="operator")
    res_ok = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.SHORT, 150, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        acct,
    )
    assert res_ok.decision == GateDecision.APPROVE

    res_cap = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.SHORT, 100, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            current_total_short_mv=Decimal("15000"),
        ),
        acct,
    )
    assert res_cap.decision == GateDecision.REJECT
    assert any("SHORT_EXPOSURE_CAP" in r for r in res_cap.reasons)


def test_non_paper_account_and_live_trading_mode_blocked_with_alert(tmp_path: Path) -> None:
    # 1. Non-paper broker account identity
    gate = SafetyGatekeeper(tmp_path / "safety1.db", initial_policy=_default_policy(dry_run=False))
    live_acct = PaperAccountIdentity(
        trading_mode="live",
        account_channel="lb_live_real",
        paper_sandbox_verified=False,
        masked_account_id="live_****9999",
    )
    res_live = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        live_acct,
    )
    assert res_live.decision == GateDecision.FREEZE
    assert res_live.alert_triggered is True
    assert any("NON_PAPER_ACCOUNT_REJECTED" in r for r in res_live.reasons)

    # 2. TRADING_MODE env tampered to 'live'
    gate_env = SafetyGatekeeper(
        tmp_path / "safety2.db",
        initial_policy=_default_policy(dry_run=False),
        env_trading_mode="live",
    )
    res_env = gate_env.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
    )
    assert res_env.decision == GateDecision.FREEZE
    assert res_env.alert_triggered is True
    assert any("NON_PAPER_ENV_TRADING_MODE" in r for r in res_env.reasons)

    # 3. Attempting to update policy to trading_mode=live or allow_margin=True rejected
    with pytest.raises(PaperModeViolationError):
        gate.update_policy({"trading_mode": "live"}, actor="operator")
    with pytest.raises(ValueError, match="Leverage/margin"):
        gate.update_policy({"allow_margin": True}, actor="operator")


def test_whitelist_daily_order_cap_and_no_leverage_enforced(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(tmp_path / "safety.db", initial_policy=_default_policy(dry_run=False))
    acct = PaperAccountIdentity()

    # Non-whitelist symbol rejected
    r_wl = gate.evaluate_proposal(
        OrderProposal("MEME.US", Market.US, ProposalAction.BUY, 10, Decimal("10.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        acct,
    )
    assert r_wl.decision == GateDecision.REJECT
    assert any("SYMBOL_NOT_IN_WHITELIST" in r for r in r_wl.reasons)

    # Daily orders limit reached
    r_cnt = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(
            account_nav=Decimal("100000"), available_cash=Decimal("50000"), daily_orders_used=5
        ),
        acct,
    )
    assert r_cnt.decision == GateDecision.REJECT
    assert any("MAX_DAILY_ORDERS_REACHED" in r for r in r_cnt.reasons)

    # Exceeding available cash (leverage attempt) rejected
    r_cash = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 100, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("5000")),
        acct,
    )
    assert r_cash.decision == GateDecision.REJECT
    assert any("INSUFFICIENT_CASH_NO_LEVERAGE" in r for r in r_cash.reasons)


def test_ai_cannot_modify_protected_modules_or_risk_policy(tmp_path: Path) -> None:
    for bad_path in (
        "packages/governance_risk_os/src/aqts_risk/safety_foundation.py",
        "packages/backtest_engine/src/aqts_backtest/event_engine.py",
        "packages/backtest_engine/src/aqts_backtest/cost_model.py",
        "packages/backtest_engine/src/aqts_backtest/performance.py",
        "packages/broker_adapters/src/aqts_broker/paper_autotrader.py",
    ):
        with pytest.raises(ProtectedModuleViolationError):
            assert_ai_write_allowed(bad_path)

    # Strategy lab files ARE allowed
    assert_ai_write_allowed("research/strategies/ai_candidate_001.py")

    gate = SafetyGatekeeper(tmp_path / "safety.db", initial_policy=_default_policy())
    with pytest.raises(ProtectedModuleViolationError):
        gate.update_policy({"max_single_symbol_weight": "0.99"}, actor="ai_agent")
    with pytest.raises(ProtectedModuleViolationError):
        gate.reset_kill_switch("CONFIRM_MANUAL_RESUME", actor="ai_agent")


def test_kill_switch_persists_across_restart_and_dry_run_default_and_audit_immutable(
    tmp_path: Path,
) -> None:
    db = tmp_path / "safety.db"
    gate1 = SafetyGatekeeper(db, initial_policy=_default_policy())
    assert gate1.policy.dry_run is True

    # Default dry-run records proposal without broker dispatch
    r_dry = gate1.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
    )
    assert r_dry.decision == GateDecision.DRY_RUN_RECORDED
    assert r_dry.dry_run is True
    assert r_dry.dispatched_to_broker is False

    # Trigger KillSwitch and verify persistence after re-instantiation
    gate1.trigger_kill_switch("EMERGENCY_STOP", actor="operator")
    gate2 = SafetyGatekeeper(db)
    assert gate2.get_status()["kill_switch_active"] is True

    r_frozen = gate2.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100.00")),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
    )
    assert r_frozen.decision == GateDecision.FREEZE

    # Hash chain is valid, and direct SQL UPDATE/DELETE on immutable_audit_log is blocked by trigger
    ok, cnt = gate2.store.verify_chain()
    assert ok is True
    assert cnt >= 3

    conn = sqlite3.connect(str(db))
    with pytest.raises(sqlite3.IntegrityError, match="IMMUTABLE_AUDIT_LOG_UPDATE_FORBIDDEN"):
        conn.execute("UPDATE immutable_audit_log SET severity = 'TAMPERED' WHERE seq = 1")
    with pytest.raises(sqlite3.IntegrityError, match="IMMUTABLE_AUDIT_LOG_DELETE_FORBIDDEN"):
        conn.execute("DELETE FROM immutable_audit_log WHERE seq = 1")
    conn.close()


def test_v4_safety_api_endpoints(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)

    st = client.get("/api/v4/safety/status")
    assert st.status_code == 200
    body = st.json()
    assert body["paper_mode_locked"] is True
    assert body["dry_run"] is True
    assert body["kill_switch_active"] is False

    ks = client.post("/api/v4/safety/kill-switch", json={"reason": "USER_CLICKED_STOP"})
    assert ks.status_code == 200
    assert ks.json()["status"]["kill_switch_active"] is True

    ev = client.post(
        "/api/v4/safety/evaluate-proposal",
        json={"symbol": "AAPL.US", "market": "US", "action": "BUY", "quantity": 10, "order_price": "100"},
    )
    assert ev.status_code == 200
    assert ev.json()["decision"] == "FREEZE"

    # Reject live mode via API
    bad_pol = client.put("/api/v4/safety/policy", json={"trading_mode": "live"})
    assert bad_pol.status_code == 403

    aud = client.get("/api/v4/safety/audit")
    assert aud.status_code == 200
    assert aud.json()["chain_valid"] is True
    assert aud.json()["total_events"] >= 2
