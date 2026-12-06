"""Task 10: Runtime Safety Supervisor wiring MTM NAV, Quote Heartbeat, Broker Reconciliation, and Telegram Alerts."""

from __future__ import annotations

import threading
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from aqts_core.alerts import AlertDispatcherProtocol
from aqts_risk.safety_foundation import SafetyGatekeeper
from aqts_trading.reconciler import BrokerReconciler, ReconciliationConfig


def _is_connectivity_error(exc: Exception) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError, urllib.error.URLError, OSError)):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("connection refused", "timed out", "unreachable", "failed to connect", "errno 111")
    )


@dataclass(frozen=True)
class SupervisorTickReport:
    tick_at_utc: str
    mtm_daily_loss_pct: str | None
    mtm_kill_switch_triggered: bool
    quote_heartbeat_age_sec: float | None
    quote_stalled: bool
    reconcile_matched: bool | None
    reconcile_consecutive_mismatches: int
    reconcile_kill_switch_triggered: bool
    sidecar_offline: bool = False
    execution_sync_ok: bool | None = None
    execution_sync_applied: int = 0
    reconcile_paused_due_to_sync_failure: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick_at_utc": self.tick_at_utc,
            "mtm_daily_loss_pct": self.mtm_daily_loss_pct,
            "mtm_kill_switch_triggered": self.mtm_kill_switch_triggered,
            "quote_heartbeat_age_sec": self.quote_heartbeat_age_sec,
            "quote_stalled": self.quote_stalled,
            "reconcile_matched": self.reconcile_matched,
            "reconcile_consecutive_mismatches": self.reconcile_consecutive_mismatches,
            "reconcile_kill_switch_triggered": self.reconcile_kill_switch_triggered,
            "sidecar_offline": self.sidecar_offline,
            "execution_sync_ok": self.execution_sync_ok,
            "execution_sync_applied": self.execution_sync_applied,
            "reconcile_paused_due_to_sync_failure": self.reconcile_paused_due_to_sync_failure,
        }


class RuntimeSafetySupervisor:
    """Periodic safety supervisor wiring Task 3/4/5/6 into live paper runtime."""

    def __init__(
        self,
        *,
        gatekeeper: SafetyGatekeeper,
        reconciler: BrokerReconciler | None = None,
        execution_sync: Any | None = None,
        alert_dispatcher: AlertDispatcherProtocol | None = None,
        fetch_nav_snapshot: Callable[[], dict[str, Any] | None] | None = None,
        fetch_quote_heartbeat: Callable[[], float | None] | None = None,
        fetch_local_state: Callable[[], dict[str, Any] | None] | None = None,
        fetch_broker_state: Callable[[], dict[str, Any] | None] | None = None,
        interval_seconds: float = 60.0,
    ) -> None:
        self.gatekeeper = gatekeeper
        self.reconciler = reconciler or BrokerReconciler(gatekeeper, config=ReconciliationConfig())
        self.execution_sync = execution_sync
        if alert_dispatcher is not None:
            self.gatekeeper.set_alert_dispatcher(alert_dispatcher)
        self._fetch_nav_snapshot = fetch_nav_snapshot
        self._fetch_quote_heartbeat = fetch_quote_heartbeat
        self._fetch_local_state = fetch_local_state
        self._fetch_broker_state = fetch_broker_state
        self._interval_seconds = max(1.0, float(interval_seconds))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_report: SupervisorTickReport | None = None
        self._tick_count = 0
        self._quote_stall_alerted = False
        self._sidecar_offline = False
        self._sidecar_offline_ticks = 0

    def get_status(self) -> dict[str, Any]:
        return {
            "running_background": self._thread is not None and self._thread.is_alive(),
            "interval_seconds": self._interval_seconds,
            "tick_count": self._tick_count,
            "sidecar_offline": self._sidecar_offline,
            "sidecar_offline_ticks": self._sidecar_offline_ticks,
            "execution_sync": self.execution_sync.get_status() if self.execution_sync is not None else None,
            "last_report": self._last_report.to_dict() if self._last_report else None,
            "wiring": {
                "nav_feed_wired": self._fetch_nav_snapshot is not None,
                "quote_heartbeat_wired": self._fetch_quote_heartbeat is not None,
                "execution_sync_wired": self.execution_sync is not None,
                "local_state_wired": self._fetch_local_state is not None,
                "broker_state_wired": self._fetch_broker_state is not None,
                "alert_dispatcher_wired": getattr(self.gatekeeper, "_alert_dispatcher", None) is not None,
            },
        }

    def run_cycle(self, *, now_epoch: float | None = None) -> SupervisorTickReport:
        now_dt = datetime.now(UTC)
        cur_epoch = now_epoch if now_epoch is not None else now_dt.timestamp()
        mtm_loss_pct: Decimal | None = None
        mtm_ks = False
        hb_age: float | None = None
        quote_stalled = False
        rec_matched: bool | None = None
        rec_ks = False
        tick_saw_sidecar_offline = False
        tick_saw_sidecar_online = False

        def _note_sidecar_offline(source: str, exc: Exception) -> None:
            nonlocal tick_saw_sidecar_offline
            tick_saw_sidecar_offline = True
            if not self._sidecar_offline:
                self._sidecar_offline = True
                audit_id = self.gatekeeper.store.append_event(
                    event_type="SIDECAR_UNAVAILABLE",
                    actor="runtime_supervisor",
                    severity="WARN",
                    payload={
                        "source": source,
                        "error": f"{type(exc).__name__}: {exc}",
                        "kill_switch_triggered": False,
                        "note": "Sidecar offline; MTM & reconciliation skipped until recovery (edge-triggered, no alert storm).",
                    },
                )
                self.gatekeeper._emit_alert(
                    event_type="SIDECAR_UNAVAILABLE",
                    summary="Paper trade sidecar is offline; MTM & reconciliation paused (no KillSwitch triggered).",
                    metadata={"source": source, "audit_id": audit_id},
                )

        # 1) Fetch quote heartbeat
        hb_epoch: float | None = None
        if self._fetch_quote_heartbeat is not None:
            try:
                hb_epoch = self._fetch_quote_heartbeat()
                if hb_epoch is not None:
                    self.gatekeeper._last_quote_heartbeat_epoch = hb_epoch
            except Exception as exc:
                self.gatekeeper.store.append_event(
                    event_type="SUPERVISOR_QUOTE_HEARTBEAT_ERROR",
                    actor="runtime_supervisor",
                    severity="ALERT",
                    payload={"error": f"{type(exc).__name__}: {exc}"},
                )

        # 2) Fetch NAV snapshot and feed server-authoritative MTM
        if self._fetch_nav_snapshot is not None:
            try:
                nav_snap = self._fetch_nav_snapshot()
                tick_saw_sidecar_online = True
                if nav_snap and nav_snap.get("current_nav") is not None:
                    as_of = nav_snap.get("as_of_date") or now_dt.date()
                    if isinstance(as_of, str):
                        as_of = date.fromisoformat(as_of)
                    cur_nav = Decimal(str(nav_snap["current_nav"]))
                    start_nav = (
                        Decimal(str(nav_snap["day_start_nav"]))
                        if nav_snap.get("day_start_nav") is not None
                        else None
                    )
                    mtm_loss_pct = self.gatekeeper.update_server_mtm(
                        as_of_date=as_of,
                        current_nav=cur_nav,
                        day_start_nav=start_nav,
                        quote_heartbeat_epoch=hb_epoch,
                    )
                    if mtm_loss_pct >= self.gatekeeper.policy.max_daily_loss_pct:
                        self.gatekeeper.trigger_kill_switch_with_cancel(
                            f"SERVER_MTM_DAILY_LOSS_BREACHED:{mtm_loss_pct}>={self.gatekeeper.policy.max_daily_loss_pct}",
                            actor="runtime_supervisor",
                        )
                        mtm_ks = True
            except Exception as exc:
                if _is_connectivity_error(exc):
                    _note_sidecar_offline("mtm_nav", exc)
                else:
                    self.gatekeeper.store.append_event(
                        event_type="SUPERVISOR_MTM_ERROR",
                        actor="runtime_supervisor",
                        severity="ALERT",
                        payload={"error": f"{type(exc).__name__}: {exc}"},
                    )

        # 3) Quote feed stall detection (> quote_feed_stall_seconds)
        effective_hb = self.gatekeeper._last_quote_heartbeat_epoch
        if effective_hb is not None:
            hb_age = round(max(0.0, cur_epoch - effective_hb), 2)
            if hb_age > self.gatekeeper.policy.quote_feed_stall_seconds:
                quote_stalled = True
                if not self._quote_stall_alerted:
                    self._quote_stall_alerted = True
                    audit_id = self.gatekeeper.store.append_event(
                        event_type="QUOTE_FEED_STALLED",
                        actor="runtime_supervisor",
                        severity="ALERT",
                        payload={
                            "heartbeat_age_sec": hb_age,
                            "threshold_sec": self.gatekeeper.policy.quote_feed_stall_seconds,
                        },
                    )
                    self.gatekeeper._emit_alert(
                        event_type="QUOTE_FEED_STALLED",
                        summary=f"Quote feed stalled for {hb_age}s (threshold {self.gatekeeper.policy.quote_feed_stall_seconds}s); new orders frozen",
                        metadata={"heartbeat_age_sec": hb_age, "audit_id": audit_id},
                    )
            else:
                self._quote_stall_alerted = False

        # 4) Execution Sync MUST run BEFORE Reconciliation; reconcile ONLY runs if sync succeeds!
        exec_sync_ok: bool | None = None
        exec_sync_applied = 0
        reconcile_paused_due_to_sync = False
        if self.execution_sync is not None:
            try:
                sync_rep = self.execution_sync.sync_once(now_epoch=cur_epoch)
                tick_saw_sidecar_online = True
                exec_sync_ok = sync_rep.ok
                exec_sync_applied = sync_rep.applied_count
                reconcile_paused_due_to_sync = sync_rep.reconcile_paused
            except Exception as exc:
                if _is_connectivity_error(exc):
                    _note_sidecar_offline("execution_sync", exc)
                    reconcile_paused_due_to_sync = True
                else:
                    exec_sync_ok = False
                    reconcile_paused_due_to_sync = True
                    self.gatekeeper.store.append_event(
                        event_type="EXECUTION_SYNC_FAILED",
                        actor="runtime_supervisor",
                        severity="ALERT",
                        payload={"error": f"{type(exc).__name__}: {exc}", "reconcile_paused": True},
                    )

        # 5) Broker vs Local Reconciliation (ONLY when execution sync succeeded / not paused)
        if (
            not reconcile_paused_due_to_sync
            and self._fetch_local_state is not None
            and self._fetch_broker_state is not None
        ):
            try:
                local_st = self._fetch_local_state()
                broker_st = self._fetch_broker_state()
                tick_saw_sidecar_online = True
                if local_st is not None and broker_st is not None:
                    res = self.reconciler.reconcile_once(
                        local_positions=local_st.get("positions", {}),
                        broker_positions=broker_st.get("positions", {}),
                        local_cash=local_st.get("cash", {}),
                        broker_cash=broker_st.get("cash", {}),
                    )
                    rec_matched = res.matched
                    rec_ks = res.kill_switch_triggered
            except Exception as exc:
                if _is_connectivity_error(exc):
                    _note_sidecar_offline("reconcile", exc)
                else:
                    self.gatekeeper.store.append_event(
                        event_type="SUPERVISOR_RECONCILE_ERROR",
                        actor="runtime_supervisor",
                        severity="ALERT",
                        payload={"error": f"{type(exc).__name__}: {exc}"},
                    )

        if tick_saw_sidecar_offline:
            self._sidecar_offline_ticks += 1
        elif tick_saw_sidecar_online and self._sidecar_offline:
            prev_ticks = self._sidecar_offline_ticks
            self._sidecar_offline = False
            self._sidecar_offline_ticks = 0
            self.gatekeeper.store.append_event(
                event_type="SIDECAR_RECOVERED",
                actor="runtime_supervisor",
                severity="INFO",
                payload={"offline_ticks_elapsed": prev_ticks},
            )

        self._tick_count += 1
        report = SupervisorTickReport(
            tick_at_utc=now_dt.isoformat(),
            mtm_daily_loss_pct=str(mtm_loss_pct) if mtm_loss_pct is not None else None,
            mtm_kill_switch_triggered=mtm_ks,
            quote_heartbeat_age_sec=hb_age,
            quote_stalled=quote_stalled,
            reconcile_matched=rec_matched,
            reconcile_consecutive_mismatches=self.reconciler.consecutive_mismatches,
            reconcile_kill_switch_triggered=rec_ks,
            sidecar_offline=self._sidecar_offline,
            execution_sync_ok=exec_sync_ok,
            execution_sync_applied=exec_sync_applied,
            reconcile_paused_due_to_sync_failure=reconcile_paused_due_to_sync,
        )
        self._last_report = report
        return report

    def start_background_loop(self, *, initial_delay_seconds: float = 5.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        delay = max(0.0, float(initial_delay_seconds))

        def _loop() -> None:
            if delay > 0.0 and self._stop_event.wait(delay):
                return
            while not self._stop_event.is_set():
                try:
                    self.run_cycle()
                except Exception:
                    pass
                self._stop_event.wait(self._interval_seconds)

        self._thread = threading.Thread(
            target=_loop, name="aqts-safety-supervisor", daemon=True
        )
        self._thread.start()

    def stop_background_loop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
