"""Task 10: Local E2E Drill verifying full runtime chain:
Trigger -> Reject/KillSwitch -> Auto-Cancel Open Orders -> Sanitized Telegram Alert -> Immutable Audit Log.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.alerts import TelegramAlertDispatcher
from aqts_core.types import Market
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    GateDecision,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    SafetyGatekeeper,
)
from aqts_trading.reconciler import BrokerReconciler, ReconciliationConfig
from aqts_trading.runtime_wiring import RuntimeSafetySupervisor


def _make_mock_telegram(store: Any, outbox: list[str]) -> TelegramAlertDispatcher:
    def _post(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
        outbox.append(str(payload["text"]))
        return 200, '{"ok": true, "result": {"message_id": 1}}'

    return TelegramAlertDispatcher(
        bot_token="123456789:MOCK_E2E_TELEGRAM_TOKEN_SECRET",
        chat_id="-100999888",
        audit_store=store,
        max_retries=2,
        retry_backoff_sec=0.0,
        http_post=_post,
    )


def test_e2e_scenario_1_daily_loss_over_3pct_triggers_killswitch_cancel_alert_audit(tmp_path: Path) -> None:
    open_orders = ["ORD-LOSS-1", "ORD-LOSS-2"]
    cancelled: list[str] = []
    telegram_outbox: list[str] = []

    gk = SafetyGatekeeper(
        tmp_path / "e2e_s1.db",
        env_trading_mode="paper",
        list_open_orders=lambda: list(open_orders),
        cancel_order=lambda oid: (cancelled.append(oid), open_orders.remove(oid)),
    )
    tg = _make_mock_telegram(gk.store, telegram_outbox)

    today = date(2026, 4, 15)
    now_ep = 1_776_200_000.0
    sup = RuntimeSafetySupervisor(
        gatekeeper=gk,
        alert_dispatcher=tg,
        fetch_nav_snapshot=lambda: {
            "as_of_date": today,
            "day_start_nav": Decimal("100000.00"),
            "current_nav": Decimal("96000.00"),  # -4.0% > 3.0% limit
        },
        fetch_quote_heartbeat=lambda: now_ep - 5.0,
    )

    report = sup.run_cycle(now_epoch=now_ep)
    assert report.mtm_daily_loss_pct == "0.0400"
    assert report.mtm_kill_switch_triggered is True
    assert cancelled == ["ORD-LOSS-1", "ORD-LOSS-2"]
    assert open_orders == []
    assert any("KILL_SWITCH_TRIGGERED" in m for m in telegram_outbox)
    # Sanitization verified: no token or raw NAV leaked
    assert all("MOCK_E2E_TELEGRAM_TOKEN_SECRET" not in m for m in telegram_outbox)

    # Subsequent proposal with spoofed 0% daily loss MUST be frozen
    res = gk.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("150"), client_order_id="e2e-s1-ord"),
        AccountRiskSnapshot(
            account_nav=Decimal("96000"),
            available_cash=Decimal("50000"),
            current_daily_loss_pct=Decimal("0.00"),
            as_of_date=today,
        ),
        PaperAccountIdentity(),
        now_epoch=now_ep + 1.0,
    )
    assert res.decision == GateDecision.FREEZE
    chain_ok, total = gk.store.verify_chain()
    assert chain_ok is True and total >= 4


def test_e2e_scenario_2_two_consecutive_position_mismatches_trigger_full_chain(tmp_path: Path) -> None:
    open_orders = ["ORD-REC-1"]
    cancelled: list[str] = []
    telegram_outbox: list[str] = []

    gk = SafetyGatekeeper(
        tmp_path / "e2e_s2.db",
        env_trading_mode="paper",
        list_open_orders=lambda: list(open_orders),
        cancel_order=lambda oid: (cancelled.append(oid), open_orders.remove(oid)),
    )
    tg = _make_mock_telegram(gk.store, telegram_outbox)
    rec = BrokerReconciler(
        gk,
        config=ReconciliationConfig(
            qty_tolerance_shares=0,
            cash_tolerance_abs=Decimal("10.00"),
            consecutive_mismatches_to_halt=2,
        ),
    )

    sup = RuntimeSafetySupervisor(
        gatekeeper=gk,
        reconciler=rec,
        alert_dispatcher=tg,
        fetch_local_state=lambda: {"positions": {"AAPL.US": 10}, "cash": {"USD": Decimal("50000.00")}},
        fetch_broker_state=lambda: {"positions": {"AAPL.US": 0}, "cash": {"USD": Decimal("50000.00")}},
    )

    # Tick 1: first mismatch -> logged, NO KillSwitch yet
    r1 = sup.run_cycle(now_epoch=1_776_200_100.0)
    assert r1.reconcile_matched is False
    assert r1.reconcile_consecutive_mismatches == 1
    assert r1.reconcile_kill_switch_triggered is False
    assert cancelled == []

    # Tick 2: second consecutive mismatch -> KillSwitch + cancel + Telegram alert + audit log
    r2 = sup.run_cycle(now_epoch=1_776_200_160.0)
    assert r2.reconcile_matched is False
    assert r2.reconcile_consecutive_mismatches == 2
    assert r2.reconcile_kill_switch_triggered is True
    assert cancelled == ["ORD-REC-1"]
    assert any("BROKER_RECONCILIATION_MISMATCH_STREAK:2" in m for m in telegram_outbox)

    audit_rec = gk.store.list_events(event_type="BROKER_RECONCILIATION")
    assert len(audit_rec) == 2
    assert audit_rec[0]["payload"]["local_positions"] == {"AAPL.US": 10}
    assert audit_rec[0]["payload"]["broker_positions"] == {}


def test_e2e_scenario_3_quote_feed_stall_over_120s_freezes_orders_and_alerts(tmp_path: Path) -> None:
    telegram_outbox: list[str] = []
    gk = SafetyGatekeeper(tmp_path / "e2e_s3.db", env_trading_mode="paper")
    tg = _make_mock_telegram(gk.store, telegram_outbox)

    now_ep = 1_776_200_500.0
    sup = RuntimeSafetySupervisor(
        gatekeeper=gk,
        alert_dispatcher=tg,
        fetch_quote_heartbeat=lambda: now_ep - 180.0,  # stalled 180s > 120s
    )

    report = sup.run_cycle(now_epoch=now_ep)
    assert report.quote_stalled is True
    assert report.quote_heartbeat_age_sec == 180.0
    assert any("QUOTE_FEED_STALLED" in m for m in telegram_outbox)

    # Incoming order MUST be frozen by SafetyGatekeeper
    res = gk.evaluate_proposal(
        OrderProposal("AAPL.US", Market.US, ProposalAction.BUY, 1, Decimal("150"), client_order_id="e2e-s3-ord"),
        AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
        PaperAccountIdentity(),
        now_epoch=now_ep + 1.0,
    )
    assert res.decision == GateDecision.FREEZE
    assert any("QUOTE_FEED_STALLED" in r for r in res.reasons)
    assert len(gk.store.list_events(event_type="QUOTE_FEED_STALLED")) >= 2


def test_fastapi_app_wires_runtime_safety_supervisor(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)
    resp = client.get("/api/v4/safety/supervisor/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["running_background"] is True  # Default ON without setting any env var
    assert body["wiring"]["nav_feed_wired"] is True
    assert body["wiring"]["quote_heartbeat_wired"] is True
    assert body["wiring"]["local_state_wired"] is True
    assert body["wiring"]["broker_state_wired"] is True
    assert body["wiring"]["alert_dispatcher_wired"] is True


def test_disabling_supervisor_loop_writes_audit_alert_and_dispatches_telegram(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("AQTS_ENABLE_SAFETY_SUPERVISOR_LOOP", "0")
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)
    status = client.get("/api/v4/safety/supervisor/status").json()
    assert status["running_background"] is False

    audit = client.get("/api/v4/safety/audit?severity=ALERT").json()
    event_types = [e["event_type"] for e in audit["events"]]
    assert "SAFETY_SUPERVISOR_DISABLED" in event_types
    # Alert dispatcher was invoked (logs ALERT_DELIVERY_FAILED when Telegram creds unset)
    assert "ALERT_DELIVERY_FAILED" in event_types or "ALERT_DELIVERED" in event_types


def test_sidecar_offline_prevents_alert_storm_and_false_killswitch(tmp_path: Path) -> None:
    telegram_outbox: list[str] = []
    gk = SafetyGatekeeper(tmp_path / "offline.db", env_trading_mode="paper")
    tg = _make_mock_telegram(gk.store, telegram_outbox)
    sidecar_up = {"flag": False}

    def _nav() -> dict[str, Any]:
        if not sidecar_up["flag"]:
            raise ConnectionRefusedError("[Errno 111] Connection refused: 127.0.0.1:8013")
        return {"as_of_date": date(2026, 4, 15), "day_start_nav": Decimal("100000"), "current_nav": Decimal("100000")}

    def _broker() -> dict[str, Any]:
        if not sidecar_up["flag"]:
            raise ConnectionRefusedError("[Errno 111] Connection refused: 127.0.0.1:8013")
        return {"positions": {}, "cash": {"USD": Decimal("100000")}}

    sup = RuntimeSafetySupervisor(
        gatekeeper=gk,
        alert_dispatcher=tg,
        fetch_nav_snapshot=_nav,
        fetch_local_state=lambda: {"positions": {}, "cash": {"USD": Decimal("100000")}},
        fetch_broker_state=_broker,
    )

    # 5 consecutive 60s ticks while sidecar is offline
    for i in range(5):
        rep = sup.run_cycle(now_epoch=1_776_300_000.0 + i * 60.0)
        assert rep.sidecar_offline is True
        assert rep.mtm_kill_switch_triggered is False
        assert rep.reconcile_kill_switch_triggered is False

    # ZERO false KillSwitch, ZERO mismatch streak, ONLY 1 audit & 1 Telegram notice (no storm!)
    assert gk.get_status()["kill_switch_active"] is False
    assert sup.reconciler.consecutive_mismatches == 0
    assert sup.get_status()["sidecar_offline_ticks"] == 5
    assert len(gk.store.list_events(event_type="SIDECAR_UNAVAILABLE")) == 1
    assert len(telegram_outbox) == 1

    # Sidecar comes back online -> clean recovery event
    sidecar_up["flag"] = True
    rep_ok = sup.run_cycle(now_epoch=1_776_300_360.0)
    assert rep_ok.sidecar_offline is False
    assert rep_ok.reconcile_matched is True
    assert len(gk.store.list_events(event_type="SIDECAR_RECOVERED")) == 1


def test_create_app_quote_heartbeat_uses_real_quote_hub_get_health(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from aqts_broker.contracts import BrokerAuthorizationError
    from aqts_broker.paper_sidecar_transport import HttpLongbridgePaperTransport
    from aqts_data.realtime_quotes import RealtimeQuoteHub

    monkeypatch.setenv("TRADING_MODE", "paper")
    monkeypatch.setenv("AQTS_RUNTIME_MODE", "SHADOW_ONLINE")
    monkeypatch.setenv("AQTS_ENABLE_SAFETY_SUPERVISOR_LOOP", "0")
    monkeypatch.setenv("AQTS_PAPER_SIDECAR_URL", "http://127.0.0.1:19999")
    monkeypatch.setattr(
        RealtimeQuoteHub,
        "_request_json",
        lambda self, method, path, **kw: {"connection_state": "CONNECTED"},
    )
    monkeypatch.setattr(
        HttpLongbridgePaperTransport,
        "fetch_account_summary",
        lambda self: (_ for _ in ()).throw(
            BrokerAuthorizationError("Paper sidecar unreachable at http://127.0.0.1:19999: Connection refused")
        ),
    )
    monkeypatch.setattr(
        HttpLongbridgePaperTransport,
        "fetch_executions",
        lambda self, **kw: (_ for _ in ()).throw(
            BrokerAuthorizationError("Paper sidecar unreachable at http://127.0.0.1:19999: Connection refused")
        ),
    )

    app = create_app(state_dir=tmp_path)
    client = TestClient(app)

    tick_resp = client.post("/api/v4/safety/supervisor/tick")
    assert tick_resp.status_code == 200
    rep = tick_resp.json()
    assert rep["sidecar_offline"] is True
    assert rep["quote_heartbeat_age_sec"] is not None
    assert rep["quote_stalled"] is False

    audit = client.get("/api/v4/safety/audit").json()
    event_types = [e["event_type"] for e in audit["events"]]
    assert "SUPERVISOR_QUOTE_HEARTBEAT_ERROR" not in event_types
    assert event_types.count("SIDECAR_UNAVAILABLE") == 1

    safety = client.get("/api/v4/safety/status").json()
    assert safety["kill_switch_active"] is False
    assert safety["audit_chain_valid"] is True

