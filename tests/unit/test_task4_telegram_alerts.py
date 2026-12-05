from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from aqts_core.alerts import TelegramAlertDispatcher, sanitize_alert_message
from aqts_core.types import Market
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    GateDecision,
    ImmutableAuditStore,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    SafetyGatekeeper,
)


def test_sanitize_alert_message_strips_secrets_accounts_and_amounts() -> None:
    raw = (
        "Alert for lb_papertrading_99886299 with api_key=abc123456789 "
        "bot12345678:AAH_super_secret_token_value_12345 "
        "nav=250000.50 cash=$180,420.00 HKD 500000 notional=19500.00 loss=3.5%"
    )
    cleaned = sanitize_alert_message(raw, extra_secrets=("AAH_super_secret_token_value_12345",))
    assert "lb_papertrading_99886299" not in cleaned
    assert "abc123456789" not in cleaned
    assert "AAH_super_secret_token_value_12345" not in cleaned
    assert "250000.50" not in cleaned
    assert "180,420.00" not in cleaned
    assert "500000" not in cleaned
    assert "19500.00" not in cleaned
    # Operational percentage / context remains readable
    assert "3.5%" in cleaned
    assert "[REDACTED_AMOUNT]" in cleaned
    assert "[REDACTED_ACCOUNT]" in cleaned


def test_telegram_dispatcher_retries_then_succeeds(tmp_path: Path) -> None:
    store = ImmutableAuditStore(tmp_path / "audit.db")
    calls: list[tuple[str, dict[str, Any]]] = []

    def flaky_post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        calls.append((url, payload))
        if len(calls) < 3:
            raise TimeoutError("transient timeout")
        return 200, '{"ok": true, "result": {"message_id": 42}}'

    dispatcher = TelegramAlertDispatcher(
        bot_token="123456789:TEST_TOKEN_SECRET_XYZ987654321",
        chat_id="-1001234567890",
        audit_store=store,
        max_retries=3,
        retry_backoff_sec=0.0,
        http_post=flaky_post,
    )
    res = dispatcher.send_alert(
        event_type="KILL_SWITCH_TRIGGERED",
        severity="ALERT",
        summary="KillSwitch triggered on AAPL.US with nav=500000.00",
        metadata={"symbol": "AAPL.US", "account_nav": "500000.00", "api_key": "secret123"},
    )
    assert res.delivered is True
    assert res.channel == "telegram"
    assert res.attempts == 3
    assert "500000.00" not in res.sanitized_text
    assert "secret123" not in res.sanitized_text
    assert "AAPL.US" in res.sanitized_text
    delivered_events = store.list_events(event_type="ALERT_DELIVERED")
    assert len(delivered_events) == 1


def test_telegram_dispatcher_logs_audit_on_permanent_failure_without_leaking_token(tmp_path: Path) -> None:
    store = ImmutableAuditStore(tmp_path / "audit.db")
    secret_token = "987654321:SUPER_SECRET_BOT_TOKEN_DO_NOT_LEAK"

    def always_fail(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        raise ConnectionError(f"failed reaching {url}")

    dispatcher = TelegramAlertDispatcher(
        bot_token=secret_token,
        chat_id="999888777",
        audit_store=store,
        max_retries=3,
        retry_backoff_sec=0.0,
        http_post=always_fail,
    )
    res = dispatcher.send_alert(
        event_type="DAILY_LOSS_CIRCUIT_BREAKER",
        severity="ALERT",
        summary="Daily loss breached 3.5%",
    )
    assert res.delivered is False
    assert res.attempts == 3
    assert res.audit_id is not None
    assert secret_token not in (res.error or "")

    failed_events = store.list_events(event_type="ALERT_DELIVERY_FAILED", severity="ALERT")
    assert len(failed_events) == 1
    payload_str = str(failed_events[0]["payload"])
    assert secret_token not in payload_str
    assert "DAILY_LOSS_CIRCUIT_BREAKER" in payload_str


def test_telegram_dispatcher_unconfigured_logs_failure(tmp_path: Path) -> None:
    store = ImmutableAuditStore(tmp_path / "audit.db")
    dispatcher = TelegramAlertDispatcher(
        bot_token="",
        chat_id="",
        audit_store=store,
        max_retries=2,
        retry_backoff_sec=0.0,
    )
    res = dispatcher.send_alert(event_type="TEST_ALERT", summary="hello")
    assert res.delivered is False
    assert res.attempts == 0
    assert "TELEGRAM_NOT_CONFIGURED" in (res.error or "")
    assert len(store.list_events(event_type="ALERT_DELIVERY_FAILED")) == 1


def test_safety_gatekeeper_dispatches_telegram_alert_on_kill_switch_and_daily_loss(tmp_path: Path) -> None:
    sent_messages: list[str] = []

    def mock_post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        sent_messages.append(str(payload["text"]))
        return 200, '{"ok": true}'

    gk = SafetyGatekeeper(tmp_path / "safety.db", env_trading_mode="paper")
    dispatcher = TelegramAlertDispatcher(
        bot_token="111222333:MOCK_TOKEN_ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        chat_id="12345",
        audit_store=gk.store,
        max_retries=2,
        retry_backoff_sec=0.0,
        http_post=mock_post,
    )
    gk.set_alert_dispatcher(dispatcher)

    # 1) Daily loss circuit breaker triggers Telegram alert
    today = date(2026, 4, 15)
    gk.update_server_mtm(
        as_of_date=today,
        day_start_nav=Decimal("100000"),
        current_nav=Decimal("96000"),
        quote_heartbeat_epoch=datetime.now(UTC).timestamp(),
    )
    res = gk.evaluate_proposal(
        OrderProposal(
            symbol="AAPL.US",
            market=Market.US,
            action=ProposalAction.BUY,
            quantity=1,
            order_price=Decimal("150"),
            client_order_id="t4-loss-1",
        ),
        AccountRiskSnapshot(
            account_nav=Decimal("96000"),
            available_cash=Decimal("50000"),
            current_daily_loss_pct=Decimal("0.00"),
            as_of_date=today,
        ),
        PaperAccountIdentity(),
    )
    assert res.decision == GateDecision.FREEZE
    assert any("DAILY_LOSS_CIRCUIT_BREAKER" in m for m in sent_messages)

    # 2) KillSwitch triggers Telegram alert
    gk.trigger_kill_switch("TEST_KS_ALERT", actor="operator")
    assert any("KILL_SWITCH_TRIGGERED" in m and "TEST_KS_ALERT" in m for m in sent_messages)
