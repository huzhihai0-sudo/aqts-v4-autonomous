"""Unified FastAPI router for AQTS v4: Strategy Health Check (S3), AI Decision & News (S4),
AI Strategy Lab (S5), and Gated Paper Trend Execution (S6)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from aqts_core.types import Market, Side
from aqts_data.hk_board_lots import UnknownHkBoardLotError, resolve_hk_board_lot
from aqts_data.parquet_lake import ParquetDataLake
from aqts_research.ai_decision_engine import (
    AIDecisionStore,
    NewsItem,
    evaluate_ai_decision_dry_run,
    fetch_news_from_adapters,
    is_market_open_now,
)
from aqts_research.intel_platform import redact_secrets, validate_outbound_url
from aqts_research.strategy_health import (
    HealthCheckRules,
    StrategyHealthStore,
    run_strategy_health_check,
    select_default_health_universe,
)
from aqts_research.strategy_lab_v4 import (
    LockedValidationReuseError,
    SandboxSecurityError,
    StrategyLabStore,
    detect_sandbox_isolation_level,
)
from aqts_risk.position_sizing import RiskSizingConfig, compute_risk_sized_quantity
from aqts_risk.safety_foundation import (
    AccountRiskSnapshot,
    OrderProposal,
    PaperAccountIdentity,
    ProposalAction,
    SafetyGatekeeper,
)
from aqts_strategy.builtins import build_default_registry


class HealthRunReq(BaseModel):
    strategy_ids: list[str] | None = None
    symbols: list[str] | None = None
    min_oos_trades_per_symbol: int = 4
    min_beat_bh_ratio: float = 0.50
    max_mdd_worse_tolerance_pct: float = 5.0


class AIProviderConfigReq(BaseModel):
    provider_type: str = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model_name: str = "gpt-4o-mini"
    api_key: str | None = None
    webhook_url: str = ""
    daily_budget_calls: int = 50
    run_interval_minutes: int = 30
    news_max_age_hours: int = 48
    notify_channel: str = "none"


class NewsAdapterReq(BaseModel):
    adapter_id: str | None = None
    adapter_type: str
    name: str
    endpoint_url: str = ""
    api_key: str = ""
    enabled: bool = True


class LabSettingsReq(BaseModel):
    ai_research_paused: bool | None = None
    forward_min_days: int | None = None


class LabProposeReq(BaseModel):
    strategy_id: str | None = None
    name_zh: str
    market_logic_zh: str
    diff_from_eliminated: str
    source_code: str


class TrendCheckReq(BaseModel):
    symbol: str
    strategy_id: str = "sma_crossover"
    operator_approved_strategy: bool = False
    account_nav: str = "100000.00"
    available_cash: str = "100000.00"
    current_symbol_qty: int = 0
    current_daily_loss_pct: str = "0.00"
    daily_orders_used: int = 0


def create_v4_router(
    *,
    state_dir: Path,
    lake_dir: Path,
    gatekeeper: SafetyGatekeeper,
) -> APIRouter:
    router = APIRouter(prefix="/api/v4", tags=["aqts-v4"])
    health_store = StrategyHealthStore(state_dir / "strategy_health_v4.db")
    ai_store = AIDecisionStore(state_dir / "ai_decisions_v4.db", master_key_path=state_dir / ".intel_master.key")
    lab_store = StrategyLabStore(state_dir / "strategy_lab_v4.db")

    # ---- Stage 3: Strategy Health Check ----
    @router.get("/health-check/default-universe")
    def get_default_universe() -> dict[str, Any]:
        syms = select_default_health_universe(lake_dir, target_count=35)
        return {"count": len(syms), "symbols": syms}

    @router.get("/health-check/runs")
    def list_health_runs(limit: int = Query(default=10, ge=1, le=50)) -> dict[str, Any]:
        return {
            "cumulative_trials": health_store.get_cumulative_trials(),
            "rules": HealthCheckRules().to_dict(),
            "runs": health_store.list_runs(limit=limit),
        }

    @router.post("/health-check/run")
    def trigger_health_check(req: HealthRunReq) -> dict[str, Any]:
        rules = HealthCheckRules(
            min_oos_trades_per_symbol=req.min_oos_trades_per_symbol,
            min_beat_bh_ratio=req.min_beat_bh_ratio,
            max_mdd_worse_tolerance_pct=req.max_mdd_worse_tolerance_pct,
        )
        return run_strategy_health_check(
            lake_dir=lake_dir,
            store=health_store,
            strategy_ids=req.strategy_ids,
            symbols=req.symbols,
            rules=rules,
        )

    # ---- Stage 4: AI Provider, News Adapters & Decision Log ----
    @router.get("/ai/config")
    def get_ai_config() -> dict[str, Any]:
        cfg = ai_store.get_provider_config()
        cfg["today_usage_calls"] = ai_store.get_today_usage()
        cfg["market_hours"] = is_market_open_now()
        return cfg

    @router.put("/ai/config")
    def save_ai_config(req: AIProviderConfigReq) -> dict[str, Any]:
        try:
            return ai_store.save_provider_config(req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/ai/config/test")
    def test_ai_connection() -> dict[str, Any]:
        cfg = ai_store.get_provider_config(include_secret=True)
        key = cfg.get("api_key_plain", "")
        ptype = cfg["provider_type"]
        try:
            if ptype == "webhook":
                url = cfg["webhook_url"]
                if not url:
                    return {"ok": False, "detail": "未配置 Webhook 地址"}
                validate_outbound_url(url)
                r = httpx.post(url, json={"event": "aqts_ping"}, timeout=6.0)
                return {"ok": r.status_code < 400, "status_code": r.status_code, "detail": f"HTTP {r.status_code}"}
            if not key:
                return {"ok": False, "detail": "尚未填写 API Key"}
            if ptype == "anthropic":
                r = httpx.get(
                    "https://api.anthropic.com/v1/models",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                    timeout=6.0,
                )
                return {"ok": r.status_code < 400, "status_code": r.status_code, "detail": f"HTTP {r.status_code}"}
            base = cfg["base_url"].rstrip("/")
            validate_outbound_url(base)
            r = httpx.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=6.0)
            return {"ok": r.status_code < 400, "status_code": r.status_code, "detail": f"HTTP {r.status_code}"}
        except Exception as exc:
            return {"ok": False, "detail": redact_secrets(f"{type(exc).__name__}: {exc}", [key] if key else [])}

    @router.get("/ai/news-adapters")
    def list_news_adapters() -> list[dict[str, Any]]:
        return ai_store.list_news_adapters()

    @router.post("/ai/news-adapters")
    def upsert_news_adapter(req: NewsAdapterReq) -> dict[str, Any]:
        try:
            return ai_store.upsert_news_adapter(req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/ai/news-adapters/{adapter_id}")
    def delete_news_adapter(adapter_id: str) -> dict[str, Any]:
        ai_store.delete_news_adapter(adapter_id)
        return {"deleted": adapter_id}

    @router.post("/ai/news-adapters/{adapter_id}/test")
    def test_news_adapter(adapter_id: str) -> dict[str, Any]:
        adapters = ai_store.list_news_adapters(include_secret=True)
        match = [a for a in adapters if a["adapter_id"] == adapter_id]
        if not match:
            raise HTTPException(status_code=404, detail="Adapter not found")
        items, errs = fetch_news_from_adapters(match, "AAPL.US", max_age_hours=72, timeout_sec=6.0)
        return {"ok": len(errs) == 0, "items_fetched": len(items), "errors": errs}

    @router.get("/ai/decisions")
    def list_ai_decisions(limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        return {
            "dry_run_notice": "依赖大模型读新闻的策略不能用历史回测验证（模型训练数据可能包含当时新闻与后续涨跌），只能通过前向 dry-run 验证。",
            "quality_stats": ai_store.compute_quality_stats(),
            "decisions": ai_store.list_decisions(limit=limit),
        }

    # ---- Stage 5: AI Strategy Research Lab ----
    @router.get("/lab/overview")
    def get_lab_overview() -> dict[str, Any]:
        strategies = lab_store.list_strategies()
        counts: dict[str, int] = {}
        for s in strategies:
            counts[s["stage"]] = counts.get(s["stage"], 0) + 1
        return {
            "settings": lab_store.get_settings(),
            "sandbox_isolation": detect_sandbox_isolation_level(),
            "pipeline_counts": counts,
            "total_trials": len(strategies),
            "strategies": strategies,
            "experiment_notes": lab_store.list_notes(limit=30),
        }

    @router.put("/lab/settings")
    def update_lab_settings(req: LabSettingsReq) -> dict[str, Any]:
        try:
            return lab_store.update_settings(
                ai_research_paused=req.ai_research_paused,
                forward_min_days=req.forward_min_days,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/lab/propose")
    def propose_lab_strategy(req: LabProposeReq) -> dict[str, Any]:
        try:
            return lab_store.propose_strategy(
                strategy_id=req.strategy_id,
                name_zh=req.name_zh,
                market_logic_zh=req.market_logic_zh,
                diff_from_eliminated=req.diff_from_eliminated,
                source_code=req.source_code,
            )
        except (SandboxSecurityError, PermissionError) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/lab/{strategy_id}/dev-backtest")
    def run_lab_dev_backtest(strategy_id: str, symbol: str = "SPY.US") -> dict[str, Any]:
        try:
            return lab_store.run_gate_dev_backtest(strategy_id, lake_dir, symbol=symbol)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/lab/{strategy_id}/locked-validation")
    def run_lab_locked_validation(strategy_id: str, symbol: str = "SPY.US") -> dict[str, Any]:
        try:
            return lab_store.run_gate_locked_validation(strategy_id, lake_dir, symbol=symbol)
        except LockedValidationReuseError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ---- Stage 6: Gated Trend Assessment + Paper Order Gate ----
    @router.post("/trade/trend-check")
    def evaluate_trend_and_gate_order(req: TrendCheckReq) -> dict[str, Any]:
        """Evaluate real stock trend from ForwardAdjust history and pass through SafetyGatekeeper."""
        sym = req.symbol.strip().upper()
        lake = ParquetDataLake(lake_dir)
        bars = lake.read_normalized(sym)
        if len(bars) < 35:
            raise HTTPException(status_code=400, detail=f"{sym} 历史行情不足 35 根，无法判断趋势")

        # Stage 6 gate: strategy must either be PASSED in Lab OR explicitly approved by operator
        lab_st = lab_store.get_strategy(req.strategy_id)
        is_forward_passed = bool(lab_st and lab_st["stage"] == "PASSED")
        if not is_forward_passed and not req.operator_approved_strategy:
            raise HTTPException(
                status_code=403,
                detail=f"策略 {req.strategy_id} 尚未通过前向模拟盘验证，且未被人工指定允许交易。",
            )

        reg = build_default_registry()
        if req.strategy_id not in reg.list_ids():
            raise HTTPException(status_code=400, detail=f"未知策略 ID: {req.strategy_id}")
        strat = reg.get_class(req.strategy_id)()
        now_utc = datetime.now(UTC)
        sigs = strat.generate_signals({sym: bars}, now_utc)
        sig = sigs[0] if sigs else None

        latest = bars[-1]
        close_px = latest.close_adj if latest.close_adj is not None else latest.close_raw
        sma5 = sum((b.close_adj or b.close_raw) for b in bars[-5:]) / Decimal("5")
        sma20 = sum((b.close_adj or b.close_raw) for b in bars[-20:]) / Decimal("20")
        trend_label = "UPTREND" if sma5 > sma20 else ("DOWNTREND" if sma5 < sma20 else "SIDEWAYS")

        mkt = latest.market
        try:
            lot = resolve_hk_board_lot(sym).lot_size if mkt == Market.HK else 1
        except UnknownHkBoardLotError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        nav = Decimal(req.account_nav)
        cash = Decimal(req.available_cash)

        pos_provider = getattr(gatekeeper, "_position_qty_provider", None)
        server_held_qty = (
            max(0, int(pos_provider(sym))) if callable(pos_provider) else 0
        )

        risk_sizing_info: dict[str, Any] | None = None
        if sig and sig.side == Side.BUY:
            act = ProposalAction.BUY
            sizing_cfg = RiskSizingConfig(
                default_risk_per_trade_pct=gatekeeper.policy.risk_per_trade_pct,
                max_single_symbol_weight=gatekeeper.policy.max_single_symbol_weight,
            )
            sized = compute_risk_sized_quantity(
                account_nav=nav,
                entry_price=close_px,
                strategy_id=req.strategy_id,
                config=sizing_cfg,
                lot_size=lot,
            )
            max_by_cash = (int(cash // close_px) // lot) * lot if close_px > Decimal("0") else 0
            qty = min(sized.quantity, max_by_cash)
            risk_sizing_info = {
                "sized_quantity": sized.quantity,
                "cash_capped_quantity": qty,
                "stop_price": str(sized.stop_price),
                "risk_budget": str(sized.risk_budget),
                "actual_worst_case_loss": str(sized.actual_worst_case_loss),
                "actual_risk_pct": str(sized.actual_risk_pct),
                "reason": sized.reason,
            }
        elif sig and sig.side == Side.SELL and server_held_qty > 0:
            act = ProposalAction.SELL
            qty = server_held_qty
        else:
            act = ProposalAction.HOLD
            qty = 0

        risk_res = gatekeeper.evaluate_proposal(
            OrderProposal(
                symbol=sym,
                market=mkt,
                action=act,
                quantity=max(0, qty),
                order_price=close_px,
                lot_size=lot,
                strategy_id=req.strategy_id,
                reason=f"trend={trend_label}; signal={sig.reason if sig else 'none'}",
                actor="stage6_trend_runner",
            ),
            AccountRiskSnapshot(
                account_nav=nav,
                available_cash=cash,
                current_symbol_qty=server_held_qty,
                current_daily_loss_pct=Decimal(req.current_daily_loss_pct),
                daily_orders_used=req.daily_orders_used,
            ),
            PaperAccountIdentity(),
        )
        return {
            "symbol": sym,
            "latest_date": latest.market_date.isoformat(),
            "latest_close": str(close_px),
            "sma5": str(round(sma5, 3)),
            "sma20": str(round(sma20, 3)),
            "trend": trend_label,
            "strategy_id": req.strategy_id,
            "signal_side": sig.side.value if sig else "HOLD",
            "signal_reason": sig.reason if sig else "no_signal",
            "proposed_action": act.value,
            "risk_sizing": risk_sizing_info,
            "proposed_quantity": qty,
            "gate_decision": risk_res.decision.value,
            "approved_quantity": risk_res.approved_quantity,
            "reasons": list(risk_res.reasons),
            "dry_run": risk_res.dry_run,
            "dispatched_to_broker": risk_res.dispatched_to_broker,
            "audit_id": risk_res.audit_id,
        }

    return router
