"""Task 7 wiring & stop-loss gate policy tests (no direct sell bypass, KillSwitch reduce-only pass, no auto-retry)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from aqts_core.alerts import TelegramAlertDispatcher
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


def test_stop_loss_reduce_only_passes_kill_switch_and_rate_limit_but_blocks_buy_spoof(tmp_path: Path) -> None:
    gk = SafetyGatekeeper(
        tmp_path / "sl_ks.db",
        initial_policy=SafetyPolicyConfig(
            dry_run=False,
            allowed_symbols=("AAPL.US",),
            max_orders_per_minute=1,
            allow_reduce_only_stop_loss_during_kill_switch=True,
        ),
        env_trading_mode="paper",
    )
    snap = AccountRiskSnapshot(
        account_nav=Decimal("100000"),
        available_cash=Decimal("50000"),
        current_symbol_qty=10,
        as_of_date=date(2026, 4, 15),
    )
    acct = PaperAccountIdentity()

    # Fill up the 1/min rate limit with a normal order first
    r0 = gk.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("100"), client_order_id="NORM-1"),
        snap,
        acct,
        now_epoch=1000.0,
    )
    assert r0.decision == GateDecision.APPROVE

    # Activate KillSwitch
    gk.trigger_kill_switch("CRASH_TEST", actor="operator")

    # 1) Spoofed BUY with is_stop_loss_reduce_only=True MUST be FROZEN by KillSwitch!
    r_spoof_buy = gk.evaluate_proposal(
        OrderProposal(
            "AAPL.US",
            Market.US,
            ProposalAction.BUY,
            1,
            Decimal("90"),
            client_order_id="SPOOF-BUY",
            is_stop_loss_reduce_only=True,
        ),
        snap,
        acct,
        now_epoch=1005.0,
    )
    assert r_spoof_buy.decision == GateDecision.FREEZE

    # 2) Spoofed SELL exceeding held qty (15 > 10) MUST be FROZEN by KillSwitch!
    r_spoof_over = gk.evaluate_proposal(
        OrderProposal(
            "AAPL.US",
            Market.US,
            ProposalAction.SELL,
            15,
            Decimal("90"),
            client_order_id="SPOOF-OVER",
            is_stop_loss_reduce_only=True,
        ),
        snap,
        acct,
        now_epoch=1006.0,
    )
    assert r_spoof_over.decision == GateDecision.FREEZE

    # 3) Legitimate reduce-only stop-loss SELL (10 <= 10) PASSES KillSwitch AND rate limit!
    r_sl = gk.evaluate_proposal(
        OrderProposal(
            "AAPL.US",
            Market.US,
            ProposalAction.SELL,
            10,
            Decimal("92"),
            client_order_id="SL:strat1:AAPL.US:2026-04-15",
            is_stop_loss_reduce_only=True,
        ),
        snap,
        acct,
        now_epoch=1007.0,
    )
    assert r_sl.decision == GateDecision.APPROVE
    assert r_sl.approved_quantity == 10
    assert any("REDUCE_ONLY_STOP_LOSS_PERMITTED_DURING_KILL_SWITCH" in r for r in r_sl.reasons)

    # 4) Duplicate stop-loss with same idempotency key is STILL rejected!
    r_sl_dup = gk.evaluate_proposal(
        OrderProposal(
            "AAPL.US",
            Market.US,
            ProposalAction.SELL,
            10,
            Decimal("92"),
            client_order_id="SL:strat1:AAPL.US:2026-04-15",
            is_stop_loss_reduce_only=True,
        ),
        snap,
        acct,
        now_epoch=1008.0,
    )
    assert r_sl_dup.decision == GateDecision.REJECT
    assert any("DUPLICATE_CLIENT_ORDER_ID" in r for r in r_sl_dup.reasons)


def test_stop_loss_dry_run_only_records_and_halted_failure_sets_pending_manual_no_auto_retry(
    tmp_path: Path,
) -> None:
    telegram_outbox: list[str] = []

    def _mock_tg(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        telegram_outbox.append(str(payload["text"]))
        return 200, '{"ok": true}'

    gk = SafetyGatekeeper(
        tmp_path / "sl_dry.db",
        initial_policy=SafetyPolicyConfig(dry_run=True, allowed_symbols=("AAPL.US", "NVDA.US")),
        env_trading_mode="paper",
    )
    gk.set_alert_dispatcher(
        TelegramAlertDispatcher(
            bot_token="123456789:MOCK_SL_TOKEN_SECRET",
            chat_id="-1001",
            audit_store=gk.store,
            retry_backoff_sec=0.0,
            http_post=_mock_tg,
        )
    )
    snap = AccountRiskSnapshot(
        account_nav=Decimal("100000"),
        available_cash=Decimal("50000"),
        current_symbol_qty=10,
        as_of_date=date(2026, 4, 15),
    )
    acct = PaperAccountIdentity()

    # 1) When dry_run=True (auto-trading OFF): stop-loss proposal is generated & logged, NEVER dispatched
    out_dry = gk.evaluate_stop_loss_proposal(
        symbol="AAPL.US",
        market=Market.US,
        entry_price=Decimal("100.00"),
        current_price=Decimal("93.00"),
        stop_loss_pct=Decimal("0.05"),
        held_qty=10,
        lot_size=1,
        strategy_id="sma_crossover",
        snapshot=snap,
        account=acct,
    )
    assert out_dry["triggered"] is True
    assert out_dry["dispatched_to_broker"] is False
    assert out_dry["evaluation"].decision == GateDecision.DRY_RUN_RECORDED
    assert len(gk.store.list_events(event_type="STOP_LOSS_PROPOSAL_RECORDED")) == 1

    # 2) Halted stock stop-loss failure -> sets STOP_LOSS_PENDING_MANUAL + alert + NO auto-retry!
    out_halt = gk.evaluate_stop_loss_proposal(
        symbol="NVDA.US",
        market=Market.US,
        entry_price=Decimal("100.00"),
        current_price=Decimal("90.00"),
        stop_loss_pct=Decimal("0.05"),
        held_qty=10,
        lot_size=1,
        strategy_id="sma_crossover",
        snapshot=snap,
        account=acct,
        is_halted=True,
    )
    assert out_halt["status"] == "STOP_LOSS_PENDING_MANUAL"
    assert "NVDA.US" in gk.list_stop_loss_pending_manual()
    assert any("STOP_LOSS_EXECUTION_FAILED" in m for m in telegram_outbox)

    # Next cycle when stock resumes: MUST NOT auto-retry stop-loss!
    out_next = gk.evaluate_stop_loss_proposal(
        symbol="NVDA.US",
        market=Market.US,
        entry_price=Decimal("100.00"),
        current_price=Decimal("88.00"),
        stop_loss_pct=Decimal("0.05"),
        held_qty=10,
        lot_size=1,
        strategy_id="sma_crossover",
        snapshot=snap,
        account=acct,
        is_halted=False,
    )
    assert out_next["status"] == "STOP_LOSS_PENDING_MANUAL"
    assert out_next["auto_retry_blocked"] is True

    # New BUY on NVDA.US while STOP_LOSS_PENDING_MANUAL is also blocked!
    r_buy = gk.evaluate_proposal(
        OrderProposal("NVDA.US", Market.US, ProposalAction.BUY, 1, Decimal("88"), client_order_id="BUY-HOLD"),
        snap,
        acct,
    )
    assert r_buy.decision == GateDecision.REJECT
    assert any("STOP_LOSS_PENDING_MANUAL_BUY_BLOCKED" in r for r in r_buy.reasons)
