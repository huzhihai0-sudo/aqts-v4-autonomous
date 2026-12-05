"""Fail-closed broker adapter contracts, Longbridge G4 paper gate, and shadow readonly probe."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol, runtime_checkable

from aqts_core.runtime_mode import (
    ModeIsolationError,
    RuntimeMode,
    assert_no_offline_queue_replay,
)
from aqts_core.types import Currency, Market, Side, require_decimal, require_tz_aware
from aqts_trading.local_oms import LocalOrder, LocalSimulationAccount

_ALLOWED_PAPER_REGIONS: frozenset[str] = frozenset({"HK", "SG"})
_DISALLOWED_PROOF_SOURCES: frozenset[str] = frozenset(
    {"", "env_only", "nickname_only", "ui_label_only"}
)
_SENSITIVE_KEY_FRAGMENTS: tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "api_key",
    "app_key",
    "authorization",
    "credential",
    "private_key",
)
_SENSITIVE_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Bearer\s+\S+", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9]{12,}"),
    re.compile(r"ghp_[A-Za-z0-9]{12,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_OPEN_ORDER_STATES: frozenset[str] = frozenset({"SUBMITTED", "PARTIALLY_FILLED", "OPEN", "NEW"})


class BrokerAuthorizationError(PermissionError):
    """Fail-closed exception raised whenever unauthorized live/broker routing is attempted."""


@dataclass
class MockBrokerAdapter:
    adapter_name: str = "mock_local_broker"
    is_live: bool = False

    def verify_environment(self) -> dict[str, object]:
        return {"adapter": self.adapter_name, "mode": "LOCAL_SIMULATION", "live_allowed": False}


@dataclass
class LocalPaperBrokerAdapter:
    """Routes exclusively to LocalSimulationAccount. Zero external network paths."""

    account: LocalSimulationAccount
    adapter_name: str = "local_paper_broker"

    def submit_local_paper_order(
        self,
        client_order_id: str,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        quote_ts_utc: datetime,
    ) -> LocalOrder:
        return self.account.submit_local_order(
            client_order_id=client_order_id,
            symbol=symbol,
            market=market,
            currency=currency,
            side=side,
            quantity=quantity,
            price=price,
            reference_price=price,
            quote_ts_utc=quote_ts_utc,
        )


class LongbridgeReadonlyContract:
    """Fail-closed contract for future Longbridge read-only quotes (TASK-003 BLOCKED)."""

    adapter_name = "longbridge_readonly_contract"
    supports_order_write = False
    status = "BLOCKED_AWAITING_EXPLICIT_USER_AUTH"

    def assert_not_live(self) -> None:
        raise BrokerAuthorizationError(
            "Longbridge connection is fail-closed and BLOCKED awaiting TASK-003 authorization."
        )


def _redact_value(value: object) -> object:
    if isinstance(value, dict):
        return _redact_dict(value)
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        for pat in _SENSITIVE_VALUE_PATTERNS:
            if pat.search(value):
                return "[REDACTED]"
    return value


def _redact_dict(payload: dict[object, object]) -> dict[str, object]:
    redacted: dict[str, object] = {}
    for raw_key, raw_val in payload.items():
        key = str(raw_key)
        lowered_key = key.lower()
        if any(frag in lowered_key for frag in _SENSITIVE_KEY_FRAGMENTS):
            redacted[key] = "[REDACTED]"
        else:
            redacted[key] = _redact_value(raw_val)
    return redacted


@dataclass(frozen=True)
class PaperAccountProof:
    """Server-verified Longbridge paper account identity proof (HK/SG only)."""

    provider: str
    masked_account_id: str
    region: str
    paper_header_enforced: bool
    server_verified_paper_token: bool
    verified_at_utc: datetime
    proof_source: str

    def validate(self) -> None:
        """Fail closed unless all server-verified paper account invariants hold."""
        if self.provider != "LONGBRIDGE":
            raise BrokerAuthorizationError(
                f"Unsupported paper provider {self.provider!r}; expected 'LONGBRIDGE'."
            )
        acct = self.masked_account_id.strip() if isinstance(self.masked_account_id, str) else ""
        if not acct:
            raise BrokerAuthorizationError("masked_account_id must be non-empty.")
        mask_count = acct.count("*") + acct.count("•")
        acct_body = acct.removeprefix("lb_papertrading_")
        if mask_count < 2 or re.search(r"[0-9]{6,}|[A-Za-z0-9]{10,}", acct_body):
            raise BrokerAuthorizationError(
                "masked_account_id must be masked (at least 2 mask chars, no raw unmasked IDs)."
            )
        for pat in _SENSITIVE_VALUE_PATTERNS:
            if pat.search(acct):
                raise BrokerAuthorizationError("masked_account_id must never contain raw secrets.")

        region_norm = self.region.strip().upper() if isinstance(self.region, str) else ""
        if region_norm not in _ALLOWED_PAPER_REGIONS:
            raise BrokerAuthorizationError(
                f"Paper region {self.region!r} is not supported; only HK and SG have "
                "Longbridge paper sandbox (US/LBUS is rejected)."
            )
        if self.paper_header_enforced is not True:
            raise BrokerAuthorizationError(
                "Paper trading request header x-papertrading: true must be enforced."
            )
        if self.server_verified_paper_token is not True:
            raise BrokerAuthorizationError(
                "Server-verified paper token proof is required (live tokens are forbidden)."
            )
        try:
            require_tz_aware(self.verified_at_utc, "verified_at_utc")
        except ValueError as exc:
            raise BrokerAuthorizationError(str(exc)) from exc

        source_norm = (
            self.proof_source.strip().lower() if isinstance(self.proof_source, str) else ""
        )
        if source_norm in _DISALLOWED_PROOF_SOURCES:
            raise BrokerAuthorizationError(
                f"Paper proof_source {self.proof_source!r} is insufficient; "
                "env-only, nickname-only, and UI-label-only proofs are rejected."
            )


@dataclass(frozen=True)
class PaperRunAuthorization:
    """Explicit operator batch authorization for G4/G5 paper runs (safe default: DISABLED)."""

    approved: bool = False
    allowed_symbols: tuple[str, ...] = ()
    allowed_order_types: tuple[str, ...] = ("LIMIT",)
    allowed_sides: tuple[str, ...] = ("BUY", "SELL")
    allow_margin: bool = False
    allow_short: bool = False
    allow_derivatives: bool = False
    allow_extended_hours: bool = False
    valid_from_utc: datetime | None = None
    valid_until_utc: datetime | None = None
    max_order_notional: Decimal = Decimal("0")
    max_cumulative_notional: Decimal = Decimal("0")
    max_quantity: int = 0
    max_attempts: int = 0
    max_open_orders: int = 0
    max_daily_loss_pct: Decimal = Decimal("0")
    max_drawdown_pct: Decimal = Decimal("0")
    max_requests_per_minute: int = 0

    def validate(self, now_utc: datetime) -> None:
        """Fail closed unless approved, within time window, and all caps are strictly positive."""
        require_tz_aware(now_utc, "now_utc")
        if self.approved is not True:
            raise BrokerAuthorizationError(
                "PaperRunAuthorization is NOT approved (safe default is disabled)."
            )
        if not self.allowed_symbols:
            raise BrokerAuthorizationError(
                "PaperRunAuthorization requires non-empty allowed_symbols."
            )
        if self.valid_from_utc is None or self.valid_until_utc is None:
            raise BrokerAuthorizationError(
                "PaperRunAuthorization requires valid_from_utc and valid_until_utc."
            )
        try:
            require_tz_aware(self.valid_from_utc, "valid_from_utc")
            require_tz_aware(self.valid_until_utc, "valid_until_utc")
        except ValueError as exc:
            raise BrokerAuthorizationError(str(exc)) from exc

        if self.valid_from_utc >= self.valid_until_utc:
            raise BrokerAuthorizationError("valid_from_utc must precede valid_until_utc.")
        if not (self.valid_from_utc <= now_utc <= self.valid_until_utc):
            raise BrokerAuthorizationError(
                "Current timestamp is outside the authorized paper run window."
            )

        for field_name, dec_val in (
            ("max_order_notional", self.max_order_notional),
            ("max_cumulative_notional", self.max_cumulative_notional),
            ("max_daily_loss_pct", self.max_daily_loss_pct),
            ("max_drawdown_pct", self.max_drawdown_pct),
        ):
            try:
                require_decimal(dec_val, field_name)
            except (TypeError, ValueError) as exc:
                raise BrokerAuthorizationError(str(exc)) from exc
            if dec_val <= Decimal("0"):
                raise BrokerAuthorizationError(
                    f"PaperRunAuthorization.{field_name} must be > 0 (got {dec_val})."
                )

        for field_name, int_val in (
            ("max_quantity", self.max_quantity),
            ("max_attempts", self.max_attempts),
            ("max_open_orders", self.max_open_orders),
            ("max_requests_per_minute", self.max_requests_per_minute),
        ):
            if isinstance(int_val, bool) or not isinstance(int_val, int) or int_val <= 0:
                raise BrokerAuthorizationError(
                    f"PaperRunAuthorization.{field_name} must be a positive int (got {int_val!r})."
                )


@dataclass(frozen=True)
class PaperOrderRequest:
    """Order intent submitted to the single paper execution gateway."""

    intent_id: str
    symbol: str
    market: Market | str
    side: Side | str
    order_type: str
    quantity: int
    limit_price: Decimal
    quote_timestamp_utc: datetime
    data_version: str
    origin_mode: RuntimeMode
    is_regular_hours: bool = True
    is_margin: bool = False
    is_short: bool = False
    is_derivative: bool = False


@dataclass(frozen=True)
class PaperOrderStatus:
    """Normalized paper broker order status record."""

    broker_order_id: str
    client_order_id: str
    symbol: str
    side: str
    order_type: str
    requested_qty: int
    filled_qty: int
    limit_price: Decimal
    status: str
    is_paper: bool = True
    message: str = ""


@runtime_checkable
class PaperBrokerTransport(Protocol):
    """Transport abstraction for Longbridge paper trading (never imports live SDKs)."""

    def query_account_proof(self) -> PaperAccountProof: ...

    def query_order(self, client_order_id: str) -> PaperOrderStatus | None: ...

    def submit_limit_order(
        self, req: PaperOrderRequest, auth_proof: PaperAccountProof
    ) -> PaperOrderStatus: ...

    def cancel_order(self, broker_order_id: str) -> PaperOrderStatus: ...


@runtime_checkable
class ShadowReadonlyTransport(Protocol):
    """Strict read-only transport interface for SHADOW_ONLINE mode."""

    def query_account_proof(self) -> PaperAccountProof: ...

    def fetch_quote_snapshot(self, symbol: str) -> dict[str, object]: ...

    def fetch_account_balance(self) -> dict[str, Decimal]: ...


@dataclass
class MockLongbridgePaperTransport:
    """In-memory mock Longbridge paper transport with deterministic failure injection."""

    account_proof: PaperAccountProof = field(
        default_factory=lambda: PaperAccountProof(
            provider="LONGBRIDGE",
            masked_account_id="LB****8888",
            region="HK",
            paper_header_enforced=True,
            server_verified_paper_token=True,
            verified_at_utc=datetime(2026, 12, 4, 15, 0, tzinfo=UTC),
            proof_source="broker_paper_account_api",
        )
    )
    simulate_live_token_error: bool = False
    simulate_unknown_account: bool = False
    simulate_mode_mismatch: bool = False
    simulate_timeout: bool = False
    simulate_timeout_order_landed: bool = False
    simulate_partial_fill: bool = False
    pre_existing_user_orders: dict[str, PaperOrderStatus] = field(default_factory=dict)
    quotes: dict[str, tuple[Decimal, datetime]] = field(default_factory=dict)
    balances: dict[str, Decimal] = field(
        default_factory=lambda: {"USD": Decimal("100000.00"), "HKD": Decimal("0.00")}
    )
    submitted_calls: int = 0
    cancelled_calls: list[str] = field(default_factory=list)
    orders_by_client_id: dict[str, PaperOrderStatus] = field(default_factory=dict)
    orders_by_broker_id: dict[str, PaperOrderStatus] = field(default_factory=dict)
    _seq: int = 0

    def __post_init__(self) -> None:
        for order_id, order in self.pre_existing_user_orders.items():
            self.orders_by_broker_id.setdefault(order_id, order)
            self.orders_by_client_id.setdefault(order.client_order_id, order)

    def query_account_proof(self) -> PaperAccountProof:
        if self.simulate_unknown_account:
            return PaperAccountProof(
                provider=self.account_proof.provider,
                masked_account_id="",
                region=self.account_proof.region,
                paper_header_enforced=False,
                server_verified_paper_token=False,
                verified_at_utc=self.account_proof.verified_at_utc,
                proof_source="nickname_only",
            )
        if self.simulate_live_token_error:
            return PaperAccountProof(
                provider=self.account_proof.provider,
                masked_account_id=self.account_proof.masked_account_id,
                region=self.account_proof.region,
                paper_header_enforced=self.account_proof.paper_header_enforced,
                server_verified_paper_token=False,
                verified_at_utc=self.account_proof.verified_at_utc,
                proof_source=self.account_proof.proof_source,
            )
        if self.simulate_mode_mismatch:
            return PaperAccountProof(
                provider=self.account_proof.provider,
                masked_account_id=self.account_proof.masked_account_id,
                region=self.account_proof.region,
                paper_header_enforced=False,
                server_verified_paper_token=self.account_proof.server_verified_paper_token,
                verified_at_utc=self.account_proof.verified_at_utc,
                proof_source=self.account_proof.proof_source,
            )
        return self.account_proof

    def query_order(self, client_order_id: str) -> PaperOrderStatus | None:
        return self.orders_by_client_id.get(client_order_id)

    def submit_limit_order(
        self, req: PaperOrderRequest, auth_proof: PaperAccountProof
    ) -> PaperOrderStatus:
        self.submitted_calls += 1
        auth_proof.validate()
        self.query_account_proof().validate()

        if self.simulate_timeout:
            if self.simulate_timeout_order_landed:
                self._seq += 1
                broker_id = f"PB-EXP-{self._seq:04d}"
                landed = PaperOrderStatus(
                    broker_order_id=broker_id,
                    client_order_id=req.intent_id,
                    symbol=req.symbol,
                    side=str(req.side),
                    order_type=req.order_type,
                    requested_qty=req.quantity,
                    filled_qty=0,
                    limit_price=req.limit_price,
                    status="SUBMITTED",
                    is_paper=True,
                    message="Landed on mock paper broker prior to timeout",
                )
                self.orders_by_client_id[req.intent_id] = landed
                self.orders_by_broker_id[broker_id] = landed
            raise TimeoutError(f"Simulated paper broker timeout for {req.intent_id!r}.")

        self._seq += 1
        broker_id = f"PB-EXP-{self._seq:04d}"
        if self.simulate_partial_fill:
            filled = req.quantity // 2 if req.quantity > 1 else 0
            status = "PARTIALLY_FILLED"
        else:
            filled = req.quantity
            status = "FILLED"

        record = PaperOrderStatus(
            broker_order_id=broker_id,
            client_order_id=req.intent_id,
            symbol=req.symbol,
            side=str(req.side),
            order_type=req.order_type,
            requested_qty=req.quantity,
            filled_qty=filled,
            limit_price=req.limit_price,
            status=status,
            is_paper=True,
            message="Mock paper execution",
        )
        self.orders_by_client_id[req.intent_id] = record
        self.orders_by_broker_id[broker_id] = record
        return record

    def cancel_order(self, broker_order_id: str) -> PaperOrderStatus:
        self.cancelled_calls.append(broker_order_id)
        existing = self.orders_by_broker_id.get(broker_order_id)
        if existing is None:
            raise BrokerAuthorizationError(f"Unknown paper order {broker_order_id!r}.")
        cancelled = PaperOrderStatus(
            broker_order_id=existing.broker_order_id,
            client_order_id=existing.client_order_id,
            symbol=existing.symbol,
            side=existing.side,
            order_type=existing.order_type,
            requested_qty=existing.requested_qty,
            filled_qty=existing.filled_qty,
            limit_price=existing.limit_price,
            status="CANCELLED",
            is_paper=True,
            message="Cancelled via mock paper transport",
        )
        self.orders_by_broker_id[broker_order_id] = cancelled
        self.orders_by_client_id[existing.client_order_id] = cancelled
        return cancelled

    def fetch_quote_snapshot(self, symbol: str) -> dict[str, object]:
        if symbol in self.quotes:
            price, ts = self.quotes[symbol]
        else:
            price = Decimal("100.00")
            ts = self.account_proof.verified_at_utc
        return {
            "symbol": symbol,
            "last_price": price,
            "quote_timestamp_utc": ts,
            "data_version": "shadow_quote_v1",
        }

    def fetch_account_balance(self) -> dict[str, Decimal]:
        return dict(self.balances)


@dataclass
class SinglePaperExecutionGateway:
    """Deterministic, fail-closed single execution gateway for BROKER_PAPER mode."""

    active_mode: RuntimeMode
    authorization: PaperRunAuthorization
    transport: PaperBrokerTransport
    account_proof: PaperAccountProof | None = None
    max_quote_age_seconds: int = 60
    kill_switch_active: bool = False
    kill_switch_reason: str = ""
    unknown_frozen: bool = False
    experiment_order_ids: set[str] = field(default_factory=set)
    open_order_ids: set[str] = field(default_factory=set)
    attempts_used: int = 0
    cumulative_notional: Decimal = Decimal("0")
    current_daily_loss_pct: Decimal = Decimal("0")
    current_drawdown_pct: Decimal = Decimal("0")
    audit_log: list[dict[str, object]] = field(default_factory=list)
    _submitted_orders: dict[str, tuple[tuple[object, ...], PaperOrderStatus]] = field(
        default_factory=dict
    )
    _request_timestamps_utc: list[datetime] = field(default_factory=list)

    def _record_audit(self, event: str, now_utc: datetime, detail: dict[object, object]) -> None:
        self.audit_log.append(
            {
                "timestamp_utc": now_utc.isoformat(),
                "mode": str(self.active_mode),
                "event": event,
                "detail": _redact_dict(detail),
            }
        )

    def trigger_kill_switch(self, reason: str, now_utc: datetime | None = None) -> None:
        ts = now_utc or datetime.now(UTC)
        require_tz_aware(ts, "now_utc")
        self.kill_switch_active = True
        self.kill_switch_reason = reason
        self._record_audit("KILL_SWITCH_TRIGGERED", ts, {"reason": reason})

    def mark_order_closed(self, broker_order_id: str) -> None:
        self.open_order_ids.discard(broker_order_id)

    def _validate_and_get_proof(self) -> PaperAccountProof:
        if self.account_proof is not None:
            self.account_proof.validate()
        live_proof = self.transport.query_account_proof()
        live_proof.validate()
        if self.account_proof is not None and (
            live_proof.masked_account_id != self.account_proof.masked_account_id
            or live_proof.region != self.account_proof.region
        ):
            raise BrokerAuthorizationError(
                "Transport paper account proof does not match configured PaperAccountProof."
            )
        return live_proof

    def submit_order(
        self,
        req: PaperOrderRequest,
        now_utc: datetime,
        current_daily_loss_pct: Decimal = Decimal("0"),
        current_drawdown_pct: Decimal = Decimal("0"),
    ) -> PaperOrderStatus:
        require_tz_aware(now_utc, "now_utc")

        if self.active_mode != RuntimeMode.BROKER_PAPER:
            self._record_audit(
                "REJECTED_WRONG_MODE",
                now_utc,
                {"intent_id": req.intent_id, "active_mode": str(self.active_mode)},
            )
            raise ModeIsolationError(
                f"SinglePaperExecutionGateway requires BROKER_PAPER mode, got {self.active_mode}."
            )

        assert_no_offline_queue_replay(req.origin_mode, self.active_mode)

        if self.kill_switch_active:
            self._record_audit(
                "REJECTED_KILL_SWITCH",
                now_utc,
                {"intent_id": req.intent_id, "reason": self.kill_switch_reason},
            )
            raise BrokerAuthorizationError(
                f"KillSwitch is active ({self.kill_switch_reason}); paper execution blocked."
            )

        if self.unknown_frozen:
            self._record_audit(
                "REJECTED_UNKNOWN_FROZEN",
                now_utc,
                {"intent_id": req.intent_id},
            )
            raise BrokerAuthorizationError(
                "Gateway is frozen due to unknown order state; no further orders permitted."
            )

        if not isinstance(req.intent_id, str) or not req.intent_id.strip():
            raise BrokerAuthorizationError("intent_id must be a non-empty string.")
        if not isinstance(req.data_version, str) or not req.data_version.strip():
            raise BrokerAuthorizationError("data_version must be a non-empty string.")

        fingerprint: tuple[object, ...] = (
            req.symbol,
            str(req.market),
            str(req.side).upper(),
            req.order_type.upper(),
            req.quantity,
            req.limit_price,
        )
        if req.intent_id in self._submitted_orders:
            prev_fp, prev_status = self._submitted_orders[req.intent_id]
            if prev_fp != fingerprint:
                self._record_audit(
                    "REJECTED_IDEMPOTENCY_CONFLICT",
                    now_utc,
                    {"intent_id": req.intent_id, "symbol": req.symbol},
                )
                raise BrokerAuthorizationError(
                    f"Idempotency conflict: intent_id={req.intent_id!r} already exists with "
                    "different order parameters."
                )
            self._record_audit(
                "IDEMPOTENT_DEDUP_RETURNED",
                now_utc,
                {"intent_id": req.intent_id, "broker_order_id": prev_status.broker_order_id},
            )
            return prev_status

        try:
            self.authorization.validate(now_utc)
            live_proof = self._validate_and_get_proof()
            self._validate_request_gates(
                req=req,
                now_utc=now_utc,
                current_daily_loss_pct=current_daily_loss_pct,
                current_drawdown_pct=current_drawdown_pct,
            )
        except BrokerAuthorizationError as exc:
            self._record_audit(
                "REJECTED_GATE",
                now_utc,
                {"intent_id": req.intent_id, "symbol": req.symbol, "reason": str(exc)},
            )
            raise

        notional = Decimal(req.quantity) * req.limit_price
        self.attempts_used += 1
        self._request_timestamps_utc.append(now_utc)

        try:
            status = self.transport.submit_limit_order(req, live_proof)
        except TimeoutError as exc:
            queried = self.transport.query_order(req.intent_id)
            if queried is None or queried.status.upper() in {"UNKNOWN", "NOT_FOUND"}:
                self.unknown_frozen = True
                self._record_audit(
                    "ORDER_TIMEOUT_UNKNOWN_FROZEN",
                    now_utc,
                    {
                        "intent_id": req.intent_id,
                        "symbol": req.symbol,
                        "masked_account_id": live_proof.masked_account_id,
                    },
                )
                raise BrokerAuthorizationError(
                    f"Transport timeout for intent_id={req.intent_id!r}; order state is unknown "
                    "so gateway is now unknown_frozen (blind retry forbidden)."
                ) from exc

            self._record_accepted_order(
                req, fingerprint, queried, notional, now_utc, recovered=True
            )
            return queried

        self._record_accepted_order(req, fingerprint, status, notional, now_utc, recovered=False)
        return status

    def _validate_request_gates(
        self,
        req: PaperOrderRequest,
        now_utc: datetime,
        current_daily_loss_pct: Decimal,
        current_drawdown_pct: Decimal,
    ) -> None:
        if req.symbol not in self.authorization.allowed_symbols:
            raise BrokerAuthorizationError(
                f"Symbol {req.symbol!r} is not in allowed_symbols "
                f"{self.authorization.allowed_symbols}."
            )
        side_norm = str(req.side).upper()
        allowed_sides = {s.upper() for s in self.authorization.allowed_sides}
        if side_norm == "HOLD" or side_norm not in allowed_sides:
            raise BrokerAuthorizationError(f"Order side {req.side!r} is not authorized.")

        order_type_norm = req.order_type.upper()
        allowed_types = {t.upper() for t in self.authorization.allowed_order_types}
        if order_type_norm not in allowed_types:
            raise BrokerAuthorizationError(
                f"Order type {req.order_type!r} is not in allowed_order_types "
                f"{self.authorization.allowed_order_types}."
            )

        if req.is_margin and not self.authorization.allow_margin:
            raise BrokerAuthorizationError("Margin orders are forbidden by authorization.")
        if req.is_short and not self.authorization.allow_short:
            raise BrokerAuthorizationError("Short selling is forbidden by authorization.")
        if req.is_derivative and not self.authorization.allow_derivatives:
            raise BrokerAuthorizationError("Derivatives are forbidden by authorization.")
        if not req.is_regular_hours and not self.authorization.allow_extended_hours:
            raise BrokerAuthorizationError("Extended-hours orders are forbidden by authorization.")

        try:
            require_tz_aware(req.quote_timestamp_utc, "quote_timestamp_utc")
        except ValueError as exc:
            raise BrokerAuthorizationError(str(exc)) from exc
        quote_age = (now_utc - req.quote_timestamp_utc).total_seconds()
        if quote_age < -5 or quote_age > self.max_quote_age_seconds:
            raise BrokerAuthorizationError(
                f"Quote age {quote_age:.1f}s exceeds max allowed {self.max_quote_age_seconds}s."
            )

        if isinstance(req.quantity, bool) or not isinstance(req.quantity, int) or req.quantity <= 0:
            raise BrokerAuthorizationError(
                f"quantity must be a positive int, got {req.quantity!r}."
            )
        try:
            require_decimal(req.limit_price, "limit_price")
        except (TypeError, ValueError) as exc:
            raise BrokerAuthorizationError(str(exc)) from exc
        if req.limit_price <= Decimal("0"):
            raise BrokerAuthorizationError(f"limit_price must be > 0, got {req.limit_price}.")

        if req.quantity > self.authorization.max_quantity:
            raise BrokerAuthorizationError(
                f"quantity {req.quantity} exceeds max_quantity {self.authorization.max_quantity}."
            )
        notional = Decimal(req.quantity) * req.limit_price
        if notional > self.authorization.max_order_notional:
            raise BrokerAuthorizationError(
                f"order notional {notional} exceeds max_order_notional "
                f"{self.authorization.max_order_notional}."
            )
        if self.cumulative_notional + notional > self.authorization.max_cumulative_notional:
            raise BrokerAuthorizationError(
                f"cumulative notional {self.cumulative_notional + notional} exceeds "
                f"max_cumulative_notional {self.authorization.max_cumulative_notional}."
            )
        if self.attempts_used + 1 > self.authorization.max_attempts:
            raise BrokerAuthorizationError(
                f"attempts_used ({self.attempts_used}) reached max_attempts "
                f"{self.authorization.max_attempts}."
            )
        if len(self.open_order_ids) + 1 > self.authorization.max_open_orders:
            raise BrokerAuthorizationError(
                f"open orders ({len(self.open_order_ids)}) reached max_open_orders "
                f"{self.authorization.max_open_orders}."
            )

        require_decimal(current_daily_loss_pct, "current_daily_loss_pct")
        require_decimal(current_drawdown_pct, "current_drawdown_pct")
        eff_daily_loss = max(self.current_daily_loss_pct, current_daily_loss_pct)
        eff_drawdown = max(self.current_drawdown_pct, current_drawdown_pct)
        if eff_daily_loss >= self.authorization.max_daily_loss_pct:
            raise BrokerAuthorizationError(
                f"Daily loss {eff_daily_loss} reached max_daily_loss_pct "
                f"{self.authorization.max_daily_loss_pct}."
            )
        if eff_drawdown >= self.authorization.max_drawdown_pct:
            raise BrokerAuthorizationError(
                f"Drawdown {eff_drawdown} reached max_drawdown_pct "
                f"{self.authorization.max_drawdown_pct}."
            )

        cutoff = now_utc - timedelta(seconds=60)
        self._request_timestamps_utc = [ts for ts in self._request_timestamps_utc if ts > cutoff]
        if len(self._request_timestamps_utc) >= self.authorization.max_requests_per_minute:
            raise BrokerAuthorizationError(
                f"Rate limit exceeded ({self.authorization.max_requests_per_minute}/min)."
            )

    def _record_accepted_order(
        self,
        req: PaperOrderRequest,
        fingerprint: tuple[object, ...],
        status: PaperOrderStatus,
        notional: Decimal,
        now_utc: datetime,
        *,
        recovered: bool,
    ) -> None:
        self._submitted_orders[req.intent_id] = (fingerprint, status)
        self.experiment_order_ids.add(status.broker_order_id)
        if status.status.upper() in _OPEN_ORDER_STATES:
            self.open_order_ids.add(status.broker_order_id)
        self.cumulative_notional += notional
        self._record_audit(
            "ORDER_RECOVERED_AFTER_TIMEOUT" if recovered else "ORDER_SUBMITTED",
            now_utc,
            {
                "intent_id": req.intent_id,
                "broker_order_id": status.broker_order_id,
                "symbol": req.symbol,
                "quantity": req.quantity,
                "filled_qty": status.filled_qty,
                "status": status.status,
                "notional": str(notional),
            },
        )

    def cancel_experiment_order(
        self, broker_order_id: str, now_utc: datetime | None = None
    ) -> PaperOrderStatus:
        ts = now_utc or datetime.now(UTC)
        require_tz_aware(ts, "now_utc")
        if self.active_mode != RuntimeMode.BROKER_PAPER:
            raise ModeIsolationError(
                f"cancel_experiment_order requires BROKER_PAPER mode, got {self.active_mode}."
            )
        if broker_order_id not in self.experiment_order_ids:
            self._record_audit(
                "REJECTED_NON_EXPERIMENT_CANCEL",
                ts,
                {"broker_order_id": broker_order_id},
            )
            raise BrokerAuthorizationError(
                f"Refusing to cancel order {broker_order_id!r}: not owned by this paper experiment."
            )
        if self.unknown_frozen:
            raise BrokerAuthorizationError(
                "Gateway is frozen due to unknown order state; cancel blocked."
            )
        self._validate_and_get_proof()
        cancelled = self.transport.cancel_order(broker_order_id)
        self.open_order_ids.discard(broker_order_id)
        self._record_audit(
            "EXPERIMENT_ORDER_CANCELLED",
            ts,
            {"broker_order_id": broker_order_id, "status": cancelled.status},
        )
        return cancelled


@dataclass
class ShadowReadonlyProbe:
    """Strictly read-only probe for SHADOW_ONLINE mode (never exposes or calls write methods)."""

    active_mode: RuntimeMode
    transport: ShadowReadonlyTransport
    account_proof: PaperAccountProof | None = None
    audit_log: list[dict[str, object]] = field(default_factory=list)

    def verify_readonly_context(self) -> PaperAccountProof:
        if self.active_mode != RuntimeMode.SHADOW_ONLINE:
            raise ModeIsolationError(
                f"ShadowReadonlyProbe requires SHADOW_ONLINE mode, got {self.active_mode}."
            )
        if self.account_proof is not None:
            self.account_proof.validate()
        live_proof = self.transport.query_account_proof()
        live_proof.validate()
        if self.account_proof is not None and (
            live_proof.masked_account_id != self.account_proof.masked_account_id
            or live_proof.region != self.account_proof.region
        ):
            raise BrokerAuthorizationError(
                "Shadow transport proof does not match configured PaperAccountProof."
            )
        return live_proof

    def read_snapshot(self, symbol: str, now_utc: datetime | None = None) -> dict[str, object]:
        ts = now_utc or datetime.now(UTC)
        require_tz_aware(ts, "now_utc")
        proof = self.verify_readonly_context()
        quote = self.transport.fetch_quote_snapshot(symbol)
        balances = self.transport.fetch_account_balance()
        snapshot: dict[str, object] = {
            "mode": str(self.active_mode),
            "masked_account_id": proof.masked_account_id,
            "region": proof.region,
            "symbol": symbol,
            "quote": quote,
            "balances": {k: str(v) for k, v in balances.items()},
        }
        self.audit_log.append(
            {
                "timestamp_utc": ts.isoformat(),
                "event": "SHADOW_READ_SNAPSHOT",
                "detail": _redact_dict({"symbol": symbol, "region": proof.region}),
            }
        )
        return snapshot

    def propose_order_intent(
        self,
        intent_id: str,
        symbol: str,
        market: Market | str,
        side: Side | str,
        quantity: int,
        limit_price: Decimal,
        data_version: str,
        now_utc: datetime,
    ) -> PaperOrderRequest:
        require_tz_aware(now_utc, "now_utc")
        self.verify_readonly_context()
        quote = self.transport.fetch_quote_snapshot(symbol)
        quote_ts = quote.get("quote_timestamp_utc")
        if not isinstance(quote_ts, datetime):
            quote_ts = now_utc
        intent = PaperOrderRequest(
            intent_id=intent_id,
            symbol=symbol,
            market=market,
            side=side,
            order_type="LIMIT",
            quantity=quantity,
            limit_price=limit_price,
            quote_timestamp_utc=quote_ts,
            data_version=data_version,
            origin_mode=RuntimeMode.SHADOW_ONLINE,
        )
        self.audit_log.append(
            {
                "timestamp_utc": now_utc.isoformat(),
                "event": "SHADOW_INTENT_PROPOSED",
                "detail": _redact_dict(
                    {
                        "intent_id": intent_id,
                        "symbol": symbol,
                        "side": str(side),
                        "quantity": quantity,
                    }
                ),
            }
        )
        return intent
