"""FastAPI routes for AQTS v4 Global Safety Foundation (KillSwitch, Policy, Risk Gate, Immutable Audit)."""

from __future__ import annotations

import hmac
import os
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from aqts_core.alert_config_store import EncryptedAlertConfigStore, mask_secret_tail
from aqts_core.alerts import TelegramAlertDispatcher, sanitize_alert_message
from aqts_core.types import Market
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    OrderProposal,
    PaperAccountIdentity,
    PaperModeViolationError,
    ProposalAction,
    ProtectedModuleViolationError,
    SafetyGatekeeper,
)


class KillSwitchTriggerReq(BaseModel):
    reason: str = Field(default="MANUAL_KILL_SWITCH", max_length=200)
    cancel_open_orders: bool = True


class EmergencyFlattenReq(BaseModel):
    confirmation: str = Field(..., min_length=1, max_length=100)


class KillSwitchResetReq(BaseModel):
    confirmation: str = Field(..., min_length=1, max_length=64)


class SafetyPolicyUpdateReq(BaseModel):
    dry_run: bool | None = None
    allow_short: bool | None = None
    max_short_exposure_weight: str | None = None
    max_single_symbol_weight: str | None = None
    max_total_exposure_weight: str | None = None
    max_single_order_notional: str | None = None
    max_daily_orders: int | None = None
    max_orders_per_minute: int | None = None
    max_daily_loss_pct: str | None = None
    max_quote_age_seconds: int | None = None
    quote_feed_stall_seconds: int | None = None
    max_price_deviation_pct: str | None = None
    risk_per_trade_pct: str | None = None
    reconcile_qty_tolerance_shares: int | None = None
    reconcile_cash_tolerance_abs: str | None = None
    reconcile_consecutive_mismatches_to_halt: int | None = None
    execution_sync_freeze_escalation_seconds: int | None = None
    max_locked_validation_uses: int | None = None
    stop_loss_idempotency_tier_step_bps: int | None = None
    operator_auth_max_failures: int | None = None
    operator_auth_lockout_seconds: int | None = None
    allowed_symbols: list[str] | None = None
    trading_mode: str | None = None
    allow_margin: bool | None = None


class AlertConfigUpdateReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bot_token: str = Field(default="", max_length=256, repr=False)
    chat_id: str = Field(..., min_length=1, max_length=64)
    operator_password: str = Field(..., min_length=1, max_length=256, repr=False)


class AlertTestReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator_password: str = Field(default="", max_length=256, repr=False)


_DEFAULT_ALLOWED_ORIGINS = frozenset(
    {
        "https://aqts.quoriva.eu.cc",
        "http://127.0.0.1:8010",
        "http://localhost:8010",
        "http://testserver",
    }
)


def _allowed_origins() -> frozenset[str]:
    raw = os.environ.get("AQTS_ALLOWED_ORIGINS", "").strip()
    if not raw:
        return _DEFAULT_ALLOWED_ORIGINS
    return frozenset(x.strip().rstrip("/") for x in raw.split(",") if x.strip())


def _origin_base(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _enforce_alert_mutation_guards(
    request: Request,
    gatekeeper: SafetyGatekeeper,
    operator_password: str,
) -> None:
    """Enforce CSRF header + Origin allowlist + Scheme A (X-AQTS-Proxy-Secret) + Scheme C (scrypt password)."""
    csrf = request.headers.get("x-aqts-csrf", "").strip()
    if csrf != "1":
        raise HTTPException(status_code=403, detail="CSRF 校验失败：缺少 X-AQTS-CSRF 请求头。")

    raw_origin = (
        request.headers.get("origin", "").strip()
        or request.headers.get("referer", "").strip()
    )
    origin = _origin_base(raw_origin)
    if not origin or origin not in _allowed_origins():
        raise HTTPException(
            status_code=403,
            detail=f"Origin 校验失败：不允许的来源 ({origin or 'missing'})。",
        )

    expected_proxy = os.environ.get("AQTS_PROXY_SHARED_SECRET", "").strip()
    got_proxy = request.headers.get("x-aqts-proxy-secret", "").strip()
    if not expected_proxy or not got_proxy or not hmac.compare_digest(got_proxy, expected_proxy):
        gatekeeper.store.append_event(
            event_type="ALERT_CONFIG_DIRECT_ACCESS_BLOCKED",
            actor="alert_guard",
            severity="ALERT",
            payload={"path": request.url.path, "reason": "missing_or_invalid_proxy_secret"},
        )
        raise HTTPException(
            status_code=403,
            detail="拒绝直连访问：缺少有效的反向代理内部鉴权头。",
        )

    try:
        gatekeeper.verify_and_record_operator_auth(operator_password)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


class EvaluateProposalReq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    market: str = "US"
    action: str = "BUY"
    quantity: int = 1
    order_price: str = "100.00"
    lot_size: int = 1
    strategy_id: str = "ai_decision"
    reason: str = ""
    client_order_id: str | None = None
    account_nav: str = "100000.00"
    available_cash: str = "100000.00"
    current_symbol_mv: str = "0.00"
    current_total_long_mv: str = "0.00"
    current_total_short_mv: str = "0.00"
    current_symbol_qty: int = 0
    current_symbol_short_qty: int = 0
    current_daily_loss_pct: str = "0.00"
    daily_orders_used: int = 0


def _dec(raw: str, name: str) -> Decimal:
    try:
        v = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid decimal for {name}") from exc
    if not v.is_finite():
        raise HTTPException(status_code=400, detail=f"Non-finite decimal for {name}")
    return v


def create_safety_router(
    gatekeeper: SafetyGatekeeper,
    supervisor: Any | None = None,
    alert_config_store: EncryptedAlertConfigStore | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v4/safety", tags=["safety-v4"])

    @router.get("/status")
    def get_safety_status() -> dict[str, Any]:
        return gatekeeper.get_status()

    @router.post("/kill-switch")
    def trigger_kill_switch(req: KillSwitchTriggerReq) -> dict[str, Any]:
        result = gatekeeper.trigger_kill_switch_with_cancel(
            req.reason,
            actor="operator",
            cancel_open_orders=req.cancel_open_orders,
        )
        return {**result, "status": gatekeeper.get_status()}

    @router.post("/emergency-flatten")
    def emergency_flatten(req: EmergencyFlattenReq) -> dict[str, Any]:
        try:
            return gatekeeper.request_emergency_flatten(req.confirmation, actor="operator")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @router.post("/kill-switch/reset")
    def reset_kill_switch(req: KillSwitchResetReq) -> dict[str, Any]:
        try:
            audit_id = gatekeeper.reset_kill_switch(req.confirmation, actor="operator")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return {"audit_id": audit_id, "status": gatekeeper.get_status()}

    @router.put("/policy")
    def update_safety_policy(req: SafetyPolicyUpdateReq) -> dict[str, Any]:
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        try:
            policy = gatekeeper.update_policy(updates, actor="operator")
        except (PaperModeViolationError, ProtectedModuleViolationError) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, InvalidOperation) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"policy": policy.to_dict(), "status": gatekeeper.get_status()}

    @router.post("/evaluate-proposal")
    def evaluate_proposal(req: EvaluateProposalReq) -> dict[str, Any]:
        try:
            mkt = Market(req.market.strip().upper())
            act = ProposalAction(req.action.strip().upper())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        prop = OrderProposal(
            symbol=req.symbol,
            market=mkt,
            action=act,
            quantity=req.quantity,
            order_price=_dec(req.order_price, "order_price"),
            lot_size=req.lot_size,
            strategy_id=req.strategy_id,
            reason=req.reason,
            actor="ai_agent",
            client_order_id=req.client_order_id,
        )
        snap = AccountRiskSnapshot(
            account_nav=_dec(req.account_nav, "account_nav"),
            available_cash=_dec(req.available_cash, "available_cash"),
            current_symbol_mv=_dec(req.current_symbol_mv, "current_symbol_mv"),
            current_total_long_mv=_dec(req.current_total_long_mv, "current_total_long_mv"),
            current_total_short_mv=_dec(req.current_total_short_mv, "current_total_short_mv"),
            current_symbol_qty=req.current_symbol_qty,
            current_symbol_short_qty=req.current_symbol_short_qty,
            current_daily_loss_pct=_dec(req.current_daily_loss_pct, "current_daily_loss_pct"),
            daily_orders_used=req.daily_orders_used,
        )
        acct = PaperAccountIdentity()
        res = gatekeeper.evaluate_proposal(prop, snap, acct)
        return {
            "audit_id": res.audit_id,
            "decision": res.decision.value,
            "approved_quantity": res.approved_quantity,
            "original_quantity": res.original_quantity,
            "reasons": list(res.reasons),
            "alert_triggered": res.alert_triggered,
            "dry_run": res.dry_run,
            "dispatched_to_broker": res.dispatched_to_broker,
            "evaluated_at_utc": res.evaluated_at_utc,
        }

    @router.get("/audit")
    def list_audit_events(
        limit: int = Query(default=100, ge=1, le=500),
        event_type: str | None = None,
        severity: str | None = None,
    ) -> dict[str, Any]:
        chain_ok, total = gatekeeper.store.verify_chain()
        return {
            "chain_valid": chain_ok,
            "total_events": total,
            "events": gatekeeper.store.list_events(
                limit=limit, event_type=event_type, severity=severity
            ),
        }

    @router.get("/alerts/config")
    def get_alert_config() -> dict[str, Any]:
        if alert_config_store is not None:
            return alert_config_store.get_public_config()
        dispatcher = getattr(gatekeeper, "_alert_dispatcher", None)
        configured = bool(dispatcher and getattr(dispatcher, "is_configured", False))
        return {
            "channel": "telegram",
            "state": "never_tested" if configured else "unconfigured",
            "label_zh": "从未测试" if configured else "未配置",
            "configured": configured,
            "decrypt_failed": False,
            "active_source": "env_fallback" if configured else "none",
            "env_fallback_present": configured,
            "conflict_note": "",
            "bot_token_masked": "",
            "chat_id_masked": "",
            "last_test_status": "never_tested",
            "last_test_at_utc": None,
            "last_test_error": None,
        }

    @router.put("/alerts/config")
    def update_alert_config(req: AlertConfigUpdateReq, request: Request) -> dict[str, Any]:
        if alert_config_store is None:
            raise HTTPException(status_code=503, detail="EncryptedAlertConfigStore is not configured.")
        _enforce_alert_mutation_guards(request, gatekeeper, req.operator_password)

        prev = alert_config_store.resolve()
        new_cid = req.chat_id.strip()
        new_tok = req.bot_token.strip()
        if not new_tok:
            if prev.settings_bot_token:
                new_tok = prev.settings_bot_token
            else:
                raise HTTPException(
                    status_code=400,
                    detail="首次配置必须填写完整的 Telegram Bot Token。",
                )

        old_tok = prev.bot_token
        old_cid = prev.chat_id
        if old_tok and old_cid and new_cid != old_cid:
            old_disp = TelegramAlertDispatcher(
                bot_token=old_tok,
                chat_id=old_cid,
                audit_store=gatekeeper.store,
                max_retries=2,
                retry_backoff_sec=0.0,
            )
            old_disp.send_alert(
                event_type="ALERT_TARGET_CHANGED",
                severity="ALERT",
                summary=f"高风险操作提醒：告警接收目标已被修改（新目标尾号 {mask_secret_tail(new_cid)}），后续告警将发往新目标。",
                metadata={
                    "old_chat_masked": mask_secret_tail(old_cid),
                    "new_chat_masked": mask_secret_tail(new_cid),
                },
            )
            gatekeeper.store.append_event(
                event_type="ALERT_TARGET_CHANGED",
                actor="operator",
                severity="ALERT",
                payload={
                    "old_chat_masked": mask_secret_tail(old_cid),
                    "new_chat_masked": mask_secret_tail(new_cid),
                },
            )

        try:
            alert_config_store.save_encrypted(bot_token=new_tok, chat_id=new_cid)
        except Exception as exc:
            safe_err = sanitize_alert_message(
                f"{type(exc).__name__}: {exc}", extra_secrets=(new_tok, req.operator_password)
            )
            raise HTTPException(status_code=503, detail=safe_err) from exc

        new_disp = alert_config_store.build_dispatcher()
        gatekeeper.set_alert_dispatcher(new_disp)
        gatekeeper.store.append_event(
            event_type="ALERT_CONFIG_UPDATED",
            actor="operator",
            severity="INFO",
            payload={
                "channel": "telegram",
                "bot_token_masked": mask_secret_tail(new_tok),
                "chat_id_masked": mask_secret_tail(new_cid),
                "encrypted_at_rest": True,
            },
        )
        return {"ok": True, "config": alert_config_store.get_public_config()}

    @router.post("/alerts/test")
    def send_test_alert(request: Request, req: AlertTestReq | None = None) -> dict[str, Any]:
        if alert_config_store is not None:
            pwd = req.operator_password if req is not None else ""
            _enforce_alert_mutation_guards(request, gatekeeper, pwd)
            dispatcher = alert_config_store.build_dispatcher()
            gatekeeper.set_alert_dispatcher(dispatcher)
        else:
            dispatcher = getattr(gatekeeper, "_alert_dispatcher", None)

        if dispatcher is None:
            raise HTTPException(status_code=503, detail="Telegram alert dispatcher is not configured.")
        res = dispatcher.send_alert(
            event_type="ALERT_CHANNEL_SELF_TEST",
            severity="INFO",
            summary="AQTS Paper Trading Telegram alert self-test",
            metadata={"mode": "paper"},
        )
        if alert_config_store is not None:
            alert_config_store.record_test_result(ok=res.delivered, error=res.error)
        return {
            "delivered": res.delivered,
            "channel": res.channel,
            "attempts": res.attempts,
            "error": res.error,
            "audit_id": res.audit_id,
            "alert_health": (
                alert_config_store.get_public_config() if alert_config_store is not None else None
            ),
        }

    @router.get("/supervisor/status")
    def get_supervisor_status() -> dict[str, Any]:
        if supervisor is None:
            return {"configured": False}
        return {"configured": True, **supervisor.get_status()}

    @router.post("/supervisor/tick")
    def run_supervisor_tick() -> dict[str, Any]:
        if supervisor is None:
            raise HTTPException(status_code=503, detail="RuntimeSafetySupervisor is not configured.")
        return supervisor.run_cycle().to_dict()

    return router
