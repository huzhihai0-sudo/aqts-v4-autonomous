"""Localhost-only HTTP transport connecting SinglePaperExecutionGateway to Paper Trade Sidecar."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from aqts_broker.contracts import (
    BrokerAuthorizationError,
    PaperAccountProof,
    PaperOrderRequest,
    PaperOrderStatus,
)

_ALLOWED_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})


def _validate_local_base_url(base_url: str) -> str:
    parsed = urllib.parse.urlparse(base_url.strip())
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in _ALLOWED_HOSTS:
        raise BrokerAuthorizationError(
            f"Paper sidecar URL must bind localhost/127.0.0.1 over http, got {base_url!r}."
        )
    return base_url.rstrip("/")


class HttpLongbridgePaperTransport:
    """Implements PaperBrokerTransport over 127.0.0.1:8013 without importing broker SDKs."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8013",
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = _validate_local_base_url(base_url)
        self.timeout_seconds = timeout_seconds
        self._next_gatekeeper_token: str | None = None

    def set_next_gatekeeper_token(self, token_header: str | None) -> None:
        self._next_gatekeeper_token = token_header

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:  # noqa: S310
                raw = resp.read().decode("utf-8")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise BrokerAuthorizationError("Unexpected non-object JSON from paper sidecar.")
                return parsed
        except TimeoutError as exc:
            raise TimeoutError(f"Paper sidecar request timed out: {method} {path}") from exc
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:400]
            except OSError:
                body = ""
            if exc.code in (401, 403):
                raise BrokerAuthorizationError(
                    f"Paper sidecar authorization rejected ({exc.code}): {body}"
                ) from exc
            raise BrokerAuthorizationError(
                f"Paper sidecar HTTP {exc.code} on {path}: {body}"
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise TimeoutError(f"Paper sidecar timeout on {path}") from exc
            raise BrokerAuthorizationError(
                f"Paper sidecar unreachable at {self.base_url}: {exc.reason}"
            ) from exc

    def fetch_health(self) -> dict[str, Any]:
        try:
            return self._request_json("GET", "/v1/paper/health")
        except Exception as exc:
            return {
                "connection_state": "DISCONNECTED",
                "paper_sandbox_verified": False,
                "account_channel": "",
                "masked_account_id": "",
                "region": "",
                "live_trading_forbidden": True,
                "last_error": str(exc),
            }

    def fetch_account_summary(self) -> dict[str, Any]:
        return self._request_json("GET", "/v1/paper/account")

    def fetch_executions(self) -> list[dict[str, Any]]:
        data = self._request_json("GET", "/v1/paper/executions")
        raw = data.get("executions")
        return list(raw) if isinstance(raw, list) else []

    def query_account_proof(self) -> PaperAccountProof:
        data = self._request_json("GET", "/v1/paper/account-proof")
        verified_raw = str(data.get("verified_at_utc") or "")
        verified_dt = datetime.fromisoformat(verified_raw) if verified_raw else datetime.now(UTC)
        if verified_dt.tzinfo is None:
            verified_dt = verified_dt.replace(tzinfo=UTC)
        proof = PaperAccountProof(
            provider=str(data.get("provider") or ""),
            masked_account_id=str(data.get("masked_account_id") or ""),
            region=str(data.get("region") or ""),
            paper_header_enforced=bool(data.get("paper_header_enforced")),
            server_verified_paper_token=bool(data.get("server_verified_paper_token")),
            verified_at_utc=verified_dt,
            proof_source=str(data.get("proof_source") or ""),
        )
        proof.validate()
        return proof

    def query_order(self, client_order_id: str) -> PaperOrderStatus | None:
        quoted = urllib.parse.quote(client_order_id, safe="")
        data = self._request_json("GET", f"/v1/paper/orders/by-intent/{quoted}")
        if not data.get("found") or not isinstance(data.get("order"), dict):
            return None
        return self._to_order_status(data["order"])

    def submit_limit_order(
        self,
        req: PaperOrderRequest,
        auth_proof: PaperAccountProof,
    ) -> PaperOrderStatus:
        auth_proof.validate()
        payload = {
            "intent_id": req.intent_id,
            "symbol": req.symbol,
            "side": str(req.side).upper(),
            "order_type": req.order_type.upper(),
            "quantity": req.quantity,
            "limit_price": str(req.limit_price),
        }
        extra: dict[str, str] | None = None
        if self._next_gatekeeper_token:
            extra = {"X-AQTS-Gatekeeper-Token": self._next_gatekeeper_token}
            self._next_gatekeeper_token = None
        data = self._request_json("POST", "/v1/paper/orders/submit", payload, extra_headers=extra)
        return self._to_order_status(data)

    def cancel_order(self, broker_order_id: str) -> PaperOrderStatus:
        quoted = urllib.parse.quote(broker_order_id, safe="")
        data = self._request_json("POST", f"/v1/paper/orders/{quoted}/cancel", {})
        return self._to_order_status(data)

    @staticmethod
    def _to_order_status(raw: dict[str, Any]) -> PaperOrderStatus:
        return PaperOrderStatus(
            broker_order_id=str(raw.get("broker_order_id") or ""),
            client_order_id=str(raw.get("client_order_id") or ""),
            symbol=str(raw.get("symbol") or "").upper(),
            side=str(raw.get("side") or "").upper(),
            order_type=str(raw.get("order_type") or "LIMIT").upper(),
            requested_qty=int(raw.get("requested_qty") or 0),
            filled_qty=int(raw.get("filled_qty") or 0),
            limit_price=Decimal(str(raw.get("limit_price") or "0")),
            status=str(raw.get("status") or "SUBMITTED").upper(),
            is_paper=bool(raw.get("is_paper", True)),
            message=str(raw.get("message") or ""),
        )
