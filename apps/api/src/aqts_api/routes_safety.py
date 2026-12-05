"""FastAPI routes for AQTS v4 Global Safety Foundation (KillSwitch, Policy, Risk Gate, Immutable Audit)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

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
    allowed_symbols: list[str] | None = None
    trading_mode: str | None = None
    allow_margin: bool | None = None


class EvaluateProposalReq(BaseModel):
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


def create_safety_router(gatekeeper: SafetyGatekeeper, supervisor: Any | None = None) -> APIRouter:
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

    @router.post("/alerts/test")
    def send_test_alert() -> dict[str, Any]:
        dispatcher = getattr(gatekeeper, "_alert_dispatcher", None)
        if dispatcher is None:
            raise HTTPException(status_code=503, detail="Telegram alert dispatcher is not configured.")
        res = dispatcher.send_alert(
            event_type="ALERT_CHANNEL_SELF_TEST",
            severity="INFO",
            summary="AQTS Paper Trading Telegram alert self-test",
            metadata={"mode": "paper"},
        )
        return {
            "delivered": res.delivered,
            "channel": res.channel,
            "attempts": res.attempts,
            "error": res.error,
            "audit_id": res.audit_id,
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
