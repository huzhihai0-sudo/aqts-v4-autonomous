"""Mountable FastAPI routes for user-authored Safe Declarative Custom Strategies (DSL)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aqts_core.local_store import LocalStateStore
from aqts_strategy.dsl_strategy import (
    DSL_SCHEMA_VERSION,
    DeclarativeDslStrategy,
    validate_dsl_spec,
)

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


def _clean_custom_id(raw: str) -> str:
    sid = raw.strip()
    if sid.startswith("custom:"):
        sid = sid[len("custom:") :]
    if "@v" in sid:
        sid = sid.split("@v", 1)[0]
    if not _ID_RE.match(sid):
        raise HTTPException(status_code=400, detail=f"Invalid custom strategy_id: {raw!r}")
    return sid


def parse_custom_strategy_ref(strategy_id: str) -> tuple[str, int | None] | None:
    """Parse 'custom:<id>' or 'custom:<id>@v<N>'; return None for built-in IDs."""
    clean = strategy_id.strip()
    if not clean.startswith("custom:"):
        return None
    rest = clean[len("custom:") :]
    ver: int | None = None
    if "@v" in rest:
        id_part, ver_part = rest.split("@v", 1)
        if not ver_part.isdigit() or int(ver_part) <= 0:
            raise HTTPException(
                status_code=400, detail=f"Invalid custom strategy version tag: {strategy_id!r}"
            )
        ver = int(ver_part)
    else:
        id_part = rest
    if not _ID_RE.match(id_part):
        raise HTTPException(status_code=400, detail=f"Invalid custom strategy_id: {strategy_id!r}")
    return id_part, ver


class CustomStrategyUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: dict[str, Any]
    change_note: str = Field(default="", max_length=200)


class CustomStrategyDuplicateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_name: str | None = Field(default=None, max_length=80)


def instantiate_custom_strategy(
    store: LocalStateStore,
    strategy_id: str,
    params_override: dict[str, Any] | None = None,
) -> DeclarativeDslStrategy:
    """Load and validate a stored custom strategy DSL spec into a DeclarativeDslStrategy."""
    parsed = parse_custom_strategy_ref(strategy_id)
    if parsed is None:
        raise HTTPException(
            status_code=400, detail=f"Not a custom strategy reference: {strategy_id}"
        )
    cid, ver = parsed
    rec = store.get_custom_strategy(cid, version=ver)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Custom strategy not found: {strategy_id}")
    raw_spec = dict(rec["spec"])
    if params_override:
        for key in (
            "position_weight",
            "take_profit_pct",
            "stop_loss_pct",
            "buy_rules",
            "sell_rules",
        ):
            if key in params_override and params_override[key] is not None:
                raw_spec[key] = params_override[key]
    try:
        spec = validate_dsl_spec(raw_spec)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid DSL spec/override: {exc}") from exc
    return DeclarativeDslStrategy(
        spec,
        strategy_id=f"custom:{cid}",
        version=f"v{rec['loaded_version']}",
    )


def create_custom_strategies_router(store: LocalStateStore) -> APIRouter:
    """Build APIRouter for declarative custom strategy CRUD, versions, cloning & export."""
    router = APIRouter(prefix="/api/custom-strategies", tags=["custom-strategies"])

    @router.get("")
    def list_custom_strategies() -> list[dict[str, Any]]:
        return store.list_custom_strategies()

    @router.post("")
    def create_custom_strategy(req: CustomStrategyUpsertRequest) -> dict[str, Any]:
        try:
            spec = validate_dsl_spec(req.spec)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid strategy DSL: {exc}") from exc
        note = req.change_note.strip() or "Initial version (v1)"
        return store.create_custom_strategy(
            name=spec.name,
            description=spec.description,
            spec=spec.canonical_dict(),
            change_note=note,
        )

    @router.get("/{strategy_id}")
    def get_custom_strategy(
        strategy_id: str, version: int | None = Query(default=None, ge=1)
    ) -> dict[str, Any]:
        cid = _clean_custom_id(strategy_id)
        rec = store.get_custom_strategy(cid, version=version)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
        return rec

    @router.put("/{strategy_id}")
    def update_custom_strategy(
        strategy_id: str, req: CustomStrategyUpsertRequest
    ) -> dict[str, Any]:
        cid = _clean_custom_id(strategy_id)
        try:
            spec = validate_dsl_spec(req.spec)
        except (ValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid strategy DSL: {exc}") from exc
        note = req.change_note.strip() or "Updated rules/parameters"
        updated = store.update_custom_strategy(
            cid,
            name=spec.name,
            description=spec.description,
            spec=spec.canonical_dict(),
            change_note=note,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
        return updated

    @router.post("/{strategy_id}/duplicate")
    def duplicate_custom_strategy(
        strategy_id: str, req: CustomStrategyDuplicateRequest | None = None
    ) -> dict[str, Any]:
        cid = _clean_custom_id(strategy_id)
        new_name = req.new_name.strip() if req and req.new_name else None
        if new_name:
            # Validate cloned name against DSL text guard
            src = store.get_custom_strategy(cid)
            if src is None:
                raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
            probe = dict(src["spec"])
            probe["name"] = new_name
            try:
                validate_dsl_spec(probe)
            except (ValidationError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=f"Invalid new_name: {exc}") from exc
        dup = store.duplicate_custom_strategy(cid, new_name=new_name)
        if dup is None:
            raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
        return dup

    @router.get("/{strategy_id}/versions")
    def list_versions(strategy_id: str) -> list[dict[str, Any]]:
        cid = _clean_custom_id(strategy_id)
        if store.get_custom_strategy(cid) is None:
            raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
        return store.list_custom_strategy_versions(cid)

    @router.get("/{strategy_id}/export")
    def export_custom_strategy(
        strategy_id: str, version: int | None = Query(default=None, ge=1)
    ) -> JSONResponse:
        cid = _clean_custom_id(strategy_id)
        rec = store.get_custom_strategy(cid, version=version)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
        ver = rec["loaded_version"]
        payload = {
            "export_schema": "aqts-strategy-export-v1",
            "dsl_schema_version": DSL_SCHEMA_VERSION,
            "exported_at_utc": datetime.now(UTC).isoformat(),
            "strategy_id": rec["strategy_id"],
            "full_strategy_id": rec["full_strategy_id"],
            "version": ver,
            "versioned_strategy_id": f"custom:{cid}@v{ver}",
            "spec_sha256": rec["spec_sha256"],
            "spec": rec["spec"],
        }
        return JSONResponse(
            content=json.loads(json.dumps(payload, ensure_ascii=False)),
            headers={
                "Content-Disposition": f'attachment; filename="{cid}_v{ver}.json"',
            },
        )

    @router.delete("/{strategy_id}")
    def delete_custom_strategy(strategy_id: str) -> dict[str, Any]:
        cid = _clean_custom_id(strategy_id)
        deleted = store.delete_custom_strategy(cid)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Custom strategy not found: {cid}")
        return {"deleted": True, "strategy_id": cid}

    return router
