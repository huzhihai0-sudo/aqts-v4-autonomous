"""Mountable FastAPI V2 Agent Platform routes (Registry, Research, Signals, Proposals, Audit)."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.market_rules import MarketCalendarService
from aqts_data.parquet_lake import ParquetDataLake
from aqts_data.storage_guard import assert_safe_local_db_path
from aqts_portfolio.multi_currency_ledger import PitFxRateTable
from aqts_research.agent_platform import (
    FORBIDDEN_CAPABILITIES,
    AgentAuthenticationError,
    AgentPlatformStore,
    DuplicateSignalError,
    ExpiredSignalError,
    FutureDataLeakageError,
    SymbolMappingError,
    TimestampInconsistencyError,
    UnauthorizedToolError,
    UnverifiedSourceError,
)
from aqts_research.orchestrator_v2 import ResearchOrchestrator
from aqts_trading.local_oms import LocalSimulationAccount

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_STATE_DIR = REPO_ROOT / "local_state"
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")


def _validate_symbol(symbol: str) -> str:
    clean = symbol.strip()
    if not _SYMBOL_RE.match(clean) or ".." in clean or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"Invalid symbol identifier: {symbol!r}")
    return clean


def _parse_optional_iso_date(raw: str | None, field_name: str) -> date | None:
    if raw is None or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid ISO date for {field_name}: {raw!r}"
        ) from exc


def _parse_iso_datetime(raw: str, field_name: str) -> datetime:
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid ISO datetime for {field_name}: {raw!r}"
        ) from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise HTTPException(
            status_code=400, detail=f"{field_name} must be timezone-aware UTC/offset datetime"
        )
    return dt.astimezone(UTC)


def _parse_decimal(raw: str, field_name: str) -> Decimal:
    try:
        val = Decimal(raw.strip())
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid decimal for {field_name}") from exc
    if not val.is_finite():
        raise HTTPException(status_code=400, detail=f"Non-finite decimal for {field_name}")
    return val


def _load_lake_bars(
    lake: ParquetDataLake,
    symbol: str,
    start_date: date | None,
    end_date: date | None,
) -> tuple[NormalizedBar, ...]:
    raw = lake.read_normalized(symbol=symbol)
    dedup_by_date: dict[date, NormalizedBar] = {}
    for b in raw:
        if b.interval != BarInterval.D1:
            continue
        if start_date is not None and b.market_date < start_date:
            continue
        if end_date is not None and b.market_date > end_date:
            continue
        prev = dedup_by_date.get(b.market_date)
        if prev is None or (b.available_at_utc, b.ingested_at_utc, b.data_version) > (
            prev.available_at_utc,
            prev.ingested_at_utc,
            prev.data_version,
        ):
            dedup_by_date[b.market_date] = b
    return tuple(sorted(dedup_by_date.values(), key=lambda x: x.market_date))


def _generate_synthetic_bars(symbol: str, count: int = 35) -> tuple[NormalizedBar, ...]:
    cal = MarketCalendarService()
    mkt = Market.HK if symbol.upper().endswith(".HK") else Market.US
    ccy = Currency.HKD if mkt == Market.HK else Currency.USD
    tz = "Asia/Hong_Kong" if mkt == Market.HK else "America/New_York"
    base_px = Decimal("380.00") if mkt == Market.HK else Decimal("200.00")
    end_d = date(2026, 3, 20)
    cur = end_d - timedelta(days=90)
    days: list[date] = []
    while cur <= end_d:
        if cal.is_trading_day(mkt, cur):
            days.append(cur)
        cur += timedelta(days=1)
    days = days[-count:]

    bars: list[NormalizedBar] = []
    ingested = datetime(2026, 3, 21, 0, 0, tzinfo=UTC)
    prev_c = base_px
    for idx, d in enumerate(days):
        sess = cal.get_session(mkt, d)
        drift = Decimal(str(round(idx * 0.45 + math.sin(idx / 4.0) * 1.5, 2)))
        c_px = max(Decimal("1.00"), base_px + drift).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        o_px = ((prev_c + c_px) / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        h_px = (max(o_px, c_px) + Decimal("1.20")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        l_px = max(Decimal("0.50"), min(o_px, c_px) - Decimal("1.20")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        bars.append(
            NormalizedBar(
                instrument_uid=f"SYN:{mkt.value}:{symbol}",
                symbol=symbol,
                market=mkt,
                currency=ccy,
                interval=BarInterval.D1,
                provider="LOCAL_SYNTHETIC_DEMO",
                origin_tag=DataOriginTag.SYNTHETIC,
                timestamp_utc=sess.open_utc,
                market_date=d,
                exchange_tz=tz,
                ingested_at_utc=ingested,
                available_at_utc=sess.close_utc,
                data_version="syn-agent-v2",
                open_raw=o_px,
                high_raw=h_px,
                low_raw=l_px,
                close_raw=c_px,
                volume=100_000 + idx * 1_500,
            )
        )
        prev_c = c_px
    return tuple(bars)


class RegisterAgentRequest(BaseModel):
    agent_id: str
    version: str = "1.0.0"
    role: str
    allowed_tools: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    secret_salt: str | None = None


class RunAgentResearchRequest(BaseModel):
    symbol: str = "SYN_AAPL.US"
    workflow_id: str | None = None
    as_of_utc: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    research_goal: str = "Systematic multi-agent PIT equity research"
    account_nav_base: str = "100000.00"
    lot_size: int | None = None
    signal_ttl_seconds: int = Field(default=3600, ge=1)
    resume_workflow_id: str | None = None
    simulate_fail_after_stage: str | None = None


class PublishSignalRequest(BaseModel):
    agent_id: str
    token: str
    workflow_id: str
    symbol: str
    market: str | None = None
    side: str
    confidence: str = "0.70"
    target_weight: str = "0.10"
    reference_price: str
    quote_timestamp_utc: str
    decision_as_of_utc: str
    expires_at_utc: str | None = None
    ttl_seconds: int = Field(default=3600, ge=1)
    evidence_ids: list[str] = Field(default_factory=list)
    rationale: str = ""
    idempotency_key: str | None = None
    decision_bucket: str | None = None


class ReviewProposalRequest(BaseModel):
    approved: bool
    reviewer_id: str = "operator"
    now_utc: str | None = None
    bypass_risk: bool = False


def create_agent_platform_router(
    state_dir: Path | None = None,
    lake_dir: Path | None = None,
    get_sim_account: Callable[[], LocalSimulationAccount] | None = None,
    get_mark_prices: Callable[[], dict[str, Decimal]] | None = None,
    get_fx_table: Callable[[], PitFxRateTable | None] | None = None,
) -> APIRouter:
    """Create mountable FastAPI APIRouter for V2 Agent Platform & 9-Stage Orchestrator."""
    router = APIRouter(tags=["agent-platform-v2"])

    def _resolve_paths() -> tuple[Path, Path]:
        env_state = os.environ.get("AQTS_STATE_DIR", "").strip()
        resolved_state = assert_safe_local_db_path(
            state_dir or (Path(env_state) if env_state else DEFAULT_STATE_DIR)
        )
        env_lake = os.environ.get("AQTS_PARQUET_LAKE_DIR", "").strip()
        resolved_lake = assert_safe_local_db_path(
            lake_dir or (Path(env_lake) if env_lake else resolved_state / "parquet_lake")
        )
        return resolved_state, resolved_lake

    def _open_store() -> AgentPlatformStore:
        resolved_state, _ = _resolve_paths()
        return AgentPlatformStore(state_dir=resolved_state)

    @router.get("/api/agents/registry")
    def list_registered_agents() -> dict[str, Any]:
        store = _open_store()
        try:
            agents = store.registry.list_agents()
            return {
                "count": len(agents),
                "agents": [a.to_dict(include_token=False) for a in agents],
            }
        finally:
            store.close()

    @router.post("/api/agents/register")
    def register_agent(req: RegisterAgentRequest) -> dict[str, Any]:
        requested_caps = {x.strip().upper() for x in [*req.allowed_tools, *req.permissions]}
        forbidden = sorted(requested_caps & FORBIDDEN_CAPABILITIES)
        if forbidden:
            store = _open_store()
            try:
                store.audit_log.append(
                    workflow_id="SYSTEM_REGISTRY",
                    agent_id=req.agent_id,
                    agent_version=req.version,
                    action="UNAUTHORIZED_TOOL_BLOCKED",
                    input_summary=f"forbidden_registration={forbidden}",
                    status="BLOCKED",
                    error_detail=f"Forbidden capabilities requested: {forbidden}",
                )
            finally:
                store.close()
            raise HTTPException(
                status_code=403,
                detail=f"Forbidden capabilities cannot be granted: {forbidden}",
            )

        store = _open_store()
        try:
            agent = store.registry.register(
                agent_id=req.agent_id,
                version=req.version,
                role=req.role,
                allowed_tools=req.allowed_tools,
                permissions=req.permissions,
                secret_salt=req.secret_salt,
            )
            return agent.to_dict(include_token=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            store.close()

    @router.post("/api/agents/research/run")
    def run_agent_research(req: RunAgentResearchRequest) -> dict[str, Any]:
        _, resolved_lake = _resolve_paths()
        sym = _validate_symbol(req.symbol)
        s_date = _parse_optional_iso_date(req.start_date, "start_date")
        e_date = _parse_optional_iso_date(req.end_date, "end_date")
        as_of = _parse_iso_datetime(req.as_of_utc, "as_of_utc") if req.as_of_utc else None
        nav_base = _parse_decimal(req.account_nav_base, "account_nav_base")

        lake = ParquetDataLake(resolved_lake)
        bars = _load_lake_bars(lake, sym, s_date, e_date)
        if not bars:
            if sym.upper().startswith("SYN_"):
                bars = _generate_synthetic_bars(sym)
            else:
                raise HTTPException(
                    status_code=404,
                    detail=f"No local Parquet lake bars found for symbol {sym!r}",
                )

        store = _open_store()
        try:
            orch = ResearchOrchestrator(store=store)
            res = orch.run_research(
                symbol=sym,
                bars=bars,
                workflow_id=req.workflow_id,
                as_of_utc=as_of,
                research_goal=req.research_goal,
                account_nav_base=nav_base,
                lot_size=req.lot_size,
                signal_ttl_seconds=req.signal_ttl_seconds,
                resume_workflow_id=req.resume_workflow_id,
                simulate_fail_after_stage=req.simulate_fail_after_stage,
            )
            return res.to_dict()
        except (
            SymbolMappingError,
            FutureDataLeakageError,
            UnverifiedSourceError,
            TimestampInconsistencyError,
            ValueError,
        ) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            store.close()

    @router.get("/api/agents/research/{workflow_id}")
    def get_agent_research(workflow_id: str) -> dict[str, Any]:
        store = _open_store()
        try:
            orch = ResearchOrchestrator(store=store)
            report = orch.get_research_report(workflow_id)
            if report is None:
                raise HTTPException(status_code=404, detail=f"Workflow {workflow_id!r} not found")
            return report
        finally:
            store.close()

    @router.post("/api/agents/signals")
    def publish_agent_signal(req: PublishSignalRequest) -> dict[str, Any]:
        sym = _validate_symbol(req.symbol)
        conf = _parse_decimal(req.confidence, "confidence")
        tw = _parse_decimal(req.target_weight, "target_weight")
        ref_px = _parse_decimal(req.reference_price, "reference_price")
        q_ts = _parse_iso_datetime(req.quote_timestamp_utc, "quote_timestamp_utc")
        dec_ts = _parse_iso_datetime(req.decision_as_of_utc, "decision_as_of_utc")
        exp_ts = (
            _parse_iso_datetime(req.expires_at_utc, "expires_at_utc")
            if req.expires_at_utc
            else None
        )

        store = _open_store()
        try:
            sig = store.signal_registry.publish_signal(
                agent_id=req.agent_id,
                token=req.token,
                workflow_id=req.workflow_id,
                symbol=sym,
                market=req.market,
                side=req.side,
                confidence=conf,
                target_weight=tw,
                reference_price=ref_px,
                quote_timestamp_utc=q_ts,
                decision_as_of_utc=dec_ts,
                expires_at_utc=exp_ts,
                ttl_seconds=req.ttl_seconds,
                evidence_ids=req.evidence_ids,
                rationale=req.rationale,
                idempotency_key=req.idempotency_key,
                decision_bucket=req.decision_bucket,
            )
            return sig.to_dict()
        except AgentAuthenticationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except UnauthorizedToolError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except DuplicateSignalError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (SymbolMappingError, TimestampInconsistencyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            store.close()

    @router.get("/api/agents/signals")
    def list_agent_signals(
        symbol: str | None = None,
        status: str | None = None,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        store = _open_store()
        try:
            sigs = store.signal_registry.list_signals(symbol=symbol, status=status, limit=limit)
            return {"count": len(sigs), "signals": [s.to_dict() for s in sigs]}
        finally:
            store.close()

    @router.get("/api/agents/proposals")
    def list_agent_proposals(
        workflow_id: str | None = None,
        status: str | None = None,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        store = _open_store()
        try:
            orch = ResearchOrchestrator(store=store)
            props = orch.list_proposals(workflow_id=workflow_id, status=status, limit=limit)
            return {"count": len(props), "proposals": props}
        finally:
            store.close()

    @router.post("/api/agents/proposals/{proposal_id}/review")
    def review_agent_proposal(proposal_id: str, req: ReviewProposalRequest) -> dict[str, Any]:
        now_dt = _parse_iso_datetime(req.now_utc, "now_utc") if req.now_utc else None
        resolved_state, _ = _resolve_paths()
        store = _open_store()
        created_local_oms: LocalSimulationAccount | None = None
        try:
            orch = ResearchOrchestrator(store=store)
            if get_sim_account is not None:
                oms = get_sim_account()
            else:
                created_local_oms = LocalSimulationAccount(db_path=resolved_state / "local_oms.db")
                oms = created_local_oms
            marks = get_mark_prices() if get_mark_prices is not None else None
            fx = get_fx_table() if get_fx_table is not None else None

            return orch.review_and_route_proposal(
                proposal_id=proposal_id,
                approved=req.approved,
                reviewer_id=req.reviewer_id,
                oms=oms,
                fx_table=fx,
                now_utc=now_dt,
                mark_prices=marks,
                bypass_risk=req.bypass_risk,
            )
        except UnauthorizedToolError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PermissionError as exc:
            if not req.approved:
                return {
                    "proposal_id": proposal_id,
                    "status": "REJECTED_BY_USER",
                    "executed": False,
                    "detail": str(exc),
                }
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ExpiredSignalError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            if created_local_oms is not None:
                created_local_oms.close()
            store.close()

    @router.get("/api/agents/audit-log")
    def list_agent_audit_log(
        workflow_id: str | None = None,
        agent_id: str | None = None,
        action: str | None = None,
        limit: int = Query(default=200, ge=1, le=2000),
    ) -> dict[str, Any]:
        store = _open_store()
        try:
            entries = store.audit_log.list_logs(
                workflow_id=workflow_id,
                agent_id=agent_id,
                action=action,
                limit=limit,
            )
            return {"count": len(entries), "entries": [e.to_dict() for e in entries]}
        finally:
            store.close()

    @router.get("/api/agents/experiments")
    def list_agent_experiments(
        workflow_id: str | None = None,
        status: str | None = None,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        store = _open_store()
        try:
            exps = store.experiment_registry.list_experiments(
                workflow_id=workflow_id, status=status, limit=limit
            )
            return {"count": len(exps), "experiments": [e.to_dict() for e in exps]}
        finally:
            store.close()

    return router


router = create_agent_platform_router()

__all__ = [
    "PublishSignalRequest",
    "RegisterAgentRequest",
    "ReviewProposalRequest",
    "RunAgentResearchRequest",
    "create_agent_platform_router",
    "router",
]
