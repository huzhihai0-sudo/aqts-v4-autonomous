"""FastAPI router for encrypted AI/News configuration, ingestion scheduler, and evidence reports."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from aqts_research.intel_platform import IntelBackgroundScheduler, IntelPlatformStore


class IntelConfigIn(BaseModel):
    scope: str = "global"
    provider: str = "openai_compatible"
    base_url: str = ""
    model_id: str = "deepseek-chat"
    ai_api_key: str | None = None
    clear_ai_api_key: bool = False
    timeout_sec: float = 15.0
    budget_limit_usd: float = 5.0
    failure_policy: str = "FAIL_CLOSED_DISCLOSE"
    news_base_url: str = ""
    news_api_key: str | None = None
    clear_news_api_key: bool = False


class IntelSourceIn(BaseModel):
    scope: str = "global"
    name: str
    source_type: str = "RSS"
    url: str
    license_status: str = "EXCERPT_ONLY_LINK_OUT"
    license_note: str = ""
    requires_api_key: bool = False
    max_age_hours: int = 24


class IntelSchedulerConfigIn(BaseModel):
    enabled: bool = True
    interval_seconds: int = 900


class IntelSynthesizeIn(BaseModel):
    scope: str = "global"
    symbol: str | None = None
    sector: str | None = None
    as_of_utc: str | None = None
    use_live_llm: bool = True


def create_intel_router(
    store_provider: Callable[[], IntelPlatformStore],
    scheduler_provider: Callable[[], IntelBackgroundScheduler],
) -> APIRouter:
    """Create APIRouter for A1–A4 verifiable AI & news intelligence endpoints."""
    router = APIRouter(prefix="/api/intel", tags=["intel"])

    @router.get("/config")
    def get_intel_config(scope: str = "global") -> dict[str, Any]:
        try:
            return store_provider().get_config_masked(scope)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.put("/config")
    def put_intel_config(req: IntelConfigIn) -> dict[str, Any]:
        try:
            return store_provider().update_config(
                scope=req.scope,
                provider=req.provider,
                base_url=req.base_url,
                model_id=req.model_id,
                ai_api_key=req.ai_api_key,
                clear_ai_api_key=req.clear_ai_api_key,
                timeout_sec=req.timeout_sec,
                budget_limit_usd=req.budget_limit_usd,
                failure_policy=req.failure_policy,
                news_base_url=req.news_base_url,
                news_api_key=req.news_api_key,
                clear_news_api_key=req.clear_news_api_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/config")
    def delete_intel_config(scope: str = "global") -> dict[str, Any]:
        try:
            deleted = store_provider().delete_config(scope)
            return {"deleted": deleted, "scope": scope}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/config/test")
    def test_intel_config(scope: str = "global") -> dict[str, Any]:
        try:
            return store_provider().test_provider_connection(scope)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/sources")
    def list_intel_sources(scope: str = "global") -> list[dict[str, Any]]:
        try:
            return store_provider().list_sources(scope)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/sources")
    def add_intel_source(req: IntelSourceIn) -> dict[str, Any]:
        try:
            return store_provider().add_source(
                scope=req.scope,
                name=req.name,
                source_type=req.source_type,
                url=req.url,
                license_status=req.license_status,
                license_note=req.license_note,
                requires_api_key=req.requires_api_key,
                max_age_hours=req.max_age_hours,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/sources/{source_id}")
    def delete_intel_source(source_id: str, scope: str = "global") -> dict[str, Any]:
        deleted = store_provider().delete_source(source_id, scope)
        return {"deleted": deleted, "source_id": source_id}

    @router.post("/ingest/run")
    def run_intel_ingest(scope: str = "global", trigger_source: str = "MANUAL") -> dict[str, Any]:
        try:
            return store_provider().run_ingestion(scope=scope, trigger_source=trigger_source)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/items")
    def list_intel_items(
        scope: str = "global",
        symbol: str | None = None,
        sector: str | None = None,
        date: str | None = Query(default=None),
        as_of_utc: str | None = None,
    ) -> list[dict[str, Any]]:
        try:
            return store_provider().query_items(
                scope=scope, symbol=symbol, sector=sector, date_str=date, as_of_utc=as_of_utc
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/scheduler/status")
    def get_intel_scheduler_status(scope: str = "global") -> dict[str, Any]:
        return scheduler_provider().status(scope)

    @router.post("/scheduler/configure")
    def configure_intel_scheduler(req: IntelSchedulerConfigIn) -> dict[str, Any]:
        return scheduler_provider().configure(
            enabled=req.enabled, interval_seconds=req.interval_seconds
        )

    @router.post("/scheduler/tick")
    def trigger_intel_scheduler_tick(scope: str = "global") -> dict[str, Any]:
        return store_provider().run_ingestion(scope=scope, trigger_source="SCHEDULER_TICK")

    @router.get("/alerts")
    def list_intel_alerts(scope: str = "global") -> list[dict[str, Any]]:
        return store_provider().list_alerts(scope)

    @router.post("/reports/synthesize")
    def synthesize_intel_report(req: IntelSynthesizeIn) -> dict[str, Any]:
        try:
            return store_provider().synthesize_report(
                scope=req.scope,
                symbol=req.symbol,
                sector=req.sector,
                as_of_utc=req.as_of_utc,
                report_kind="SYMBOL_EVIDENCE_BRIEF",
                use_live_llm=req.use_live_llm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/reports/daily")
    def generate_daily_intel_briefing(req: IntelSynthesizeIn) -> dict[str, Any]:
        try:
            return store_provider().synthesize_report(
                scope=req.scope,
                symbol=req.symbol,
                sector=req.sector,
                as_of_utc=req.as_of_utc,
                report_kind="WATCHLIST_DAILY_BRIEFING",
                use_live_llm=req.use_live_llm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/reports")
    def list_intel_reports(scope: str = "global") -> list[dict[str, Any]]:
        return store_provider().list_reports(scope)

    return router
