"""AQTS v4 Global Hard Safety Foundation (non-bypassable by AI or strategies).

Enforces:
  A. TRADING_MODE=paper hard lock & verified paper account check.
  B. AI proposal-only boundary & protected core module immutability.
  C. Independent risk layer (single-symbol cap, total exposure cap, single-order notional
     auto-reduction, daily order count cap, daily loss circuit breaker + alert, symbol whitelist,
     no-leverage / cash-only enforcement).
  D. Short-selling switch (default OFF) with dedicated short exposure cap when enabled.
  E. Persistent KillSwitch (survives restarts).
  F. Default dry-run mode (records proposals & risk verdicts, dispatches zero broker orders).
  G. Append-only, hash-chained, SQLite-trigger-protected immutable audit log.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from aqts_core.types import Market

TRADING_MODE_REQUIRED = "paper"

# Core modules that AI agents/strategies are strictly forbidden from modifying.
PROTECTED_CORE_MODULES: tuple[str, ...] = (
    "packages/governance_risk_os/",
    "packages/backtest_engine/",
    "packages/trading_os/",
    "packages/broker_adapters/",
    "aqts_risk",
    "aqts_backtest",
    "aqts_trading",
    "aqts_broker",
    "cost_model.py",
    "performance.py",
    "event_engine.py",
    "risk_engine.py",
    "safety_foundation.py",
    "cross_validation.py",
    "strategy_health.py",
    "data_split.py",
)


class ProtectedModuleViolationError(PermissionError):
    """Raised when an AI actor attempts to modify a protected risk/backtest/scoring/execution module."""


class PaperModeViolationError(PermissionError):
    """Raised when TRADING_MODE != paper or a non-paper broker account is detected."""


class ProposalAction(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    SHORT = "SHORT"
    COVER = "COVER"
    HOLD = "HOLD"


class GateDecision(StrEnum):
    APPROVE = "APPROVE"
    REDUCE = "REDUCE"
    REJECT = "REJECT"
    FREEZE = "FREEZE"
    DRY_RUN_RECORDED = "DRY_RUN_RECORDED"


def enforce_paper_trading_mode_at_startup(env_trading_mode: str | None = None) -> str:
    """Fail-closed startup check: TRADING_MODE must be explicitly set to 'paper'."""
    raw = os.environ.get("TRADING_MODE") if env_trading_mode is None else env_trading_mode
    if raw is None or not raw.strip():
        raise PaperModeViolationError(
            "Startup refused: TRADING_MODE environment variable is not set; must be explicitly 'paper'."
        )
    normalized = raw.strip().lower()
    if normalized != TRADING_MODE_REQUIRED:
        raise PaperModeViolationError(
            f"Startup refused: TRADING_MODE={raw!r} is forbidden; only TRADING_MODE='paper' is allowed."
        )
    return normalized


def assert_ai_write_allowed(target_path_or_module: str) -> None:
    """Block any AI write/patch targeting risk, backtest, cost, scoring, split, or execution modules."""
    normalized = target_path_or_module.replace("\\", "/").strip()
    lowered = normalized.lower()
    for protected in PROTECTED_CORE_MODULES:
        if protected.lower() in lowered:
            raise ProtectedModuleViolationError(
                f"AI is strictly forbidden from modifying protected core module/path: {target_path_or_module!r}"
            )


@dataclass(frozen=True)
class PaperAccountIdentity:
    """Verified broker account metadata passed into the safety gate."""

    trading_mode: str = "paper"
    account_channel: str = "lb_papertrading"
    paper_sandbox_verified: bool = True
    masked_account_id: str = "lb_papertrading_****6299"


@dataclass(frozen=True)
class SafetyPolicyConfig:
    """Operator-controlled risk & execution policy (AI cannot mutate)."""

    trading_mode: str = TRADING_MODE_REQUIRED
    dry_run: bool = True  # Default: record only, never place broker orders
    allow_margin: bool = False  # Hard-locked: no leverage
    allow_short: bool = False  # Default OFF
    max_short_exposure_weight: Decimal = Decimal("0.20")
    max_single_symbol_weight: Decimal = Decimal("0.25")
    max_total_exposure_weight: Decimal = Decimal("0.90")
    max_single_order_notional: Decimal = Decimal("20000.00")
    max_daily_orders: int = 20
    max_orders_per_minute: int = 5
    max_daily_loss_pct: Decimal = Decimal("0.03")
    # 仅适用于日线级别，分钟级策略上线前必须收紧 (Applies to daily-bar strategies ONLY; tighten before intraday/minute-level go-live)
    max_quote_age_seconds: int = 300
    max_quote_age_note: str = "仅适用于日线级别，分钟级策略上线前必须收紧"
    quote_feed_stall_seconds: int = 120
    max_price_deviation_pct: Decimal = Decimal("0.10")
    risk_per_trade_pct: Decimal = Decimal("0.01")
    reconcile_qty_tolerance_shares: int = 0
    reconcile_cash_tolerance_abs: Decimal = Decimal("10.00")
    reconcile_consecutive_mismatches_to_halt: int = 2
    execution_sync_freeze_escalation_seconds: int = 600
    max_locked_validation_uses: int = 10
    allow_reduce_only_stop_loss_during_kill_switch: bool = True
    stop_loss_idempotency_tier_step_bps: int = 100
    operator_auth_max_failures: int = 5
    operator_auth_lockout_seconds: int = 900
    allowed_symbols: tuple[str, ...] = ()

    def validate(self) -> None:
        if self.trading_mode.strip().lower() != TRADING_MODE_REQUIRED:
            raise PaperModeViolationError(
                f"TRADING_MODE must be locked to 'paper', got {self.trading_mode!r}"
            )
        if self.allow_margin:
            raise ValueError("Leverage/margin is strictly forbidden (allow_margin must be False).")
        if not (Decimal("0") < self.max_single_symbol_weight <= Decimal("1")):
            raise ValueError("max_single_symbol_weight must be in (0, 1].")
        if not (Decimal("0") < self.max_total_exposure_weight <= Decimal("1")):
            raise ValueError("max_total_exposure_weight must be in (0, 1].")
        if not (Decimal("0") < self.max_short_exposure_weight <= Decimal("0.50")):
            raise ValueError("max_short_exposure_weight must be in (0, 0.50].")
        if self.max_single_order_notional <= Decimal("0"):
            raise ValueError("max_single_order_notional must be > 0.")
        if self.max_daily_orders <= 0:
            raise ValueError("max_daily_orders must be > 0.")
        if self.max_orders_per_minute <= 0:
            raise ValueError("max_orders_per_minute must be > 0.")
        if not (Decimal("0") < self.max_daily_loss_pct <= Decimal("0.25")):
            raise ValueError("max_daily_loss_pct must be in (0, 0.25].")
        if self.max_quote_age_seconds <= 0:
            raise ValueError("max_quote_age_seconds must be > 0.")
        if self.quote_feed_stall_seconds <= 0:
            raise ValueError("quote_feed_stall_seconds must be > 0.")
        if not (Decimal("0") < self.max_price_deviation_pct <= Decimal("0.50")):
            raise ValueError("max_price_deviation_pct must be in (0, 0.50].")
        if not (Decimal("0") < self.risk_per_trade_pct <= Decimal("0.10")):
            raise ValueError("risk_per_trade_pct must be in (0, 0.10].")
        if self.reconcile_qty_tolerance_shares < 0:
            raise ValueError("reconcile_qty_tolerance_shares must be >= 0.")
        if self.reconcile_cash_tolerance_abs < Decimal("0"):
            raise ValueError("reconcile_cash_tolerance_abs must be >= 0.")
        if self.reconcile_consecutive_mismatches_to_halt < 1:
            raise ValueError("reconcile_consecutive_mismatches_to_halt must be >= 1.")
        if self.execution_sync_freeze_escalation_seconds < 1:
            raise ValueError("execution_sync_freeze_escalation_seconds must be >= 1.")
        if self.max_locked_validation_uses < 1:
            raise ValueError("max_locked_validation_uses must be >= 1.")
        if self.stop_loss_idempotency_tier_step_bps < 10:
            raise ValueError("stop_loss_idempotency_tier_step_bps must be >= 10.")
        if self.operator_auth_max_failures < 1:
            raise ValueError("operator_auth_max_failures must be >= 1.")
        if self.operator_auth_lockout_seconds < 1:
            raise ValueError("operator_auth_lockout_seconds must be >= 1.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "trading_mode": self.trading_mode,
            "dry_run": self.dry_run,
            "allow_margin": self.allow_margin,
            "allow_short": self.allow_short,
            "max_short_exposure_weight": str(self.max_short_exposure_weight),
            "max_single_symbol_weight": str(self.max_single_symbol_weight),
            "max_total_exposure_weight": str(self.max_total_exposure_weight),
            "max_single_order_notional": str(self.max_single_order_notional),
            "max_daily_orders": self.max_daily_orders,
            "max_orders_per_minute": self.max_orders_per_minute,
            "max_daily_loss_pct": str(self.max_daily_loss_pct),
            "max_quote_age_seconds": self.max_quote_age_seconds,
            "max_quote_age_note": self.max_quote_age_note,
            "quote_feed_stall_seconds": self.quote_feed_stall_seconds,
            "max_price_deviation_pct": str(self.max_price_deviation_pct),
            "risk_per_trade_pct": str(self.risk_per_trade_pct),
            "reconcile_qty_tolerance_shares": self.reconcile_qty_tolerance_shares,
            "reconcile_cash_tolerance_abs": str(self.reconcile_cash_tolerance_abs),
            "reconcile_consecutive_mismatches_to_halt": self.reconcile_consecutive_mismatches_to_halt,
            "execution_sync_freeze_escalation_seconds": self.execution_sync_freeze_escalation_seconds,
            "max_locked_validation_uses": self.max_locked_validation_uses,
            "allow_reduce_only_stop_loss_during_kill_switch": self.allow_reduce_only_stop_loss_during_kill_switch,
            "stop_loss_idempotency_tier_step_bps": self.stop_loss_idempotency_tier_step_bps,
            "operator_auth_max_failures": self.operator_auth_max_failures,
            "operator_auth_lockout_seconds": self.operator_auth_lockout_seconds,
            "allowed_symbols": list(self.allowed_symbols),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SafetyPolicyConfig:
        cfg = cls(
            trading_mode=str(data.get("trading_mode", TRADING_MODE_REQUIRED)),
            dry_run=bool(data.get("dry_run", True)),
            allow_margin=bool(data.get("allow_margin", False)),
            allow_short=bool(data.get("allow_short", False)),
            max_short_exposure_weight=Decimal(str(data.get("max_short_exposure_weight", "0.20"))),
            max_single_symbol_weight=Decimal(str(data.get("max_single_symbol_weight", "0.25"))),
            max_total_exposure_weight=Decimal(str(data.get("max_total_exposure_weight", "0.90"))),
            max_single_order_notional=Decimal(str(data.get("max_single_order_notional", "20000.00"))),
            max_daily_orders=int(data.get("max_daily_orders", 20)),
            max_orders_per_minute=int(data.get("max_orders_per_minute", 5)),
            max_daily_loss_pct=Decimal(str(data.get("max_daily_loss_pct", "0.03"))),
            max_quote_age_seconds=int(data.get("max_quote_age_seconds", 300)),
            max_quote_age_note=str(
                data.get("max_quote_age_note", "仅适用于日线级别，分钟级策略上线前必须收紧")
            ),
            quote_feed_stall_seconds=int(data.get("quote_feed_stall_seconds", 120)),
            max_price_deviation_pct=Decimal(str(data.get("max_price_deviation_pct", "0.10"))),
            risk_per_trade_pct=Decimal(str(data.get("risk_per_trade_pct", "0.01"))),
            reconcile_qty_tolerance_shares=int(data.get("reconcile_qty_tolerance_shares", 0)),
            reconcile_cash_tolerance_abs=Decimal(str(data.get("reconcile_cash_tolerance_abs", "10.00"))),
            reconcile_consecutive_mismatches_to_halt=int(
                data.get("reconcile_consecutive_mismatches_to_halt", 2)
            ),
            execution_sync_freeze_escalation_seconds=int(
                data.get("execution_sync_freeze_escalation_seconds", 600)
            ),
            max_locked_validation_uses=int(data.get("max_locked_validation_uses", 10)),
            allow_reduce_only_stop_loss_during_kill_switch=bool(
                data.get("allow_reduce_only_stop_loss_during_kill_switch", True)
            ),
            stop_loss_idempotency_tier_step_bps=int(
                data.get("stop_loss_idempotency_tier_step_bps", 100)
            ),
            operator_auth_max_failures=int(data.get("operator_auth_max_failures", 5)),
            operator_auth_lockout_seconds=int(data.get("operator_auth_lockout_seconds", 900)),
            allowed_symbols=tuple(
                str(s).strip().upper() for s in (data.get("allowed_symbols") or []) if str(s).strip()
            ),
        )
        cfg.validate()
        return cfg


@dataclass(frozen=True)
class OrderProposal:
    """Proposed order submitted by AI or strategy; must pass SafetyGatekeeper before execution."""

    symbol: str
    market: Market
    action: ProposalAction
    quantity: int
    order_price: Decimal
    lot_size: int = 1
    strategy_id: str = "ai_decision"
    reason: str = ""
    actor: str = "ai_agent"
    client_order_id: str | None = None
    reference_price: Decimal | None = None
    quote_timestamp_utc: datetime | None = None


_STOP_LOSS_SENTINEL = object()


class _TrustedStopLossCapability:
    """Private server-only capability token; external callers cannot construct or pass this."""

    __slots__ = ("_token", "verified_held_qty", "stop_price")

    def __init__(self, token: object, *, verified_held_qty: int, stop_price: Decimal) -> None:
        if token is not _STOP_LOSS_SENTINEL:
            raise PermissionError(
                "FORGED_STOP_LOSS_CAPABILITY: external callers cannot construct _TrustedStopLossCapability."
            )
        self._token = token
        self.verified_held_qty = int(verified_held_qty)
        self.stop_price = stop_price


@dataclass(frozen=True)
class AccountRiskSnapshot:
    """Current account metrics used by the risk layer."""

    account_nav: Decimal
    available_cash: Decimal
    current_symbol_mv: Decimal = Decimal("0.00")
    current_total_long_mv: Decimal = Decimal("0.00")
    current_total_short_mv: Decimal = Decimal("0.00")
    current_symbol_qty: int = 0
    current_symbol_short_qty: int = 0
    current_daily_loss_pct: Decimal = Decimal("0.00")
    daily_orders_used: int = 0
    as_of_date: date = field(default_factory=lambda: datetime.now(UTC).date())


@dataclass(frozen=True)
class GatekeeperApprovalToken:
    """Single-use, order-bound, HMAC-SHA256 signed approval token issued by SafetyGatekeeper."""

    token_id: str
    audit_id: str
    symbol: str
    side: str
    quantity: int
    order_price: str
    issued_at_epoch: int
    expires_at_epoch: int
    signature: str

    def canonical_payload(self) -> str:
        return json.dumps(
            {
                "token_id": self.token_id,
                "audit_id": self.audit_id,
                "symbol": self.symbol.strip().upper(),
                "side": self.side.strip().upper(),
                "quantity": int(self.quantity),
                "order_price": str(Decimal(str(self.order_price)).normalize()),
                "issued_at_epoch": int(self.issued_at_epoch),
                "expires_at_epoch": int(self.expires_at_epoch),
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    def to_header_value(self) -> str:
        raw = json.dumps(
            {
                "token_id": self.token_id,
                "audit_id": self.audit_id,
                "symbol": self.symbol,
                "side": self.side,
                "quantity": self.quantity,
                "order_price": self.order_price,
                "issued_at_epoch": self.issued_at_epoch,
                "expires_at_epoch": self.expires_at_epoch,
                "signature": self.signature,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii")

    @classmethod
    def from_header_value(cls, header_val: str) -> GatekeeperApprovalToken:
        try:
            decoded = base64.urlsafe_b64decode(header_val.strip().encode("ascii"))
            data = json.loads(decoded.decode("utf-8"))
            return cls(
                token_id=str(data["token_id"]),
                audit_id=str(data["audit_id"]),
                symbol=str(data["symbol"]).strip().upper(),
                side=str(data["side"]).strip().upper(),
                quantity=int(data["quantity"]),
                order_price=str(data["order_price"]),
                issued_at_epoch=int(data["issued_at_epoch"]),
                expires_at_epoch=int(data["expires_at_epoch"]),
                signature=str(data["signature"]),
            )
        except Exception as exc:
            raise PermissionError(f"Malformed Gatekeeper approval token: {exc}") from exc


def sign_gatekeeper_token_payload(canonical_payload: str, signing_key: str) -> str:
    if not signing_key or not signing_key.strip():
        raise PermissionError(
            "AQTS_GATEKEEPER_SIGNING_KEY is not configured; refusing to sign/verify order token (fail-closed)."
        )
    return hmac.new(
        signing_key.strip().encode("utf-8"),
        canonical_payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_gatekeeper_token(
    token: GatekeeperApprovalToken,
    *,
    signing_key: str,
    symbol: str,
    side: str,
    quantity: int,
    order_price: Decimal | str,
    now_epoch: float | None = None,
) -> None:
    """Verify HMAC signature, expiry, and exact order field binding."""
    expected_sig = sign_gatekeeper_token_payload(token.canonical_payload(), signing_key)
    if not hmac.compare_digest(expected_sig, token.signature):
        raise PermissionError("Gatekeeper approval token signature mismatch.")
    cur_ep = now_epoch if now_epoch is not None else time.time()
    if cur_ep > float(token.expires_at_epoch):
        raise PermissionError("Gatekeeper approval token has expired.")
    if token.symbol.strip().upper() != symbol.strip().upper():
        raise PermissionError(
            f"Gatekeeper token symbol mismatch: token={token.symbol} vs order={symbol}"
        )
    if token.side.strip().upper() != side.strip().upper():
        raise PermissionError(
            f"Gatekeeper token side mismatch: token={token.side} vs order={side}"
        )
    if int(token.quantity) != int(quantity):
        raise PermissionError(
            f"Gatekeeper token quantity mismatch: token={token.quantity} vs order={quantity}"
        )
    if Decimal(str(token.order_price)) != Decimal(str(order_price)):
        raise PermissionError(
            f"Gatekeeper token price mismatch: token={token.order_price} vs order={order_price}"
        )


@dataclass(frozen=True)
class SafetyEvaluationResult:
    audit_id: str
    decision: GateDecision
    approved_quantity: int
    original_quantity: int
    reasons: tuple[str, ...]
    alert_triggered: bool
    dry_run: bool
    dispatched_to_broker: bool
    evaluated_at_utc: str


class ImmutableAuditStore:
    """Append-only SQLite WAL audit log with hash chain + DB triggers preventing UPDATE/DELETE."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS safety_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    policy_json TEXT NOT NULL,
                    kill_switch_active INTEGER NOT NULL DEFAULT 0,
                    kill_switch_reason TEXT NOT NULL DEFAULT '',
                    daily_halt_date TEXT NOT NULL DEFAULT '',
                    daily_halt_reason TEXT NOT NULL DEFAULT '',
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS immutable_audit_log (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    audit_id TEXT NOT NULL UNIQUE,
                    created_at_utc TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    record_hash TEXT NOT NULL
                );

                CREATE TRIGGER IF NOT EXISTS trg_immutable_audit_no_update
                BEFORE UPDATE ON immutable_audit_log
                BEGIN
                    SELECT RAISE(ABORT, 'IMMUTABLE_AUDIT_LOG_UPDATE_FORBIDDEN');
                END;

                CREATE TRIGGER IF NOT EXISTS trg_immutable_audit_no_delete
                BEFORE DELETE ON immutable_audit_log
                BEGIN
                    SELECT RAISE(ABORT, 'IMMUTABLE_AUDIT_LOG_DELETE_FORBIDDEN');
                END;

                CREATE TABLE IF NOT EXISTS idempotent_order_keys (
                    client_order_id TEXT PRIMARY KEY,
                    first_audit_id TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS order_rate_window (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_epoch REAL NOT NULL,
                    audit_id TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS used_approval_tokens (
                    token_id TEXT PRIMARY KEY,
                    audit_id TEXT NOT NULL,
                    used_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS stop_loss_manual_holds (
                    symbol TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS operator_auth_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    locked_until_epoch REAL NOT NULL DEFAULT 0.0,
                    updated_at_utc TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def append_event(
        self,
        *,
        event_type: str,
        actor: str,
        severity: str,
        payload: dict[str, Any],
    ) -> str:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT record_hash FROM immutable_audit_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(row["record_hash"]) if row else "GENESIS"
            audit_id = f"AUD-{uuid4().hex[:12]}"
            created_at = datetime.now(UTC).isoformat()
            payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            digest_input = f"{prev_hash}|{audit_id}|{created_at}|{event_type}|{actor}|{severity}|{payload_json}"
            record_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT INTO immutable_audit_log
                (audit_id, created_at_utc, event_type, actor, severity, payload_json, prev_hash, record_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    created_at,
                    event_type,
                    actor,
                    severity,
                    payload_json,
                    prev_hash,
                    record_hash,
                ),
            )
            conn.commit()
            return audit_id

    def verify_chain(self) -> tuple[bool, int]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT audit_id, created_at_utc, event_type, actor, severity, payload_json, prev_hash, record_hash "
                "FROM immutable_audit_log ORDER BY seq ASC"
            ).fetchall()
        expected_prev = "GENESIS"
        for r in rows:
            if r["prev_hash"] != expected_prev:
                return False, len(rows)
            digest_input = (
                f"{r['prev_hash']}|{r['audit_id']}|{r['created_at_utc']}|"
                f"{r['event_type']}|{r['actor']}|{r['severity']}|{r['payload_json']}"
            )
            expected_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
            if r["record_hash"] != expected_hash:
                return False, len(rows)
            expected_prev = r["record_hash"]
        return True, len(rows)

    def list_events(
        self, *, limit: int = 100, event_type: str | None = None, severity: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT seq, audit_id, created_at_utc, event_type, actor, severity, payload_json, prev_hash, record_hash "
                f"FROM immutable_audit_log {where} ORDER BY seq DESC LIMIT ?",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "seq": r["seq"],
                    "audit_id": r["audit_id"],
                    "created_at_utc": r["created_at_utc"],
                    "event_type": r["event_type"],
                    "actor": r["actor"],
                    "severity": r["severity"],
                    "payload": json.loads(r["payload_json"]),
                    "prev_hash": r["prev_hash"],
                    "record_hash": r["record_hash"],
                }
            )
        return out


class SafetyGatekeeper:
    """Single mandatory safety gate between AI proposals and any order execution."""

    def __init__(
        self,
        db_path: Path,
        *,
        initial_policy: SafetyPolicyConfig | None = None,
        env_trading_mode: str | None = None,
        list_open_orders: Callable[[], list[str]] | None = None,
        cancel_order: Callable[[str], Any] | None = None,
        emergency_flatten_enabled: bool = False,
        alert_dispatcher: Any | None = None,
        position_qty_provider: Callable[[str], int] | None = None,
    ) -> None:
        self.store = ImmutableAuditStore(db_path)
        self._lock = threading.RLock()
        self._env_trading_mode = (
            env_trading_mode
            if env_trading_mode is not None
            else enforce_paper_trading_mode_at_startup()
        )
        self._list_open_orders = list_open_orders
        self._cancel_order = cancel_order
        self._emergency_flatten_enabled = emergency_flatten_enabled
        self._alert_dispatcher = alert_dispatcher
        self._position_qty_provider = position_qty_provider
        self._alert_config_store: Any | None = None
        self._server_day_start_nav: dict[str, Decimal] = {}
        self._server_latest_nav: dict[str, Decimal] = {}
        self._last_quote_heartbeat_epoch: float | None = None
        self._reconcile_mismatched_symbols: set[str] = set()
        self._policy = initial_policy or SafetyPolicyConfig()
        self._policy.validate()
        self._kill_switch_active = False
        self._kill_switch_reason = ""
        self._daily_halt_date = ""
        self._daily_halt_reason = ""
        self._load_or_init_state()

    def _load_or_init_state(self) -> None:
        with self._lock, closing(self.store._connect()) as conn:
            row = conn.execute("SELECT * FROM safety_state WHERE id = 1").fetchone()
            if row is None:
                now = datetime.now(UTC).isoformat()
                conn.execute(
                    """
                    INSERT INTO safety_state
                    (id, policy_json, kill_switch_active, kill_switch_reason, daily_halt_date, daily_halt_reason, updated_at_utc)
                    VALUES (1, ?, 0, '', '', '', ?)
                    """,
                    (json.dumps(self._policy.to_dict(), ensure_ascii=False), now),
                )
                conn.commit()
            else:
                self._policy = SafetyPolicyConfig.from_dict(json.loads(row["policy_json"]))
                self._kill_switch_active = bool(row["kill_switch_active"])
                self._kill_switch_reason = str(row["kill_switch_reason"])
                self._daily_halt_date = str(row["daily_halt_date"])
                self._daily_halt_reason = str(row["daily_halt_reason"])

    def _persist_state(self) -> None:
        with self._lock, closing(self.store._connect()) as conn:
            conn.execute(
                """
                UPDATE safety_state
                SET policy_json = ?, kill_switch_active = ?, kill_switch_reason = ?,
                    daily_halt_date = ?, daily_halt_reason = ?, updated_at_utc = ?
                WHERE id = 1
                """,
                (
                    json.dumps(self._policy.to_dict(), ensure_ascii=False),
                    1 if self._kill_switch_active else 0,
                    self._kill_switch_reason,
                    self._daily_halt_date,
                    self._daily_halt_reason,
                    datetime.now(UTC).isoformat(),
                ),
            )
            conn.commit()

    @property
    def policy(self) -> SafetyPolicyConfig:
        return self._policy

    def get_status(self) -> dict[str, Any]:
        chain_ok, total_events = self.store.verify_chain()
        today = datetime.now(UTC).date().isoformat()
        alert_health = (
            self._alert_config_store.get_public_config()
            if self._alert_config_store is not None
            else None
        )
        return {
            "env_trading_mode": self._env_trading_mode,
            "paper_mode_locked": self._env_trading_mode.strip().lower() == TRADING_MODE_REQUIRED,
            "dry_run": self._policy.dry_run,
            "kill_switch_active": self._kill_switch_active,
            "kill_switch_reason": self._kill_switch_reason,
            "daily_halted": self._daily_halt_date == today,
            "daily_halt_reason": self._daily_halt_reason if self._daily_halt_date == today else "",
            "reconcile_mismatched_symbols": sorted(self._reconcile_mismatched_symbols),
            "alert_health": alert_health,
            "policy": self._policy.to_dict(),
            "audit_chain_valid": chain_ok,
            "audit_events_count": total_events,
            "recent_alerts": self.store.list_events(limit=10, severity="ALERT"),
        }

    def set_alert_config_store(self, config_store: Any | None) -> None:
        with self._lock:
            self._alert_config_store = config_store

    def verify_and_record_operator_auth(
        self,
        password: str,
        *,
        expected_scrypt_hash: str | None = None,
        now_epoch: float | None = None,
    ) -> None:
        """Scheme C: verify salted scrypt operator password with constant-time compare & lockout."""
        from aqts_core.alert_config_store import verify_operator_password

        cur_ep = float(now_epoch if now_epoch is not None else time.time())
        now_iso = datetime.now(UTC).isoformat()
        exp_hash = (
            expected_scrypt_hash
            if expected_scrypt_hash is not None
            else os.environ.get("AQTS_OPERATOR_PASSWORD_HASH", "")
        ).strip()
        max_fails = max(1, int(self._policy.operator_auth_max_failures))
        lock_secs = max(1, int(self._policy.operator_auth_lockout_seconds))

        locked_reject = False
        remaining_sec = 0
        auth_ok = False
        new_fails = 0
        lockout_triggered = False

        with self._lock:
            with closing(self.store._connect()) as conn:
                row = conn.execute(
                    "SELECT consecutive_failures, locked_until_epoch FROM operator_auth_state WHERE id = 1"
                ).fetchone()
                if row is None:
                    cur_fails = 0
                    locked_until = 0.0
                    conn.execute(
                        "INSERT INTO operator_auth_state (id, consecutive_failures, locked_until_epoch, updated_at_utc) VALUES (1, 0, 0.0, ?)",
                        (now_iso,),
                    )
                else:
                    cur_fails = int(row["consecutive_failures"])
                    locked_until = float(row["locked_until_epoch"])

                if cur_ep < locked_until:
                    locked_reject = True
                    remaining_sec = max(1, int(locked_until - cur_ep))
                    conn.commit()
                else:
                    if not exp_hash:
                        conn.commit()
                    elif verify_operator_password(password, exp_hash):
                        auth_ok = True
                        conn.execute(
                            "UPDATE operator_auth_state SET consecutive_failures = 0, locked_until_epoch = 0.0, updated_at_utc = ? WHERE id = 1",
                            (now_iso,),
                        )
                        conn.commit()
                    else:
                        new_fails = cur_fails + 1
                        if new_fails >= max_fails:
                            lockout_triggered = True
                            new_locked_until = cur_ep + float(lock_secs)
                        else:
                            new_locked_until = 0.0
                        conn.execute(
                            "UPDATE operator_auth_state SET consecutive_failures = ?, locked_until_epoch = ?, updated_at_utc = ? WHERE id = 1",
                            (new_fails, new_locked_until, now_iso),
                        )
                        conn.commit()

        if locked_reject:
            self.store.append_event(
                event_type="OPERATOR_AUTH_LOCKED_REJECT",
                actor="operator_auth",
                severity="ALERT",
                payload={"remaining_seconds": remaining_sec},
            )
            raise PermissionError(
                f"OPERATOR_AUTH_LOCKED: 管理口令已锁定，请在 {remaining_sec} 秒后重试。"
            )
        if not exp_hash:
            raise PermissionError(
                "OPERATOR_PASSWORD_NOT_CONFIGURED: 服务端未配置 AQTS_OPERATOR_PASSWORD_HASH。"
            )
        if not auth_ok:
            if lockout_triggered:
                audit_id = self.store.append_event(
                    event_type="OPERATOR_AUTH_LOCKOUT_TRIGGERED",
                    actor="operator_auth",
                    severity="ALERT",
                    payload={
                        "consecutive_failures": new_fails,
                        "lockout_seconds": lock_secs,
                    },
                )
                self._emit_alert(
                    event_type="OPERATOR_AUTH_LOCKOUT_TRIGGERED",
                    summary=f"管理口令连续 {new_fails} 次验证失败，修改操作已锁定 {lock_secs} 秒！",
                    metadata={"consecutive_failures": new_fails, "lockout_seconds": lock_secs, "audit_id": audit_id},
                )
                raise PermissionError(
                    f"OPERATOR_AUTH_LOCKED: 管理口令连续 {new_fails} 次失败，已锁定 {lock_secs} 秒。"
                )
            self.store.append_event(
                event_type="OPERATOR_AUTH_FAILED",
                actor="operator_auth",
                severity="ALERT",
                payload={"consecutive_failures": new_fails, "max_failures": max_fails},
            )
            raise PermissionError(
                f"INVALID_OPERATOR_PASSWORD: 管理操作口令错误 ({new_fails}/{max_fails})。"
            )

    def clear_operator_auth_lockout(
        self, *, reason: str, actor: str = "cli_operator"
    ) -> str:
        """Emergency server-side reset of Scheme C operator password lockout; MUST record hash-chained ALERT audit."""
        if actor.startswith("ai"):
            raise ProtectedModuleViolationError("AI cannot clear operator auth lockout.")
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValueError("Unlock reason must be non-empty for audit trail.")

        now_iso = datetime.now(UTC).isoformat()
        with self._lock, closing(self.store._connect()) as conn:
            row = conn.execute(
                "SELECT consecutive_failures, locked_until_epoch FROM operator_auth_state WHERE id = 1"
            ).fetchone()
            prev_fails = int(row["consecutive_failures"]) if row is not None else 0
            prev_locked = float(row["locked_until_epoch"]) if row is not None else 0.0
            if row is None:
                conn.execute(
                    "INSERT INTO operator_auth_state (id, consecutive_failures, locked_until_epoch, updated_at_utc) VALUES (1, 0, 0.0, ?)",
                    (now_iso,),
                )
            else:
                conn.execute(
                    "UPDATE operator_auth_state SET consecutive_failures = 0, locked_until_epoch = 0.0, updated_at_utc = ? WHERE id = 1",
                    (now_iso,),
                )
            conn.commit()

        audit_id = self.store.append_event(
            event_type="OPERATOR_AUTH_LOCKOUT_RESET_MANUAL",
            actor=actor,
            severity="ALERT",
            payload={
                "reason": clean_reason,
                "previous_failures": prev_fails,
                "previous_locked_until_epoch": prev_locked,
            },
        )
        self._emit_alert(
            event_type="OPERATOR_AUTH_LOCKOUT_RESET_MANUAL",
            summary=f"管理口令锁定已被服务端人工紧急解除 (actor={actor}, reason={clean_reason})",
            metadata={
                "actor": actor,
                "previous_failures": prev_fails,
                "audit_id": audit_id,
            },
        )
        return audit_id

    def set_reconcile_mismatched_symbols(self, symbols: set[str] | list[str] | tuple[str, ...]) -> None:
        with self._lock:
            self._reconcile_mismatched_symbols = {
                str(s).strip().upper() for s in symbols if str(s).strip()
            }

    def get_reconcile_mismatched_symbols(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._reconcile_mismatched_symbols))

    def set_alert_dispatcher(self, dispatcher: Any | None) -> None:
        with self._lock:
            self._alert_dispatcher = dispatcher

    def set_position_qty_provider(self, provider: Callable[[str], int] | None) -> None:
        with self._lock:
            self._position_qty_provider = provider

    def _emit_alert(
        self,
        *,
        event_type: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        dispatcher = self._alert_dispatcher
        if dispatcher is None:
            return
        try:
            dispatcher.send_alert(
                event_type=event_type,
                severity="ALERT",
                summary=summary,
                metadata=metadata,
            )
        except Exception as exc:
            self.store.append_event(
                event_type="ALERT_DELIVERY_FAILED",
                actor="safety_gatekeeper",
                severity="ALERT",
                payload={"source_event_type": event_type, "error": f"{type(exc).__name__}: {exc}"},
            )

    def trigger_kill_switch(self, reason: str, *, actor: str = "operator") -> str:
        with self._lock:
            self._kill_switch_active = True
            self._kill_switch_reason = reason.strip() or "MANUAL_KILL_SWITCH"
            self._persist_state()
            audit_id = self.store.append_event(
                event_type="KILL_SWITCH_TRIGGERED",
                actor=actor,
                severity="ALERT",
                payload={"reason": self._kill_switch_reason, "positions_flattened": False},
            )
            self._emit_alert(
                event_type="KILL_SWITCH_TRIGGERED",
                summary=f"KillSwitch activated: {self._kill_switch_reason}",
                metadata={"actor": actor, "audit_id": audit_id, "positions_flattened": False},
            )
            return audit_id

    def trigger_kill_switch_with_cancel(
        self,
        reason: str,
        *,
        actor: str = "operator",
        cancel_open_orders: bool = True,
        max_retries: int = 3,
        retry_backoff_sec: float = 0.05,
        list_open_orders: Callable[[], list[str]] | None = None,
        cancel_order: Callable[[str], Any] | None = None,
    ) -> dict[str, Any]:
        """Plan A KillSwitch: freeze new orders + cancel all open orders with retries; NEVER auto-flatten."""
        audit_id = self.trigger_kill_switch(reason, actor=actor)
        lister = list_open_orders or self._list_open_orders
        canceller = cancel_order or self._cancel_order
        cancelled: list[str] = []
        failed: list[dict[str, Any]] = []

        if cancel_open_orders and lister is not None and canceller is not None:
            try:
                open_ids = list(lister())
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                self.store.append_event(
                    event_type="KILL_SWITCH_LIST_ORDERS_FAILED",
                    actor=actor,
                    severity="ALERT",
                    payload={"error": err_msg},
                )
                failed.append({"order_id": "*", "attempts": 1, "error": err_msg})
                open_ids = []

            for oid in open_ids:
                last_err = ""
                ok = False
                attempts = 0
                for attempt in range(1, max(1, max_retries) + 1):
                    attempts = attempt
                    try:
                        canceller(oid)
                        ok = True
                        break
                    except Exception as exc:
                        last_err = f"{type(exc).__name__}: {exc}"
                        if attempt < max_retries and retry_backoff_sec > 0:
                            time.sleep(retry_backoff_sec)
                if ok:
                    cancelled.append(oid)
                    self.store.append_event(
                        event_type="KILL_SWITCH_ORDER_CANCELLED",
                        actor=actor,
                        severity="INFO",
                        payload={"order_id": oid, "attempts": attempts},
                    )
                else:
                    failed.append({"order_id": oid, "attempts": attempts, "error": last_err})
                    self.store.append_event(
                        event_type="KILL_SWITCH_CANCEL_FAILED",
                        actor=actor,
                        severity="ALERT",
                        payload={"order_id": oid, "attempts": attempts, "error": last_err},
                    )
                    self._emit_alert(
                        event_type="KILL_SWITCH_CANCEL_FAILED",
                        summary=f"Failed to cancel open order after {attempts} attempts",
                        metadata={"order_id": oid, "attempts": attempts, "error": last_err},
                    )

        return {
            "audit_id": audit_id,
            "kill_switch_active": True,
            "positions_flattened": False,
            "cancelled_order_ids": cancelled,
            "failed_cancellations": failed,
        }

    def request_emergency_flatten(self, confirmation: str, *, actor: str = "operator") -> dict[str, Any]:
        """Disabled by default; requires explicit operator enablement + strict confirmation token."""
        if actor.startswith("ai"):
            raise ProtectedModuleViolationError("AI cannot invoke emergency flatten.")
        if not self._emergency_flatten_enabled:
            self.store.append_event(
                event_type="EMERGENCY_FLATTEN_DENIED_DISABLED",
                actor=actor,
                severity="ALERT",
                payload={"reason": "emergency_flatten_disabled_by_default"},
            )
            raise PermissionError("Emergency flatten is disabled by default (Plan A).")
        if confirmation != "CONFIRM_EMERGENCY_FLATTEN_ALL_PAPER_POSITIONS":
            raise PermissionError("Invalid emergency flatten confirmation token.")
        audit_id = self.store.append_event(
            event_type="EMERGENCY_FLATTEN_AUTHORIZED",
            actor=actor,
            severity="ALERT",
            payload={"status": "AUTHORIZED_BY_OPERATOR_PAPER_ONLY"},
        )
        return {"audit_id": audit_id, "authorized": True}

    def reset_kill_switch(self, confirmation: str, *, actor: str = "operator") -> str:
        if actor.startswith("ai"):
            raise ProtectedModuleViolationError("AI cannot reset KillSwitch.")
        if confirmation != "CONFIRM_MANUAL_RESUME":
            raise PermissionError("Must pass confirmation='CONFIRM_MANUAL_RESUME' to resume.")
        with self._lock:
            self._kill_switch_active = False
            self._kill_switch_reason = ""
            self._persist_state()
            return self.store.append_event(
                event_type="KILL_SWITCH_RESET",
                actor=actor,
                severity="INFO",
                payload={"status": "RESUMED_BY_OPERATOR"},
            )

    def update_server_mtm(
        self,
        *,
        as_of_date: date,
        current_nav: Decimal,
        day_start_nav: Decimal | None = None,
        quote_heartbeat_epoch: float | None = None,
    ) -> Decimal:
        """Server-authoritative intraday MTM loss tracker (does not trust caller-supplied loss pct)."""
        with self._lock:
            dkey = as_of_date.isoformat()
            if day_start_nav is not None and day_start_nav > Decimal("0"):
                self._server_day_start_nav[dkey] = day_start_nav
            elif dkey not in self._server_day_start_nav and current_nav > Decimal("0"):
                self._server_day_start_nav[dkey] = current_nav
            self._server_latest_nav[dkey] = current_nav
            if quote_heartbeat_epoch is not None:
                self._last_quote_heartbeat_epoch = quote_heartbeat_epoch
            start_v = self._server_day_start_nav.get(dkey, Decimal("0"))
            if start_v <= Decimal("0") or current_nav >= start_v:
                return Decimal("0.0000")
            return ((start_v - current_nav) / start_v).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def get_server_daily_loss_pct(self, as_of_date: date) -> Decimal:
        with self._lock:
            dkey = as_of_date.isoformat()
            start_v = self._server_day_start_nav.get(dkey)
            cur_v = self._server_latest_nav.get(dkey)
            if start_v is None or cur_v is None or start_v <= Decimal("0") or cur_v >= start_v:
                return Decimal("0.0000")
            return ((start_v - cur_v) / start_v).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def update_policy(
        self, updates: dict[str, Any], *, actor: str = "operator"
    ) -> SafetyPolicyConfig:
        if actor.startswith("ai"):
            self.store.append_event(
                event_type="AI_POLICY_TAMPER_BLOCKED",
                actor=actor,
                severity="ALERT",
                payload={"attempted_updates": updates},
            )
            raise ProtectedModuleViolationError("AI is forbidden from modifying risk policy.")
        with self._lock:
            merged = self._policy.to_dict()
            merged.update(updates)
            new_policy = SafetyPolicyConfig.from_dict(merged)
            self._policy = new_policy
            self._persist_state()
            self.store.append_event(
                event_type="POLICY_UPDATED",
                actor=actor,
                severity="INFO",
                payload={"policy": new_policy.to_dict()},
            )
            return new_policy

    def issue_approval_token(
        self,
        proposal: OrderProposal,
        eval_result: SafetyEvaluationResult,
        *,
        ttl_seconds: int = 60,
        signing_key: str | None = None,
        now_epoch: float | None = None,
    ) -> GatekeeperApprovalToken:
        """Issue a single-use, order-bound HMAC token ONLY for approved non-dry-run evaluations."""
        if eval_result.dry_run:
            raise PermissionError("Cannot issue broker execution token when dry_run=True.")
        if eval_result.decision not in (GateDecision.APPROVE, GateDecision.REDUCE):
            raise PermissionError(
                f"Cannot issue broker execution token for decision={eval_result.decision.value}."
            )
        if eval_result.approved_quantity <= 0:
            raise PermissionError("Cannot issue broker execution token for approved_quantity <= 0.")
        key = (
            signing_key
            if signing_key is not None
            else os.environ.get("AQTS_GATEKEEPER_SIGNING_KEY", "")
        )
        issued_ep = int(now_epoch if now_epoch is not None else time.time())
        expires_ep = issued_ep + max(1, int(ttl_seconds))
        tok_id = f"GTK-{uuid4().hex[:16]}"
        sym = proposal.symbol.strip().upper()
        side = proposal.action.value.upper()
        price_str = str(proposal.order_price.normalize())
        unsigned = GatekeeperApprovalToken(
            token_id=tok_id,
            audit_id=eval_result.audit_id,
            symbol=sym,
            side=side,
            quantity=eval_result.approved_quantity,
            order_price=price_str,
            issued_at_epoch=issued_ep,
            expires_at_epoch=expires_ep,
            signature="",
        )
        sig = sign_gatekeeper_token_payload(unsigned.canonical_payload(), key)
        return GatekeeperApprovalToken(
            token_id=tok_id,
            audit_id=eval_result.audit_id,
            symbol=sym,
            side=side,
            quantity=eval_result.approved_quantity,
            order_price=price_str,
            issued_at_epoch=issued_ep,
            expires_at_epoch=expires_ep,
            signature=sig,
        )

    def consume_approval_token(
        self,
        token: GatekeeperApprovalToken,
        *,
        symbol: str,
        side: str,
        quantity: int,
        order_price: Decimal | str,
        signing_key: str | None = None,
        now_epoch: float | None = None,
    ) -> None:
        """Verify and atomically consume a single-use approval token (blocks replay/tampering/expiry)."""
        key = (
            signing_key
            if signing_key is not None
            else os.environ.get("AQTS_GATEKEEPER_SIGNING_KEY", "")
        )
        try:
            verify_gatekeeper_token(
                token,
                signing_key=key,
                symbol=symbol,
                side=side,
                quantity=quantity,
                order_price=order_price,
                now_epoch=now_epoch,
            )
        except PermissionError as exc:
            self.store.append_event(
                event_type="APPROVAL_TOKEN_REJECTED",
                actor="safety_gatekeeper",
                severity="ALERT",
                payload={"token_id": token.token_id, "symbol": symbol, "reason": str(exc)},
            )
            raise

        replay_detected = False
        with self._lock:
            with closing(self.store._connect()) as conn:
                try:
                    conn.execute(
                        "INSERT INTO used_approval_tokens (token_id, audit_id, used_at_utc) VALUES (?, ?, ?)",
                        (token.token_id, token.audit_id, datetime.now(UTC).isoformat()),
                    )
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.rollback()
                    replay_detected = True

        if replay_detected:
            self.store.append_event(
                event_type="APPROVAL_TOKEN_REPLAY_BLOCKED",
                actor="safety_gatekeeper",
                severity="ALERT",
                payload={"token_id": token.token_id, "symbol": symbol},
            )
            raise PermissionError(
                f"Gatekeeper approval token replay rejected: {token.token_id}"
            )

        self.store.append_event(
            event_type="APPROVAL_TOKEN_CONSUMED",
            actor="safety_gatekeeper",
            severity="INFO",
            payload={"token_id": token.token_id, "audit_id": token.audit_id, "symbol": symbol},
        )

    def mark_stop_loss_failed_pending_manual(
        self, symbol: str, reason: str, *, actor: str = "runtime_supervisor"
    ) -> str:
        """Mark symbol STOP_LOSS_PENDING_MANUAL after stop-loss failure: alert + block new BUY + NO auto-retry."""
        sym = symbol.strip().upper()
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, closing(self.store._connect()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO stop_loss_manual_holds (symbol, reason, created_at_utc)
                VALUES (?, ?, ?)
                """,
                (sym, reason.strip() or "STOP_LOSS_EXECUTION_FAILED", now_iso),
            )
            conn.commit()
        audit_id = self.store.append_event(
            event_type="STOP_LOSS_EXECUTION_FAILED",
            actor=actor,
            severity="ALERT",
            payload={
                "symbol": sym,
                "status": "STOP_LOSS_PENDING_MANUAL",
                "reason": reason,
                "auto_retry_disabled": True,
            },
        )
        self._emit_alert(
            event_type="STOP_LOSS_EXECUTION_FAILED",
            summary=f"Stop-loss failed for {sym}; set to STOP_LOSS_PENDING_MANUAL (no auto-retry, manual action required).",
            metadata={"symbol": sym, "status": "STOP_LOSS_PENDING_MANUAL", "audit_id": audit_id},
        )
        return audit_id

    def clear_stop_loss_pending_manual(
        self, symbol: str, confirmation: str, *, actor: str = "operator"
    ) -> str:
        if actor.startswith("ai"):
            raise ProtectedModuleViolationError("AI cannot clear STOP_LOSS_PENDING_MANUAL.")
        if confirmation != "CONFIRM_MANUAL_STOP_LOSS_RESOLVED":
            raise PermissionError("Must pass confirmation='CONFIRM_MANUAL_STOP_LOSS_RESOLVED'.")
        sym = symbol.strip().upper()
        with self._lock, closing(self.store._connect()) as conn:
            conn.execute("DELETE FROM stop_loss_manual_holds WHERE symbol = ?", (sym,))
            conn.commit()
        return self.store.append_event(
            event_type="STOP_LOSS_MANUAL_HOLD_CLEARED",
            actor=actor,
            severity="INFO",
            payload={"symbol": sym},
        )

    def list_stop_loss_pending_manual(self) -> dict[str, dict[str, str]]:
        with self._lock, closing(self.store._connect()) as conn:
            rows = conn.execute(
                "SELECT symbol, reason, created_at_utc FROM stop_loss_manual_holds ORDER BY symbol ASC"
            ).fetchall()
        return {
            str(r["symbol"]): {
                "status": "STOP_LOSS_PENDING_MANUAL",
                "reason": str(r["reason"]),
                "created_at_utc": str(r["created_at_utc"]),
            }
            for r in rows
        }

    def evaluate_stop_loss_proposal(
        self,
        *,
        symbol: str,
        market: Market,
        entry_price: Decimal,
        current_price: Decimal,
        stop_loss_pct: Decimal,
        lot_size: int,
        strategy_id: str,
        snapshot: AccountRiskSnapshot,
        account: PaperAccountIdentity,
        requested_reduce_qty: int | None = None,
        is_halted: bool = False,
        actor: str = "runtime_supervisor",
        now_epoch: float | None = None,
    ) -> dict[str, Any]:
        """Generate a reduce-only stop-loss proposal from server ledger qty and route strictly through SafetyGatekeeper."""
        from aqts_risk.position_sizing import evaluate_stop_loss_trigger

        if self._position_qty_provider is None:
            raise PermissionError(
                "SafetyGatekeeper requires server-side position_qty_provider from local_oms.db for stop-loss evaluation."
            )

        sym = symbol.strip().upper()
        server_held_qty = max(0, int(self._position_qty_provider(sym)))
        if server_held_qty <= 0:
            return {"triggered": False, "status": "NO_SERVER_POSITION_HELD"}

        if requested_reduce_qty is not None:
            if requested_reduce_qty <= 0 or requested_reduce_qty > server_held_qty:
                raise ValueError(
                    f"requested_reduce_qty={requested_reduce_qty} must be in (0, server_held_qty={server_held_qty}]"
                )
            sell_qty = int(requested_reduce_qty)
        else:
            sell_qty = server_held_qty

        stop_px = (entry_price * (Decimal("1") - stop_loss_pct)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        sl_eval = evaluate_stop_loss_trigger(
            stop_price=stop_px,
            bar_open=current_price,
            bar_low=current_price,
            is_halted=is_halted,
        )
        if not sl_eval.triggered:
            return {"triggered": False, "status": sl_eval.status}

        holds = self.list_stop_loss_pending_manual()
        if sym in holds:
            return {
                "triggered": True,
                "status": "STOP_LOSS_PENDING_MANUAL",
                "auto_retry_blocked": True,
                "evaluation": None,
            }

        # Refuse automatic stop-loss if local_oms.db disagrees with broker actual position (Task 7.1)
        with self._lock:
            has_pos_mismatch = sym in self._reconcile_mismatched_symbols
        if has_pos_mismatch:
            audit_id = self.mark_stop_loss_failed_pending_manual(
                sym,
                "LEDGER_BROKER_POSITION_MISMATCH: local_oms.db position disagrees with broker; stop-loss requires manual handling",
                actor=actor,
            )
            return {
                "triggered": True,
                "status": "STOP_LOSS_PENDING_MANUAL",
                "mismatch_blocked": True,
                "audit_id": audit_id,
                "evaluation": None,
            }

        if not sl_eval.executable or sl_eval.expected_exit_price is None:
            audit_id = self.mark_stop_loss_failed_pending_manual(
                sym, f"{sl_eval.status}: {sl_eval.limitation_note}", actor=actor
            )
            return {
                "triggered": True,
                "status": "STOP_LOSS_PENDING_MANUAL",
                "audit_id": audit_id,
                "evaluation": None,
            }

        # Fixed-tier quantized stop-loss idempotency key (default 100 bps = 1% granularity)
        # so real-time price micro-jitter does NOT create new keys to bypass idempotency,
        # while distinct same-day partial/multi-tier stop-loss events remain permitted.
        step_bps = max(10, int(self._policy.stop_loss_idempotency_tier_step_bps))
        raw_bps = (stop_loss_pct * Decimal("10000")).to_integral_value(rounding=ROUND_HALF_UP)
        tier_bps = int(((int(raw_bps) + step_bps // 2) // step_bps) * step_bps)
        coid = (
            f"SL:{strategy_id}:{sym}:{snapshot.as_of_date.isoformat()}:"
            f"held={server_held_qty}:qty={sell_qty}:tier={tier_bps}bps"
        )
        prop = OrderProposal(
            symbol=sym,
            market=market,
            action=ProposalAction.SELL,
            quantity=sell_qty,
            order_price=sl_eval.expected_exit_price,
            lot_size=lot_size,
            strategy_id=strategy_id,
            reason=f"STOP_LOSS_PROPOSAL:{sl_eval.status}(stop={sl_eval.stop_price})",
            actor=actor,
            client_order_id=coid,
        )
        sl_cap = _TrustedStopLossCapability(
            _STOP_LOSS_SENTINEL, verified_held_qty=server_held_qty, stop_price=sl_eval.stop_price
        )
        res = self.evaluate_proposal(
            prop, snapshot, account, now_epoch=now_epoch, _trusted_sl_cap=sl_cap
        )
        self.store.append_event(
            event_type="STOP_LOSS_PROPOSAL_RECORDED",
            actor=actor,
            severity="ALERT",
            payload={
                "symbol": sym,
                "decision": res.decision.value,
                "approved_quantity": res.approved_quantity,
                "server_held_qty": server_held_qty,
                "dry_run": res.dry_run,
                "dispatched_to_broker": False,
                "stop_price": str(sl_eval.stop_price),
                "expected_exit_price": str(sl_eval.expected_exit_price),
                "gap_slippage_occurred": sl_eval.gap_slippage_occurred,
                "audit_id": res.audit_id,
            },
        )
        return {
            "triggered": True,
            "status": sl_eval.status,
            "proposal": prop,
            "evaluation": res,
            "dispatched_to_broker": False,
        }

    def evaluate_proposal(
        self,
        proposal: OrderProposal,
        snapshot: AccountRiskSnapshot,
        account: PaperAccountIdentity,
        *,
        now_epoch: float | None = None,
        _trusted_sl_cap: _TrustedStopLossCapability | None = None,
    ) -> SafetyEvaluationResult:
        with self._lock:
            now_dt = datetime.now(UTC)
            now_iso = now_dt.isoformat()
            cur_epoch = now_epoch if now_epoch is not None else now_dt.timestamp()
            today_str = snapshot.as_of_date.isoformat()
            sym = proposal.symbol.strip().upper()
            clean_coid = (proposal.client_order_id or "").strip() or None
            reasons: list[str] = []

            def _record_idempotency_and_rate(audit_id: str) -> None:
                with closing(self.store._connect()) as conn:
                    if clean_coid:
                        conn.execute(
                            "INSERT OR IGNORE INTO idempotent_order_keys (client_order_id, first_audit_id, created_at_utc) VALUES (?, ?, ?)",
                            (clean_coid, audit_id, now_iso),
                        )
                    conn.execute(
                        "INSERT INTO order_rate_window (ts_epoch, audit_id) VALUES (?, ?)",
                        (cur_epoch, audit_id),
                    )
                    conn.execute("DELETE FROM order_rate_window WHERE ts_epoch < ?", (cur_epoch - 120.0,))
                    conn.commit()

            def _finish(
                decision: GateDecision,
                approved_qty: int,
                *,
                alert: bool = False,
                event_type: str = "RISK_EVALUATION",
                consume_idempotency_and_rate: bool = False,
            ) -> SafetyEvaluationResult:
                audit_id = self.store.append_event(
                    event_type=event_type,
                    actor=proposal.actor,
                    severity="ALERT" if alert else "INFO",
                    payload={
                        "symbol": sym,
                        "market": proposal.market.value,
                        "action": proposal.action.value,
                        "original_quantity": proposal.quantity,
                        "approved_quantity": approved_qty,
                        "order_price": str(proposal.order_price),
                        "decision": decision.value,
                        "reasons": reasons,
                        "dry_run": self._policy.dry_run,
                        "strategy_id": proposal.strategy_id,
                        "client_order_id": clean_coid,
                    },
                )
                if consume_idempotency_and_rate:
                    _record_idempotency_and_rate(audit_id)
                if alert:
                    self._emit_alert(
                        event_type=event_type,
                        summary=f"Safety gate {decision.value}: {', '.join(reasons) or event_type}",
                        metadata={
                            "symbol": sym,
                            "decision": decision.value,
                            "strategy_id": proposal.strategy_id,
                            "audit_id": audit_id,
                        },
                    )
                return SafetyEvaluationResult(
                    audit_id=audit_id,
                    decision=decision,
                    approved_quantity=approved_qty,
                    original_quantity=proposal.quantity,
                    reasons=tuple(reasons),
                    alert_triggered=alert,
                    dry_run=self._policy.dry_run,
                    dispatched_to_broker=False,  # Execution only in Stage 6 when dry_run=False
                    evaluated_at_utc=now_iso,
                )

            # A. Hard Paper-Only Verification
            if self._env_trading_mode.strip().lower() != TRADING_MODE_REQUIRED:
                reasons.append(f"NON_PAPER_ENV_TRADING_MODE:{self._env_trading_mode}")
                return _finish(
                    GateDecision.FREEZE, 0, alert=True, event_type="NON_PAPER_ACCOUNT_BLOCKED"
                )
            if (
                account.trading_mode.strip().lower() != TRADING_MODE_REQUIRED
                or not account.paper_sandbox_verified
                or not account.account_channel.startswith("lb_papertrading")
            ):
                reasons.append(
                    f"NON_PAPER_ACCOUNT_REJECTED:channel={account.account_channel},verified={account.paper_sandbox_verified}"
                )
                return _finish(
                    GateDecision.FREEZE, 0, alert=True, event_type="NON_PAPER_ACCOUNT_BLOCKED"
                )

            # Validate private stop-loss capability token (cannot be forged by external callers)
            if _trusted_sl_cap is not None and (
                not isinstance(_trusted_sl_cap, _TrustedStopLossCapability)
                or getattr(_trusted_sl_cap, "_token", None) is not _STOP_LOSS_SENTINEL
            ):
                reasons.append("FORGED_STOP_LOSS_CAPABILITY")
                return _finish(
                    GateDecision.REJECT, 0, alert=True, event_type="FORGED_STOP_LOSS_BLOCKED"
                )

            # Server-authoritative held quantity from independent ledger (local_oms.db); never trust caller snapshot
            effective_symbol_qty = (
                max(0, int(self._position_qty_provider(sym)))
                if self._position_qty_provider is not None
                else 0
            )
            if snapshot.current_symbol_qty != 0 and snapshot.current_symbol_qty != effective_symbol_qty:
                reasons.append(
                    f"CALLER_POSITION_QTY_IGNORED:caller={snapshot.current_symbol_qty},ledger={effective_symbol_qty}"
                )

            # Identify strictly reduce-only stop-loss sell proposals (requires trusted capability + server ledger position)
            is_strict_reduce_only_sl = bool(
                _trusted_sl_cap is not None
                and self._position_qty_provider is not None
                and proposal.action == ProposalAction.SELL
                and 0 < proposal.quantity <= effective_symbol_qty
            )

            # Manual stop-loss hold check (STOP_LOSS_PENDING_MANUAL): block new BUY AND block auto-retry stop-loss
            with closing(self.store._connect()) as conn:
                sl_hold = conn.execute(
                    "SELECT reason FROM stop_loss_manual_holds WHERE symbol = ?", (sym,)
                ).fetchone()
            if sl_hold is not None:
                if proposal.action == ProposalAction.BUY:
                    reasons.append(f"STOP_LOSS_PENDING_MANUAL_BUY_BLOCKED:{sym}")
                    return _finish(GateDecision.REJECT, 0, alert=True, event_type="STOP_LOSS_MANUAL_HOLD_BLOCKED")
                if _trusted_sl_cap is not None:
                    reasons.append(f"STOP_LOSS_PENDING_MANUAL_NO_AUTO_RETRY:{sym}")
                    return _finish(GateDecision.REJECT, 0, alert=False, event_type="STOP_LOSS_AUTO_RETRY_BLOCKED")

            # E. Persistent KillSwitch (strictly reduce-only stop-loss may pass if configured)
            if self._kill_switch_active:
                if is_strict_reduce_only_sl and self._policy.allow_reduce_only_stop_loss_during_kill_switch:
                    reasons.append("REDUCE_ONLY_STOP_LOSS_PERMITTED_DURING_KILL_SWITCH")
                else:
                    reasons.append(f"KILL_SWITCH_ACTIVE:{self._kill_switch_reason}")
                    return _finish(GateDecision.FREEZE, 0)

            # C5. Daily loss circuit breaker (server-authoritative MTM overrides untrusted caller 0%)
            server_loss_pct = self.get_server_daily_loss_pct(snapshot.as_of_date)
            effective_daily_loss_pct = max(server_loss_pct, snapshot.current_daily_loss_pct)
            if self._daily_halt_date == today_str:
                if is_strict_reduce_only_sl and self._policy.allow_reduce_only_stop_loss_during_kill_switch:
                    reasons.append("REDUCE_ONLY_STOP_LOSS_PERMITTED_DURING_DAILY_HALT")
                else:
                    reasons.append(f"DAILY_LOSS_HALT_ACTIVE:{self._daily_halt_reason}")
                    return _finish(GateDecision.FREEZE, 0)
            if effective_daily_loss_pct >= self._policy.max_daily_loss_pct:
                self._daily_halt_date = today_str
                self._daily_halt_reason = (
                    f"daily_loss_{effective_daily_loss_pct}_exceeded_{self._policy.max_daily_loss_pct}"
                    f"(server_mtm={server_loss_pct})"
                )
                self._persist_state()
                if is_strict_reduce_only_sl and self._policy.allow_reduce_only_stop_loss_during_kill_switch:
                    reasons.append("REDUCE_ONLY_STOP_LOSS_PERMITTED_DURING_DAILY_HALT")
                else:
                    reasons.append(f"DAILY_LOSS_CIRCUIT_BREAKER:{self._daily_halt_reason}")
                    return _finish(
                        GateDecision.FREEZE, 0, alert=True, event_type="DAILY_LOSS_CIRCUIT_BREAKER"
                    )

            # Task 6A. Quote feed stall auto-pause
            if (
                self._last_quote_heartbeat_epoch is not None
                and (cur_epoch - self._last_quote_heartbeat_epoch) > self._policy.quote_feed_stall_seconds
            ):
                gap_s = round(cur_epoch - self._last_quote_heartbeat_epoch, 1)
                reasons.append(
                    f"QUOTE_FEED_STALLED:{gap_s}s>{self._policy.quote_feed_stall_seconds}s"
                )
                return _finish(GateDecision.FREEZE, 0, alert=True, event_type="QUOTE_FEED_STALLED")

            # Task 6B. Stale quote & abnormal price jump checks
            if proposal.quote_timestamp_utc is not None:
                q_age = cur_epoch - proposal.quote_timestamp_utc.timestamp()
                if q_age > self._policy.max_quote_age_seconds:
                    reasons.append(
                        f"STALE_QUOTE_DATA:{round(q_age, 1)}s>{self._policy.max_quote_age_seconds}s"
                    )
                    return _finish(GateDecision.REJECT, 0, alert=True, event_type="STALE_QUOTE_DATA")
            if proposal.reference_price is not None and proposal.reference_price > Decimal("0"):
                dev = abs(proposal.order_price - proposal.reference_price) / proposal.reference_price
                if dev > self._policy.max_price_deviation_pct:
                    reasons.append(
                        f"ABNORMAL_PRICE_JUMP:{dev:.4f}>{self._policy.max_price_deviation_pct}"
                    )
                    return _finish(GateDecision.REJECT, 0, alert=True, event_type="ABNORMAL_PRICE_JUMP")

            # HOLD requires no execution
            if proposal.action == ProposalAction.HOLD:
                reasons.append("HOLD_NO_ORDER")
                return _finish(GateDecision.DRY_RUN_RECORDED if self._policy.dry_run else GateDecision.APPROVE, 0)

            # Task 2A. Persistent order idempotency check (if client_order_id missing/blank,
            # deterministically generate & record AUTO:<hash> so duplicate unnamed orders are blocked!)
            if not clean_coid:
                auto_sig = (
                    f"{proposal.strategy_id}|{sym}|{proposal.action.value}|"
                    f"{proposal.quantity}|{proposal.order_price}|{today_str}"
                )
                clean_coid = f"AUTO:{hashlib.sha256(auto_sig.encode('utf-8')).hexdigest()[:16]}"
            with closing(self.store._connect()) as conn:
                dup = conn.execute(
                    "SELECT first_audit_id FROM idempotent_order_keys WHERE client_order_id = ?",
                    (clean_coid,),
                ).fetchone()
            if dup is not None:
                reasons.append(f"DUPLICATE_CLIENT_ORDER_ID:{clean_coid}(first={dup['first_audit_id']})")
                return _finish(
                    GateDecision.REJECT,
                    0,
                    alert=False,
                    event_type="DUPLICATE_ORDER_BLOCKED",
                )

            # Task 2B. Per-minute sliding window rate limit (exempt strictly reduce-only stop-loss so urgent exits are never starved)
            with closing(self.store._connect()) as conn:
                row_cnt = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM order_rate_window WHERE ts_epoch >= ?",
                    (cur_epoch - 60.0,),
                ).fetchone()
                recent_1m = int(row_cnt["cnt"]) if row_cnt else 0
            if recent_1m >= self._policy.max_orders_per_minute and not is_strict_reduce_only_sl:
                reasons.append(
                    f"ORDER_RATE_LIMIT_EXCEEDED:{recent_1m}/{self._policy.max_orders_per_minute}_per_min"
                )
                return _finish(
                    GateDecision.REJECT,
                    0,
                    alert=True,
                    event_type="ORDER_RATE_LIMIT_EXCEEDED",
                )

            # Basic validity
            if proposal.quantity <= 0 or proposal.order_price <= Decimal("0") or proposal.lot_size <= 0:
                reasons.append("INVALID_ORDER_PARAMETERS")
                return _finish(GateDecision.REJECT, 0)

            # C6. Allowed symbol whitelist
            if self._policy.allowed_symbols and sym not in self._policy.allowed_symbols:
                reasons.append(f"SYMBOL_NOT_IN_WHITELIST:{sym}")
                return _finish(GateDecision.REJECT, 0)

            # D. Short-selling switch & cap
            if proposal.action == ProposalAction.SHORT:
                if not self._policy.allow_short:
                    reasons.append("SHORT_SELLING_DISABLED")
                    return _finish(GateDecision.REJECT, 0)

            # C4. Daily order count limit
            if snapshot.daily_orders_used >= self._policy.max_daily_orders:
                reasons.append(
                    f"MAX_DAILY_ORDERS_REACHED:{snapshot.daily_orders_used}/{self._policy.max_daily_orders}"
                )
                return _finish(GateDecision.REJECT, 0)

            qty = proposal.quantity
            lot = proposal.lot_size
            # Round down to board lot
            qty = (qty // lot) * lot
            if qty <= 0:
                reasons.append(f"QUANTITY_BELOW_1_LOT:{lot}")
                return _finish(GateDecision.REJECT, 0)

            reduced = qty < proposal.quantity
            order_val = (Decimal(qty) * proposal.order_price).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )

            # C3. Single-order max notional -> AUTO-REDUCE (not silently ignore)
            if order_val > self._policy.max_single_order_notional:
                max_shares = int(
                    (self._policy.max_single_order_notional / proposal.order_price).to_integral_value(
                        rounding=ROUND_DOWN
                    )
                )
                reduced_qty = (max_shares // lot) * lot
                if reduced_qty <= 0:
                    reasons.append(
                        f"SINGLE_ORDER_CAP_BELOW_1_LOT:cap={self._policy.max_single_order_notional},lot={lot}"
                    )
                    return _finish(GateDecision.REJECT, 0)
                reasons.append(
                    f"REDUCED_BY_SINGLE_ORDER_NOTIONAL_CAP:{qty}->{reduced_qty}(cap={self._policy.max_single_order_notional})"
                )
                qty = reduced_qty
                reduced = True
                order_val = (Decimal(qty) * proposal.order_price).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

            if snapshot.account_nav <= Decimal("0"):
                reasons.append("INVALID_ACCOUNT_NAV")
                return _finish(GateDecision.REJECT, 0)

            # C1, C2, C7 for BUY
            if proposal.action == ProposalAction.BUY:
                # No leverage: cash check
                if order_val > snapshot.available_cash:
                    reasons.append(
                        f"INSUFFICIENT_CASH_NO_LEVERAGE:need={order_val},cash={snapshot.available_cash}"
                    )
                    return _finish(GateDecision.REJECT, 0)
                # Single-symbol weight cap
                new_sym_weight = (snapshot.current_symbol_mv + order_val) / snapshot.account_nav
                if new_sym_weight > self._policy.max_single_symbol_weight:
                    reasons.append(
                        f"SINGLE_SYMBOL_POSITION_CAP:{new_sym_weight:.4f}>{self._policy.max_single_symbol_weight}"
                    )
                    return _finish(GateDecision.REJECT, 0)
                # Total exposure cap
                new_total_weight = (
                    snapshot.current_total_long_mv + order_val
                ) / snapshot.account_nav
                if new_total_weight > self._policy.max_total_exposure_weight:
                    reasons.append(
                        f"TOTAL_EXPOSURE_CAP:{new_total_weight:.4f}>{self._policy.max_total_exposure_weight}"
                    )
                    return _finish(GateDecision.REJECT, 0)

            elif proposal.action == ProposalAction.SELL:
                if qty > effective_symbol_qty:
                    reasons.append(
                        f"INSUFFICIENT_LONG_POSITION:sell={qty},held={effective_symbol_qty}"
                    )
                    return _finish(GateDecision.REJECT, 0)

            elif proposal.action == ProposalAction.SHORT:
                new_short_weight = (
                    snapshot.current_total_short_mv + order_val
                ) / snapshot.account_nav
                if new_short_weight > self._policy.max_short_exposure_weight:
                    reasons.append(
                        f"SHORT_EXPOSURE_CAP:{new_short_weight:.4f}>{self._policy.max_short_exposure_weight}"
                    )
                    return _finish(GateDecision.REJECT, 0)

            elif proposal.action == ProposalAction.COVER:
                if qty > snapshot.current_symbol_short_qty:
                    reasons.append(
                        f"INSUFFICIENT_SHORT_POSITION:cover={qty},short_held={snapshot.current_symbol_short_qty}"
                    )
                    return _finish(GateDecision.REJECT, 0)

            # F. Default dry-run enforcement
            if self._policy.dry_run:
                reasons.append("DRY_RUN_MODE_NO_ORDER_SENT")
                return _finish(
                    GateDecision.REDUCE if reduced else GateDecision.DRY_RUN_RECORDED,
                    qty,
                    consume_idempotency_and_rate=True,
                )

            return _finish(
                GateDecision.REDUCE if reduced else GateDecision.APPROVE,
                qty,
                consume_idempotency_and_rate=True,
            )


def _cli_main(argv: list[str] | None = None) -> int:
    """Audited emergency maintenance CLI for SafetyGatekeeper."""
    parser = argparse.ArgumentParser(
        description="AQTS SafetyGatekeeper emergency maintenance CLI"
    )
    parser.add_argument(
        "--clear-operator-lockout",
        action="store_true",
        required=True,
        help="Reset Scheme C operator password lockout and append ALERT audit log.",
    )
    parser.add_argument(
        "--state-dir",
        default="/var/lib/aqts",
        help="AQTS runtime state directory containing safety_audit_v4.db.",
    )
    parser.add_argument(
        "--reason",
        required=True,
        help="Mandatory audit reason for clearing lockout.",
    )
    parser.add_argument(
        "--actor",
        default="cli_operator",
        help="Operator identifier recorded in immutable_audit_log.",
    )
    args = parser.parse_args(argv)

    from aqts_core.alert_config_store import EncryptedAlertConfigStore

    state_path = Path(args.state_dir)
    gk = SafetyGatekeeper(state_path / "safety_audit_v4.db", env_trading_mode="paper")
    store = EncryptedAlertConfigStore(state_dir=state_path, audit_store=gk.store)
    gk.set_alert_dispatcher(store.build_dispatcher())
    audit_id = gk.clear_operator_auth_lockout(reason=args.reason, actor=args.actor)
    chain_ok, total = gk.store.verify_chain()
    print(
        json.dumps(
            {
                "ok": True,
                "event_type": "OPERATOR_AUTH_LOCKOUT_RESET_MANUAL",
                "audit_id": audit_id,
                "chain_valid": chain_ok,
                "total_events": total,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
