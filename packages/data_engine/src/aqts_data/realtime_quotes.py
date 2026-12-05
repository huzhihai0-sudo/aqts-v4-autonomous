"""Three-mode real-time quote hub and normalized snapshot model (zero SDK imports)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import struct
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import httpx

from aqts_core.runtime_mode import ModeIsolationError, RuntimeMode, parse_runtime_mode
from aqts_core.types import Currency, Market
from aqts_data.longbridge_quotes import (
    classify_market_session,
    exchange_tz_for_market,
    infer_market_from_symbol,
    normalize_naive_exchange_datetime,
    normalize_push_quote,
)
from aqts_data.market_rules import MarketCalendarService

_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def validate_quote_symbol(symbol: str) -> str:
    """Validate and normalize a market symbol identifier."""
    clean = symbol.strip()
    if not _SYMBOL_RE.match(clean) or ".." in clean or "/" in clean or "\\" in clean:
        raise ValueError(f"Invalid symbol identifier: {symbol!r}")
    return clean


@dataclass(frozen=True)
class QuoteSnapshot:
    """Canonical real-time quote telemetry record with explicit freshness & entitlement flags."""

    symbol: str
    market: Market
    currency: Currency
    source: str
    last_price: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    bid_size: int | None
    ask_size: int | None
    volume: int | None
    turnover: Decimal | None
    market_time_utc: datetime | None
    market_time_exchange_tz: datetime | None
    exchange_tz: str
    received_at_utc: datetime
    latency_ms: float | None
    market_session_state: str
    entitlement_status: str
    subscription_confirmed: bool
    connection_state: str
    stale: bool
    status_badge: str
    lot_size: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "market": self.market.value,
            "currency": self.currency.value,
            "source": self.source,
            "last_price": str(self.last_price) if self.last_price is not None else None,
            "bid": str(self.bid) if self.bid is not None else None,
            "ask": str(self.ask) if self.ask is not None else None,
            "bid_size": self.bid_size,
            "ask_size": self.ask_size,
            "volume": self.volume,
            "turnover": str(self.turnover) if self.turnover is not None else None,
            "market_time_utc": self.market_time_utc.isoformat()
            if self.market_time_utc is not None
            else None,
            "market_time_exchange_tz": self.market_time_exchange_tz.isoformat()
            if self.market_time_exchange_tz is not None
            else None,
            "exchange_tz": self.exchange_tz,
            "received_at_utc": self.received_at_utc.isoformat(),
            "latency_ms": self.latency_ms,
            "market_session_state": self.market_session_state,
            "entitlement_status": self.entitlement_status,
            "subscription_confirmed": self.subscription_confirmed,
            "connection_state": self.connection_state,
            "stale": self.stale,
            "status_badge": self.status_badge,
            "lot_size": self.lot_size,
            "error": self.error,
        }


class RealtimeQuoteHub:
    """Mode-enforced quote hub talking to isolated read-only Longbridge sidecar."""

    def __init__(
        self,
        *,
        mode: RuntimeMode | str | None = None,
        sidecar_url: str | None = None,
        stale_threshold_seconds: float = 15.0,
        timeout_seconds: float = 4.0,
        http_client: httpx.Client | None = None,
        clock: Callable[[], datetime] | None = None,
        calendar: MarketCalendarService | None = None,
    ) -> None:
        raw_mode = (
            mode
            if mode is not None
            else os.environ.get("AQTS_RUNTIME_MODE", RuntimeMode.OFFLINE_REPLAY.value)
        )
        self._mode: RuntimeMode = (
            raw_mode if isinstance(raw_mode, RuntimeMode) else parse_runtime_mode(str(raw_mode))
        )
        raw_url = (
            sidecar_url or os.environ.get("AQTS_QUOTE_SIDECAR_URL") or "http://127.0.0.1:8012"
        ).strip()
        self._sidecar_url = raw_url.rstrip("/")
        self._stale_threshold_seconds = stale_threshold_seconds
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client
        self._clock = clock or (lambda: datetime.now(UTC))
        self._calendar = calendar or MarketCalendarService()
        self._static_info_cache: dict[str, dict[str, Any]] = {}

    @property
    def mode(self) -> RuntimeMode:
        return self._mode

    @property
    def sidecar_url(self) -> str:
        return self._sidecar_url

    @property
    def is_online_mode(self) -> bool:
        return self._mode in (RuntimeMode.SHADOW_ONLINE, RuntimeMode.BROKER_PAPER)

    def assert_online_allowed(self) -> None:
        """Fail closed in OFFLINE_REPLAY mode so no network or sidecar call can occur."""
        if not self.is_online_mode:
            raise ModeIsolationError(
                "Live quote sidecar access is strictly forbidden in OFFLINE_REPLAY mode."
            )

    def _build_offline_snapshot(self, symbol: str) -> QuoteSnapshot:
        mkt = infer_market_from_symbol(symbol)
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD
        tz_name, _ = exchange_tz_for_market(mkt)
        now_utc = self._clock().astimezone(UTC)
        return QuoteSnapshot(
            symbol=symbol,
            market=mkt,
            currency=ccy,
            source="OFFLINE_DISABLED",
            last_price=None,
            bid=None,
            ask=None,
            bid_size=None,
            ask_size=None,
            volume=None,
            turnover=None,
            market_time_utc=None,
            market_time_exchange_tz=None,
            exchange_tz=tz_name,
            received_at_utc=now_utc,
            latency_ms=None,
            market_session_state=classify_market_session(
                mkt, at_utc=now_utc, calendar=self._calendar
            ),
            entitlement_status="OFFLINE_DISABLED",
            subscription_confirmed=False,
            connection_state="OFFLINE_DISABLED",
            stale=False,
            status_badge="OFFLINE_DISABLED",
            lot_size=None,
            error="Live quotes disabled in OFFLINE_REPLAY mode",
        )

    def _build_unavailable_snapshot(
        self, symbol: str, error: str, *, connection_state: str = "DISCONNECTED"
    ) -> QuoteSnapshot:
        mkt = infer_market_from_symbol(symbol)
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD
        tz_name, _ = exchange_tz_for_market(mkt)
        now_utc = self._clock().astimezone(UTC)
        return QuoteSnapshot(
            symbol=symbol,
            market=mkt,
            currency=ccy,
            source="SIDECAR_UNAVAILABLE",
            last_price=None,
            bid=None,
            ask=None,
            bid_size=None,
            ask_size=None,
            volume=None,
            turnover=None,
            market_time_utc=None,
            market_time_exchange_tz=None,
            exchange_tz=tz_name,
            received_at_utc=now_utc,
            latency_ms=None,
            market_session_state=classify_market_session(
                mkt, at_utc=now_utc, calendar=self._calendar
            ),
            entitlement_status="UNAVAILABLE",
            subscription_confirmed=False,
            connection_state=connection_state,
            stale=False,
            status_badge="UNAVAILABLE",
            lot_size=self._static_info_cache.get(symbol, {}).get("lot_size"),
            error=error,
        )

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.assert_online_allowed()
        url = f"{self._sidecar_url}{path}"
        if self._http_client is not None:
            resp = self._http_client.request(
                method,
                url,
                params=params,
                json=json_body,
                timeout=self._timeout_seconds,
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError(f"Expected JSON object from sidecar {path}")
            return payload

        with httpx.Client(timeout=self._timeout_seconds) as client:
            resp = client.request(method, url, params=params, json=json_body)
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError(f"Expected JSON object from sidecar {path}")
            return payload

    def normalize_sidecar_event(
        self,
        payload: Mapping[str, Any],
        *,
        connection_state: str = "CONNECTED",
    ) -> QuoteSnapshot:
        """Convert a raw sidecar quote dict into a freshness-checked QuoteSnapshot."""
        now_utc = self._clock().astimezone(UTC)
        norm = normalize_push_quote(
            payload,
            received_at_utc=payload.get("received_at_utc") or now_utc,
            calendar=self._calendar,
        )
        sym = norm["symbol"]
        mkt = norm["market"]
        market_time_utc: datetime | None = norm["market_time_utc"]
        if market_time_utc is not None and norm["market_time_exchange_tz"] is None:
            norm["market_time_exchange_tz"] = normalize_naive_exchange_datetime(
                market_time_utc, mkt
            )

        session_state = str(norm["market_session_state"])
        entitlement = str(norm["entitlement_status"])
        age_seconds = (
            (now_utc - market_time_utc).total_seconds() if market_time_utc is not None else None
        )

        has_price = (
            norm["last_price"] is not None or norm["bid"] is not None or norm["ask"] is not None
        )

        if entitlement == "PERMISSION_INSUFFICIENT":
            stale = False
            badge = "PERMISSION_INSUFFICIENT"
        elif not has_price:
            stale = False
            badge = "MARKET_CLOSED" if session_state == "CLOSED" else "UNAVAILABLE"
        elif session_state == "CLOSED":
            stale = False
            badge = "MARKET_CLOSED"
        elif session_state == "OPEN":
            stale = age_seconds is None or age_seconds > self._stale_threshold_seconds
            if entitlement == "DELAYED":
                stale = True
            badge = "STALE" if stale else "LIVE"
        elif session_state == "PRE_POST":
            stale = age_seconds is not None and age_seconds > self._stale_threshold_seconds
            if entitlement == "DELAYED":
                stale = True
            badge = "STALE" if stale else "PRE_POST"
        else:
            stale = age_seconds is not None and age_seconds > self._stale_threshold_seconds
            badge = "STALE" if stale else "LIVE"

        raw_lot = payload.get("lot_size")
        cached_lot = self._static_info_cache.get(sym, {}).get("lot_size")
        lot_size = int(raw_lot) if raw_lot is not None else cached_lot

        return QuoteSnapshot(
            symbol=sym,
            market=mkt,
            currency=norm["currency"],
            source=str(norm["source"]),
            last_price=norm["last_price"],
            bid=norm["bid"],
            ask=norm["ask"],
            bid_size=norm["bid_size"],
            ask_size=norm["ask_size"],
            volume=norm["volume"],
            turnover=norm["turnover"],
            market_time_utc=market_time_utc,
            market_time_exchange_tz=norm["market_time_exchange_tz"],
            exchange_tz=str(norm["exchange_tz"]),
            received_at_utc=norm["received_at_utc"],
            latency_ms=norm["latency_ms"],
            market_session_state=session_state,
            entitlement_status=entitlement,
            subscription_confirmed=bool(norm["subscription_confirmed"]),
            connection_state=str(payload.get("connection_state") or connection_state),
            stale=stale,
            status_badge=badge,
            lot_size=lot_size,
            error=str(payload["error"]) if payload.get("error") else None,
        )

    def get_health(self) -> dict[str, Any]:
        if not self.is_online_mode:
            return {
                "mode": self._mode.value,
                "connection_state": "OFFLINE_DISABLED",
                "reconnect_count": 0,
                "subscribed_symbols": [],
                "last_error": None,
            }
        try:
            data = self._request_json("GET", "/v1/health")
            return {"mode": self._mode.value, **data}
        except Exception as exc:
            return {
                "mode": self._mode.value,
                "connection_state": "DISCONNECTED",
                "reconnect_count": 0,
                "subscribed_symbols": [],
                "last_error": str(exc),
            }

    def get_entitlements(self) -> dict[str, Any]:
        if not self.is_online_mode:
            return {
                "mode": self._mode.value,
                "available": False,
                "status": "OFFLINE_DISABLED",
                "packages": [],
                "quote_level": {},
            }
        try:
            data = self._request_json("GET", "/v1/entitlements")
            return {"mode": self._mode.value, "available": True, "status": "OK", **data}
        except Exception as exc:
            return {
                "mode": self._mode.value,
                "available": False,
                "status": "UNAVAILABLE",
                "packages": [],
                "quote_level": {},
                "error": str(exc),
            }

    def subscribe(self, symbols: Sequence[str]) -> dict[str, Any]:
        self.assert_online_allowed()
        clean = [validate_quote_symbol(s) for s in symbols if s and s.strip()]
        if not clean:
            raise ValueError("At least one valid symbol is required")
        return self._request_json("POST", "/v1/subscribe", json_body={"symbols": clean})

    def unsubscribe(self, symbols: Sequence[str]) -> dict[str, Any]:
        self.assert_online_allowed()
        clean = [validate_quote_symbol(s) for s in symbols if s and s.strip()]
        if not clean:
            raise ValueError("At least one valid symbol is required")
        return self._request_json("POST", "/v1/unsubscribe", json_body={"symbols": clean})

    def get_static_info(self, symbols: Sequence[str]) -> dict[str, dict[str, Any]]:
        self.assert_online_allowed()
        clean = [validate_quote_symbol(s) for s in symbols if s and s.strip()]
        missing = [s for s in clean if s not in self._static_info_cache]
        if missing:
            payload = self._request_json(
                "GET", "/v1/static-info", params={"symbols": ",".join(missing)}
            )
            items = payload.get("items") or payload.get("static_info") or []
            if isinstance(items, dict):
                for sym, info in items.items():
                    if isinstance(info, dict):
                        self._static_info_cache[sym] = info
            elif isinstance(items, list):
                for info in items:
                    if isinstance(info, dict) and info.get("symbol"):
                        self._static_info_cache[str(info["symbol"])] = info
        return {s: self._static_info_cache[s] for s in clean if s in self._static_info_cache}

    def get_live_quotes(self, symbols: Sequence[str]) -> list[QuoteSnapshot]:
        clean = [validate_quote_symbol(s) for s in symbols if s and s.strip()]
        if not clean:
            return []
        if not self.is_online_mode:
            return [self._build_offline_snapshot(s) for s in clean]

        try:
            payload = self._request_json("GET", "/v1/quotes", params={"symbols": ",".join(clean)})
        except Exception as exc:
            err = f"Sidecar unavailable: {exc}"
            return [self._build_unavailable_snapshot(s, err) for s in clean]

        conn_state = str(payload.get("connection_state") or "CONNECTED")
        raw_quotes = payload.get("quotes") or []
        by_sym: dict[str, dict[str, Any]] = {}
        if isinstance(raw_quotes, dict):
            for k, v in raw_quotes.items():
                if isinstance(v, dict):
                    by_sym[str(k)] = {"symbol": k, **v}
        elif isinstance(raw_quotes, list):
            for item in raw_quotes:
                if isinstance(item, dict) and item.get("symbol"):
                    by_sym[str(item["symbol"])] = item

        out: list[QuoteSnapshot] = []
        for sym in clean:
            item = by_sym.get(sym)
            if item is None:
                out.append(
                    self._build_unavailable_snapshot(
                        sym,
                        "Symbol not returned by quote sidecar",
                        connection_state=conn_state,
                    )
                )
            else:
                out.append(self.normalize_sidecar_event(item, connection_state=conn_state))
        return out

    def get_history_daily(
        self, symbol: str, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        self.assert_online_allowed()
        sym = validate_quote_symbol(symbol)
        payload = self._request_json(
            "GET",
            "/v1/history-daily",
            params={
                "symbol": sym,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
            },
        )
        bars = payload.get("bars") or []
        return list(bars) if isinstance(bars, list) else []

    def ws_quotes_url(self, symbols: Sequence[str] = ()) -> str:
        parsed = urlparse(self._sidecar_url)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        base = f"{ws_scheme}://{parsed.netloc}/v1/ws/quotes"
        clean = [validate_quote_symbol(s) for s in symbols if s and s.strip()]
        if clean:
            return f"{base}?symbols={','.join(clean)}"
        return base


async def iter_sidecar_ws_events(
    ws_url: str,
    *,
    connect_timeout: float = 3.0,
) -> AsyncIterator[dict[str, Any]]:
    """Minimal RFC 6455 text-frame WS client using Python stdlib asyncio (zero extra deps)."""
    parsed = urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port), timeout=connect_timeout
    )
    try:
        key_bytes = os.urandom(16)
        sec_key = base64.b64encode(key_bytes).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {sec_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        writer.write(req.encode("ascii"))
        await writer.drain()

        header_blob = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=connect_timeout)
        status_line = header_blob.split(b"\r\n", 1)[0].decode("latin1")
        if "101" not in status_line:
            raise ConnectionError(f"WebSocket handshake failed: {status_line}")

        expected_accept = base64.b64encode(
            hashlib.sha1((sec_key + _WS_GUID).encode("ascii")).digest()  # noqa: S324
        ).decode("ascii")
        if expected_accept.encode("ascii") not in header_blob:
            raise ConnectionError("Invalid Sec-WebSocket-Accept from sidecar")

        while True:
            hdr = await reader.readexactly(2)
            b1, b2 = hdr[0], hdr[1]
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", await reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await reader.readexactly(8))[0]
            mask_key = await reader.readexactly(4) if masked else b""
            payload = bytearray(await reader.readexactly(length))
            if masked:
                for i in range(length):
                    payload[i] ^= mask_key[i % 4]

            if opcode == 0x8:  # Close
                break
            if opcode == 0x9:  # Ping -> Pong
                pong_mask = os.urandom(4)
                plen = len(payload)
                if plen < 126:
                    frame_hdr = bytes([0x8A, 0x80 | plen]) + pong_mask
                else:
                    frame_hdr = struct.pack("!BBH", 0x8A, 0x80 | 126, plen) + pong_mask
                masked_p = bytes(payload[i] ^ pong_mask[i % 4] for i in range(plen))
                writer.write(frame_hdr + masked_p)
                await writer.drain()
                continue
            if opcode in (0x1, 0x2):  # Text / Binary JSON
                try:
                    msg = json.loads(payload.decode("utf-8"))
                    if isinstance(msg, dict):
                        yield msg
                except json.JSONDecodeError:
                    continue
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
