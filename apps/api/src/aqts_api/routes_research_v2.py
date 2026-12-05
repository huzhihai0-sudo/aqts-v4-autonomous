"""Mountable FastAPI V2 Research routes (6-Agent Lab & Factor Analysis over local lake)."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_data.parquet_lake import ParquetDataLake
from aqts_data.storage_guard import assert_safe_local_db_path
from aqts_research.factor_analysis import (
    build_factor_and_forward_returns_from_bars,
    compute_factor_tearsheet,
)
from aqts_research.model_provider import MockModelProvider
from aqts_research.multi_agent_lab import LabExperimentStore, MultiAgentResearchLab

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


class MultiAgentResearchRequest(BaseModel):
    symbol: str = "SYN_AAPL.US"
    start_date: str | None = None
    end_date: str | None = None
    split_date: str | None = None
    research_goal: str = "Evaluate systematic strategies with independent QA verification"
    candidates: list[dict[str, Any]] | None = None
    min_oos_return_pct: str = "0.00"
    max_oos_drawdown_pct: str = "-15.00"
    lot_size: int | None = None


class FactorAnalysisRequest(BaseModel):
    symbols: list[str] = Field(min_length=2)
    factor_kind: str = "momentum"
    factor_name: str | None = None
    lookback: int = Field(default=10, ge=2, le=252)
    forward_horizon: int = Field(default=5, ge=1, le=60)
    n_quantiles: int = Field(default=5, ge=2, le=10)
    start_date: str | None = None
    end_date: str | None = None


def create_research_v2_router(
    state_dir: Path | None = None,
    lake_dir: Path | None = None,
) -> APIRouter:
    """Create mountable FastAPI router for V2 multi-agent lab and factor analysis."""
    router = APIRouter(tags=["research-v2"])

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

    @router.post("/api/research/multi-agent")
    def run_multi_agent_research(req: MultiAgentResearchRequest) -> dict[str, Any]:
        resolved_state, resolved_lake = _resolve_paths()
        lake = ParquetDataLake(resolved_lake)
        sym = _validate_symbol(req.symbol)
        s_date = _parse_optional_iso_date(req.start_date, "start_date")
        e_date = _parse_optional_iso_date(req.end_date, "end_date")
        bars = _load_lake_bars(lake, sym, s_date, e_date)
        if not bars:
            raise HTTPException(
                status_code=404,
                detail=f"No local Parquet lake bars found for symbol {sym!r}",
            )

        sp_date = _parse_optional_iso_date(req.split_date, "split_date")
        if sp_date is None:
            split_idx = max(0, min(len(bars) - 2, int(len(bars) * 0.65)))
            sp_date = bars[split_idx].market_date

        min_oos = _parse_decimal(req.min_oos_return_pct, "min_oos_return_pct")
        max_dd = _parse_decimal(req.max_oos_drawdown_pct, "max_oos_drawdown_pct")
        if req.lot_size is not None and req.lot_size <= 0:
            raise HTTPException(status_code=400, detail="lot_size must be positive")

        store = LabExperimentStore(resolved_state / "research_lab.db")
        lab = MultiAgentResearchLab(store=store, model_provider=MockModelProvider())
        wf_id = f"LAB-{datetime.now(UTC).strftime('%Y%m%d%H%M%S%f')}"
        try:
            outcome = lab.run_experiment(
                workflow_id=wf_id,
                symbol=sym,
                bars=bars,
                split_date=sp_date,
                research_goal=req.research_goal,
                candidates=req.candidates,
                min_oos_return_pct=min_oos,
                max_oos_drawdown_pct=max_dd,
                lot_size=req.lot_size,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return outcome.to_dict()

    @router.post("/api/research/factor-analysis")
    def run_factor_analysis(req: FactorAnalysisRequest) -> dict[str, Any]:
        _, resolved_lake = _resolve_paths()
        lake = ParquetDataLake(resolved_lake)
        s_date = _parse_optional_iso_date(req.start_date, "start_date")
        e_date = _parse_optional_iso_date(req.end_date, "end_date")

        bars_by_sym: dict[str, tuple[NormalizedBar, ...]] = {}
        for raw_sym in req.symbols:
            sym = _validate_symbol(raw_sym)
            bars = _load_lake_bars(lake, sym, s_date, e_date)
            if not bars:
                raise HTTPException(
                    status_code=404,
                    detail=f"No local Parquet lake bars found for symbol {sym!r}",
                )
            bars_by_sym[sym] = bars

        try:
            factor_by_date, fwd_by_date = build_factor_and_forward_returns_from_bars(
                bars_by_symbol=bars_by_sym,
                factor_kind=req.factor_kind,
                lookback=req.lookback,
                forward_horizon=req.forward_horizon,
            )
            tearsheet = compute_factor_tearsheet(
                factor_values_by_date=factor_by_date,
                forward_returns_by_date=fwd_by_date,
                n_quantiles=req.n_quantiles,
                factor_name=req.factor_name or f"{req.factor_kind}_{req.lookback}",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return tearsheet.to_dict()

    return router


router = create_research_v2_router()
