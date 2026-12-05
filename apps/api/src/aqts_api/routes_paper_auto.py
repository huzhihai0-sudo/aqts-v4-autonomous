"""FastAPI router for Longbridge PAPER-ONLY automated trading control & Kill-Switch."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from aqts_broker.contracts import BrokerAuthorizationError
from aqts_broker.paper_autotrader import PaperAutoTrader


class PaperAutoConfigUpdate(BaseModel):
    strategy_id: str | None = None
    interval_seconds: int | None = None
    allowed_symbols: list[str] | None = None
    max_order_notional: str | None = None
    max_cumulative_notional: str | None = None
    max_quantity: int | None = None
    max_open_orders: int | None = None
    max_daily_loss_pct: str | None = None
    max_drawdown_pct: str | None = None
    order_notional_target: str | None = None
    valid_days: int | None = None


class PaperAutoArmRequest(BaseModel):
    confirm_paper_only: bool = False


class PaperAutoDisarmRequest(BaseModel):
    reason: str = "OPERATOR_PAUSED"


class PaperAutoKillSwitchRequest(BaseModel):
    reason: str = "OPERATOR_KILL_SWITCH"
    cancel_open_orders: bool = True


class PaperAutoTickRequest(BaseModel):
    dry_run: bool = True


def _opt_dec(raw: str | None, field_name: str) -> Decimal | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid decimal for {field_name}") from exc
    if not val.is_finite():
        raise HTTPException(status_code=400, detail=f"Non-finite decimal for {field_name}")
    return val


def create_paper_auto_router(
    *,
    trader_provider: Callable[[], PaperAutoTrader],
    fetch_account: Callable[[], dict[str, Any]] | None = None,
    record_risk_event: Callable[[str, dict[str, Any]], None] | None = None,
    write_enabled: bool = False,
) -> APIRouter:
    """Create mountable FastAPI router for BROKER_PAPER automated trading.

    Write routes (/config, /sync-holdings, /arm, /tick) are DISABLED BY DEFAULT
    to close the SafetyGatekeeper bypass gap (#4). Read-only /status, /account
    and emergency /disarm, /kill-switch remain available.
    """
    router = APIRouter(prefix="/api/paper-auto", tags=["paper-auto"])

    def _assert_write_enabled(endpoint: str) -> None:
        if not write_enabled:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"已禁用：{endpoint} 默认关闭以防止绕过 SafetyGatekeeper；"
                    "如需临时启用必须显式设置环境变量 AQTS_ENABLE_LEGACY_PAPER_AUTO=1（启动时将写审计并告警）。"
                ),
            )

    @router.get("/status")
    def get_paper_auto_status() -> dict[str, Any]:
        return trader_provider().get_status()

    @router.get("/account")
    def get_paper_auto_account() -> dict[str, Any]:
        if fetch_account is None:
            raise HTTPException(status_code=503, detail="Paper sidecar account fetcher unavailable")
        try:
            return fetch_account()
        except BrokerAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.post("/config")
    def update_paper_auto_config(req: PaperAutoConfigUpdate) -> dict[str, Any]:
        _assert_write_enabled("/api/paper-auto/config")
        try:
            updated = trader_provider().update_config(
                strategy_id=req.strategy_id,
                interval_seconds=req.interval_seconds,
                allowed_symbols=req.allowed_symbols,
                max_order_notional=_opt_dec(req.max_order_notional, "max_order_notional"),
                max_cumulative_notional=_opt_dec(
                    req.max_cumulative_notional, "max_cumulative_notional"
                ),
                max_quantity=req.max_quantity,
                max_open_orders=req.max_open_orders,
                max_daily_loss_pct=_opt_dec(req.max_daily_loss_pct, "max_daily_loss_pct"),
                max_drawdown_pct=_opt_dec(req.max_drawdown_pct, "max_drawdown_pct"),
                order_notional_target=_opt_dec(req.order_notional_target, "order_notional_target"),
                valid_days=req.valid_days,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if record_risk_event is not None:
            record_risk_event("PAPER_AUTO_CONFIG_UPDATED", {"strategy_id": updated["strategy_id"]})
        return {"ok": True, "config": updated}

    @router.post("/sync-holdings")
    def sync_paper_holdings() -> dict[str, Any]:
        _assert_write_enabled("/api/paper-auto/sync-holdings")
        try:
            res = trader_provider().sync_holdings_symbols()
        except BrokerAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"ok": True, **res}

    @router.post("/arm")
    def arm_paper_auto(req: PaperAutoArmRequest) -> dict[str, Any]:
        _assert_write_enabled("/api/paper-auto/arm")
        try:
            status = trader_provider().arm(confirm_paper_only=req.confirm_paper_only)
        except BrokerAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if record_risk_event is not None:
            record_risk_event("PAPER_AUTO_ARMED", {"mode": "BROKER_PAPER"})
        return {"ok": True, "status": status}

    @router.post("/disarm")
    def disarm_paper_auto(req: PaperAutoDisarmRequest | None = None) -> dict[str, Any]:
        body = req or PaperAutoDisarmRequest()
        status = trader_provider().disarm(reason=body.reason)
        if record_risk_event is not None:
            record_risk_event("PAPER_AUTO_DISARMED", {"reason": body.reason})
        return {"ok": True, "status": status}

    @router.post("/kill-switch")
    def kill_switch_paper_auto(req: PaperAutoKillSwitchRequest | None = None) -> dict[str, Any]:
        body = req or PaperAutoKillSwitchRequest()
        res = trader_provider().trigger_kill_switch(
            reason=body.reason,
            cancel_open_orders=body.cancel_open_orders,
        )
        if record_risk_event is not None:
            record_risk_event(
                "PAPER_AUTO_KILL_SWITCH",
                {"reason": body.reason, "cancelled": len(res.get("cancelled_orders") or [])},
            )
        return {"ok": True, **res}

    @router.post("/tick")
    def tick_paper_auto(req: PaperAutoTickRequest | None = None) -> dict[str, Any]:
        _assert_write_enabled("/api/paper-auto/tick")
        body = req or PaperAutoTickRequest()
        try:
            summary = trader_provider().run_cycle(dry_run=body.dry_run)
        except BrokerAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"ok": True, "run": summary}

    @router.post("/orders/{broker_order_id}/cancel")
    def cancel_paper_auto_order(broker_order_id: str) -> dict[str, Any]:
        try:
            res = trader_provider().cancel_paper_order(broker_order_id)
        except BrokerAuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"ok": True, "order": res}

    return router
