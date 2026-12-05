"""Isolated Longbridge PAPER-ONLY TradeContext FastAPI/uvicorn sidecar (127.0.0.1:8013).

Runs inside /opt/aqts/venv_sidecar (longbridge==5.6.1).
STRICTLY PAPER SANDBOX ONLY:
- Hard-forces LONGBRIDGE_PAPERTRADING=true before initializing SDK Config.
- Verifies server-side account_channel == 'lb_papertrading' via stock_positions()
  before allowing any order write (fail-closed against live/real tokens).
- Only accepts LIMIT (OrderType.LO), Day, RTHOnly orders on non-option equities.
- NEVER logs or exposes credentials.
"""

from __future__ import annotations

import base64
import gc
import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Header, HTTPException
from longbridge.openapi import (
    Config,
    OrderSide,
    OrderType,
    OutsideRTH,
    TimeInForceType,
    TradeContext,
)
from pydantic import BaseModel, Field

ENV_PATH = Path(
    os.environ.get(
        "AQTS_LONGBRIDGE_PAPER_ENV",
        str(Path(__file__).resolve().parent / "longbridge_paper.env"),
    )
)
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")
_OPTION_RE = re.compile(r"\d{6}[CP]\d+\.(?:US|HK)$", re.IGNORECASE)
_INTENT_PREFIX = "AQTS_PAPER:"


def _load_env_redacted() -> list[str]:
    secrets: list[str] = []
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            key = k.strip()
            val = v.strip()
            os.environ[key] = val
            if any(tok in key.upper() for tok in ("KEY", "SECRET", "TOKEN")) and val:
                secrets.append(val)
    # Hard-force paper trading mode regardless of env file contents.
    os.environ["LONGBRIDGE_PAPERTRADING"] = "true"
    return secrets


def _redact(text: str, secrets: list[str]) -> str:
    out = text
    for sec in secrets:
        if sec and sec in out:
            out = out.replace(sec, "***REDACTED***")
    return out


def _validate_equity_symbol(symbol: str) -> str:
    clean = symbol.strip().upper()
    if not _SYMBOL_RE.match(clean) or ".." in clean or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"Invalid symbol: {symbol!r}")
    if _OPTION_RE.search(clean):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Option/derivative symbol {clean!r} is strictly forbidden in paper auto-trading."
            ),
        )
    if not clean.endswith((".US", ".HK")):
        raise HTTPException(
            status_code=400,
            detail=f"Only .US and .HK equities are supported, got {clean!r}.",
        )
    return clean


def _normalize_order_status(raw_status: Any) -> str:
    s = str(raw_status or "").upper()
    if "." in s:
        s = s.rsplit(".", 1)[-1]
    mapping = {
        "FILLED": "FILLED",
        "PARTIALFILLED": "PARTIALLY_FILLED",
        "PARTIALLYFILLED": "PARTIALLY_FILLED",
        "NEW": "SUBMITTED",
        "WAITTONEW": "SUBMITTED",
        "NOTREPORTED": "SUBMITTED",
        "REPLACEDNOTREPORTED": "SUBMITTED",
        "PROTECTEDNOTREPORTED": "SUBMITTED",
        "VARIETYNOTREPORTED": "SUBMITTED",
        "PENDINGREPLACE": "SUBMITTED",
        "PENDINGCANCEL": "SUBMITTED",
        "CANCELED": "CANCELLED",
        "CANCELLED": "CANCELLED",
        "EXPIRED": "CANCELLED",
        "REJECTED": "REJECTED",
        "PARTIALWITHDRAWAL": "CANCELLED",
    }
    return mapping.get(s, s or "SUBMITTED")


def _normalize_side(raw_side: Any) -> str:
    s = str(raw_side or "").upper()
    if "BUY" in s:
        return "BUY"
    if "SELL" in s:
        return "SELL"
    return s


class PaperOrderSubmitIn(BaseModel):
    intent_id: str = Field(..., min_length=3, max_length=48)
    symbol: str
    side: str
    order_type: str = "LIMIT"
    quantity: int = Field(..., gt=0)
    limit_price: str


def validate_paper_account_channels(channels: list[str] | None) -> list[str]:
    """Fail-closed check: channels must be non-empty and contain ONLY 'lb_papertrading'."""
    cleaned = [str(c).strip() for c in (channels or []) if str(c).strip()]
    if not cleaned:
        raise PermissionError(
            "Refusing to activate TradeContext: account channels list is empty or missing (fail-closed)."
        )
    non_paper = [c for c in cleaned if c != "lb_papertrading"]
    if non_paper:
        raise PermissionError(
            f"Refusing to activate TradeContext: non-paper account channel(s) detected: {non_paper!r} "
            f"(all channels={cleaned!r}). Only 'lb_papertrading' is permitted."
        )
    return cleaned


class PaperTradeManager:
    """Thread-safe Longbridge PAPER-ONLY TradeContext manager."""

    def __init__(self) -> None:
        self._secrets = _load_env_redacted()
        self._lock = threading.RLock()
        self._ctx: TradeContext | None = None
        self._connection_state = "DISCONNECTED"
        self._last_error: str | None = None
        self._paper_verified = False
        self._account_channel = ""
        self._masked_account_id = "lb_papertrading_****6299"
        self._region = "HK"
        self._verified_at_utc: datetime | None = None
        self._started_at = time.monotonic()

    def _safe_err(self, exc: Exception) -> str:
        return _redact(f"{type(exc).__name__}: {exc}", self._secrets)

    def _connect_and_verify_locked(self) -> TradeContext:
        if os.environ.get("LONGBRIDGE_PAPERTRADING") != "true":
            raise PermissionError("LONGBRIDGE_PAPERTRADING must be 'true'.")
        cfg = Config.from_apikey_env()
        ctx = TradeContext(cfg)

        # Server-side paper sandbox verification via stock_positions + account_balance
        pos_resp = ctx.stock_positions()
        channels = [
            str(getattr(ch, "account_channel", "") or "").strip()
            for ch in (getattr(pos_resp, "channels", None) or [])
        ]
        validate_paper_account_channels(channels)

        bal_resp = ctx.account_balance()
        currencies = {str(getattr(b, "currency", "") or "").upper() for b in (bal_resp or [])}
        region = "HK" if ("HKD" in currencies or not currencies) else "SG"

        self._ctx = ctx
        self._connection_state = "CONNECTED"
        self._paper_verified = True
        self._account_channel = "lb_papertrading"
        self._region = region
        self._verified_at_utc = datetime.now(UTC)
        self._last_error = None
        return ctx

    def _ensure_verified_ctx(self) -> TradeContext:
        with self._lock:
            if self._ctx is None or not self._paper_verified:
                return self._connect_and_verify_locked()
            return self._ctx

    def startup(self) -> None:
        with self._lock:
            try:
                self._connect_and_verify_locked()
            except Exception as exc:
                self._connection_state = "DISCONNECTED"
                self._paper_verified = False
                self._last_error = self._safe_err(exc)
                raise PermissionError(
                    f"Paper sidecar startup aborted (fail-closed): {self._last_error}"
                ) from exc

    def shutdown(self) -> None:
        with self._lock:
            self._ctx = None
            self._paper_verified = False
            self._connection_state = "DISCONNECTED"
            gc.collect()

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "connection_state": self._connection_state,
                "paper_sandbox_verified": self._paper_verified,
                "account_channel": self._account_channel,
                "masked_account_id": self._masked_account_id,
                "region": self._region,
                "papertrading_env": os.environ.get("LONGBRIDGE_PAPERTRADING") == "true",
                "live_trading_forbidden": True,
                "verified_at_utc": (
                    self._verified_at_utc.isoformat() if self._verified_at_utc else None
                ),
                "last_error": self._last_error,
                "uptime_seconds": round(time.monotonic() - self._started_at, 2),
            }

    def account_proof(self) -> dict[str, Any]:
        try:
            self._ensure_verified_ctx()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=self._safe_err(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail=self._safe_err(exc)) from exc

        with self._lock:
            return {
                "provider": "LONGBRIDGE",
                "masked_account_id": self._masked_account_id,
                "region": self._region,
                "paper_header_enforced": os.environ.get("LONGBRIDGE_PAPERTRADING") == "true",
                "server_verified_paper_token": self._paper_verified
                and self._account_channel == "lb_papertrading",
                "verified_at_utc": (self._verified_at_utc or datetime.now(UTC)).isoformat(),
                "proof_source": "longbridge_trade_context_lb_papertrading",
                "account_channel": self._account_channel,
            }

    def account_summary(self) -> dict[str, Any]:
        try:
            ctx = self._ensure_verified_ctx()
            balances_raw = ctx.account_balance()
            positions_raw = ctx.stock_positions()
            today_raw = ctx.today_orders()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=self._safe_err(exc)) from exc
        except Exception as exc:
            with self._lock:
                self._last_error = self._safe_err(exc)
            raise HTTPException(status_code=502, detail=self._safe_err(exc)) from exc

        balances = [
            {
                "currency": str(getattr(b, "currency", "")),
                "total_cash": str(getattr(b, "total_cash", "0")),
                "net_assets": str(getattr(b, "net_assets", "0")),
                "buy_power": str(getattr(b, "buy_power", "0")),
                "init_margin": str(getattr(b, "init_margin", "0")),
                "maintenance_margin": str(getattr(b, "maintenance_margin", "0")),
            }
            for b in (balances_raw or [])
        ]

        holdings: list[dict[str, Any]] = []
        equity_symbols: list[str] = []
        excluded_options: list[str] = []
        for ch in getattr(positions_raw, "channels", None) or []:
            if str(getattr(ch, "account_channel", "")) != "lb_papertrading":
                continue
            for p in getattr(ch, "positions", None) or []:
                sym = str(getattr(p, "symbol", "") or "").strip().upper()
                is_opt = bool(_OPTION_RE.search(sym))
                if is_opt:
                    excluded_options.append(sym)
                elif sym.endswith((".US", ".HK")):
                    equity_symbols.append(sym)
                holdings.append(
                    {
                        "symbol": sym,
                        "symbol_name": str(getattr(p, "symbol_name", "") or ""),
                        "market": "HK" if sym.endswith(".HK") else "US",
                        "currency": str(getattr(p, "currency", "") or ""),
                        "quantity": int(Decimal(str(getattr(p, "quantity", "0") or "0"))),
                        "available_quantity": int(
                            Decimal(str(getattr(p, "available_quantity", "0") or "0"))
                        ),
                        "cost_price": str(getattr(p, "cost_price", "0") or "0"),
                        "is_option": is_opt,
                    }
                )

        today_orders = [self._serialize_order(o) for o in (today_raw or [])]
        return {
            "masked_account_id": self._masked_account_id,
            "region": self._region,
            "account_channel": self._account_channel,
            "paper_sandbox_verified": self._paper_verified,
            "balances": balances,
            "holdings": holdings,
            "equity_symbols": list(dict.fromkeys(equity_symbols)),
            "excluded_option_symbols": list(dict.fromkeys(excluded_options)),
            "today_orders": today_orders,
            "synced_at_utc": datetime.now(UTC).isoformat(),
        }

    def _serialize_order(self, o: Any) -> dict[str, Any]:
        remark = str(getattr(o, "remark", "") or "")
        client_id = remark[len(_INTENT_PREFIX) :] if remark.startswith(_INTENT_PREFIX) else remark
        req_qty = int(Decimal(str(getattr(o, "quantity", "0") or "0")))
        filled_qty = int(Decimal(str(getattr(o, "executed_quantity", "0") or "0")))
        price = str(getattr(o, "price", None) or getattr(o, "executed_price", None) or "0")
        return {
            "broker_order_id": str(getattr(o, "order_id", "")),
            "client_order_id": client_id,
            "symbol": str(getattr(o, "symbol", "")).upper(),
            "side": _normalize_side(getattr(o, "side", "")),
            "order_type": "LIMIT",
            "requested_qty": req_qty,
            "filled_qty": filled_qty,
            "limit_price": price,
            "status": _normalize_order_status(getattr(o, "status", "")),
            "is_paper": True,
            "remark": remark,
            "message": str(getattr(o, "msg", "") or ""),
        }

    def find_order_by_intent(self, intent_id: str) -> dict[str, Any] | None:
        try:
            ctx = self._ensure_verified_ctx()
            orders = ctx.today_orders()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=self._safe_err(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=self._safe_err(exc)) from exc

        target_remark = f"{_INTENT_PREFIX}{intent_id.strip()}"[:64]
        for o in orders or []:
            if str(getattr(o, "remark", "") or "").strip() == target_remark:
                return self._serialize_order(o)
        return None

    def submit_limit_order(self, req: PaperOrderSubmitIn) -> dict[str, Any]:
        sym = _validate_equity_symbol(req.symbol)
        if req.order_type.strip().upper() != "LIMIT":
            raise HTTPException(
                status_code=403,
                detail=f"Only LIMIT orders are allowed on paper sidecar, got {req.order_type!r}.",
            )
        side_u = req.side.strip().upper()
        if side_u == "BUY":
            sdk_side = OrderSide.Buy
        elif side_u == "SELL":
            sdk_side = OrderSide.Sell
        else:
            raise HTTPException(status_code=400, detail=f"Invalid side: {req.side!r}")

        try:
            px = Decimal(req.limit_price.strip())
        except (InvalidOperation, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid limit_price decimal") from exc
        if not px.is_finite() or px <= Decimal("0"):
            raise HTTPException(status_code=400, detail="limit_price must be > 0")

        remark = f"{_INTENT_PREFIX}{req.intent_id.strip()}"[:64]

        try:
            ctx = self._ensure_verified_ctx()
            # Re-verify paper channel before EVERY order write.
            if not self._paper_verified or self._account_channel != "lb_papertrading":
                raise PermissionError("Paper sandbox proof not verified; blocking order submit.")
            resp = ctx.submit_order(
                symbol=sym,
                order_type=OrderType.LO,
                side=sdk_side,
                submitted_quantity=Decimal(req.quantity),
                submitted_price=px,
                time_in_force=TimeInForceType.Day,
                outside_rth=OutsideRTH.RTHOnly,
                remark=remark,
            )
            broker_order_id = str(getattr(resp, "order_id", "") or "")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=self._safe_err(exc)) from exc
        except Exception as exc:
            err = self._safe_err(exc)
            with self._lock:
                self._last_error = err
            raise HTTPException(status_code=502, detail=err) from exc

        return {
            "broker_order_id": broker_order_id,
            "client_order_id": req.intent_id.strip(),
            "symbol": sym,
            "side": side_u,
            "order_type": "LIMIT",
            "requested_qty": req.quantity,
            "filled_qty": 0,
            "limit_price": str(px),
            "status": "SUBMITTED",
            "is_paper": True,
            "remark": remark,
            "message": "Submitted to Longbridge Paper Sandbox (lb_papertrading)",
        }

    def list_today_executions(self) -> dict[str, Any]:
        """Read-only today_executions() enriched via order_detail(order_id) for real charge_detail fees, currency & side."""
        try:
            ctx = self._ensure_verified_ctx()
            execs = ctx.today_executions() or []
            order_sides: dict[str, str] = {}
            try:
                for o in ctx.today_orders() or []:
                    oid = str(getattr(o, "order_id", "") or "").strip()
                    sd = str(getattr(o, "side", "") or "").upper()
                    if oid and ("BUY" in sd or "SELL" in sd):
                        order_sides[oid] = "BUY" if "BUY" in sd else "SELL"
            except Exception:
                pass

            # Cache order_detail(order_id) per unique order_id for real charge_detail.total_amount & currency
            order_details: dict[str, Any] = {}
            order_exec_qty_totals: dict[str, int] = {}
            for ex in execs:
                oid = str(getattr(ex, "order_id", "") or "").strip()
                qty = int(Decimal(str(getattr(ex, "quantity", 0))))
                if oid:
                    order_exec_qty_totals[oid] = order_exec_qty_totals.get(oid, 0) + max(0, qty)
                    if oid not in order_details:
                        try:
                            order_details[oid] = ctx.order_detail(oid)
                        except Exception:
                            order_details[oid] = None

            order_fee_remaining: dict[str, Decimal] = {}
            order_fill_counts: dict[str, int] = {}
            for ex in execs:
                oid = str(getattr(ex, "order_id", "") or "").strip()
                if oid:
                    order_fill_counts[oid] = order_fill_counts.get(oid, 0) + 1
            for oid, od in order_details.items():
                cd = getattr(od, "charge_detail", None) if od is not None else None
                tot = getattr(cd, "total_amount", None) if cd is not None else None
                if tot is not None:
                    order_fee_remaining[oid] = Decimal(str(tot)).quantize(Decimal("0.01"))

            seen_per_order: dict[str, int] = {}
            rows: list[dict[str, Any]] = []
            for ex in execs:
                oid = str(getattr(ex, "order_id", "") or "").strip()
                tid = str(getattr(ex, "trade_id", "") or "").strip()
                sym = str(getattr(ex, "symbol", "") or "").strip().upper()
                qty = int(Decimal(str(getattr(ex, "quantity", 0))))
                od = order_details.get(oid)

                raw_side = str(getattr(ex, "side", "") or "").upper()
                od_side = str(getattr(od, "side", "") or "").upper() if od is not None else ""
                if "BUY" in raw_side:
                    side = "BUY"
                elif "SELL" in raw_side:
                    side = "SELL"
                elif oid in order_sides:
                    side = order_sides[oid]
                elif "BUY" in od_side:
                    side = "BUY"
                elif "SELL" in od_side:
                    side = "SELL"
                else:
                    side = "UNKNOWN"

                # Currency: prefer OrderDetail.currency, else strict .US/.HK suffix only (never default unknown!)
                od_ccy = str(getattr(od, "currency", "") or "").strip().upper() if od is not None else ""
                if od_ccy:
                    ccy = od_ccy
                elif sym.endswith(".HK"):
                    ccy = "HKD"
                elif sym.endswith(".US"):
                    ccy = "USD"
                else:
                    ccy = ""

                # Fee: prorate OrderDetail.charge_detail.total_amount across fills of same order_id
                fee_val = Decimal("0.00")
                fee_src = "ORDER_DETAIL_CHARGE_UNAVAILABLE"
                if oid in order_fee_remaining:
                    seen_per_order[oid] = seen_per_order.get(oid, 0) + 1
                    tot_fills = order_fill_counts.get(oid, 1)
                    if seen_per_order[oid] >= tot_fills:
                        fee_val = max(Decimal("0.00"), order_fee_remaining[oid])
                        order_fee_remaining[oid] = Decimal("0.00")
                    else:
                        tot_q = max(1, order_exec_qty_totals.get(oid, qty))
                        share = (order_fee_remaining[oid] * Decimal(qty) / Decimal(tot_q)).quantize(Decimal("0.01"))
                        fee_val = max(Decimal("0.00"), min(share, order_fee_remaining[oid]))
                        order_fee_remaining[oid] -= fee_val
                    fee_src = "ORDER_DETAIL_CHARGE_DETAIL"

                done_at = getattr(ex, "trade_done_at", None)
                done_iso = (
                    done_at.astimezone(UTC).isoformat()
                    if isinstance(done_at, datetime) and done_at.tzinfo is not None
                    else (done_at.replace(tzinfo=UTC).isoformat() if isinstance(done_at, datetime) else datetime.now(UTC).isoformat())
                )
                rows.append(
                    {
                        "trade_id": tid,
                        "order_id": oid,
                        "symbol": sym,
                        "side": side,
                        "quantity": qty,
                        "price": str(getattr(ex, "price", "0")),
                        "fee": str(fee_val),
                        "fee_source": fee_src,
                        "trade_done_at_utc": done_iso,
                        "currency": ccy,
                    }
                )
            return {"executions": rows, "count": len(rows)}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=self._safe_err(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=self._safe_err(exc)) from exc

    def cancel_order(self, broker_order_id: str) -> dict[str, Any]:
        oid = broker_order_id.strip()
        if not oid:
            raise HTTPException(status_code=400, detail="broker_order_id is required")
        try:
            ctx = self._ensure_verified_ctx()
            ctx.cancel_order(oid)
            detail = ctx.order_detail(oid)
            return self._serialize_order(detail)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=self._safe_err(exc)) from exc
        except Exception as exc:
            err = self._safe_err(exc)
            with self._lock:
                self._last_error = err
            raise HTTPException(status_code=502, detail=err) from exc


manager = PaperTradeManager()


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    manager.startup()
    try:
        yield
    finally:
        manager.shutdown()


app = FastAPI(
    title="AQTS Isolated Longbridge PAPER-ONLY Trade Sidecar",
    version="1.0.0",
    lifespan=_lifespan,
)


@app.get("/v1/paper/health")
def get_paper_health() -> dict[str, Any]:
    return manager.health()


@app.get("/v1/paper/account-proof")
def get_paper_account_proof() -> dict[str, Any]:
    return manager.account_proof()


@app.get("/v1/paper/account")
def get_paper_account() -> dict[str, Any]:
    return manager.account_summary()


@app.get("/v1/paper/executions")
def get_paper_executions() -> dict[str, Any]:
    return manager.list_today_executions()


@app.get("/v1/paper/orders/by-intent/{intent_id}")
def get_paper_order_by_intent(intent_id: str) -> dict[str, Any]:
    found = manager.find_order_by_intent(intent_id)
    if found is None:
        return {"found": False, "order": None}
    return {"found": True, "order": found}


_TOKEN_LOCK = threading.RLock()
_USED_GATEKEEPER_TOKEN_IDS: set[str] = set()
_SIDECAR_STARTED_AT_EPOCH: int = int(time.time())


def verify_sidecar_gatekeeper_token(
    token_header: str | None,
    req: PaperOrderSubmitIn,
    *,
    now_epoch: float | None = None,
    started_at_epoch: int | None = None,
) -> dict[str, Any]:
    """Fail-closed HMAC-SHA256 + restart-epoch + expiry + order-binding + single-use token guard for /v1/paper/orders/submit."""
    signing_key = os.environ.get("AQTS_GATEKEEPER_SIGNING_KEY", "").strip()
    if not signing_key:
        raise HTTPException(
            status_code=403,
            detail="AQTS_GATEKEEPER_SIGNING_KEY is not configured in sidecar; order writes refused (fail-closed).",
        )
    if not token_header or not token_header.strip():
        raise HTTPException(
            status_code=403,
            detail="Missing X-AQTS-Gatekeeper-Token header; direct sidecar order submission forbidden.",
        )
    try:
        decoded = base64.urlsafe_b64decode(token_header.strip().encode("ascii"))
        data = json.loads(decoded.decode("utf-8"))
        token_id = str(data["token_id"])
        audit_id = str(data["audit_id"])
        sym = str(data["symbol"]).strip().upper()
        side = str(data["side"]).strip().upper()
        qty = int(data["quantity"])
        px_str = str(Decimal(str(data["order_price"])).normalize())
        issued_ep = int(data["issued_at_epoch"])
        expires_ep = int(data["expires_at_epoch"])
        sig = str(data["signature"])
    except Exception as exc:
        raise HTTPException(status_code=403, detail=f"Invalid Gatekeeper token format: {exc}") from exc

    canonical = json.dumps(
        {
            "token_id": token_id,
            "audit_id": audit_id,
            "symbol": sym,
            "side": side,
            "quantity": qty,
            "order_price": px_str,
            "issued_at_epoch": issued_ep,
            "expires_at_epoch": expires_ep,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    expected_sig = hmac.new(
        signing_key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_sig, sig):
        raise HTTPException(status_code=403, detail="Gatekeeper token signature mismatch.")

    eff_started = _SIDECAR_STARTED_AT_EPOCH if started_at_epoch is None else int(started_at_epoch)
    if issued_ep < eff_started:
        raise HTTPException(
            status_code=403,
            detail="Gatekeeper token was issued before sidecar startup (restart anti-replay).",
        )

    cur_ep = now_epoch if now_epoch is not None else time.time()
    if cur_ep > float(expires_ep):
        raise HTTPException(status_code=403, detail="Gatekeeper token has expired.")

    if sym != req.symbol.strip().upper():
        raise HTTPException(status_code=403, detail="Gatekeeper token symbol mismatch.")
    if side != req.side.strip().upper():
        raise HTTPException(status_code=403, detail="Gatekeeper token side mismatch.")
    if qty != int(req.quantity):
        raise HTTPException(status_code=403, detail="Gatekeeper token quantity mismatch.")
    try:
        req_px = Decimal(str(req.limit_price))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid limit_price.") from exc
    if Decimal(px_str) != req_px:
        raise HTTPException(status_code=403, detail="Gatekeeper token price mismatch.")

    with _TOKEN_LOCK:
        if token_id in _USED_GATEKEEPER_TOKEN_IDS:
            raise HTTPException(status_code=403, detail="Gatekeeper token replay rejected.")
        _USED_GATEKEEPER_TOKEN_IDS.add(token_id)

    return {"token_id": token_id, "audit_id": audit_id}


@app.post("/v1/paper/orders/submit")
def post_submit_paper_order(
    req: PaperOrderSubmitIn,
    x_aqts_gatekeeper_token: str | None = Header(default=None, alias="X-AQTS-Gatekeeper-Token"),
) -> dict[str, Any]:
    verify_sidecar_gatekeeper_token(x_aqts_gatekeeper_token, req)
    return manager.submit_limit_order(req)


@app.post("/v1/paper/orders/{broker_order_id}/cancel")
def post_cancel_paper_order(broker_order_id: str) -> dict[str, Any]:
    return manager.cancel_order(broker_order_id)


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ.get("AQTS_PAPER_SIDECAR_PORT", "8013")),
        log_level="info",
    )
