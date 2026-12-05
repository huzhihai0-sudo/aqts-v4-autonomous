"""FastAPI V2 router exposing the Unified External Research & Backtest Adapter Gateway."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Market
from aqts_data.parquet_lake import ParquetDataLake
from aqts_research.adapter_gateway import (
    AdapterGatewayRegistry,
    AdapterRequest,
    compare_backtest_with_aqts,
    make_synthetic_validation_bars,
    serialize_bars_for_adapter,
)

_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")


def _safe_sym(symbol: str) -> str:
    clean = symbol.strip()
    if not _SYMBOL_RE.match(clean) or ".." in clean or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"Invalid symbol: {symbol!r}")
    return clean


class CompareBacktestIn(BaseModel):
    symbol: str = "SYN_CMP.US"
    market: str = "US"
    strategy_id: str = "buy_and_hold"
    referee: str = "backtrader"
    start_date: str = "2026-01-02"
    end_date: str = "2026-12-03"
    initial_cash: str = "100000.00"


class AdapterResearchJobIn(BaseModel):
    project_id: str
    symbol: str = "SYN_CMP.US"
    market: str = "US"
    run_mode: str = "OFFLINE_REPLAY"
    params: dict[str, Any] = Field(default_factory=dict)


def create_adapters_router(
    *,
    lake_dir: Path,
    envs_root: Path | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2/adapters", tags=["adapters-v2"])
    registry = AdapterGatewayRegistry(envs_root=envs_root)
    lake = ParquetDataLake(lake_dir)

    def _load_bars(
        symbol: str, market: Market, s_date: date, e_date: date
    ) -> tuple[NormalizedBar, ...]:
        lake_bars = lake.read_normalized(symbol)
        if lake_bars:
            filtered = tuple(b for b in lake_bars if s_date <= b.market_date <= e_date)
            if len(filtered) >= 20:
                return filtered
        return make_synthetic_validation_bars(symbol=symbol, market=market, n_days=45)

    @router.get("")
    def list_adapters() -> dict[str, Any]:
        return registry.list_inventory()

    @router.post("/compare-backtest")
    def compare_backtest(req: CompareBacktestIn) -> dict[str, Any]:
        sym = _safe_sym(req.symbol)
        mkt_str = req.market.upper()
        if mkt_str not in ("US", "HK"):
            raise HTTPException(status_code=400, detail="Market must be US or HK")
        mkt = Market(mkt_str)
        if req.strategy_id not in ("buy_and_hold", "sma_crossover"):
            raise HTTPException(status_code=400, detail="Unsupported comparison strategy_id")
        if req.referee not in ("backtrader", "nautilus_trader"):
            raise HTTPException(
                status_code=400, detail="Referee must be backtrader or nautilus_trader"
            )
        s_date = date.fromisoformat(req.start_date)
        e_date = date.fromisoformat(req.end_date)
        bars = _load_bars(sym, mkt, s_date, e_date)
        try:
            return compare_backtest_with_aqts(
                bars=bars,
                symbol=sym,
                market=mkt,
                strategy_id=req.strategy_id,
                referee_project_id=req.referee,
                initial_cash=Decimal(req.initial_cash),
                registry=registry,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/research-job")
    def run_research_job(req: AdapterResearchJobIn) -> dict[str, Any]:
        sym = _safe_sym(req.symbol)
        mkt_str = req.market.upper()
        if mkt_str not in ("US", "HK"):
            raise HTTPException(status_code=400, detail="Market must be US or HK")
        mkt = Market(mkt_str)
        try:
            adapter = registry.get(req.project_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        bars = _load_bars(sym, mkt, date(2025, 1, 1), date(2026, 12, 31))
        cfg_hash = hashlib.sha256(
            json.dumps(req.params, sort_keys=True).encode("utf-8")
        ).hexdigest()
        try:
            areq = AdapterRequest(
                request_id=f"REQ-{uuid4().hex[:10]}",
                project_id=req.project_id,
                project_version=adapter.installed_version,
                strategy_version="1.0",
                dataset_snapshot_id="local-lake-or-synth",
                market=mkt.value,
                symbol=sym,
                bar_interval=BarInterval.D1.value,
                timezone=bars[0].exchange_tz,
                as_of_utc=max(b.available_at_utc for b in bars),
                run_mode=req.run_mode,
                config_hash=cfg_hash,
                bars=serialize_bars_for_adapter(bars),
                params=req.params,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        resp = adapter.run_research_job(areq)
        return asdict(resp)

    @router.get("/jobs/{job_id}")
    def get_job_status(job_id: str, project_id: str) -> dict[str, Any]:
        try:
            adapter = registry.get(project_id)
            res = adapter.get_result(job_id)
            return asdict(res)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, project_id: str) -> dict[str, Any]:
        try:
            adapter = registry.get(project_id)
            ok = adapter.cancel_job(job_id)
            if not ok:
                raise HTTPException(status_code=404, detail="Job not found")
            return {
                "job_id": job_id,
                "project_id": project_id,
                "status": adapter.get_job_status(job_id),
            }
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return router
