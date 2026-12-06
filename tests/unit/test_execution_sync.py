"""Unit tests for Broker Execution Sync Service (idempotency, out-of-order, partial fills, retry, timeout escalation, pre-reconcile ordering)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from aqts_core.alerts import TelegramAlertDispatcher
from aqts_core.types import Currency, Side
from aqts_portfolio.multi_currency_ledger import MultiCurrencyPortfolioLedger
from aqts_risk.safety_foundation import SafetyGatekeeper, SafetyPolicyConfig
from aqts_trading.execution_sync import BrokerExecutionRecord, ExecutionSyncService
from aqts_trading.reconciler import BrokerReconciler
from aqts_trading.runtime_wiring import RuntimeSafetySupervisor


def _make_ledger() -> MultiCurrencyPortfolioLedger:
    ledger = MultiCurrencyPortfolioLedger()
    ledger.deposit(Currency.USD, Decimal("100000.00"))
    return ledger


def _apply_to(ledger: MultiCurrencyPortfolioLedger):
    def _apply(rec: BrokerExecutionRecord) -> None:
        ledger.apply_fill(
            symbol=rec.symbol,
            market=rec.resolved_market(),
            currency=rec.resolved_currency(),
            side=Side(rec.side),
            quantity=rec.quantity,
            fill_price=rec.price,
            explicit_fees=rec.fee,
        )

    return _apply


def _qty_of(ledger: MultiCurrencyPortfolioLedger):
    def _qty(sym: str) -> int:
        lot = ledger.positions.get(sym.upper())
        return int(lot.quantity) if lot is not None else 0

    return _qty


def test_execution_sync_deduplicates_repeated_trade_ids_and_handles_partial_fills(tmp_path: Path) -> None:
    gk = SafetyGatekeeper(tmp_path / "safety.db", env_trading_mode="paper")
    ledger = _make_ledger()

    # Partial fills: 2 distinct trade_ids under the same order_id (3 + 7 = 10 shares)
    fills = [
        BrokerExecutionRecord("TRD-001", "ORD-100", "AAPL.US", "BUY", 3, Decimal("100.00"), "2026-04-15T14:00:01+00:00"),
        BrokerExecutionRecord("TRD-002", "ORD-100", "AAPL.US", "BUY", 7, Decimal("101.00"), "2026-04-15T14:00:02+00:00"),
    ]
    sync = ExecutionSyncService(
        db_path=tmp_path / "oms.db",
        gatekeeper=gk,
        fetch_executions=lambda: list(fills),
        apply_fill_to_local_ledger=_apply_to(ledger),
        get_local_position_qty=_qty_of(ledger),
    )

    r1 = sync.sync_once(now_epoch=1000.0)
    assert r1.ok is True
    assert r1.applied_count == 2
    assert r1.skipped_duplicates == 0
    assert ledger.positions["AAPL.US"].quantity == 10
    assert ledger.cash[Currency.USD] == Decimal("98993.00")

    # Duplicate delivery of the exact same trade_ids -> skipped, zero double-booking!
    r2 = sync.sync_once(now_epoch=1060.0)
    assert r2.ok is True
    assert r2.applied_count == 0
    assert r2.skipped_duplicates == 2
    assert ledger.positions["AAPL.US"].quantity == 10
    assert ledger.cash[Currency.USD] == Decimal("98993.00")


def test_execution_sync_buffers_out_of_order_sell_and_replays_when_buy_arrives(tmp_path: Path) -> None:
    gk = SafetyGatekeeper(tmp_path / "safety.db", env_trading_mode="paper")
    ledger = _make_ledger()
    batch: list[BrokerExecutionRecord] = [
        # Out-of-order: SELL arrives before prior BUY
        BrokerExecutionRecord("TRD-SELL-2", "ORD-2", "AAPL.US", "SELL", 5, Decimal("110.00"), "2026-04-15T14:05:00+00:00"),
    ]
    sync = ExecutionSyncService(
        db_path=tmp_path / "oms.db",
        gatekeeper=gk,
        fetch_executions=lambda: list(batch),
        apply_fill_to_local_ledger=_apply_to(ledger),
        get_local_position_qty=_qty_of(ledger),
    )

    # First sync: SELL buffered without crashing ledger
    r1 = sync.sync_once(now_epoch=1000.0)
    assert r1.ok is True
    assert r1.applied_count == 0
    assert r1.pending_out_of_order == 1
    assert _qty_of(ledger)("AAPL.US") == 0

    # Prior BUY now arrives -> both BUY and buffered SELL apply in strict chronological order!
    batch.append(
        BrokerExecutionRecord("TRD-BUY-1", "ORD-1", "AAPL.US", "BUY", 10, Decimal("100.00"), "2026-04-15T14:00:00+00:00")
    )
    r2 = sync.sync_once(now_epoch=1060.0)
    assert r2.ok is True
    assert r2.applied_count == 2
    assert r2.pending_out_of_order == 0
    assert ledger.positions["AAPL.US"].quantity == 5
    # 100000 - 1000 + 550 = 99550
    assert ledger.cash[Currency.USD] == Decimal("99550.00")


def test_execution_sync_write_failure_retries_and_escalates_after_timeout_pausing_reconcile(
    tmp_path: Path,
) -> None:
    telegram_outbox: list[str] = []

    def _mock_tg(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        telegram_outbox.append(str(payload["text"]))
        return 200, '{"ok": true}'

    gk = SafetyGatekeeper(
        tmp_path / "safety.db",
        initial_policy=SafetyPolicyConfig(execution_sync_freeze_escalation_seconds=600),
        env_trading_mode="paper",
    )
    gk.set_alert_dispatcher(
        TelegramAlertDispatcher(
            bot_token="123456789:MOCK_SYNC_TOKEN_SECRET",
            chat_id="-1001",
            audit_store=gk.store,
            retry_backoff_sec=0.0,
            http_post=_mock_tg,
        )
    )

    attempts = {"count": 0, "fail_mode": True}
    ledger = _make_ledger()

    def _flaky_apply(rec: BrokerExecutionRecord) -> None:
        attempts["count"] += 1
        if attempts["fail_mode"]:
            raise RuntimeError("simulated disk/sqlite lock failure")
        _apply_to(ledger)(rec)

    fill = BrokerExecutionRecord("TRD-FAIL-1", "ORD-9", "AAPL.US", "BUY", 2, Decimal("100.00"), "2026-04-15T14:10:00+00:00")
    sync = ExecutionSyncService(
        db_path=tmp_path / "oms.db",
        gatekeeper=gk,
        fetch_executions=lambda: [fill],
        apply_fill_to_local_ledger=_flaky_apply,
        get_local_position_qty=_qty_of(ledger),
        max_write_retries=3,
        retry_backoff_sec=0.0,
    )

    reconcile_calls = {"count": 0}

    def _broker_state() -> dict[str, Any]:
        reconcile_calls["count"] += 1
        return {"positions": {"AAPL.US": 2}, "cash": {"USD": Decimal("99800.00")}}

    sup = RuntimeSafetySupervisor(
        gatekeeper=gk,
        reconciler=BrokerReconciler(gk),
        execution_sync=sync,
        fetch_local_state=lambda: {"positions": {s: lot.quantity for s, lot in ledger.positions.items()}, "cash": dict(ledger.cash)},
        fetch_broker_state=_broker_state,
    )

    # Tick at t=0: write fails after 3 retries -> reconcile MUST be paused & skipped (no false KillSwitch)
    t0 = 1_776_400_000.0
    rep1 = sup.run_cycle(now_epoch=t0)
    assert attempts["count"] == 3  # retried 3x
    assert rep1.execution_sync_ok is False
    assert rep1.reconcile_paused_due_to_sync_failure is True
    assert reconcile_calls["count"] == 0  # reconcile skipped!
    assert gk.get_status()["kill_switch_active"] is False
    assert sup.get_status()["execution_sync"]["reconcile_paused_due_to_sync_failure"] is True
    assert any("期间止损提案" in m and "需人工处理" in m for m in telegram_outbox)

    # Tick at t=+605s (> 600s escalation threshold) -> MUST escalate to EXECUTION_SYNC_TIMEOUT_ESCALATED + Telegram alert!
    rep2 = sup.run_cycle(now_epoch=t0 + 605.0)
    assert rep2.reconcile_paused_due_to_sync_failure is True
    assert reconcile_calls["count"] == 0
    assert sup.get_status()["execution_sync"]["escalated"] is True
    assert any("EXECUTION_SYNC_TIMEOUT_ESCALATED" in m for m in telegram_outbox)
    esc_events = gk.store.list_events(event_type="EXECUTION_SYNC_TIMEOUT_ESCALATED")
    assert len(esc_events) == 1
    assert "期间止损提案" in str(esc_events[0]["payload"])
    assert any("EXECUTION_SYNC_TIMEOUT_ESCALATED" in m and "需人工处理" in m for m in telegram_outbox)

    # Now write recovers -> sync applies fill BEFORE reconcile -> reconcile runs & MATCHES!
    attempts["fail_mode"] = False
    rep3 = sup.run_cycle(now_epoch=t0 + 660.0)
    assert rep3.execution_sync_ok is True
    assert rep3.execution_sync_applied == 1
    assert rep3.reconcile_paused_due_to_sync_failure is False
    assert reconcile_calls["count"] == 1
    assert rep3.reconcile_matched is True
    assert sup.get_status()["execution_sync"]["reconcile_paused_due_to_sync_failure"] is False


def test_execution_sync_books_real_charge_detail_fee(tmp_path: Path) -> None:
    gk = SafetyGatekeeper(tmp_path / "safety_fee.db", env_trading_mode="paper")
    ledger = _make_ledger()
    fill = BrokerExecutionRecord(
        "TRD-FEE-1",
        "ORD-FEE-1",
        "AAPL.US",
        "BUY",
        5,
        Decimal("100.00"),
        "2026-04-15T14:20:00+00:00",
        fee=Decimal("2.49"),
        fee_source="ORDER_DETAIL_CHARGE_DETAIL",
    )
    sync = ExecutionSyncService(
        db_path=tmp_path / "oms_fee.db",
        gatekeeper=gk,
        fetch_executions=lambda: [fill],
        apply_fill_to_local_ledger=_apply_to(ledger),
        get_local_position_qty=_qty_of(ledger),
    )
    rep = sync.sync_once(now_epoch=2000.0)
    assert rep.ok is True
    assert rep.applied_count == 1
    # 100000 - (5 * 100 + 2.49) = 99497.51
    assert ledger.cash[Currency.USD] == Decimal("99497.51")


def test_execution_sync_rejects_unknown_currency_suffix_and_pauses_reconcile(tmp_path: Path) -> None:
    gk = SafetyGatekeeper(tmp_path / "safety_ccy.db", env_trading_mode="paper")
    ledger = _make_ledger()
    bad_fill = BrokerExecutionRecord(
        "TRD-SG-1",
        "ORD-SG-1",
        "D05.SG",  # Unsupported suffix; currency omitted
        "BUY",
        10,
        Decimal("30.00"),
        "2026-04-15T14:25:00+00:00",
        currency=None,
    )
    sync = ExecutionSyncService(
        db_path=tmp_path / "oms_ccy.db",
        gatekeeper=gk,
        fetch_executions=lambda: [bad_fill],
        apply_fill_to_local_ledger=_apply_to(ledger),
        get_local_position_qty=_qty_of(ledger),
    )
    rep = sync.sync_once(now_epoch=3000.0)
    assert rep.ok is False
    assert rep.reconcile_paused is True
    assert rep.applied_count == 0
    assert len(gk.store.list_events(event_type="EXECUTION_SYNC_UNKNOWN_CURRENCY", severity="ALERT")) == 1
    assert ledger.cash[Currency.USD] == Decimal("100000.00")


def test_execution_sync_rejects_unknown_side_and_pauses_reconcile(tmp_path: Path) -> None:
    gk = SafetyGatekeeper(tmp_path / "safety_side.db", env_trading_mode="paper")
    ledger = _make_ledger()
    bad_side_fill = BrokerExecutionRecord(
        "TRD-UNK-1",
        "ORD-UNK-1",
        "AAPL.US",
        "UNKNOWN",  # Cross-day history_executions where side could not be resolved
        5,
        Decimal("100.00"),
        "2026-04-15T14:30:00+00:00",
    )
    sync = ExecutionSyncService(
        db_path=tmp_path / "oms_side.db",
        gatekeeper=gk,
        fetch_executions=lambda: [bad_side_fill],
        apply_fill_to_local_ledger=_apply_to(ledger),
        get_local_position_qty=_qty_of(ledger),
    )
    rep = sync.sync_once(now_epoch=4000.0)
    assert rep.ok is False
    assert rep.reconcile_paused is True
    assert rep.applied_count == 0
    assert len(gk.store.list_events(event_type="EXECUTION_SYNC_UNKNOWN_SIDE", severity="ALERT")) == 1
    assert _qty_of(ledger)("AAPL.US") == 0
