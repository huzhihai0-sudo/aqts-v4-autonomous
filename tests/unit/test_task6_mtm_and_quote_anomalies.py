"""Task 6 tests: server-authoritative MTM daily loss, quote feed stall auto-pause, stale quote & price jump."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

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


def test_server_mtm_daily_loss_overrides_untrusted_caller_zero_loss(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(allowed_symbols=("AAPL.US",), max_daily_loss_pct=Decimal("0.03")),
    )
    today = date(2026, 12, 5)
    # Server observes day_start_nav=100,000 -> current_nav=96,000 (-4.0% >= 3.0%)
    loss = gate.update_server_mtm(
        as_of_date=today,
        day_start_nav=Decimal("100000"),
        current_nav=Decimal("96000"),
        quote_heartbeat_epoch=5000.0,
    )
    assert loss == Decimal("0.0400")

    # Caller maliciously/buggily sends current_daily_loss_pct=0.00 -> STILL FROZEN by server MTM!
    res = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100"), client_order_id="T6-1"),
        AccountRiskSnapshot(
            account_nav=Decimal("96000"),
            available_cash=Decimal("50000"),
            current_daily_loss_pct=Decimal("0.00"),
            as_of_date=today,
        ),
        PaperAccountIdentity(),
        now_epoch=5010.0,
    )
    assert res.decision == GateDecision.FREEZE
    assert res.alert_triggered is True
    assert any("DAILY_LOSS_CIRCUIT_BREAKER" in r and "server_mtm=0.0400" in r for r in res.reasons)


def test_quote_feed_stall_auto_pauses_trading(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(allowed_symbols=("AAPL.US",), quote_feed_stall_seconds=120),
    )
    today = date(2026, 12, 5)
    gate.update_server_mtm(as_of_date=today, current_nav=Decimal("100000"), quote_heartbeat_epoch=1000.0)

    # 150s later with no new heartbeat -> QUOTE_FEED_STALLED FREEZE + ALERT
    res = gate.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100"), client_order_id="T6-2"),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000"), as_of_date=today),
        PaperAccountIdentity(),
        now_epoch=1150.0,
    )
    assert res.decision == GateDecision.FREEZE
    assert res.alert_triggered is True
    assert any("QUOTE_FEED_STALLED" in r for r in res.reasons)


def test_stale_quote_and_abnormal_price_jump_rejected(tmp_path: Path) -> None:
    gate = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(
            allowed_symbols=("AAPL.US",),
            max_quote_age_seconds=300,
            max_price_deviation_pct=Decimal("0.10"),
        ),
    )
    now_dt = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    stale_dt = now_dt - timedelta(seconds=400)
    snap = AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000"))
    acct = PaperAccountIdentity()

    # Stale quote (>300s)
    r_stale = gate.evaluate_proposal(
        OrderProposal(
            "AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("100"),
            client_order_id="T6-STALE", quote_timestamp_utc=stale_dt,
        ),
        snap,
        acct,
        now_epoch=now_dt.timestamp(),
    )
    assert r_stale.decision == GateDecision.REJECT
    assert r_stale.alert_triggered is True
    assert any("STALE_QUOTE_DATA" in r for r in r_stale.reasons)

    # Abnormal price jump (+25% > 10%)
    r_jump = gate.evaluate_proposal(
        OrderProposal(
            "AAPL.US", Market.US, ProposalAction.BUY, 10, Decimal("125"),
            client_order_id="T6-JUMP", reference_price=Decimal("100"), quote_timestamp_utc=now_dt,
        ),
        snap,
        acct,
        now_epoch=now_dt.timestamp(),
    )
    assert r_jump.decision == GateDecision.REJECT
    assert r_jump.alert_triggered is True
    assert any("ABNORMAL_PRICE_JUMP" in r for r in r_jump.reasons)
