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

import hashlib
import json
import os
import sqlite3
import threading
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
    masked_account_id: str = "lb_papertrading_****0000"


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
    max_daily_loss_pct: Decimal = Decimal("0.03")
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
        if not (Decimal("0") < self.max_daily_loss_pct <= Decimal("0.25")):
            raise ValueError("max_daily_loss_pct must be in (0, 0.25].")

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
            "max_daily_loss_pct": str(self.max_daily_loss_pct),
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
            max_daily_loss_pct=Decimal(str(data.get("max_daily_loss_pct", "0.03"))),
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
    ) -> None:
        self.store = ImmutableAuditStore(db_path)
        self._lock = threading.RLock()
        self._env_trading_mode = (
            env_trading_mode
            if env_trading_mode is not None
            else os.environ.get("TRADING_MODE", TRADING_MODE_REQUIRED)
        )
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
        return {
            "env_trading_mode": self._env_trading_mode,
            "paper_mode_locked": self._env_trading_mode.strip().lower() == TRADING_MODE_REQUIRED,
            "dry_run": self._policy.dry_run,
            "kill_switch_active": self._kill_switch_active,
            "kill_switch_reason": self._kill_switch_reason,
            "daily_halted": self._daily_halt_date == today,
            "daily_halt_reason": self._daily_halt_reason if self._daily_halt_date == today else "",
            "policy": self._policy.to_dict(),
            "audit_chain_valid": chain_ok,
            "audit_events_count": total_events,
            "recent_alerts": self.store.list_events(limit=10, severity="ALERT"),
        }

    def trigger_kill_switch(self, reason: str, *, actor: str = "operator") -> str:
        with self._lock:
            self._kill_switch_active = True
            self._kill_switch_reason = reason.strip() or "MANUAL_KILL_SWITCH"
            self._persist_state()
            return self.store.append_event(
                event_type="KILL_SWITCH_TRIGGERED",
                actor=actor,
                severity="ALERT",
                payload={"reason": self._kill_switch_reason},
            )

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

    def evaluate_proposal(
        self,
        proposal: OrderProposal,
        snapshot: AccountRiskSnapshot,
        account: PaperAccountIdentity,
    ) -> SafetyEvaluationResult:
        with self._lock:
            now_iso = datetime.now(UTC).isoformat()
            today_str = snapshot.as_of_date.isoformat()
            sym = proposal.symbol.strip().upper()
            reasons: list[str] = []

            def _finish(
                decision: GateDecision,
                approved_qty: int,
                *,
                alert: bool = False,
                event_type: str = "RISK_EVALUATION",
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

            # E. Persistent KillSwitch
            if self._kill_switch_active:
                reasons.append(f"KILL_SWITCH_ACTIVE:{self._kill_switch_reason}")
                return _finish(GateDecision.FREEZE, 0)

            # C5. Daily loss circuit breaker (halts trading for the rest of the day + ALERT)
            if self._daily_halt_date == today_str:
                reasons.append(f"DAILY_LOSS_HALT_ACTIVE:{self._daily_halt_reason}")
                return _finish(GateDecision.FREEZE, 0)
            if snapshot.current_daily_loss_pct >= self._policy.max_daily_loss_pct:
                self._daily_halt_date = today_str
                self._daily_halt_reason = (
                    f"daily_loss_{snapshot.current_daily_loss_pct}_exceeded_{self._policy.max_daily_loss_pct}"
                )
                self._persist_state()
                reasons.append(f"DAILY_LOSS_CIRCUIT_BREAKER:{self._daily_halt_reason}")
                return _finish(
                    GateDecision.FREEZE, 0, alert=True, event_type="DAILY_LOSS_CIRCUIT_BREAKER"
                )

            # HOLD requires no execution
            if proposal.action == ProposalAction.HOLD:
                reasons.append("HOLD_NO_ORDER")
                return _finish(GateDecision.DRY_RUN_RECORDED if self._policy.dry_run else GateDecision.APPROVE, 0)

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
                if qty > snapshot.current_symbol_qty:
                    reasons.append(
                        f"INSUFFICIENT_LONG_POSITION:sell={qty},held={snapshot.current_symbol_qty}"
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
                )

            return _finish(GateDecision.REDUCE if reduced else GateDecision.APPROVE, qty)
