"""Mountable FastAPI router for real-time quotes, subscriptions, entitlements, and WS stream."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from aqts_core.runtime_mode import ModeIsolationError
from aqts_data.realtime_quotes import (
    RealtimeQuoteHub,
    iter_sidecar_ws_events,
    validate_quote_symbol,
)


class SubscribeQuotesRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)


def _parse_symbols_csv(raw: str) -> list[str]:
    items = [s.strip() for s in raw.split(",") if s.strip()]
    if not items:
        raise HTTPException(status_code=400, detail="At least one symbol must be provided")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        try:
            sym = validate_quote_symbol(item)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def _validate_symbols_list(raw: list[str]) -> list[str]:
    if not raw:
        raise HTTPException(status_code=400, detail="symbols list must not be empty")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        try:
            sym = validate_quote_symbol(item)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def create_quotes_router(
    hub: RealtimeQuoteHub | None = None,
    *,
    hub_provider: Callable[[], RealtimeQuoteHub] | None = None,
    ws_stream_factory: Callable[[RealtimeQuoteHub, list[str]], AsyncIterator[dict[str, Any]]]
    | None = None,
) -> APIRouter:
    """Create a mountable APIRouter for V2 real-time quote endpoints and WS streaming."""
    router = APIRouter(tags=["quotes"])

    def _get_hub() -> RealtimeQuoteHub:
        if hub_provider is not None:
            return hub_provider()
        if hub is not None:
            return hub
        return RealtimeQuoteHub()

    @router.get("/api/quotes/live")
    def get_live_quotes(
        symbols: str = Query(..., description="Comma-separated symbol list, e.g. AAPL.US,700.HK"),
    ) -> dict[str, Any]:
        sym_list = _parse_symbols_csv(symbols)
        active_hub = _get_hub()
        snapshots = active_hub.get_live_quotes(sym_list)
        return {
            "mode": active_hub.mode.value,
            "status": "OFFLINE_DISABLED" if not active_hub.is_online_mode else "OK",
            "quotes": [s.to_dict() for s in snapshots],
            "timestamp_utc": datetime.now(UTC).isoformat(),
        }

    @router.post("/api/quotes/subscribe")
    def subscribe_quotes(req: SubscribeQuotesRequest) -> dict[str, Any]:
        sym_list = _validate_symbols_list(req.symbols)
        active_hub = _get_hub()
        try:
            res = active_hub.subscribe(sym_list)
        except ModeIsolationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Quote sidecar error: {exc}") from exc
        return {
            "mode": active_hub.mode.value,
            **res,
        }

    @router.get("/api/quotes/entitlements")
    def get_quote_entitlements() -> dict[str, Any]:
        active_hub = _get_hub()
        return active_hub.get_entitlements()

    @router.websocket("/ws/quotes")
    async def ws_quotes(websocket: WebSocket) -> None:
        await websocket.accept()
        active_hub = _get_hub()
        raw_syms = websocket.query_params.get("symbols", "")
        tracked: list[str] = []
        if raw_syms.strip():
            for part in raw_syms.split(","):
                if part.strip():
                    try:
                        tracked.append(validate_quote_symbol(part))
                    except ValueError:
                        await websocket.send_json(
                            {"type": "error", "detail": f"Invalid symbol: {part!r}"}
                        )
                        await websocket.close(code=1008)
                        return

        if not active_hub.is_online_mode:
            snapshots = active_hub.get_live_quotes(tracked)
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "mode": active_hub.mode.value,
                    "connection_state": "OFFLINE_DISABLED",
                    "status": "OFFLINE_DISABLED",
                    "quotes": [s.to_dict() for s in snapshots],
                    "timestamp_utc": datetime.now(UTC).isoformat(),
                }
            )
            try:
                while True:
                    msg_text = await websocket.receive_text()
                    with contextlib.suppress(json.JSONDecodeError):
                        msg = json.loads(msg_text)
                        if isinstance(msg, dict) and msg.get("action") == "ping":
                            await websocket.send_json(
                                {"type": "pong", "timestamp_utc": datetime.now(UTC).isoformat()}
                            )
                        else:
                            await websocket.send_json(
                                {
                                    "type": "status",
                                    "mode": active_hub.mode.value,
                                    "connection_state": "OFFLINE_DISABLED",
                                    "status": "OFFLINE_DISABLED",
                                    "detail": "Live quotes disabled in OFFLINE_REPLAY mode",
                                }
                            )
            except WebSocketDisconnect:
                return

        # Online modes (SHADOW_ONLINE / BROKER_PAPER)
        if tracked:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(active_hub.subscribe, tracked)

        initial_snaps = await asyncio.to_thread(active_hub.get_live_quotes, tracked)
        conn_state = initial_snaps[0].connection_state if initial_snaps else "CONNECTED"
        await websocket.send_json(
            {
                "type": "snapshot",
                "mode": active_hub.mode.value,
                "connection_state": conn_state,
                "quotes": [s.to_dict() for s in initial_snaps],
                "timestamp_utc": datetime.now(UTC).isoformat(),
            }
        )

        stop_event = asyncio.Event()

        async def _relay_sidecar_stream() -> None:
            if ws_stream_factory is not None:
                try:
                    async for raw_ev in ws_stream_factory(active_hub, list(tracked)):
                        if stop_event.is_set():
                            break
                        if "quotes" in raw_ev and isinstance(raw_ev["quotes"], list):
                            for item in raw_ev["quotes"]:
                                if isinstance(item, dict) and (
                                    not tracked or item.get("symbol") in tracked
                                ):
                                    snap = active_hub.normalize_sidecar_event(item)
                                    await websocket.send_json(
                                        {
                                            "type": "quote",
                                            "mode": active_hub.mode.value,
                                            "quote": snap.to_dict(),
                                        }
                                    )
                        elif raw_ev.get("symbol"):
                            if not tracked or raw_ev["symbol"] in tracked:
                                snap = active_hub.normalize_sidecar_event(raw_ev)
                                await websocket.send_json(
                                    {
                                        "type": "quote",
                                        "mode": active_hub.mode.value,
                                        "quote": snap.to_dict(),
                                    }
                                )
                        elif raw_ev.get("type"):
                            await websocket.send_json(raw_ev)
                except Exception as exc:
                    if not stop_event.is_set():
                        await websocket.send_json(
                            {
                                "type": "status",
                                "mode": active_hub.mode.value,
                                "connection_state": "DISCONNECTED",
                                "error": str(exc),
                            }
                        )
                return

            # Default live sidecar WS relay with graceful HTTP snapshot polling fallback
            while not stop_event.is_set():
                try:
                    ws_url = active_hub.ws_quotes_url(tracked)
                    async for raw_ev in iter_sidecar_ws_events(ws_url):
                        if stop_event.is_set():
                            break
                        raw_quote = raw_ev.get("quote")
                        payload = raw_quote if isinstance(raw_quote, dict) else raw_ev
                        if isinstance(payload, dict) and payload.get("symbol"):
                            if not tracked or payload["symbol"] in tracked:
                                snap = active_hub.normalize_sidecar_event(payload)
                                await websocket.send_json(
                                    {
                                        "type": "quote",
                                        "mode": active_hub.mode.value,
                                        "quote": snap.to_dict(),
                                    }
                                )
                        elif isinstance(raw_ev.get("quotes"), list):
                            for item in raw_ev["quotes"]:
                                if isinstance(item, dict) and item.get("symbol"):
                                    if not tracked or item["symbol"] in tracked:
                                        snap = active_hub.normalize_sidecar_event(item)
                                        await websocket.send_json(
                                            {
                                                "type": "quote",
                                                "mode": active_hub.mode.value,
                                                "quote": snap.to_dict(),
                                            }
                                        )
                except asyncio.CancelledError:
                    break
                except Exception:
                    if stop_event.is_set():
                        break
                    if tracked:
                        snaps = await asyncio.to_thread(active_hub.get_live_quotes, tracked)
                        await websocket.send_json(
                            {
                                "type": "snapshot",
                                "mode": active_hub.mode.value,
                                "connection_state": snaps[0].connection_state
                                if snaps
                                else "DISCONNECTED",
                                "quotes": [s.to_dict() for s in snaps],
                                "timestamp_utc": datetime.now(UTC).isoformat(),
                            }
                        )
                    await asyncio.sleep(2.0)

        stream_task = asyncio.create_task(_relay_sidecar_stream())
        try:
            while True:
                msg_text = await websocket.receive_text()
                try:
                    msg = json.loads(msg_text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("action") == "ping":
                    await websocket.send_json(
                        {"type": "pong", "timestamp_utc": datetime.now(UTC).isoformat()}
                    )
                elif "symbols" in msg and isinstance(msg["symbols"], list):
                    new_syms: list[str] = []
                    for item in msg["symbols"]:
                        if isinstance(item, str) and item.strip():
                            with contextlib.suppress(ValueError):
                                new_syms.append(validate_quote_symbol(item))
                    if new_syms:
                        tracked.clear()
                        tracked.extend(dict.fromkeys(new_syms))
                        with contextlib.suppress(Exception):
                            await asyncio.to_thread(active_hub.subscribe, tracked)
                        snaps = await asyncio.to_thread(active_hub.get_live_quotes, tracked)
                        await websocket.send_json(
                            {
                                "type": "snapshot",
                                "mode": active_hub.mode.value,
                                "connection_state": snaps[0].connection_state
                                if snaps
                                else "CONNECTED",
                                "quotes": [s.to_dict() for s in snaps],
                                "timestamp_utc": datetime.now(UTC).isoformat(),
                            }
                        )
        except WebSocketDisconnect:
            pass
        finally:
            stop_event.set()
            stream_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stream_task

    return router


router = create_quotes_router()
