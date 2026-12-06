"""Task 7 hardening tests:
1. Server-authoritative held qty from local_oms.db (never trust caller snapshot.current_symbol_qty).
2. Private _TrustedStopLossCapability cannot be forged externally via OrderProposal, API JSON, or fake token.
3. Normal SELL & BUY are FROZEN during KillSwitch; only server-verified reduce-only SL passes.
4. Event-scoped SL idempotency key (held + qty + stop_price) allows partial same-day 2nd tier while blocking duplicates.
5. Dry-run records proposal without dispatch; halted SL sets STOP_LOSS_PENDING_MANUAL with no auto-retry.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.alerts import TelegramAlertDispatcher
from aqts_core.types import Currency, Market, Side
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    GateDecision,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    SafetyGatekeeper,
    SafetyPolicyConfig,
    _TrustedStopLossCapability,
)
from aqts_trading.local_oms import LocalSimulationAccount


def _make_oms(tmp_path: Path, initial_aapl_qty: int = 0) -> LocalSimulationAccount:
    acc = LocalSimulationAccount(
        initial_usd=Decimal("100000.00"),
        initial_hkd=Decimal("0.00"),
        db_path=tmp_path / "local_oms.db",
    )
    if initial_aapl_qty > 0:
        acc.ledger.apply_fill(
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.BUY,
            quantity=initial_aapl_qty,
            fill_price=Decimal("100.00"),
            explicit_fees=Decimal("0.00"),
        )
        acc._persist_account_and_positions()
    return acc


def _qty_provider(acc: LocalSimulationAccount):
    def _get(sym: str) -> int:
        lot = acc.ledger.positions.get(sym.strip().upper())
        return int(lot.quantity) if lot is not None else 0

    return _get


def test_forged_stop_loss_flag_and_forged_capability_rejected(tmp_path: Path) -> None:
    acc = _make_oms(tmp_path, initial_aapl_qty=10)
    try:
        gk = SafetyGatekeeper(
            tmp_path / "safety_forge.db",
            initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
        )
        snap = AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            current_symbol_qty=10,
            as_of_date=date(2026, 4, 15),
        )
        acct = PaperAccountIdentity()

        # 1a) OrderProposal no longer accepts is_stop_loss_reduce_only
        with pytest.raises(TypeError):
            OrderProposal(  # type: ignore[call-arg]
                "AAPL.US",
                Market.US,
                ProposalAction.SELL,
                5,
                Decimal("90"),
                is_stop_loss_reduce_only=True,
            )

        # 1b) Constructing _TrustedStopLossCapability externally with fake sentinel raises PermissionError
        with pytest.raises(PermissionError, match="FORGED_STOP_LOSS_CAPABILITY"):
            _TrustedStopLossCapability(object(), verified_held_qty=10, stop_price=Decimal("95"))

        # 1c) Passing a duck-typed fake capability into evaluate_proposal is rejected with ALERT
        class _FakeCap:
            _token = object()
            verified_held_qty = 10
            stop_price = Decimal("95")

        res = gk.evaluate_proposal(
            OrderProposal("AAPL.US", Market.US, ProposalAction.SELL, 5, Decimal("90"), client_order_id="FORGE-1"),
            snap,
            acct,
            _trusted_sl_cap=_FakeCap(),  # type: ignore[arg-type]
        )
        assert res.decision == GateDecision.REJECT
        assert any("FORGED_STOP_LOSS_CAPABILITY" in r for r in res.reasons)
    finally:
        acc.close()


def test_api_rejects_smuggled_stop_loss_flag_with_422(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path / "api_state")
    client = TestClient(app)
    resp = client.post(
        "/api/v4/safety/evaluate-proposal",
        json={
            "symbol": "AAPL.US",
            "action": "SELL",
            "quantity": 1,
            "order_price": "90.00",
            "is_stop_loss_reduce_only": True,
        },
    )
    assert resp.status_code == 422


def test_spoofed_caller_position_qty_is_ignored_in_favor_of_local_oms(tmp_path: Path) -> None:
    # Real local_oms.db holds 0 shares of AAPL.US
    acc = _make_oms(tmp_path, initial_aapl_qty=0)
    try:
        gk = SafetyGatekeeper(
            tmp_path / "safety_spoof_qty.db",
            initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
        )
        # Caller tries to spoof current_symbol_qty=100
        res = gk.evaluate_proposal(
            OrderProposal("AAPL.US", Market.US, ProposalAction.SELL, 10, Decimal("100"), client_order_id="SPOOF-QTY-1"),
            AccountRiskSnapshot(
                account_nav=Decimal("100000"),
                available_cash=Decimal("50000"),
                current_symbol_qty=100,
                as_of_date=date(2026, 4, 15),
            ),
            PaperAccountIdentity(),
        )
        assert res.decision == GateDecision.REJECT
        assert any("INSUFFICIENT_LONG_POSITION:sell=10,held=0" in r for r in res.reasons)
    finally:
        acc.close()


def test_normal_sell_and_buy_blocked_during_killswitch_only_trusted_sl_passes(tmp_path: Path) -> None:
    acc = _make_oms(tmp_path, initial_aapl_qty=10)
    try:
        gk = SafetyGatekeeper(
            tmp_path / "safety_ks.db",
            initial_policy=SafetyPolicyConfig(
                dry_run=False,
                allowed_symbols=("AAPL.US",),
                max_orders_per_minute=1,
                allow_reduce_only_stop_loss_during_kill_switch=True,
            ),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
        )
        snap = AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            as_of_date=date(2026, 4, 15),
        )
        acct = PaperAccountIdentity()

        # Consume the 1/min rate-limit budget first
        r0 = gk.evaluate_proposal(
            OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("100"), client_order_id="NORM-1"),
            snap,
            acct,
            now_epoch=1000.0,
        )
        assert r0.decision == GateDecision.APPROVE

        gk.trigger_kill_switch("CRASH_TEST", actor="operator")

        # 1) Normal SELL pretending to be stop-loss during KillSwitch -> FROZEN!
        r_normal_sell = gk.evaluate_proposal(
            OrderProposal(
                "AAPL.US",
                Market.US,
                ProposalAction.SELL,
                5,
                Decimal("92"),
                client_order_id="NORM-SELL-SPOOF",
                reason="STOP_LOSS_PROPOSAL",
            ),
            snap,
            acct,
            now_epoch=1005.0,
        )
        assert r_normal_sell.decision == GateDecision.FREEZE

        # 2) Normal BUY during KillSwitch -> FROZEN!
        r_buy = gk.evaluate_proposal(
            OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("90"), client_order_id="NORM-BUY"),
            snap,
            acct,
            now_epoch=1006.0,
        )
        assert r_buy.decision == GateDecision.FREEZE

        # 3) Server-generated trusted stop-loss via evaluate_stop_loss_proposal() -> PASSES KillSwitch + rate limit!
        out_sl = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.00"),
            current_price=Decimal("92.00"),
            stop_loss_pct=Decimal("0.05"),
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=acct,
            now_epoch=1007.0,
        )
        assert out_sl["triggered"] is True
        ev = out_sl["evaluation"]
        assert ev.decision == GateDecision.APPROVE
        assert ev.approved_quantity == 10
        assert any("REDUCE_ONLY_STOP_LOSS_PERMITTED_DURING_KILL_SWITCH" in r for r in ev.reasons)
    finally:
        acc.close()


def test_same_day_partial_stop_loss_and_second_tier_not_blocked_while_duplicate_is_blocked(
    tmp_path: Path,
) -> None:
    acc = _make_oms(tmp_path, initial_aapl_qty=10)
    try:
        gk = SafetyGatekeeper(
            tmp_path / "safety_partial_sl.db",
            initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
        )
        snap = AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            as_of_date=date(2026, 4, 15),
        )
        acct = PaperAccountIdentity()

        # 1) First partial stop-loss (4 of 10 shares at 5% stop) -> APPROVED
        out1 = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.00"),
            current_price=Decimal("94.00"),
            stop_loss_pct=Decimal("0.05"),
            requested_reduce_qty=4,
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=acct,
            now_epoch=2000.0,
        )
        assert out1["evaluation"].decision == GateDecision.APPROVE
        assert out1["evaluation"].approved_quantity == 4

        # 2) Immediate duplicate of the SAME stop-loss event (held still 10, qty=4, stop=95) -> REJECTED!
        out_dup = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.00"),
            current_price=Decimal("94.00"),
            stop_loss_pct=Decimal("0.05"),
            requested_reduce_qty=4,
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=acct,
            now_epoch=2005.0,
        )
        assert out_dup["evaluation"].decision == GateDecision.REJECT
        assert any("DUPLICATE_CLIENT_ORDER_ID" in r for r in out_dup["evaluation"].reasons)

        # 3) Partial fill lands in local_oms.db: held quantity drops from 10 to 6
        acc.ledger.apply_fill(
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.SELL,
            quantity=4,
            fill_price=Decimal("94.00"),
            explicit_fees=Decimal("0.00"),
        )
        acc._persist_account_and_positions()

        # 4) Same-day 2nd stop-loss event on remaining 6 shares (at 8% tier) -> DISTINCT KEY -> APPROVED!
        out2 = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.00"),
            current_price=Decimal("91.00"),
            stop_loss_pct=Decimal("0.08"),
            requested_reduce_qty=6,
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=acct,
            now_epoch=2010.0,
        )
        assert out2["evaluation"].decision == GateDecision.APPROVE
        assert out2["evaluation"].approved_quantity == 6
    finally:
        acc.close()


def test_stop_loss_dry_run_only_records_and_halted_failure_sets_pending_manual_no_auto_retry(
    tmp_path: Path,
) -> None:
    telegram_outbox: list[str] = []

    def _mock_tg(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        telegram_outbox.append(str(payload["text"]))
        return 200, '{"ok": true}'

    acc = _make_oms(tmp_path, initial_aapl_qty=10)
    acc.ledger.apply_fill(
        symbol="NVDA.US",
        market=Market.US,
        currency=Currency.USD,
        side=Side.BUY,
        quantity=10,
        fill_price=Decimal("100.00"),
        explicit_fees=Decimal("0.00"),
    )
    acc._persist_account_and_positions()
    try:
        gk = SafetyGatekeeper(
            tmp_path / "sl_dry.db",
            initial_policy=SafetyPolicyConfig(dry_run=True, allowed_symbols=("AAPL.US", "NVDA.US")),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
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
    finally:
        acc.close()


def test_stop_loss_price_micro_jitter_uses_same_quantized_tier_key_and_blocks_duplicate(
    tmp_path: Path,
) -> None:
    acc = _make_oms(tmp_path, initial_aapl_qty=10)
    try:
        gk = SafetyGatekeeper(
            tmp_path / "safety_tier_jitter.db",
            initial_policy=SafetyPolicyConfig(
                dry_run=False,
                allowed_symbols=("AAPL.US",),
                stop_loss_idempotency_tier_step_bps=100,
            ),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
        )
        snap = AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            as_of_date=date(2026, 4, 15),
        )
        acct = PaperAccountIdentity()

        # 1) Stop-loss with entry=100.00, stop_loss_pct=0.0500 -> tier=500bps -> APPROVE
        out1 = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.00"),
            current_price=Decimal("94.00"),
            stop_loss_pct=Decimal("0.0500"),
            requested_reduce_qty=4,
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=acct,
            now_epoch=3000.0,
        )
        assert out1["evaluation"].decision == GateDecision.APPROVE
        assert ":tier=500bps" in (out1["proposal"].client_order_id or "")

        # 2) Micro-jitter in entry price (100.07) and stop_loss_pct (0.0503 -> float stop=95.0365)
        #    Still maps to tier=500bps -> MUST BE BLOCKED as duplicate!
        out_jitter = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.07"),
            current_price=Decimal("94.00"),
            stop_loss_pct=Decimal("0.0503"),
            requested_reduce_qty=4,
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=acct,
            now_epoch=3005.0,
        )
        assert out_jitter["proposal"].client_order_id == out1["proposal"].client_order_id
        assert out_jitter["evaluation"].decision == GateDecision.REJECT
        assert any("DUPLICATE_CLIENT_ORDER_ID" in r for r in out_jitter["evaluation"].reasons)
    finally:
        acc.close()


def test_stop_loss_when_ledger_and_broker_positions_mismatch_halts_to_pending_manual(
    tmp_path: Path,
) -> None:
    from aqts_trading.reconciler import BrokerReconciler, ReconciliationConfig

    telegram_outbox: list[str] = []

    def _mock_tg(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        telegram_outbox.append(str(payload["text"]))
        return 200, '{"ok": true}'

    acc = _make_oms(tmp_path, initial_aapl_qty=10)
    try:
        gk = SafetyGatekeeper(
            tmp_path / "safety_mismatch_sl.db",
            initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
            env_trading_mode="paper",
            position_qty_provider=_qty_provider(acc),
        )
        gk.set_alert_dispatcher(
            TelegramAlertDispatcher(
                bot_token="123456789:MOCK_MM_TOKEN_SECRET",
                chat_id="-1001",
                audit_store=gk.store,
                retry_backoff_sec=0.0,
                http_post=_mock_tg,
            )
        )
        rec = BrokerReconciler(
            gk,
            config=ReconciliationConfig(
                qty_tolerance_shares=0,
                cash_tolerance_abs=Decimal("10.00"),
                consecutive_mismatches_to_halt=2,
            ),
        )
        # 1st mismatch (local=10 vs broker=4): KillSwitch not yet triggered, but AAPL.US flagged mismatched
        r1 = rec.reconcile_once(
            local_positions={"AAPL.US": 10},
            broker_positions={"AAPL.US": 4},
            local_cash={"USD": Decimal("99000")},
            broker_cash={"USD": Decimal("99000")},
        )
        assert r1.matched is False
        assert r1.kill_switch_triggered is False
        assert "AAPL.US" in gk.get_reconcile_mismatched_symbols()

        snap = AccountRiskSnapshot(
            account_nav=Decimal("100000"),
            available_cash=Decimal("50000"),
            as_of_date=date(2026, 4, 15),
        )
        out = gk.evaluate_stop_loss_proposal(
            symbol="AAPL.US",
            market=Market.US,
            entry_price=Decimal("100.00"),
            current_price=Decimal("92.00"),
            stop_loss_pct=Decimal("0.05"),
            lot_size=1,
            strategy_id="sma_crossover",
            snapshot=snap,
            account=PaperAccountIdentity(),
        )
        assert out["status"] == "STOP_LOSS_PENDING_MANUAL"
        assert out["mismatch_blocked"] is True
        assert out["evaluation"] is None
        assert "LEDGER_BROKER_POSITION_MISMATCH" in gk.list_stop_loss_pending_manual()["AAPL.US"]["reason"]
        assert len(gk.store.list_events(event_type="STOP_LOSS_EXECUTION_FAILED", severity="ALERT")) == 1
        assert any("STOP_LOSS_EXECUTION_FAILED" in m for m in telegram_outbox)
    finally:
        acc.close()
