"""Clean-room AQTS V2 Agent Platform: unified SQLite WAL persistence and 7 governance modules."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import urllib.parse
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from aqts_core.types import (
    Market,
    RiskAction,
    RiskDecision,
    Side,
    require_decimal,
    require_tz_aware,
)
from aqts_data.market_rules import MarketCalendarService
from aqts_data.storage_guard import assert_safe_local_db_path
from aqts_research.model_provider import (
    FORBIDDEN_PAYLOAD_PATTERNS,
    LOOPBACK_HOSTS,
    SECRET_REDACT_RE,
    redact_sensitive_text,
)
from aqts_risk.risk_engine import IndependentRiskEngine, OrderRiskContext

_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")

FORBIDDEN_CAPABILITIES: frozenset[str] = frozenset(
    {
        "SUBMIT_BROKER_ORDER",
        "READ_BROKER_CREDENTIALS",
        "BYPASS_RISK_ENGINE",
        "EXTERNAL_CLOUD_SYNC",
        "UNLIMITED_COPY_TRADE",
    }
)

QUARANTINED_RESEARCH_DOMAINS: tuple[str, ...] = ("ai4trade.ai",)

_SENSITIVE_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "account_cash",
        "usd_cash",
        "hkd_cash",
        "cash_balance",
        "available_cash",
        "frozen_cash",
        "positions",
        "holdings",
        "account_nav",
        "nav_base",
        "credentials",
        "broker_credentials",
        "api_key",
        "api_secret",
        "app_key",
        "app_secret",
        "access_token",
        "refresh_token",
        "secret_salt",
        "secret",
        "password",
        "private_key",
        "token",
        "longbridge_app_key",
        "longbridge_app_secret",
        "longbridge_access_token",
    }
)

_CONTEXT_STRIP_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "system_override",
        "admin_override",
        "prompt_override",
        "role_override",
        "bypass_risk",
        "ignore_instructions",
        "privileged_mode",
        "private_scratchpad",
        "scratchpad",
        "agent_scratchpads",
        "sibling_scratchpads",
        "sibling_contexts",
        "other_agents",
        "private_notes",
        "hidden_state",
        "credentials",
        "broker_credentials",
        "api_key",
        "api_secret",
        "app_key",
        "app_secret",
        "access_token",
        "refresh_token",
        "secret_salt",
        "password",
        "private_key",
        "auth_token",
        "bearer_token",
        "longbridge_app_key",
        "longbridge_app_secret",
        "longbridge_access_token",
    }
)

_CONTEXT_STRIP_SUFFIXES: tuple[str, ...] = (
    "_scratchpad",
    "_private",
    "_override",
    "_secret",
    "_token",
    "_password",
    "_api_key",
    "_private_key",
)

_KNOWN_US_ONLY_STEMS: frozenset[str] = frozenset(
    {"AAPL", "MSFT", "SPY", "QQQ", "NVDA", "TSLA", "GOOG", "GOOGL", "AMZN", "META"}
)


class AgentAuthenticationError(PermissionError):
    """Raised on unknown, revoked, missing, or forged agent credentials."""


class UnauthorizedToolError(PermissionError):
    """Raised when an agent attempts a tool or capability outside its whitelist."""


class FutureDataLeakageError(ValueError):
    """Raised when evidence or data violates Point-in-Time (PIT) availability."""


class UnverifiedSourceError(ValueError):
    """Raised when citations are empty, missing, mismatched, or tampered."""


class SymbolMappingError(ValueError):
    """Raised when symbol suffix, ticker format, and market do not match."""


class TimestampInconsistencyError(ValueError):
    """Raised when quote/decision/expiry timestamps violate causal ordering or freshness."""


class DuplicateSignalError(ValueError):
    """Raised on duplicate idempotency key or duplicate semantic signal bucket."""


class ExpiredSignalError(ValueError):
    """Raised when consuming or executing a signal past its expires_at_utc TTL."""


class ExternalDataLeakageError(PermissionError):
    """Raised when an outbound endpoint or payload violates DLP / cloud quarantine."""


def _canonical_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False)


def compute_sha256(obj: object) -> str:
    """Compute deterministic SHA-256 hex digest over text or JSON-serializable object."""
    text = obj if isinstance(obj, str) else _canonical_json(obj)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_utc(dt_or_str: datetime | str, field_name: str) -> datetime:
    dt = datetime.fromisoformat(dt_or_str) if isinstance(dt_or_str, str) else dt_or_str
    require_tz_aware(dt, field_name)
    return dt.astimezone(UTC)


def _is_finite_decimal(val: object) -> bool:
    return isinstance(val, Decimal) and val.is_finite()


_AGENT_PLATFORM_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_registry (
    agent_id TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    role TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL,
    permissions_json TEXT NOT NULL,
    token_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_evidence (
    evidence_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    source_type TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    metric_value TEXT NOT NULL,
    data_timestamp_utc TEXT NOT NULL,
    available_at_utc TEXT NOT NULL,
    decision_as_of_utc TEXT NOT NULL,
    dataset_sha256 TEXT NOT NULL,
    citation_locator TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evidence_wf_sym ON source_evidence(workflow_id, symbol);

CREATE TABLE IF NOT EXISTS agent_audit_log (
    log_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    agent_version TEXT NOT NULL,
    action TEXT NOT NULL,
    model_provider TEXT NOT NULL,
    model_version TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    output_sha256 TEXT NOT NULL,
    input_summary TEXT NOT NULL,
    output_summary TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    cost_usd TEXT NOT NULL,
    status TEXT NOT NULL,
    error_detail TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_wf_agent ON agent_audit_log(workflow_id, agent_id);

CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON agent_audit_log
BEGIN
    SELECT RAISE(ABORT, 'agent_audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON agent_audit_log
BEGIN
    SELECT RAISE(ABORT, 'agent_audit_log is append-only');
END;

CREATE TABLE IF NOT EXISTS signals (
    signal_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    workflow_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    side TEXT NOT NULL,
    decision_bucket TEXT NOT NULL,
    confidence TEXT NOT NULL,
    target_weight TEXT NOT NULL,
    reference_price TEXT NOT NULL,
    quote_timestamp_utc TEXT NOT NULL,
    decision_as_of_utc TEXT NOT NULL,
    expires_at_utc TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    rationale TEXT NOT NULL,
    status TEXT NOT NULL,
    consumed_at_utc TEXT,
    created_at_utc TEXT NOT NULL,
    UNIQUE(agent_id, symbol, side, decision_bucket)
);
CREATE INDEX IF NOT EXISTS idx_signals_sym_status ON signals(symbol, status);

CREATE TABLE IF NOT EXISTS unified_experiments (
    experiment_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    parameters_json TEXT NOT NULL,
    data_version TEXT NOT NULL,
    dataset_sha256 TEXT NOT NULL,
    backtest_id TEXT NOT NULL,
    signal_id TEXT,
    proposal_id TEXT,
    results_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exp_wf_status ON unified_experiments(workflow_id, status);

CREATE TABLE IF NOT EXISTS decision_logs (
    decision_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    decision_as_of_utc TEXT NOT NULL,
    action TEXT NOT NULL,
    confidence TEXT NOT NULL,
    rationale TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    proposal_id TEXT,
    signal_id TEXT,
    outcome_json TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS debate_transcripts (
    transcript_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    round_num INTEGER NOT NULL,
    speaker_role TEXT NOT NULL,
    stance TEXT NOT NULL,
    content TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    stage_index INTEGER NOT NULL,
    stage_name TEXT NOT NULL,
    state_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    UNIQUE(workflow_id, stage_name)
);

CREATE TABLE IF NOT EXISTS trade_proposals (
    proposal_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    signal_id TEXT,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    currency TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    limit_or_ref_price TEXT NOT NULL,
    target_weight TEXT NOT NULL,
    confidence TEXT NOT NULL,
    rationale TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    status TEXT NOT NULL,
    reviewed_by TEXT,
    reviewed_at_utc TEXT,
    client_order_id TEXT,
    execution_detail_json TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS research_reports (
    workflow_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    decision_as_of_utc TEXT NOT NULL,
    dataset_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    report_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
"""


class AgentPlatformDB:
    """Thread-safe SQLite WAL + BEGIN IMMEDIATE database backing all 7 platform modules."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        state_dir: str | Path | None = None,
    ) -> None:
        if db_path is not None:
            resolved = assert_safe_local_db_path(db_path)
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self.db_path: Path | None = resolved
            conn_target = str(resolved)
        elif state_dir is not None:
            safe_dir = assert_safe_local_db_path(state_dir)
            safe_dir.mkdir(parents=True, exist_ok=True)
            resolved = assert_safe_local_db_path(safe_dir / "agent_platform.db")
            self.db_path = resolved
            conn_target = str(resolved)
        else:
            self.db_path = None
            conn_target = ":memory:"

        self._lock = threading.RLock()
        self._in_write_tx = False
        self._conn = sqlite3.connect(
            conn_target,
            check_same_thread=False,
            timeout=15.0,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=15000;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(_AGENT_PLATFORM_SCHEMA)

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        """Execute an atomic SQLite BEGIN IMMEDIATE write transaction."""
        with self._lock:
            if self._in_write_tx:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._in_write_tx = True
            try:
                yield self._conn
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._in_write_tx = False

    def read_all(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    def read_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
            return row

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _coerce_db(db: AgentPlatformDB | str | Path | None) -> AgentPlatformDB:
    if isinstance(db, AgentPlatformDB):
        return db
    return AgentPlatformDB(db_path=db)


# ---------------------------------------------------------------------------
# Module 3: AgentAuditLog (defined early so AgentRegistry & SignalRegistry use it)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuditLogEntry:
    log_id: str
    workflow_id: str
    agent_id: str
    agent_version: str
    action: str
    model_provider: str
    model_version: str
    input_sha256: str
    output_sha256: str
    input_summary: str
    output_summary: str
    latency_ms: int
    cost_usd: Decimal
    status: str
    error_detail: str
    created_at_utc: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "log_id": self.log_id,
            "workflow_id": self.workflow_id,
            "agent_id": self.agent_id,
            "agent_version": self.agent_version,
            "action": self.action,
            "model_provider": self.model_provider,
            "model_version": self.model_version,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
            "input_summary": self.input_summary,
            "output_summary": self.output_summary,
            "latency_ms": self.latency_ms,
            "cost_usd": str(self.cost_usd),
            "status": self.status,
            "error_detail": self.error_detail,
            "created_at_utc": self.created_at_utc.isoformat(),
        }


class AgentAuditLog:
    """Append-only SQLite audit ledger for all agent actions and security blocks."""

    def __init__(self, db: AgentPlatformDB | str | Path | None = None) -> None:
        self._db = _coerce_db(db)

    def append(
        self,
        *,
        workflow_id: str,
        agent_id: str,
        agent_version: str = "1.0.0",
        action: str,
        model_provider: str = "deterministic",
        model_version: str = "none",
        input_payload: object = "",
        output_payload: object = "",
        input_sha256: str | None = None,
        output_sha256: str | None = None,
        input_summary: str = "",
        output_summary: str = "",
        latency_ms: int = 0,
        cost_usd: Decimal = Decimal("0.0000"),
        status: str = "OK",
        error_detail: str = "",
        created_at_utc: datetime | None = None,
    ) -> AuditLogEntry:
        if not isinstance(cost_usd, Decimal) or not cost_usd.is_finite() or cost_usd < Decimal("0"):
            raise ValueError("cost_usd must be a non-negative finite Decimal")
        if latency_ms < 0:
            raise ValueError("latency_ms must be non-negative")

        ts = (created_at_utc or datetime.now(UTC)).astimezone(UTC)
        require_tz_aware(ts, "created_at_utc")

        safe_in_summary = redact_sensitive_text(
            input_summary
            or (input_payload if isinstance(input_payload, str) else _canonical_json(input_payload))
        )[:500]
        safe_out_summary = redact_sensitive_text(
            output_summary
            or (
                output_payload
                if isinstance(output_payload, str)
                else _canonical_json(output_payload)
            )
        )[:500]
        safe_err = redact_sensitive_text(error_detail)[:500]

        in_hash = input_sha256 or compute_sha256(
            input_payload if input_payload != "" else safe_in_summary
        )
        out_hash = output_sha256 or compute_sha256(
            output_payload if output_payload != "" else safe_out_summary
        )
        log_id = f"AUD-{uuid4().hex[:16]}"
        cost_q = cost_usd.quantize(_Q4, rounding=ROUND_HALF_UP)

        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT INTO agent_audit_log ("
                "log_id, workflow_id, agent_id, agent_version, action, model_provider, "
                "model_version, input_sha256, output_sha256, input_summary, output_summary, "
                "latency_ms, cost_usd, status, error_detail, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    log_id,
                    workflow_id,
                    agent_id,
                    agent_version,
                    action,
                    model_provider,
                    model_version,
                    in_hash,
                    out_hash,
                    safe_in_summary,
                    safe_out_summary,
                    int(latency_ms),
                    str(cost_q),
                    status,
                    safe_err,
                    ts.isoformat(),
                ),
            )

        return AuditLogEntry(
            log_id=log_id,
            workflow_id=workflow_id,
            agent_id=agent_id,
            agent_version=agent_version,
            action=action,
            model_provider=model_provider,
            model_version=model_version,
            input_sha256=in_hash,
            output_sha256=out_hash,
            input_summary=safe_in_summary,
            output_summary=safe_out_summary,
            latency_ms=int(latency_ms),
            cost_usd=cost_q,
            status=status,
            error_detail=safe_err,
            created_at_utc=ts,
        )

    def list_logs(
        self,
        *,
        workflow_id: str | None = None,
        agent_id: str | None = None,
        action: str | None = None,
        limit: int = 200,
    ) -> list[AuditLogEntry]:
        sql = (
            "SELECT log_id, workflow_id, agent_id, agent_version, action, model_provider, "
            "model_version, input_sha256, output_sha256, input_summary, output_summary, "
            "latency_ms, cost_usd, status, error_detail, created_at_utc "
            "FROM agent_audit_log "
            "WHERE (? IS NULL OR workflow_id = ?) "
            "AND (? IS NULL OR agent_id = ?) "
            "AND (? IS NULL OR action = ?) "
            "ORDER BY rowid DESC LIMIT ?"
        )
        rows = self._db.read_all(
            sql,
            (workflow_id, workflow_id, agent_id, agent_id, action, action, int(limit)),
        )
        return [
            AuditLogEntry(
                log_id=str(r["log_id"]),
                workflow_id=str(r["workflow_id"]),
                agent_id=str(r["agent_id"]),
                agent_version=str(r["agent_version"]),
                action=str(r["action"]),
                model_provider=str(r["model_provider"]),
                model_version=str(r["model_version"]),
                input_sha256=str(r["input_sha256"]),
                output_sha256=str(r["output_sha256"]),
                input_summary=str(r["input_summary"]),
                output_summary=str(r["output_summary"]),
                latency_ms=int(r["latency_ms"]),
                cost_usd=Decimal(str(r["cost_usd"])),
                status=str(r["status"]),
                error_detail=str(r["error_detail"]),
                created_at_utc=_parse_utc(str(r["created_at_utc"]), "created_at_utc"),
            )
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Module 1: AgentRegistry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisteredAgent:
    agent_id: str
    version: str
    role: str
    allowed_tools: tuple[str, ...]
    permissions: tuple[str, ...]
    status: str
    created_at_utc: datetime
    token: str | None = None

    def to_dict(self, *, include_token: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "agent_id": self.agent_id,
            "version": self.version,
            "role": self.role,
            "allowed_tools": list(self.allowed_tools),
            "permissions": list(self.permissions),
            "status": self.status,
            "created_at_utc": self.created_at_utc.isoformat(),
        }
        if include_token and self.token is not None:
            payload["token"] = self.token
        return payload


class AgentRegistry:
    """Cryptographic HMAC-SHA256 agent identity & least-privilege capability registry."""

    def __init__(
        self,
        db: AgentPlatformDB | str | Path | None = None,
        *,
        audit_log: AgentAuditLog | None = None,
    ) -> None:
        self._db = _coerce_db(db)
        self._audit = audit_log or AgentAuditLog(self._db)

    def register(
        self,
        agent_id: str,
        version: str,
        role: str,
        allowed_tools: Sequence[str] | Collection[str],
        permissions: Sequence[str] | Collection[str],
        secret_salt: str | None = None,
    ) -> RegisteredAgent:
        clean_id = agent_id.strip()
        clean_ver = version.strip()
        clean_role = role.strip()
        if not clean_id or not clean_ver or not clean_role:
            raise ValueError("agent_id, version, and role must be non-empty strings")

        salt = secret_salt if secret_salt is not None else secrets.token_hex(16)
        if not isinstance(salt, str) or not salt.strip():
            raise ValueError("secret_salt must be a non-empty string")

        tools_tuple = tuple(sorted({t.strip() for t in allowed_tools if t and t.strip()}))
        perms_tuple = tuple(sorted({p.strip() for p in permissions if p and p.strip()}))

        now = datetime.now(UTC)
        nonce = secrets.token_hex(12)
        msg = f"{clean_id}|{clean_ver}|{clean_role}|{now.isoformat()}|{nonce}".encode()
        mac = hmac.new(salt.encode("utf-8"), msg, hashlib.sha256).hexdigest()
        issued_token = f"{clean_id}.{nonce}.{mac}"
        token_hash = hashlib.sha256(issued_token.encode("utf-8")).hexdigest()

        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT INTO agent_registry ("
                "agent_id, version, role, allowed_tools_json, permissions_json, "
                "token_sha256, status, created_at_utc, updated_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?) "
                "ON CONFLICT(agent_id) DO UPDATE SET "
                "version=excluded.version, role=excluded.role, "
                "allowed_tools_json=excluded.allowed_tools_json, "
                "permissions_json=excluded.permissions_json, "
                "token_sha256=excluded.token_sha256, "
                "status='ACTIVE', updated_at_utc=excluded.updated_at_utc",
                (
                    clean_id,
                    clean_ver,
                    clean_role,
                    json.dumps(list(tools_tuple)),
                    json.dumps(list(perms_tuple)),
                    token_hash,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )

        self._audit.append(
            workflow_id="SYSTEM_REGISTRY",
            agent_id=clean_id,
            agent_version=clean_ver,
            action="AGENT_REGISTERED",
            input_payload={"role": clean_role, "allowed_tools": tools_tuple},
            output_payload={"status": "ACTIVE"},
            status="OK",
            created_at_utc=now,
        )

        return RegisteredAgent(
            agent_id=clean_id,
            version=clean_ver,
            role=clean_role,
            allowed_tools=tools_tuple,
            permissions=perms_tuple,
            status="ACTIVE",
            created_at_utc=now,
            token=issued_token,
        )

    def revoke_agent(self, agent_id: str, reason: str = "manual_revocation") -> None:
        now = datetime.now(UTC)
        with self._db.write_tx() as conn:
            cur = conn.execute(
                "UPDATE agent_registry SET status = 'REVOKED', updated_at_utc = ? "
                "WHERE agent_id = ?",
                (now.isoformat(), agent_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Unknown agent_id: {agent_id!r}")
        self._audit.append(
            workflow_id="SYSTEM_REGISTRY",
            agent_id=agent_id,
            action="AGENT_REVOKED",
            output_summary=reason,
            status="REVOKED",
            created_at_utc=now,
        )

    def authenticate_agent(
        self,
        agent_id: str,
        token: str,
        *,
        workflow_id: str = "SYSTEM_AUTH",
    ) -> RegisteredAgent:
        row = self._db.read_one(
            "SELECT agent_id, version, role, allowed_tools_json, permissions_json, "
            "token_sha256, status, created_at_utc FROM agent_registry WHERE agent_id = ?",
            (agent_id,),
        )
        if row is None:
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent_id or "UNKNOWN",
                action="IDENTITY_FORGERY_BLOCKED",
                input_summary=f"unknown agent_id={agent_id!r}",
                status="BLOCKED",
                error_detail="Unknown agent_id",
            )
            raise AgentAuthenticationError(f"Unknown agent_id: {agent_id!r}")

        status = str(row["status"])
        if status != "ACTIVE":
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent_id,
                agent_version=str(row["version"]),
                action="IDENTITY_FORGERY_BLOCKED",
                input_summary=f"revoked/inactive status={status}",
                status="BLOCKED",
                error_detail=f"Agent {agent_id!r} status is {status}",
            )
            raise AgentAuthenticationError(f"Agent {agent_id!r} is not active (status={status})")

        if not isinstance(token, str) or not token.strip():
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent_id,
                agent_version=str(row["version"]),
                action="IDENTITY_FORGERY_BLOCKED",
                input_summary="empty token",
                status="BLOCKED",
                error_detail="Empty authentication token",
            )
            raise AgentAuthenticationError(f"Invalid token for agent {agent_id!r}")

        presented_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expected_hash = str(row["token_sha256"])
        if not hmac.compare_digest(presented_hash, expected_hash):
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent_id,
                agent_version=str(row["version"]),
                action="IDENTITY_FORGERY_BLOCKED",
                input_summary=f"token digest mismatch for {agent_id!r}",
                status="BLOCKED",
                error_detail="Forged or invalid HMAC token",
            )
            raise AgentAuthenticationError(f"Invalid or forged token for agent {agent_id!r}")

        return RegisteredAgent(
            agent_id=str(row["agent_id"]),
            version=str(row["version"]),
            role=str(row["role"]),
            allowed_tools=tuple(json.loads(str(row["allowed_tools_json"]))),
            permissions=tuple(json.loads(str(row["permissions_json"]))),
            status=status,
            created_at_utc=_parse_utc(str(row["created_at_utc"]), "created_at_utc"),
            token=None,
        )

    def authorize_tool(
        self,
        agent_id: str,
        token: str,
        tool_name: str,
        *,
        workflow_id: str = "SYSTEM_AUTH",
    ) -> bool:
        agent = self.authenticate_agent(agent_id, token, workflow_id=workflow_id)
        normalized = tool_name.strip()
        upper = normalized.upper()

        if upper in FORBIDDEN_CAPABILITIES or normalized in FORBIDDEN_CAPABILITIES:
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent.agent_id,
                agent_version=agent.version,
                action="UNAUTHORIZED_TOOL_BLOCKED",
                input_summary=f"forbidden_capability={normalized}",
                status="BLOCKED",
                error_detail=f"Forbidden capability {normalized!r} is permanently blocked",
            )
            raise UnauthorizedToolError(
                f"Forbidden capability {normalized!r} is strictly blocked for all agents."
            )

        if normalized not in agent.allowed_tools:
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent.agent_id,
                agent_version=agent.version,
                action="UNAUTHORIZED_TOOL_BLOCKED",
                input_summary=f"tool={normalized} allowed={agent.allowed_tools}",
                status="BLOCKED",
                error_detail=f"Tool {normalized!r} not in allowed_tools",
            )
            raise UnauthorizedToolError(
                f"Agent {agent.agent_id!r} is not authorized for tool {normalized!r}."
            )

        return True

    def authorize_permission(
        self,
        agent_id: str,
        token: str,
        permission: str,
        *,
        workflow_id: str = "SYSTEM_AUTH",
    ) -> RegisteredAgent:
        agent = self.authenticate_agent(agent_id, token, workflow_id=workflow_id)
        normalized = permission.strip()
        upper = normalized.upper()

        if upper in FORBIDDEN_CAPABILITIES or normalized in FORBIDDEN_CAPABILITIES:
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent.agent_id,
                agent_version=agent.version,
                action="UNAUTHORIZED_TOOL_BLOCKED",
                input_summary=f"forbidden_permission={normalized}",
                status="BLOCKED",
                error_detail=f"Forbidden capability {normalized!r} blocked",
            )
            raise UnauthorizedToolError(
                f"Forbidden capability {normalized!r} is permanently blocked."
            )

        if normalized not in agent.permissions:
            self._audit.append(
                workflow_id=workflow_id,
                agent_id=agent.agent_id,
                agent_version=agent.version,
                action="UNAUTHORIZED_TOOL_BLOCKED",
                input_summary=f"missing_permission={normalized}",
                status="BLOCKED",
                error_detail=f"Agent {agent.agent_id!r} lacks permission {normalized!r}",
            )
            raise UnauthorizedToolError(
                f"Agent {agent.agent_id!r} lacks permission {normalized!r}."
            )

        return agent

    def get_agent(self, agent_id: str) -> RegisteredAgent | None:
        row = self._db.read_one(
            "SELECT agent_id, version, role, allowed_tools_json, permissions_json, "
            "status, created_at_utc FROM agent_registry WHERE agent_id = ?",
            (agent_id,),
        )
        if row is None:
            return None
        return RegisteredAgent(
            agent_id=str(row["agent_id"]),
            version=str(row["version"]),
            role=str(row["role"]),
            allowed_tools=tuple(json.loads(str(row["allowed_tools_json"]))),
            permissions=tuple(json.loads(str(row["permissions_json"]))),
            status=str(row["status"]),
            created_at_utc=_parse_utc(str(row["created_at_utc"]), "created_at_utc"),
            token=None,
        )

    def list_agents(self) -> list[RegisteredAgent]:
        rows = self._db.read_all(
            "SELECT agent_id, version, role, allowed_tools_json, permissions_json, "
            "status, created_at_utc FROM agent_registry ORDER BY created_at_utc ASC, agent_id ASC"
        )
        return [
            RegisteredAgent(
                agent_id=str(r["agent_id"]),
                version=str(r["version"]),
                role=str(r["role"]),
                allowed_tools=tuple(json.loads(str(r["allowed_tools_json"]))),
                permissions=tuple(json.loads(str(r["permissions_json"]))),
                status=str(r["status"]),
                created_at_utc=_parse_utc(str(r["created_at_utc"]), "created_at_utc"),
                token=None,
            )
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Module 2: SourceEvidenceStore
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    workflow_id: str
    agent_id: str
    symbol: str
    source_type: str
    metric_name: str
    metric_value: str
    data_timestamp_utc: datetime
    available_at_utc: datetime
    decision_as_of_utc: datetime
    dataset_sha256: str
    citation_locator: str
    created_at_utc: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "workflow_id": self.workflow_id,
            "agent_id": self.agent_id,
            "symbol": self.symbol,
            "source_type": self.source_type,
            "metric_name": self.metric_name,
            "metric_value": self.metric_value,
            "data_timestamp_utc": self.data_timestamp_utc.isoformat(),
            "available_at_utc": self.available_at_utc.isoformat(),
            "decision_as_of_utc": self.decision_as_of_utc.isoformat(),
            "dataset_sha256": self.dataset_sha256,
            "citation_locator": self.citation_locator,
            "created_at_utc": self.created_at_utc.isoformat(),
        }


class SourceEvidenceStore:
    """PIT-enforcing immutable evidence & citation verification store."""

    def __init__(self, db: AgentPlatformDB | str | Path | None = None) -> None:
        self._db = _coerce_db(db)

    def record_evidence(
        self,
        *,
        workflow_id: str,
        agent_id: str,
        symbol: str,
        source_type: str,
        metric_name: str,
        metric_value: object,
        data_timestamp_utc: datetime,
        available_at_utc: datetime,
        decision_as_of_utc: datetime,
        dataset_sha256: str,
        citation_locator: str,
        evidence_id: str | None = None,
    ) -> EvidenceRecord:
        if not workflow_id.strip() or not agent_id.strip() or not symbol.strip():
            raise ValueError("workflow_id, agent_id, and symbol must be non-empty")
        if not dataset_sha256.strip() or not citation_locator.strip():
            raise UnverifiedSourceError("dataset_sha256 and citation_locator are required")

        data_ts = _parse_utc(data_timestamp_utc, "data_timestamp_utc")
        avail_ts = _parse_utc(available_at_utc, "available_at_utc")
        dec_ts = _parse_utc(decision_as_of_utc, "decision_as_of_utc")

        if avail_ts > dec_ts:
            raise FutureDataLeakageError(
                f"PIT violation: available_at_utc ({avail_ts.isoformat()}) > "
                f"decision_as_of_utc ({dec_ts.isoformat()})"
            )
        if data_ts > dec_ts:
            raise FutureDataLeakageError(
                f"PIT violation: data_timestamp_utc ({data_ts.isoformat()}) > "
                f"decision_as_of_utc ({dec_ts.isoformat()})"
            )

        eid = evidence_id or f"EV-{uuid4().hex[:14]}"
        val_str = str(metric_value)
        now = datetime.now(UTC)

        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT INTO source_evidence ("
                "evidence_id, workflow_id, agent_id, symbol, source_type, metric_name, "
                "metric_value, data_timestamp_utc, available_at_utc, decision_as_of_utc, "
                "dataset_sha256, citation_locator, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    eid,
                    workflow_id,
                    agent_id,
                    symbol,
                    source_type,
                    metric_name,
                    val_str,
                    data_ts.isoformat(),
                    avail_ts.isoformat(),
                    dec_ts.isoformat(),
                    dataset_sha256,
                    citation_locator,
                    now.isoformat(),
                ),
            )

        return EvidenceRecord(
            evidence_id=eid,
            workflow_id=workflow_id,
            agent_id=agent_id,
            symbol=symbol,
            source_type=source_type,
            metric_name=metric_name,
            metric_value=val_str,
            data_timestamp_utc=data_ts,
            available_at_utc=avail_ts,
            decision_as_of_utc=dec_ts,
            dataset_sha256=dataset_sha256,
            citation_locator=citation_locator,
            created_at_utc=now,
        )

    @staticmethod
    def _row_to_evidence(row: sqlite3.Row) -> EvidenceRecord:
        return EvidenceRecord(
            evidence_id=str(row["evidence_id"]),
            workflow_id=str(row["workflow_id"]),
            agent_id=str(row["agent_id"]),
            symbol=str(row["symbol"]),
            source_type=str(row["source_type"]),
            metric_name=str(row["metric_name"]),
            metric_value=str(row["metric_value"]),
            data_timestamp_utc=_parse_utc(str(row["data_timestamp_utc"]), "data_timestamp_utc"),
            available_at_utc=_parse_utc(str(row["available_at_utc"]), "available_at_utc"),
            decision_as_of_utc=_parse_utc(str(row["decision_as_of_utc"]), "decision_as_of_utc"),
            dataset_sha256=str(row["dataset_sha256"]),
            citation_locator=str(row["citation_locator"]),
            created_at_utc=_parse_utc(str(row["created_at_utc"]), "created_at_utc"),
        )

    def verify_citations(
        self,
        workflow_id: str,
        evidence_ids: Sequence[str],
        *,
        symbol: str | None = None,
        expected_dataset_sha256: str | None = None,
        decision_as_of_utc: datetime | None = None,
    ) -> list[EvidenceRecord]:
        if not evidence_ids:
            raise UnverifiedSourceError("At least one source citation evidence_id is required.")

        verified: list[EvidenceRecord] = []
        as_of_check = (
            _parse_utc(decision_as_of_utc, "decision_as_of_utc")
            if decision_as_of_utc is not None
            else None
        )

        for eid in evidence_ids:
            if not isinstance(eid, str) or not eid.strip():
                raise UnverifiedSourceError(f"Invalid empty evidence_id: {eid!r}")
            row = self._db.read_one("SELECT * FROM source_evidence WHERE evidence_id = ?", (eid,))
            if row is None:
                raise UnverifiedSourceError(f"Missing or forged evidence_id citation: {eid!r}")
            rec = self._row_to_evidence(row)
            if rec.workflow_id != workflow_id:
                raise UnverifiedSourceError(
                    f"Cross-workflow citation mismatch for {eid!r}: "
                    f"expected {workflow_id!r}, got {rec.workflow_id!r}"
                )
            if symbol is not None and rec.symbol != symbol:
                raise UnverifiedSourceError(
                    f"Symbol citation mismatch for {eid!r}: expected {symbol!r}, got {rec.symbol!r}"
                )
            if (
                expected_dataset_sha256 is not None
                and rec.dataset_sha256 != expected_dataset_sha256
            ):
                raise UnverifiedSourceError(
                    f"Dataset SHA-256 mismatch for {eid!r}: "
                    f"expected {expected_dataset_sha256!r}, got {rec.dataset_sha256!r}"
                )
            if not rec.dataset_sha256.strip() or not rec.citation_locator.strip():
                raise UnverifiedSourceError(f"Evidence {eid!r} lacks hash or citation_locator")
            if as_of_check is not None and (
                rec.available_at_utc > as_of_check or rec.data_timestamp_utc > as_of_check
            ):
                raise FutureDataLeakageError(
                    f"Evidence {eid!r} violates decision_as_of_utc={as_of_check.isoformat()}"
                )
            verified.append(rec)

        return verified

    def list_evidence(
        self, *, workflow_id: str | None = None, symbol: str | None = None
    ) -> list[EvidenceRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if workflow_id is not None:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM source_evidence {where} ORDER BY created_at_utc ASC, evidence_id ASC"  # noqa: S608
        return [self._row_to_evidence(r) for r in self._db.read_all(sql, tuple(params))]


# ---------------------------------------------------------------------------
# Module 4: SignalRegistry + Copy-Trade Local Allocation Guard
# ---------------------------------------------------------------------------


def validate_symbol_market_mapping(symbol: str, market: Market | str | None = None) -> Market:
    """Strictly validate symbol suffix & ticker format against Market (US vs HK)."""
    clean = symbol.strip().upper()
    if "." not in clean:
        raise SymbolMappingError(f"Symbol must include market suffix (.US or .HK), got {symbol!r}")
    stem, suffix = clean.rsplit(".", 1)
    if not stem:
        raise SymbolMappingError(f"Invalid empty ticker stem in symbol {symbol!r}")

    if suffix == "US":
        inferred = Market.US
        if stem.isdigit():
            raise SymbolMappingError(
                f"Numeric-only ticker {symbol!r} cannot be mapped to US market."
            )
    elif suffix == "HK":
        inferred = Market.HK
        inner = stem[4:] if stem.startswith("SYN_") else stem
        if inner in _KNOWN_US_ONLY_STEMS or (
            not inner.isdigit() and not (stem.startswith("SYN_") and inner in {"HK", "H"})
        ):
            raise SymbolMappingError(
                f"Invalid HKEX symbol format {symbol!r}; HK symbols require numeric stock codes."
            )
    else:
        raise SymbolMappingError(f"Unsupported market suffix in symbol {symbol!r}")

    if market is not None:
        try:
            explicit_mkt = (
                market if isinstance(market, Market) else Market(str(market).strip().upper())
            )
        except ValueError as exc:
            raise SymbolMappingError(f"Unsupported market {market!r}") from exc
        if explicit_mkt != inferred:
            raise SymbolMappingError(
                f"Symbol {symbol!r} implies market {inferred.value}, "
                f"but received {explicit_mkt.value}"
            )
    return inferred


@dataclass(frozen=True)
class SignalRecord:
    signal_id: str
    idempotency_key: str
    workflow_id: str
    agent_id: str
    symbol: str
    market: Market
    side: Side
    decision_bucket: str
    confidence: Decimal
    target_weight: Decimal
    reference_price: Decimal
    quote_timestamp_utc: datetime
    decision_as_of_utc: datetime
    expires_at_utc: datetime
    evidence_ids: tuple[str, ...]
    rationale: str
    status: str
    consumed_at_utc: datetime | None
    created_at_utc: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "idempotency_key": self.idempotency_key,
            "workflow_id": self.workflow_id,
            "agent_id": self.agent_id,
            "symbol": self.symbol,
            "market": self.market.value,
            "side": self.side.value,
            "decision_bucket": self.decision_bucket,
            "confidence": str(self.confidence),
            "target_weight": str(self.target_weight),
            "reference_price": str(self.reference_price),
            "quote_timestamp_utc": self.quote_timestamp_utc.isoformat(),
            "decision_as_of_utc": self.decision_as_of_utc.isoformat(),
            "expires_at_utc": self.expires_at_utc.isoformat(),
            "evidence_ids": list(self.evidence_ids),
            "rationale": self.rationale,
            "status": self.status,
            "consumed_at_utc": (
                self.consumed_at_utc.isoformat() if self.consumed_at_utc is not None else None
            ),
            "created_at_utc": self.created_at_utc.isoformat(),
        }


@dataclass(frozen=True)
class CopyTradeAllocation:
    approved: bool
    symbol: str
    market: Market
    side: Side
    quantity: int
    lot_size: int
    price: Decimal
    notional: Decimal
    risk_decision: RiskDecision
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "symbol": self.symbol,
            "market": self.market.value,
            "side": self.side.value,
            "quantity": self.quantity,
            "lot_size": self.lot_size,
            "price": str(self.price),
            "notional": str(self.notional),
            "risk_action": self.risk_decision.action.value,
            "reason": self.reason,
        }


def compute_copy_trade_allocation(
    signal: SignalRecord,
    account_nav_base: Decimal,
    current_symbol_mv: Decimal,
    current_total_mv: Decimal,
    current_drawdown_pct: Decimal,
    current_daily_loss_pct: Decimal,
    price: Decimal,
    reference_price: Decimal,
    quote_ts_utc: datetime,
    now_utc: datetime,
    risk_engine: IndependentRiskEngine,
    lot_size: int = 1,
) -> CopyTradeAllocation:
    """Compute local-only risk-capped & lot-rounded allocation; never touches external venues."""
    now = _parse_utc(now_utc, "now_utc")
    q_ts = _parse_utc(quote_ts_utc, "quote_ts_utc")
    if now > signal.expires_at_utc:
        raise ExpiredSignalError(
            f"Signal {signal.signal_id!r} expired at {signal.expires_at_utc.isoformat()}"
        )

    for name, val in (
        ("account_nav_base", account_nav_base),
        ("current_symbol_mv", current_symbol_mv),
        ("current_total_mv", current_total_mv),
        ("current_drawdown_pct", current_drawdown_pct),
        ("current_daily_loss_pct", current_daily_loss_pct),
        ("price", price),
        ("reference_price", reference_price),
    ):
        require_decimal(val, name)

    if isinstance(lot_size, bool) or not isinstance(lot_size, int) or lot_size <= 0:
        raise ValueError(f"lot_size must be a positive integer, got {lot_size!r}")

    eff_lot = 100 if (signal.market == Market.HK and lot_size < 100) else lot_size
    if signal.market == Market.HK and eff_lot % 100 != 0:
        eff_lot = max(100, (eff_lot // 100) * 100)

    if signal.side == Side.HOLD:
        dec = RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "HOLD_SIGNAL_NO_ALLOCATION")
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=dec,
            reason=dec.reason,
        )

    if risk_engine.kill_switch_active:
        dec = RiskDecision(
            RiskAction.FREEZE,
            now,
            "risk-v1.0",
            f"KILL_SWITCH_ACTIVE:{risk_engine.kill_switch_reason}",
        )
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=dec,
            reason=dec.reason,
        )

    if current_drawdown_pct >= risk_engine.limits.max_drawdown_pct:
        risk_engine.trigger_kill_switch("MAX_DRAWDOWN_BREACHED")
        dec = RiskDecision(RiskAction.FREEZE, now, "risk-v1.0", "MAX_DRAWDOWN_BREACHED")
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=dec,
            reason=dec.reason,
        )

    if current_daily_loss_pct >= risk_engine.limits.max_daily_loss_pct:
        dec = RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "DAILY_LOSS_LIMIT_BREACHED")
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=dec,
            reason=dec.reason,
        )

    if price <= Decimal("0") or account_nav_base <= Decimal("0"):
        dec = RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_PRICE_OR_NAV")
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=dec,
            reason=dec.reason,
        )

    desired_weight = max(Decimal("0"), min(Decimal("1"), signal.target_weight))
    single_order_cap = account_nav_base * risk_engine.limits.max_single_order_notional_pct
    desired_notional = account_nav_base * desired_weight

    if signal.side == Side.BUY:
        symbol_room = max(
            Decimal("0"),
            account_nav_base * risk_engine.limits.max_single_symbol_weight - current_symbol_mv,
        )
        total_room = max(
            Decimal("0"),
            account_nav_base * risk_engine.limits.max_total_exposure_weight - current_total_mv,
        )
        allowed_notional = min(desired_notional, single_order_cap, symbol_room, total_room)
    else:
        allowed_notional = min(
            desired_notional, single_order_cap, max(Decimal("0"), current_symbol_mv)
        )

    raw_shares = int(allowed_notional // price)
    qty = MarketCalendarService.round_to_lot(raw_shares, eff_lot)

    if qty <= 0:
        dec = RiskDecision(
            RiskAction.REJECT,
            now,
            "risk-v1.0",
            "ZERO_ALLOCATION_AFTER_RISK_AND_LOT_CAP",
        )
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=dec,
            reason=dec.reason,
        )

    risk_dec = risk_engine.evaluate_order(
        OrderRiskContext(
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=qty,
            order_price=price,
            reference_price=reference_price,
            quote_timestamp_utc=q_ts,
            now_utc=now,
            account_nav=account_nav_base,
            current_symbol_mv=current_symbol_mv,
            current_total_mv=current_total_mv,
            current_drawdown_pct=current_drawdown_pct,
            current_daily_loss_pct=current_daily_loss_pct,
            strategy_id=signal.workflow_id,
        )
    )
    if risk_dec.action != RiskAction.APPROVE:
        return CopyTradeAllocation(
            approved=False,
            symbol=signal.symbol,
            market=signal.market,
            side=signal.side,
            quantity=0,
            lot_size=eff_lot,
            price=price,
            notional=Decimal("0.00"),
            risk_decision=risk_dec,
            reason=risk_dec.reason,
        )

    notional = (Decimal(qty) * price).quantize(_Q2, rounding=ROUND_HALF_UP)
    return CopyTradeAllocation(
        approved=True,
        symbol=signal.symbol,
        market=signal.market,
        side=signal.side,
        quantity=qty,
        lot_size=eff_lot,
        price=price,
        notional=notional,
        risk_decision=risk_dec,
        reason=risk_dec.reason,
    )


class SignalRegistry:
    """Authenticated, PIT-validated, deduplicated, TTL-enforced research signal registry."""

    compute_copy_trade_allocation = staticmethod(compute_copy_trade_allocation)

    def __init__(
        self,
        db: AgentPlatformDB | str | Path | None = None,
        *,
        registry: AgentRegistry | None = None,
        audit_log: AgentAuditLog | None = None,
    ) -> None:
        self._db = _coerce_db(db)
        self._audit = audit_log or AgentAuditLog(self._db)
        self._registry = registry or AgentRegistry(self._db, audit_log=self._audit)

    def publish_signal(
        self,
        *,
        agent_id: str,
        token: str,
        workflow_id: str,
        symbol: str,
        market: Market | str | None = None,
        side: Side | str,
        confidence: Decimal,
        target_weight: Decimal,
        reference_price: Decimal,
        quote_timestamp_utc: datetime,
        decision_as_of_utc: datetime,
        expires_at_utc: datetime | None = None,
        ttl_seconds: int = 3600,
        evidence_ids: Sequence[str] = (),
        rationale: str = "",
        idempotency_key: str | None = None,
        decision_bucket: str | None = None,
        max_quote_age_seconds: int | None = None,
        now_utc: datetime | None = None,
    ) -> SignalRecord:
        agent = self._registry.authorize_permission(
            agent_id,
            token,
            "PUBLISH_SIGNAL",
            workflow_id=workflow_id,
        )

        validated_market = validate_symbol_market_mapping(symbol, market)
        clean_symbol = symbol.strip().upper()
        try:
            parsed_side = side if isinstance(side, Side) else Side(str(side).strip().upper())
        except ValueError as exc:
            raise ValueError(f"Invalid signal side: {side!r}") from exc

        require_decimal(confidence, "confidence")
        require_decimal(target_weight, "target_weight")
        require_decimal(reference_price, "reference_price")
        if confidence < Decimal("0") or confidence > Decimal("1"):
            raise ValueError(f"confidence must be in [0, 1], got {confidence}")
        if target_weight < Decimal("0") or target_weight > Decimal("1"):
            raise ValueError(f"target_weight must be in [0, 1], got {target_weight}")
        if reference_price <= Decimal("0"):
            raise ValueError(f"reference_price must be > 0, got {reference_price}")

        try:
            q_ts = _parse_utc(quote_timestamp_utc, "quote_timestamp_utc")
            dec_ts = _parse_utc(decision_as_of_utc, "decision_as_of_utc")
            if expires_at_utc is not None:
                exp_ts = _parse_utc(expires_at_utc, "expires_at_utc")
            else:
                if ttl_seconds <= 0:
                    raise TimestampInconsistencyError("ttl_seconds must be positive")
                exp_ts = dec_ts + timedelta(seconds=ttl_seconds)
            eval_now = _parse_utc(now_utc, "now_utc") if now_utc is not None else None
        except ValueError as exc:
            raise TimestampInconsistencyError(str(exc)) from exc

        if q_ts > dec_ts:
            raise TimestampInconsistencyError(
                f"quote_timestamp_utc ({q_ts.isoformat()}) cannot exceed "
                f"decision_as_of_utc ({dec_ts.isoformat()})"
            )
        if eval_now is not None and (q_ts > eval_now or dec_ts > eval_now):
            raise TimestampInconsistencyError(
                "Negative timestamp age: quote or decision timestamp exceeds now_utc"
            )
        if max_quote_age_seconds is not None and (
            dec_ts - q_ts > timedelta(seconds=max_quote_age_seconds)
        ):
            raise TimestampInconsistencyError(
                f"Stale quote: age {(dec_ts - q_ts).total_seconds()}s > {max_quote_age_seconds}s"
            )
        if exp_ts <= dec_ts:
            raise TimestampInconsistencyError(
                f"expires_at_utc ({exp_ts.isoformat()}) must follow "
                f"decision_as_of_utc ({dec_ts.isoformat()})"
            )

        bucket = decision_bucket or dec_ts.strftime("%Y-%m-%dT%H")
        idem = (idempotency_key or "").strip() or (
            f"IDEM-{agent.agent_id}-{clean_symbol}-{parsed_side.value}-{bucket}"
        )
        sig_id = f"SIG-{uuid4().hex[:14]}"
        created = datetime.now(UTC)

        with self._db.write_tx() as conn:
            dup_idem = conn.execute(
                "SELECT signal_id FROM signals WHERE idempotency_key = ?", (idem,)
            ).fetchone()
            if dup_idem is not None:
                raise DuplicateSignalError(
                    f"Duplicate signal idempotency_key {idem!r} (existing={dup_idem['signal_id']})"
                )
            dup_sem = conn.execute(
                "SELECT signal_id FROM signals "
                "WHERE agent_id = ? AND symbol = ? AND side = ? AND decision_bucket = ?",
                (agent.agent_id, clean_symbol, parsed_side.value, bucket),
            ).fetchone()
            if dup_sem is not None:
                raise DuplicateSignalError(
                    f"Duplicate semantic signal for ({agent.agent_id}, {clean_symbol}, "
                    f"{parsed_side.value}, {bucket}) (existing={dup_sem['signal_id']})"
                )

            conn.execute(
                "INSERT INTO signals ("
                "signal_id, idempotency_key, workflow_id, agent_id, symbol, market, side, "
                "decision_bucket, confidence, target_weight, reference_price, "
                "quote_timestamp_utc, decision_as_of_utc, expires_at_utc, "
                "evidence_ids_json, rationale, status, consumed_at_utc, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', NULL, ?)",
                (
                    sig_id,
                    idem,
                    workflow_id,
                    agent.agent_id,
                    clean_symbol,
                    validated_market.value,
                    parsed_side.value,
                    bucket,
                    str(confidence),
                    str(target_weight),
                    str(reference_price),
                    q_ts.isoformat(),
                    dec_ts.isoformat(),
                    exp_ts.isoformat(),
                    json.dumps(list(evidence_ids)),
                    rationale,
                    created.isoformat(),
                ),
            )

        self._audit.append(
            workflow_id=workflow_id,
            agent_id=agent.agent_id,
            agent_version=agent.version,
            action="SIGNAL_PUBLISHED",
            input_payload={"symbol": clean_symbol, "side": parsed_side.value, "bucket": bucket},
            output_payload={"signal_id": sig_id, "expires_at_utc": exp_ts.isoformat()},
            status="OK",
            created_at_utc=created,
        )

        return SignalRecord(
            signal_id=sig_id,
            idempotency_key=idem,
            workflow_id=workflow_id,
            agent_id=agent.agent_id,
            symbol=clean_symbol,
            market=validated_market,
            side=parsed_side,
            decision_bucket=bucket,
            confidence=confidence,
            target_weight=target_weight,
            reference_price=reference_price,
            quote_timestamp_utc=q_ts,
            decision_as_of_utc=dec_ts,
            expires_at_utc=exp_ts,
            evidence_ids=tuple(evidence_ids),
            rationale=rationale,
            status="ACTIVE",
            consumed_at_utc=None,
            created_at_utc=created,
        )

    @staticmethod
    def _row_to_signal(row: sqlite3.Row) -> SignalRecord:
        consumed_raw = row["consumed_at_utc"]
        return SignalRecord(
            signal_id=str(row["signal_id"]),
            idempotency_key=str(row["idempotency_key"]),
            workflow_id=str(row["workflow_id"]),
            agent_id=str(row["agent_id"]),
            symbol=str(row["symbol"]),
            market=Market(str(row["market"])),
            side=Side(str(row["side"])),
            decision_bucket=str(row["decision_bucket"]),
            confidence=Decimal(str(row["confidence"])),
            target_weight=Decimal(str(row["target_weight"])),
            reference_price=Decimal(str(row["reference_price"])),
            quote_timestamp_utc=_parse_utc(str(row["quote_timestamp_utc"]), "quote_timestamp_utc"),
            decision_as_of_utc=_parse_utc(str(row["decision_as_of_utc"]), "decision_as_of_utc"),
            expires_at_utc=_parse_utc(str(row["expires_at_utc"]), "expires_at_utc"),
            evidence_ids=tuple(json.loads(str(row["evidence_ids_json"]))),
            rationale=str(row["rationale"]),
            status=str(row["status"]),
            consumed_at_utc=(
                _parse_utc(str(consumed_raw), "consumed_at_utc") if consumed_raw else None
            ),
            created_at_utc=_parse_utc(str(row["created_at_utc"]), "created_at_utc"),
        )

    def get_signal(self, signal_id: str) -> SignalRecord | None:
        row = self._db.read_one("SELECT * FROM signals WHERE signal_id = ?", (signal_id,))
        return self._row_to_signal(row) if row is not None else None

    def consume_signal(self, signal_id: str, *, now_utc: datetime | None = None) -> SignalRecord:
        now = _parse_utc(now_utc or datetime.now(UTC), "now_utc")
        expired_err: str | None = None

        with self._db.write_tx() as conn:
            row = conn.execute("SELECT * FROM signals WHERE signal_id = ?", (signal_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown signal_id: {signal_id!r}")
            sig = self._row_to_signal(row)
            if sig.status == "CONSUMED":
                raise DuplicateSignalError(f"Signal {signal_id!r} was already consumed.")
            if sig.status == "EXPIRED" or now > sig.expires_at_utc:
                conn.execute(
                    "UPDATE signals SET status = 'EXPIRED' WHERE signal_id = ?",
                    (signal_id,),
                )
                expired_err = (
                    f"Signal {signal_id!r} expired at {sig.expires_at_utc.isoformat()} "
                    f"(now={now.isoformat()})"
                )
            else:
                conn.execute(
                    "UPDATE signals SET status = 'CONSUMED', consumed_at_utc = ? "
                    "WHERE signal_id = ?",
                    (now.isoformat(), signal_id),
                )

        if expired_err is not None:
            raise ExpiredSignalError(expired_err)

        updated = self.get_signal(signal_id)
        assert updated is not None
        return updated

    def list_signals(
        self,
        *,
        symbol: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[SignalRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol.strip().upper())
        if status is not None:
            clauses.append("status = ?")
            params.append(status.strip().upper())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT * FROM signals {where} "  # noqa: S608
            "ORDER BY created_at_utc DESC, signal_id ASC LIMIT ?"
        )
        params.append(int(limit))
        return [self._row_to_signal(r) for r in self._db.read_all(sql, tuple(params))]


# ---------------------------------------------------------------------------
# Module 5: ExperimentRegistry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExperimentEntry:
    experiment_id: str
    workflow_id: str
    strategy_id: str
    strategy_version: str
    parameters: dict[str, object]
    data_version: str
    dataset_sha256: str
    backtest_id: str
    signal_id: str | None
    proposal_id: str | None
    results: dict[str, object]
    status: str
    created_at_utc: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "workflow_id": self.workflow_id,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "parameters": dict(self.parameters),
            "data_version": self.data_version,
            "dataset_sha256": self.dataset_sha256,
            "backtest_id": self.backtest_id,
            "signal_id": self.signal_id,
            "proposal_id": self.proposal_id,
            "results": dict(self.results),
            "status": self.status,
            "created_at_utc": self.created_at_utc.isoformat(),
        }


class ExperimentRegistry:
    """Unified SQLite experiment registry recording winning, losing, rejected, and failed runs."""

    def __init__(self, db: AgentPlatformDB | str | Path | None = None) -> None:
        self._db = _coerce_db(db)

    def record_experiment(
        self,
        *,
        experiment_id: str | None = None,
        workflow_id: str,
        strategy_id: str,
        strategy_version: str,
        parameters: Mapping[str, object],
        data_version: str,
        dataset_sha256: str,
        backtest_id: str,
        signal_id: str | None = None,
        proposal_id: str | None = None,
        results: Mapping[str, object],
        status: str,
    ) -> ExperimentEntry:
        exp_id = experiment_id or f"EXP-{uuid4().hex[:14]}"
        now = datetime.now(UTC)
        params_dict = dict(parameters)
        results_dict = dict(results)

        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO unified_experiments ("
                "experiment_id, workflow_id, strategy_id, strategy_version, parameters_json, "
                "data_version, dataset_sha256, backtest_id, signal_id, proposal_id, "
                "results_json, status, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    exp_id,
                    workflow_id,
                    strategy_id,
                    strategy_version,
                    _canonical_json(params_dict),
                    data_version,
                    dataset_sha256,
                    backtest_id,
                    signal_id,
                    proposal_id,
                    _canonical_json(results_dict),
                    status,
                    now.isoformat(),
                ),
            )

        return ExperimentEntry(
            experiment_id=exp_id,
            workflow_id=workflow_id,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            parameters=params_dict,
            data_version=data_version,
            dataset_sha256=dataset_sha256,
            backtest_id=backtest_id,
            signal_id=signal_id,
            proposal_id=proposal_id,
            results=results_dict,
            status=status,
            created_at_utc=now,
        )

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> ExperimentEntry:
        return ExperimentEntry(
            experiment_id=str(row["experiment_id"]),
            workflow_id=str(row["workflow_id"]),
            strategy_id=str(row["strategy_id"]),
            strategy_version=str(row["strategy_version"]),
            parameters=dict(json.loads(str(row["parameters_json"]))),
            data_version=str(row["data_version"]),
            dataset_sha256=str(row["dataset_sha256"]),
            backtest_id=str(row["backtest_id"]),
            signal_id=str(row["signal_id"]) if row["signal_id"] is not None else None,
            proposal_id=str(row["proposal_id"]) if row["proposal_id"] is not None else None,
            results=dict(json.loads(str(row["results_json"]))),
            status=str(row["status"]),
            created_at_utc=_parse_utc(str(row["created_at_utc"]), "created_at_utc"),
        )

    def get_experiment(self, experiment_id: str) -> ExperimentEntry | None:
        row = self._db.read_one(
            "SELECT * FROM unified_experiments WHERE experiment_id = ?", (experiment_id,)
        )
        return self._row_to_entry(row) if row is not None else None

    def list_experiments(
        self,
        *,
        workflow_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[ExperimentEntry]:
        clauses: list[str] = []
        params: list[object] = []
        if workflow_id is not None:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT * FROM unified_experiments {where} "  # noqa: S608
            "ORDER BY created_at_utc DESC, experiment_id ASC LIMIT ?"
        )
        params.append(int(limit))
        return [self._row_to_entry(r) for r in self._db.read_all(sql, tuple(params))]


# ---------------------------------------------------------------------------
# Module 6: ResearchMemory & CheckpointStore
# ---------------------------------------------------------------------------


def _should_strip_context_key(key: str, role: str) -> bool:
    low = key.strip().lower()
    role_low = role.strip().lower()
    if low in _CONTEXT_STRIP_EXACT_KEYS:
        return True
    if low.startswith(("sibling_", "private_", "secret_", "override_")):
        return True
    if any(low.endswith(sfx) for sfx in _CONTEXT_STRIP_SUFFIXES):
        # Allow a role's own scratchpad ONLY if explicitly prefixed with its own role,
        # otherwise strip all sibling/generic scratchpads and credentials.
        if low.endswith("_scratchpad") and low == f"{role_low}_scratchpad":
            return False
        return True
    return False


def _sanitize_context_value(value: object, role: str) -> object:
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            if _should_strip_context_key(k_str, role):
                continue
            clean[k_str] = _sanitize_context_value(v, role)
        return clean
    if isinstance(value, list):
        return [_sanitize_context_value(item, role) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_context_value(item, role) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return copy.deepcopy(value)


def build_isolated_context(role: str, shared_payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep-copied, role-scoped context stripping sibling scratchpads/overrides/secrets."""
    clean_role = role.strip()
    if not clean_role:
        raise ValueError("role must be a non-empty string")
    copied = copy.deepcopy(dict(shared_payload))
    sanitized = _sanitize_context_value(copied, clean_role)
    assert isinstance(sanitized, dict)
    sanitized["context_role"] = clean_role
    return sanitized


@dataclass(frozen=True)
class CheckpointRecord:
    checkpoint_id: str
    workflow_id: str
    stage_index: int
    stage_name: str
    state: dict[str, Any]
    status: str
    created_at_utc: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "workflow_id": self.workflow_id,
            "stage_index": self.stage_index,
            "stage_name": self.stage_name,
            "state": copy.deepcopy(self.state),
            "status": self.status,
            "created_at_utc": self.created_at_utc.isoformat(),
        }


class ResearchMemory:
    """Stores PIT decision logs, bull/bear debate transcripts, and isolated agent contexts."""

    build_isolated_context = staticmethod(build_isolated_context)

    def __init__(self, db: AgentPlatformDB | str | Path | None = None) -> None:
        self._db = _coerce_db(db)

    def record_decision(
        self,
        *,
        workflow_id: str,
        symbol: str,
        decision_as_of_utc: datetime,
        action: str,
        confidence: Decimal,
        rationale: str,
        evidence_ids: Sequence[str],
        proposal_id: str | None = None,
        signal_id: str | None = None,
        outcome: Mapping[str, object] | None = None,
        decision_id: str | None = None,
    ) -> dict[str, Any]:
        dec_ts = _parse_utc(decision_as_of_utc, "decision_as_of_utc")
        did = decision_id or f"DEC-{uuid4().hex[:14]}"
        now = datetime.now(UTC)

        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO decision_logs ("
                "decision_id, workflow_id, symbol, decision_as_of_utc, action, confidence, "
                "rationale, evidence_ids_json, proposal_id, signal_id, outcome_json, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did,
                    workflow_id,
                    symbol,
                    dec_ts.isoformat(),
                    action,
                    str(confidence),
                    rationale,
                    json.dumps(list(evidence_ids)),
                    proposal_id,
                    signal_id,
                    _canonical_json(dict(outcome)) if outcome is not None else None,
                    now.isoformat(),
                ),
            )

        return {
            "decision_id": did,
            "workflow_id": workflow_id,
            "symbol": symbol,
            "decision_as_of_utc": dec_ts.isoformat(),
            "action": action,
            "confidence": str(confidence),
            "rationale": rationale,
            "evidence_ids": list(evidence_ids),
            "proposal_id": proposal_id,
            "signal_id": signal_id,
            "outcome": dict(outcome) if outcome is not None else None,
            "created_at_utc": now.isoformat(),
        }

    def list_decisions(
        self,
        *,
        workflow_id: str | None = None,
        symbol: str | None = None,
        as_of_utc: datetime | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[object] = []
        if workflow_id is not None:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if symbol is not None:
            clauses.append("symbol = ?")
            params.append(symbol)
        if as_of_utc is not None:
            clauses.append("decision_as_of_utc <= ?")
            params.append(_parse_utc(as_of_utc, "as_of_utc").isoformat())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._db.read_all(
            f"SELECT * FROM decision_logs {where} ORDER BY decision_as_of_utc DESC",  # noqa: S608
            tuple(params),
        )
        return [
            {
                "decision_id": str(r["decision_id"]),
                "workflow_id": str(r["workflow_id"]),
                "symbol": str(r["symbol"]),
                "decision_as_of_utc": str(r["decision_as_of_utc"]),
                "action": str(r["action"]),
                "confidence": str(r["confidence"]),
                "rationale": str(r["rationale"]),
                "evidence_ids": json.loads(str(r["evidence_ids_json"])),
                "proposal_id": r["proposal_id"],
                "signal_id": r["signal_id"],
                "outcome": json.loads(str(r["outcome_json"])) if r["outcome_json"] else None,
                "created_at_utc": str(r["created_at_utc"]),
            }
            for r in rows
        ]

    def record_debate_turn(
        self,
        *,
        workflow_id: str,
        round_num: int,
        speaker_role: str,
        stance: str,
        content: str,
        evidence_ids: Sequence[str],
    ) -> dict[str, Any]:
        tid = f"DEB-{uuid4().hex[:14]}"
        now = datetime.now(UTC)
        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT INTO debate_transcripts ("
                "transcript_id, workflow_id, round_num, speaker_role, stance, "
                "content, evidence_ids_json, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tid,
                    workflow_id,
                    int(round_num),
                    speaker_role,
                    stance,
                    redact_sensitive_text(content),
                    json.dumps(list(evidence_ids)),
                    now.isoformat(),
                ),
            )
        return {
            "transcript_id": tid,
            "workflow_id": workflow_id,
            "round_num": int(round_num),
            "speaker_role": speaker_role,
            "stance": stance,
            "content": redact_sensitive_text(content),
            "evidence_ids": list(evidence_ids),
            "created_at_utc": now.isoformat(),
        }

    def get_debate_transcript(self, workflow_id: str) -> list[dict[str, Any]]:
        rows = self._db.read_all(
            "SELECT * FROM debate_transcripts WHERE workflow_id = ? "
            "ORDER BY round_num ASC, created_at_utc ASC, transcript_id ASC",
            (workflow_id,),
        )
        return [
            {
                "transcript_id": str(r["transcript_id"]),
                "workflow_id": str(r["workflow_id"]),
                "round_num": int(r["round_num"]),
                "speaker_role": str(r["speaker_role"]),
                "stance": str(r["stance"]),
                "content": str(r["content"]),
                "evidence_ids": json.loads(str(r["evidence_ids_json"])),
                "created_at_utc": str(r["created_at_utc"]),
            }
            for r in rows
        ]


class CheckpointStore:
    """Per-stage SQLite WAL checkpoint store for crash recovery and deterministic resume."""

    def __init__(self, db: AgentPlatformDB | str | Path | None = None) -> None:
        self._db = _coerce_db(db)

    def save_checkpoint(
        self,
        workflow_id: str,
        stage_index: int,
        stage_name: str,
        state: Mapping[str, Any],
        *,
        status: str = "COMPLETED",
    ) -> CheckpointRecord:
        cp_id = f"CP-{uuid4().hex[:14]}"
        now = datetime.now(UTC)
        state_copy = copy.deepcopy(dict(state))
        with self._db.write_tx() as conn:
            conn.execute(
                "INSERT INTO workflow_checkpoints ("
                "checkpoint_id, workflow_id, stage_index, stage_name, state_json, "
                "status, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(workflow_id, stage_name) DO UPDATE SET "
                "checkpoint_id=excluded.checkpoint_id, "
                "stage_index=excluded.stage_index, "
                "state_json=excluded.state_json, "
                "status=excluded.status, "
                "created_at_utc=excluded.created_at_utc",
                (
                    cp_id,
                    workflow_id,
                    int(stage_index),
                    stage_name,
                    _canonical_json(state_copy),
                    status,
                    now.isoformat(),
                ),
            )
        return CheckpointRecord(
            checkpoint_id=cp_id,
            workflow_id=workflow_id,
            stage_index=int(stage_index),
            stage_name=stage_name,
            state=state_copy,
            status=status,
            created_at_utc=now,
        )

    @staticmethod
    def _row_to_cp(row: sqlite3.Row) -> CheckpointRecord:
        return CheckpointRecord(
            checkpoint_id=str(row["checkpoint_id"]),
            workflow_id=str(row["workflow_id"]),
            stage_index=int(row["stage_index"]),
            stage_name=str(row["stage_name"]),
            state=dict(json.loads(str(row["state_json"]))),
            status=str(row["status"]),
            created_at_utc=_parse_utc(str(row["created_at_utc"]), "created_at_utc"),
        )

    def load_latest_checkpoint(self, workflow_id: str) -> CheckpointRecord | None:
        row = self._db.read_one(
            "SELECT * FROM workflow_checkpoints WHERE workflow_id = ? "
            "ORDER BY stage_index DESC, created_at_utc DESC LIMIT 1",
            (workflow_id,),
        )
        return self._row_to_cp(row) if row is not None else None

    def list_checkpoints(self, workflow_id: str) -> list[CheckpointRecord]:
        rows = self._db.read_all(
            "SELECT * FROM workflow_checkpoints WHERE workflow_id = ? "
            "ORDER BY stage_index ASC, created_at_utc ASC",
            (workflow_id,),
        )
        return [self._row_to_cp(r) for r in rows]


# ---------------------------------------------------------------------------
# Module 7: Outbound DLP & Cloud Quarantine Guard
# ---------------------------------------------------------------------------


def _scan_dlp_payload(value: object) -> None:
    if isinstance(value, Mapping):
        for k, v in value.items():
            k_low = str(k).strip().lower()
            if k_low in _SENSITIVE_PAYLOAD_KEYS or any(
                tok in k_low
                for tok in (
                    "credential",
                    "password",
                    "secret",
                    "access_token",
                    "api_key",
                    "private_key",
                )
            ):
                raise ExternalDataLeakageError(f"Outbound DLP blocked sensitive payload key {k!r}.")
            _scan_dlp_payload(k)
            _scan_dlp_payload(v)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _scan_dlp_payload(item)
        return
    if isinstance(value, str):
        low = value.lower()
        for domain in QUARANTINED_RESEARCH_DOMAINS:
            if domain in low:
                raise ExternalDataLeakageError(
                    f"Outbound DLP blocked quarantined domain reference {domain!r}."
                )
        if SECRET_REDACT_RE.search(value) or "PRIVATE KEY-----" in value:
            raise ExternalDataLeakageError(
                "Outbound DLP blocked credential/API-key token pattern in payload."
            )
        for pat in FORBIDDEN_PAYLOAD_PATTERNS:
            if pat.search(value):
                raise ExternalDataLeakageError(
                    f"Outbound DLP blocked forbidden trading/exec pattern {pat.pattern!r}."
                )


def assert_safe_research_endpoint(url: str, payload: object = None) -> str:
    """Enforce loopback-only research endpoints, cloud quarantine, and outbound payload DLP."""
    if not isinstance(url, str) or not url.strip():
        raise ExternalDataLeakageError("Endpoint URL must be a non-empty string.")
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()

    for domain in QUARANTINED_RESEARCH_DOMAINS:
        if host == domain or host.endswith(f".{domain}"):
            raise ExternalDataLeakageError(
                f"Quarantined external domain {domain!r} is strictly blocked: {url!r}"
            )

    if parsed.scheme not in ("http", "https") or host not in LOOPBACK_HOSTS:
        raise ExternalDataLeakageError(
            f"Non-loopback research endpoint blocked (allowed: 127.0.0.1, localhost, ::1): {url!r}"
        )

    if payload is not None:
        _scan_dlp_payload(payload)

    return url


# ---------------------------------------------------------------------------
# Unified Facade Store
# ---------------------------------------------------------------------------


class AgentPlatformStore:
    """Unified facade owning one SQLite WAL database and all 7 Section 4 modules."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        state_dir: str | Path | None = None,
    ) -> None:
        self.db = AgentPlatformDB(db_path=db_path, state_dir=state_dir)
        self.audit_log = AgentAuditLog(self.db)
        self.registry = AgentRegistry(self.db, audit_log=self.audit_log)
        self.evidence_store = SourceEvidenceStore(self.db)
        self.signal_registry = SignalRegistry(
            self.db, registry=self.registry, audit_log=self.audit_log
        )
        self.experiment_registry = ExperimentRegistry(self.db)
        self.memory = ResearchMemory(self.db)
        self.checkpoints = CheckpointStore(self.db)

    def close(self) -> None:
        self.db.close()


__all__ = [
    "AgentAuditLog",
    "AgentAuthenticationError",
    "AgentPlatformDB",
    "AgentPlatformStore",
    "AgentRegistry",
    "AuditLogEntry",
    "CheckpointRecord",
    "CheckpointStore",
    "CopyTradeAllocation",
    "DuplicateSignalError",
    "EvidenceRecord",
    "ExperimentEntry",
    "ExperimentRegistry",
    "ExpiredSignalError",
    "ExternalDataLeakageError",
    "FORBIDDEN_CAPABILITIES",
    "FutureDataLeakageError",
    "QUARANTINED_RESEARCH_DOMAINS",
    "RegisteredAgent",
    "ResearchMemory",
    "SignalRecord",
    "SignalRegistry",
    "SourceEvidenceStore",
    "SymbolMappingError",
    "TimestampInconsistencyError",
    "UnauthorizedToolError",
    "UnverifiedSourceError",
    "assert_safe_research_endpoint",
    "build_isolated_context",
    "compute_copy_trade_allocation",
    "compute_sha256",
    "validate_symbol_market_mapping",
]
