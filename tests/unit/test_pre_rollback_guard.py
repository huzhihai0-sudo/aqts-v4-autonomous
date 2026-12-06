"""Fail-closed tests for pre_rollback_guard (G0/G1/G2/G3 generations, audit chain, OR lock-in, & disk)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from aqts_api.app import create_app
from aqts_trading.pre_rollback_guard import PHASE2_READY_MARKER_FILENAME, run_pre_rollback_check


def _create_empty_sqlite(path: Path, ddl: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(path)) as conn:
        conn.executescript(ddl)
        conn.commit()


def _seed_g1_state(root: Path) -> None:
    _create_empty_sqlite(root / "aqts_state.db", "CREATE TABLE IF NOT EXISTS schema_migrations (v INT);")
    _create_empty_sqlite(
        root / "modes" / "broker_paper" / "paper_auto.db",
        "CREATE TABLE IF NOT EXISTS paper_auto_orders (id INTEGER PRIMARY KEY, intent_id TEXT, broker_order_id TEXT, symbol TEXT, side TEXT, quantity INTEGER, status TEXT);",
    )
    _create_empty_sqlite(
        root / "local_oms.db",
        """
        CREATE TABLE IF NOT EXISTS positions (account_id TEXT, symbol TEXT, quantity INTEGER);
        CREATE TABLE IF NOT EXISTS order_intents (client_order_id TEXT, symbol TEXT, side TEXT, requested_qty INTEGER, filled_qty INTEGER, state TEXT);
        """,
    )


def _seed_g2_audit_db(root: Path, *, tamper: bool = False) -> None:
    aud_db = root / "safety_audit_v4.db"
    _create_empty_sqlite(
        aud_db,
        """
        CREATE TABLE IF NOT EXISTS safety_state (id INTEGER PRIMARY KEY, policy_json TEXT);
        CREATE TABLE IF NOT EXISTS immutable_audit_log (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            audit_id TEXT,
            created_at_utc TEXT,
            event_type TEXT,
            actor TEXT,
            severity TEXT,
            payload_json TEXT,
            prev_hash TEXT,
            record_hash TEXT
        );
        """,
    )
    payload_json = json.dumps({"ok": True}, sort_keys=True)
    digest_input = f"GENESIS|AUD-001|2026-12-05T12:00:00+00:00|POLICY_UPDATED|operator|INFO|{payload_json}"
    rec_hash = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
    if tamper:
        rec_hash = "0" * 64
    with sqlite3.connect(str(aud_db)) as conn:
        conn.execute("INSERT INTO safety_state (id, policy_json) VALUES (1, '{}')")
        conn.execute(
            "INSERT INTO immutable_audit_log (audit_id, created_at_utc, event_type, actor, severity, payload_json, prev_hash, record_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("AUD-001", "2026-12-05T12:00:00+00:00", "POLICY_UPDATED", "operator", "INFO", payload_json, "GENESIS", rec_hash),
        )
        conn.commit()


def test_pre_rollback_guard_g3_clean_state_writes_marker_and_passes(tmp_path: Path) -> None:
    st_dir = tmp_path / "clean_g3"
    backups_dir = tmp_path / "backups"
    varlib_dir = tmp_path / "varlib"
    backups_dir.mkdir()
    varlib_dir.mkdir()

    create_app(state_dir=st_dir)
    assert (st_dir / PHASE2_READY_MARKER_FILENAME).exists()

    res = run_pre_rollback_check(
        state_dir=st_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res.ok is True, res.blockers
    assert res.detected_generation == "G3:v4_phase2"
    assert res.audit_chain_valid is True
    assert res.blockers == ()


def test_pre_rollback_guard_g0_g1_g2_and_audit_chain_verification(tmp_path: Path) -> None:
    backups_dir = tmp_path / "backups"
    varlib_dir = tmp_path / "varlib"
    backups_dir.mkdir()
    varlib_dir.mkdir()

    # G0: empty dir -> MUST fail closed
    empty_dir = tmp_path / "g0_empty"
    (empty_dir / "modes" / "broker_paper").mkdir(parents=True)
    res_g0 = run_pre_rollback_check(
        state_dir=empty_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_g0.ok is False
    assert res_g0.detected_generation == "G0:invalid_or_incomplete"

    # G1: pre-v4 baseline -> passes with G1:v2_pre_v4
    g1_dir = tmp_path / "g1_state"
    _seed_g1_state(g1_dir)
    res_g1 = run_pre_rollback_check(
        state_dir=g1_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_g1.ok is True, res_g1.blockers
    assert res_g1.detected_generation == "G1:v2_pre_v4"

    # G2: Stage 1C with valid SHA-256 chain -> passes with G2:v4_stage1c
    g2_dir = tmp_path / "g2_state"
    _seed_g1_state(g2_dir)
    _seed_g2_audit_db(g2_dir, tamper=False)
    res_g2 = run_pre_rollback_check(
        state_dir=g2_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_g2.ok is True, res_g2.blockers
    assert res_g2.detected_generation == "G2:v4_stage1c"
    assert res_g2.audit_chain_valid is True

    # G2 tampered hash chain -> MUST fail closed
    g2_bad = tmp_path / "g2_tampered"
    _seed_g1_state(g2_bad)
    _seed_g2_audit_db(g2_bad, tamper=True)
    res_g2_bad = run_pre_rollback_check(
        state_dir=g2_bad,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_g2_bad.ok is False
    assert res_g2_bad.detected_generation == "G2:v4_stage1c"
    assert res_g2_bad.audit_chain_valid is False
    assert any("AUDIT_CHAIN_INVALID" in b for b in res_g2_bad.blockers)


def test_pre_rollback_guard_g3_or_lock_in_and_corruption_checks(tmp_path: Path) -> None:
    backups_dir = tmp_path / "backups"
    varlib_dir = tmp_path / "varlib"
    backups_dir.mkdir()
    varlib_dir.mkdir()

    # 1) G3 lock-in via marker: delete paper_oms.db while marker exists -> STILL G3 and aborts!
    dir_a = tmp_path / "g3_del_oms_keep_marker"
    create_app(state_dir=dir_a)
    (dir_a / "modes" / "broker_paper" / "paper_oms.db").unlink()
    res_a = run_pre_rollback_check(
        state_dir=dir_a,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_a.ok is False
    assert res_a.detected_generation == "G3:v4_phase2"
    assert any("DB_OPEN_OR_QUERY_ERROR:paper_oms.db" in b for b in res_a.blockers)

    # 2) G3 lock-in via audit table: delete BOTH marker and paper_oms.db while Phase 2 audit tables remain -> STILL G3 and aborts!
    dir_b = tmp_path / "g3_del_marker_and_oms"
    create_app(state_dir=dir_b)
    (dir_b / PHASE2_READY_MARKER_FILENAME).unlink()
    (dir_b / "modes" / "broker_paper" / "paper_oms.db").unlink()
    res_b = run_pre_rollback_check(
        state_dir=dir_b,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_b.ok is False
    assert res_b.detected_generation == "G3:v4_phase2"
    assert any("DB_OPEN_OR_QUERY_ERROR:paper_oms.db" in b for b in res_b.blockers)

    # 3) Dropped table in paper_oms.db -> G3 abort
    dropped_dir = tmp_path / "g3_dropped_tbl"
    create_app(state_dir=dropped_dir)
    with sqlite3.connect(str(dropped_dir / "modes" / "broker_paper" / "paper_oms.db")) as conn:
        conn.execute("DROP TABLE positions")
        conn.commit()
    res_drop = run_pre_rollback_check(
        state_dir=dropped_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_drop.ok is False
    assert res_drop.detected_generation == "G3:v4_phase2"
    assert "MISSING_REQUIRED_TABLE:paper_oms.db:positions" in res_drop.blockers

    # 4) Corrupt SQLite header -> G3 abort
    corrupt_dir = tmp_path / "g3_corrupt"
    create_app(state_dir=corrupt_dir)
    (corrupt_dir / "modes" / "broker_paper" / "paper_oms.db").write_bytes(b"NOT_SQLITE_GARBAGE")
    res_corrupt = run_pre_rollback_check(
        state_dir=corrupt_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_corrupt.ok is False
    assert res_corrupt.detected_generation == "G3:v4_phase2"
    assert any("DB_OPEN_OR_QUERY_ERROR:paper_oms.db" in b for b in res_corrupt.blockers)


def test_pre_rollback_guard_blocks_unclosed_positions_inflight_orders_and_low_disk(
    tmp_path: Path,
) -> None:
    st_dir = tmp_path / "dirty_g3"
    backups_dir = tmp_path / "backups"
    varlib_dir = tmp_path / "varlib"
    backups_dir.mkdir()
    varlib_dir.mkdir()

    create_app(state_dir=st_dir)
    oms_db = st_dir / "modes" / "broker_paper" / "paper_oms.db"
    with sqlite3.connect(str(oms_db)) as conn:
        conn.execute(
            """
            INSERT INTO positions (account_id, symbol, market, currency, quantity, avg_cost, realized_pnl)
            VALUES ('PAPER_001', 'AAPL.US', 'US', 'USD', 10, '180.00', '0.00')
            """
        )
        conn.execute(
            """
            INSERT INTO order_intents (
                client_order_id, account_id, symbol, market, currency, side,
                requested_qty, filled_qty, price, state, strategy_id, created_at_utc, reason
            ) VALUES (
                'ORD-TEST-INFLIGHT-1', 'PAPER_001', 'MSFT.US', 'US', 'USD', 'BUY',
                5, 0, '400.00', 'SUBMITTED_LOCAL', 'trend_v1', '2026-12-05T15:00:00Z', 'test'
            )
            """
        )
        conn.commit()

    res_dirty = run_pre_rollback_check(
        state_dir=st_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=1,
    )
    assert res_dirty.ok is False
    assert res_dirty.detected_generation == "G3:v4_phase2"
    assert any("UNCLOSED_POSITIONS:paper_oms.db" in b and "AAPL.US" in b for b in res_dirty.blockers)
    assert any("INFLIGHT_ORDER_INTENTS:paper_oms.db" in b and "ORD-TEST-INFLIGHT-1" in b for b in res_dirty.blockers)

    res_disk = run_pre_rollback_check(
        state_dir=st_dir,
        backups_dir=backups_dir,
        varlib_dir=varlib_dir,
        sidecar_url="http://127.0.0.1:18999",
        skip_sidecar_systemd_check=True,
        min_required_mb=999_999_999,
    )
    assert res_disk.ok is False
    assert any("INSUFFICIENT_DISK_SPACE" in b for b in res_disk.blockers)
