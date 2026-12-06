"""Fail-closed pre-rollback guard with monotonic G1/G2/G3 generation detection & audit chain check."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PHASE2_READY_MARKER_FILENAME = ".phase2_schema_ready.json"

_OPEN_ORDER_STATUSES = frozenset(
    {"NEW", "NOTREPORTED", "WAITTONEW", "PARTIALFILLED", "PENDINGREPLACE", "WAITTOREPLACE", "SUBMITTED"}
)
_PHASE2_AUDIT_TABLES = frozenset(
    {
        "stop_loss_manual_holds",
        "used_approval_tokens",
        "idempotent_order_keys",
        "order_rate_window",
        "operator_auth_state",
    }
)


@dataclass(frozen=True)
class PreRollbackCheckResult:
    ok: bool
    detected_generation: str
    audit_chain_valid: bool | None
    state_dir: str
    state_mb: int
    required_mb: int
    avail_backups_mb: int | None
    avail_varlib_mb: int | None
    blockers: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "detected_generation": self.detected_generation,
            "audit_chain_valid": self.audit_chain_valid,
            "state_dir": self.state_dir,
            "state_mb": self.state_mb,
            "required_mb": self.required_mb,
            "avail_backups_mb": self.avail_backups_mb,
            "avail_varlib_mb": self.avail_varlib_mb,
            "blockers": list(self.blockers),
        }


def write_phase2_schema_ready_marker(state_dir: Path) -> Path:
    """Atomically write .phase2_schema_ready.json ONLY after all Phase 2 DB tables are initialized."""
    target_dir = Path(state_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    marker_path = target_dir / PHASE2_READY_MARKER_FILENAME
    payload = json.dumps(
        {
            "schema_generation": "v4_phase2",
            "required_dbs": [
                "modes/broker_paper/paper_oms.db",
                "modes/broker_paper/paper_auto.db",
                "safety_audit_v4.db",
            ],
            "initialized_at_utc": datetime.now(UTC).isoformat(),
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(dir=str(target_dir), prefix=".phase2_schema_ready.")
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, marker_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return marker_path


def _compute_dir_size_mb(root: Path) -> int:
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"state_dir does not exist or is not a directory: {root}")
    total_bytes = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fname in filenames:
            fpath = Path(dirpath) / fname
            total_bytes += int(os.lstat(fpath).st_size)
    return max(1, int(math.ceil(total_bytes / (1024 * 1024))))


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    with db_path.open("rb") as fh:
        magic = fh.read(16)
    if magic != b"SQLite format 3\x00":
        raise sqlite3.DatabaseError(f"invalid SQLite file header in {db_path.name}")
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _list_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def _require_tables(
    conn: sqlite3.Connection, db_label: str, tables: tuple[str, ...]
) -> tuple[set[str], list[str]]:
    present = _list_tables(conn)
    missing = [f"MISSING_REQUIRED_TABLE:{db_label}:{tbl}" for tbl in tables if tbl not in present]
    return present, missing


def _verify_audit_chain_readonly(conn: sqlite3.Connection) -> tuple[bool, int, str | None]:
    """Read-only verification using identical SHA-256 hash chain rules as ImmutableAuditStore."""
    rows = conn.execute(
        "SELECT seq, audit_id, created_at_utc, event_type, actor, severity, payload_json, prev_hash, record_hash "
        "FROM immutable_audit_log ORDER BY seq ASC"
    ).fetchall()
    expected_prev = "GENESIS"
    for r in rows:
        if r["prev_hash"] != expected_prev:
            return False, len(rows), f"seq={r['seq']} prev_hash mismatch"
        digest_input = (
            f"{r['prev_hash']}|{r['audit_id']}|{r['created_at_utc']}|"
            f"{r['event_type']}|{r['actor']}|{r['severity']}|{r['payload_json']}"
        )
        expected_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
        if r["record_hash"] != expected_hash:
            return False, len(rows), f"seq={r['seq']} record_hash mismatch"
        expected_prev = r["record_hash"]
    return True, len(rows), None


def _is_connection_refused(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ConnectionRefusedError):
            return True
        if isinstance(reason, OSError) and reason.errno == errno.ECONNREFUSED:
            return True
    if isinstance(exc, OSError) and exc.errno == errno.ECONNREFUSED:
        return True
    msg = str(exc).lower()
    return "connection refused" in msg or "errno 111" in msg


def _check_oms_db(db_path: Path, db_label: str, *, require_pending_table: bool) -> list[str]:
    blockers: list[str] = []
    required: tuple[str, ...] = (
        ("positions", "order_intents", "pending_broker_executions")
        if require_pending_table
        else ("positions", "order_intents")
    )
    try:
        with closing(_open_readonly_sqlite(db_path)) as conn:
            present, missing = _require_tables(conn, db_label, required)
            blockers.extend(missing)
            if "positions" in present:
                pos_rows = conn.execute(
                    "SELECT account_id, symbol, quantity FROM positions WHERE quantity != 0"
                ).fetchall()
                if pos_rows:
                    blockers.append(f"UNCLOSED_POSITIONS:{db_label}:{[dict(r) for r in pos_rows]}")
            if "order_intents" in present:
                ord_rows = conn.execute(
                    """
                    SELECT client_order_id, symbol, side, requested_qty, filled_qty, state
                    FROM order_intents
                    WHERE state IN ('INTENT', 'SUBMITTED_LOCAL', 'PARTIALLY_FILLED', 'UNKNOWN_FROZEN')
                    """
                ).fetchall()
                if ord_rows:
                    blockers.append(
                        f"INFLIGHT_ORDER_INTENTS:{db_label}:{[dict(r) for r in ord_rows]}"
                    )
            if require_pending_table and "pending_broker_executions" in present:
                pend_rows = conn.execute(
                    "SELECT trade_id, order_id, symbol, quantity FROM pending_broker_executions"
                ).fetchall()
                if pend_rows:
                    blockers.append(
                        f"PENDING_BROKER_EXECUTIONS:{db_label}:{[dict(r) for r in pend_rows]}"
                    )
    except Exception as exc:
        blockers.append(f"DB_OPEN_OR_QUERY_ERROR:{db_label}:{type(exc).__name__}:{exc}")
    return blockers


def _check_paper_auto_db(db_path: Path) -> list[str]:
    blockers: list[str] = []
    try:
        with closing(_open_readonly_sqlite(db_path)) as conn:
            present, missing = _require_tables(conn, "paper_auto.db", ("paper_auto_orders",))
            blockers.extend(missing)
            if "paper_auto_orders" in present:
                pa_rows = conn.execute(
                    """
                    SELECT id, intent_id, broker_order_id, symbol, side, quantity, status
                    FROM paper_auto_orders
                    WHERE UPPER(REPLACE(status, '_', '')) IN (
                        'NEW', 'NOTREPORTED', 'WAITTONEW', 'PARTIALFILLED',
                        'PENDINGREPLACE', 'WAITTOREPLACE', 'SUBMITTED'
                    )
                    """
                ).fetchall()
                if pa_rows:
                    blockers.append(
                        f"OPEN_PAPER_AUTO_ORDERS:paper_auto.db:{[dict(r) for r in pa_rows]}"
                    )
    except Exception as exc:
        blockers.append(f"DB_OPEN_OR_QUERY_ERROR:paper_auto.db:{type(exc).__name__}:{exc}")
    return blockers


def _check_aqts_state_db(db_path: Path) -> list[str]:
    try:
        with closing(_open_readonly_sqlite(db_path)) as conn:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return []
    except Exception as exc:
        return [f"DB_OPEN_OR_QUERY_ERROR:aqts_state.db:{type(exc).__name__}:{exc}"]


def _check_safety_audit_db(
    db_path: Path, *, require_manual_holds: bool
) -> tuple[bool | None, list[str]]:
    blockers: list[str] = []
    chain_ok: bool | None = None
    required: tuple[str, ...] = (
        ("immutable_audit_log", "safety_state", "stop_loss_manual_holds")
        if require_manual_holds
        else ("immutable_audit_log", "safety_state")
    )
    try:
        with closing(_open_readonly_sqlite(db_path)) as conn:
            present, missing = _require_tables(conn, "safety_audit_v4.db", required)
            blockers.extend(missing)
            if "immutable_audit_log" in present:
                ok, _cnt, err_detail = _verify_audit_chain_readonly(conn)
                chain_ok = ok
                if not ok:
                    blockers.append(f"AUDIT_CHAIN_INVALID:safety_audit_v4.db:{err_detail}")
            if require_manual_holds and "stop_loss_manual_holds" in present:
                hold_rows = conn.execute(
                    "SELECT symbol, reason FROM stop_loss_manual_holds"
                ).fetchall()
                if hold_rows:
                    blockers.append(
                        f"STOP_LOSS_MANUAL_HOLDS:safety_audit_v4.db:{[dict(r) for r in hold_rows]}"
                    )
    except Exception as exc:
        blockers.append(f"DB_OPEN_OR_QUERY_ERROR:safety_audit_v4.db:{type(exc).__name__}:{exc}")
    return chain_ok, blockers


def run_pre_rollback_check(
    *,
    state_dir: Path,
    backups_dir: Path,
    varlib_dir: Path,
    sidecar_url: str = "http://127.0.0.1:8013",
    skip_sidecar_systemd_check: bool = False,
    min_required_mb: int = 200,
) -> PreRollbackCheckResult:
    """Run fail-closed pre-rollback checks across disk, G1/G2/G3 state DBs/schemas, and live sidecar."""
    blockers: list[str] = []
    resolved_state = Path(state_dir)
    resolved_backups = Path(backups_dir)
    resolved_varlib = Path(varlib_dir)

    state_mb = 0
    required_mb = max(1, int(min_required_mb))
    avail_backups_mb: int | None = None
    avail_varlib_mb: int | None = None

    # 1) Disk space check (fail-closed)
    try:
        state_mb = _compute_dir_size_mb(resolved_state)
        required_mb = max(state_mb * 3, int(min_required_mb))
    except Exception as exc:
        blockers.append(f"STATE_DIR_SIZE_CHECK_FAILED:{type(exc).__name__}:{exc}")

    try:
        avail_backups_mb = int(shutil.disk_usage(resolved_backups).free // (1024 * 1024))
    except Exception as exc:
        blockers.append(f"DISK_USAGE_FAILED:backups_dir:{type(exc).__name__}:{exc}")

    try:
        avail_varlib_mb = int(shutil.disk_usage(resolved_varlib).free // (1024 * 1024))
    except Exception as exc:
        blockers.append(f"DISK_USAGE_FAILED:varlib_dir:{type(exc).__name__}:{exc}")

    if avail_backups_mb is not None and avail_backups_mb < required_mb:
        blockers.append(
            f"INSUFFICIENT_DISK_SPACE:backups_dir({resolved_backups}):avail={avail_backups_mb}MB<required={required_mb}MB"
        )
    if avail_varlib_mb is not None and avail_varlib_mb < required_mb:
        blockers.append(
            f"INSUFFICIENT_DISK_SPACE:varlib_dir({resolved_varlib}):avail={avail_varlib_mb}MB<required={required_mb}MB"
        )

    # 2) Monotonic generation detection (G3 OR lock-in -> G2 -> G1 -> G0)
    marker_path = resolved_state / PHASE2_READY_MARKER_FILENAME
    marker_exists = marker_path.exists()
    if marker_exists:
        try:
            marker_obj = json.loads(marker_path.read_text(encoding="utf-8"))
            if not isinstance(marker_obj, dict) or marker_obj.get("schema_generation") != "v4_phase2":
                blockers.append("CORRUPT_PHASE2_MARKER:invalid_schema_generation")
        except Exception as exc:
            blockers.append(f"CORRUPT_PHASE2_MARKER:{type(exc).__name__}:{exc}")

    oms_db = resolved_state / "modes" / "broker_paper" / "paper_oms.db"
    pa_db = resolved_state / "modes" / "broker_paper" / "paper_auto.db"
    aud_db = resolved_state / "safety_audit_v4.db"
    aqts_db = resolved_state / "aqts_state.db"
    legacy_oms_db = resolved_state / "local_oms.db"

    has_phase2_audit_tables = False
    if aud_db.exists():
        try:
            with closing(_open_readonly_sqlite(aud_db)) as conn:
                if _list_tables(conn) & _PHASE2_AUDIT_TABLES:
                    has_phase2_audit_tables = True
        except Exception:
            # Will be reported cleanly by _check_safety_audit_db below
            pass

    audit_chain_valid: bool | None = None
    if marker_exists or oms_db.exists() or has_phase2_audit_tables:
        detected_generation = "G3:v4_phase2"
        blockers.extend(_check_aqts_state_db(aqts_db))
        blockers.extend(_check_oms_db(oms_db, "paper_oms.db", require_pending_table=True))
        blockers.extend(_check_paper_auto_db(pa_db))
        audit_chain_valid, aud_blockers = _check_safety_audit_db(aud_db, require_manual_holds=True)
        blockers.extend(aud_blockers)
    elif aud_db.exists():
        detected_generation = "G2:v4_stage1c"
        blockers.extend(_check_aqts_state_db(aqts_db))
        blockers.extend(_check_paper_auto_db(pa_db))
        audit_chain_valid, aud_blockers = _check_safety_audit_db(aud_db, require_manual_holds=False)
        blockers.extend(aud_blockers)
        if legacy_oms_db.exists():
            blockers.extend(_check_oms_db(legacy_oms_db, "local_oms.db", require_pending_table=False))
    elif aqts_db.exists() and pa_db.exists():
        detected_generation = "G1:v2_pre_v4"
        blockers.extend(_check_aqts_state_db(aqts_db))
        blockers.extend(_check_paper_auto_db(pa_db))
        blockers.extend(_check_oms_db(legacy_oms_db, "local_oms.db", require_pending_table=False))
    else:
        detected_generation = "G0:invalid_or_incomplete"
        blockers.append(
            "UNRECOGNIZED_OR_INCOMPLETE_STATE_DIR:missing_baseline_databases(aqts_state.db,paper_auto.db)"
        )

    # 3) Live sidecar check (fail-closed)
    systemd_state = "skipped"
    if not skip_sidecar_systemd_check:
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", "aqts-paper-trade-sidecar.service"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            systemd_state = (proc.stdout or proc.stderr or "").strip().lower() or f"rc={proc.returncode}"
        except Exception as exc:
            blockers.append(f"SIDECAR_CHECK_FAILED:systemctl:{type(exc).__name__}:{exc}")
            systemd_state = "error"

    acct_url = f"{sidecar_url.rstrip('/')}/v1/paper/account"
    try:
        with urllib.request.urlopen(acct_url, timeout=2.0) as resp:
            if resp.status != 200:
                blockers.append(f"SIDECAR_CHECK_FAILED:http_status={resp.status}")
            else:
                acct = json.loads(resp.read().decode("utf-8"))
                if not isinstance(acct, dict):
                    blockers.append("SIDECAR_CHECK_FAILED:non_dict_account_payload")
                else:
                    live_pos = [
                        p
                        for p in (acct.get("positions") or [])
                        if int(float(p.get("quantity", 0))) != 0
                    ]
                    live_ords = [
                        o
                        for o in (acct.get("today_orders") or [])
                        if str(o.get("status", "")).upper().replace("_", "") in _OPEN_ORDER_STATUSES
                    ]
                    if live_pos:
                        blockers.append(f"SIDECAR_LIVE_POSITIONS:{live_pos}")
                    if live_ords:
                        blockers.append(f"SIDECAR_LIVE_OPEN_ORDERS:{live_ords}")
    except Exception as exc:
        if _is_connection_refused(exc):
            if not skip_sidecar_systemd_check and systemd_state in {"active", "activating"}:
                blockers.append(
                    f"SIDECAR_CHECK_FAILED:systemd_state={systemd_state}_but_http_unreachable:{exc}"
                )
        else:
            blockers.append(f"SIDECAR_CHECK_FAILED:http_error:{type(exc).__name__}:{exc}")

    return PreRollbackCheckResult(
        ok=len(blockers) == 0,
        detected_generation=detected_generation,
        audit_chain_valid=audit_chain_valid,
        state_dir=str(resolved_state),
        state_mb=state_mb,
        required_mb=required_mb,
        avail_backups_mb=avail_backups_mb,
        avail_varlib_mb=avail_varlib_mb,
        blockers=tuple(blockers),
    )


def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AQTS fail-closed pre-rollback check for broker_paper ledger, G1/G2/G3 schemas, disk & sidecar."
    )
    parser.add_argument("--state-dir", default="/var/lib/aqts")
    parser.add_argument("--backups-dir", default="/var/backups")
    parser.add_argument("--varlib-dir", default="/var/lib")
    parser.add_argument("--sidecar-url", default="http://127.0.0.1:8013")
    parser.add_argument("--skip-sidecar-systemd-check", action="store_true")
    parser.add_argument("--min-required-mb", type=int, default=200)
    args = parser.parse_args(argv)

    res = run_pre_rollback_check(
        state_dir=Path(args.state_dir),
        backups_dir=Path(args.backups_dir),
        varlib_dir=Path(args.varlib_dir),
        sidecar_url=args.sidecar_url,
        skip_sidecar_systemd_check=bool(args.skip_sidecar_systemd_check),
        min_required_mb=int(args.min_required_mb),
    )
    if res.ok:
        print("PRE_ROLLBACK_CHECK_PASSED", json.dumps(res.to_dict(), ensure_ascii=False))
        return 0
    print(
        "ABORT: PRE_ROLLBACK_CHECK_FAILED (fail-closed; refusing rollback):",
        file=sys.stderr,
    )
    print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
