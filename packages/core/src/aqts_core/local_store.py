"""Unified local SQLite persistence for AQTS Web/CLI state (zero cloud-sync DB paths)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

_CLOUD_SYNC_MARKERS = (
    "google drive",
    "googledrive",
    "my drive",
    "onedrive",
    "dropbox",
    "icloud",
)


def _assert_safe_sqlite_path(path: Path) -> Path:
    resolved = path.resolve()
    lower = str(resolved).lower()
    for marker in _CLOUD_SYNC_MARKERS:
        if marker in lower:
            raise ValueError(
                f"Refusing to open active SQLite database inside cloud-sync directory: {resolved}"
            )
    return resolved


class LocalStateStore:
    """WAL-mode SQLite store for watchlist, experiments, AI runs, portfolio, scheduler, and risk."""

    SCHEMA_VERSION = 1

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = _assert_safe_sqlite_path(Path(db_path))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watchlist (
                    symbol TEXT PRIMARY KEY,
                    market TEXT NOT NULL,
                    name TEXT NOT NULL,
                    base_price TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'SYNTHETIC',
                    created_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS experiments (
                    run_id TEXT PRIMARY KEY,
                    created_at_utc TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    symbols_json TEXT NOT NULL,
                    origin_tag TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ai_research_runs (
                    workflow_id TEXT PRIMARY KEY,
                    created_at_utc TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    research_goal TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    model_is_mock INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_runs (
                    opt_id TEXT PRIMARY KEY,
                    created_at_utc TEXT NOT NULL,
                    method TEXT NOT NULL,
                    symbols_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scheduler_jobs (
                    job_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    result_json TEXT,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS risk_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_utc TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS custom_strategies (
                    strategy_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    current_version INTEGER NOT NULL,
                    spec_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS custom_strategy_versions (
                    strategy_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    spec_json TEXT NOT NULL,
                    change_note TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    PRIMARY KEY (strategy_id, version),
                    FOREIGN KEY (strategy_id)
                        REFERENCES custom_strategies(strategy_id) ON DELETE CASCADE
                );
                """
            )
            row = conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?",
                (self.SCHEMA_VERSION,),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at_utc) VALUES (?, ?)",
                    (self.SCHEMA_VERSION, datetime.now(UTC).isoformat()),
                )

    # --- Watchlist ---
    def ensure_default_watchlist(self, defaults: list[dict[str, str]]) -> None:
        with self._connect() as conn:
            cnt = int(conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0])
            if cnt == 0:
                now = datetime.now(UTC).isoformat()
                for item in defaults:
                    conn.execute(
                        "INSERT OR IGNORE INTO watchlist "
                        "(symbol, market, name, base_price, source, created_at_utc) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            item["symbol"],
                            item["market"],
                            item["name"],
                            item["base_price"],
                            item.get("source", "SYNTHETIC"),
                            now,
                        ),
                    )

    def list_watchlist(self) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT symbol, market, name, base_price, source "
                "FROM watchlist ORDER BY created_at_utc ASC, symbol ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_watchlist(
        self,
        symbol: str,
        market: str,
        name: str,
        base_price: str,
        source: str = "SYNTHETIC",
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO watchlist (symbol, market, name, base_price, source, created_at_utc) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(symbol) DO UPDATE SET "
                "market=excluded.market, name=excluded.name, "
                "base_price=excluded.base_price, source=excluded.source",
                (symbol, market, name, base_price, source, now),
            )

    def delete_watchlist(self, symbol: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol,))

    # --- Experiments ---
    def save_experiment(self, run_id: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO experiments "
                "(run_id, created_at_utc, strategy_id, symbols_json, origin_tag, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    str(payload.get("created_at_utc", datetime.now(UTC).isoformat())),
                    str(payload.get("request", {}).get("strategy_id", "unknown")),
                    json.dumps(payload.get("request", {}).get("symbols", [])),
                    str(payload.get("origin_tag", "SYNTHETIC")),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )

    def get_experiment(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM experiments WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            return dict(json.loads(str(row["payload_json"])))

    def list_experiments(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM experiments ORDER BY created_at_utc DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                rec: dict[str, Any] = json.loads(str(r["payload_json"]))
                out.append(
                    {
                        "run_id": rec["run_id"],
                        "created_at_utc": rec["created_at_utc"],
                        "strategy_id": rec["request"]["strategy_id"],
                        "symbols": rec["request"]["symbols"],
                        "origin_tag": rec.get("origin_tag", "SYNTHETIC"),
                        "final_nav": rec["metrics"]["final_nav"],
                        "cumulative_return_pct": rec["metrics"]["cumulative_return_pct"],
                        "max_drawdown_pct": rec["metrics"]["max_drawdown_pct"],
                        "sharpe_ratio": rec["metrics"].get("sharpe_ratio", "N/A"),
                    }
                )
            return out

    def count_experiments(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0])

    # --- AI Research ---
    def save_ai_run(self, workflow_id: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO ai_research_runs "
                "(workflow_id, created_at_utc, symbol, research_goal, verdict, "
                "model_is_mock, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    workflow_id,
                    str(payload.get("created_at_utc", datetime.now(UTC).isoformat())),
                    str(payload.get("symbol", "")),
                    str(payload.get("research_goal", "")),
                    str(payload.get("verdict", "")),
                    1 if payload.get("model_is_mock", True) else 0,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )

    def list_ai_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM ai_research_runs ORDER BY created_at_utc DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(json.loads(str(r["payload_json"]))) for r in rows]

    # --- Portfolio ---
    def save_portfolio_run(self, opt_id: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO portfolio_runs "
                "(opt_id, created_at_utc, method, symbols_json, payload_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    opt_id,
                    str(payload.get("created_at_utc", datetime.now(UTC).isoformat())),
                    str(payload.get("method", "")),
                    json.dumps(payload.get("symbols", [])),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )

    def list_portfolio_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM portfolio_runs ORDER BY created_at_utc DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(json.loads(str(r["payload_json"]))) for r in rows]

    # --- Scheduler Jobs ---
    def save_job(
        self,
        job_id: str,
        name: str,
        task_type: str,
        status: str,
        payload: dict[str, Any],
        result: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO scheduler_jobs "
                "(job_id, name, task_type, status, payload_json, result_json, updated_at_utc) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    name,
                    task_type,
                    status,
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    datetime.now(UTC).isoformat(),
                ),
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT job_id, name, task_type, status, payload_json, result_json, updated_at_utc "
                "FROM scheduler_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "job_id": str(row["job_id"]),
                "name": str(row["name"]),
                "task_type": str(row["task_type"]),
                "status": str(row["status"]),
                "payload": json.loads(str(row["payload_json"])),
                "result": json.loads(str(row["result_json"])) if row["result_json"] else None,
                "updated_at_utc": str(row["updated_at_utc"]),
            }

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT job_id, name, task_type, status, payload_json, result_json, updated_at_utc "
                "FROM scheduler_jobs ORDER BY updated_at_utc DESC"
            ).fetchall()
            return [
                {
                    "job_id": str(r["job_id"]),
                    "name": str(r["name"]),
                    "task_type": str(r["task_type"]),
                    "status": str(r["status"]),
                    "payload": json.loads(str(r["payload_json"])),
                    "result": json.loads(str(r["result_json"])) if r["result_json"] else None,
                    "updated_at_utc": str(r["updated_at_utc"]),
                }
                for r in rows
            ]

    # --- Risk Audit ---
    def record_risk_event(self, event_type: str, detail: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO risk_audit_log (timestamp_utc, event_type, detail_json) "
                "VALUES (?, ?, ?)",
                (
                    datetime.now(UTC).isoformat(),
                    event_type,
                    json.dumps(detail, ensure_ascii=False),
                ),
            )

    def list_risk_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, timestamp_utc, event_type, detail_json "
                "FROM risk_audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "id": int(r["id"]),
                    "timestamp_utc": str(r["timestamp_utc"]),
                    "event_type": str(r["event_type"]),
                    "detail": json.loads(str(r["detail_json"])),
                }
                for r in rows
            ]

    # --- Custom Strategies & Version History ---
    @staticmethod
    def _spec_sha256(spec: dict[str, Any]) -> str:
        raw = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def create_custom_strategy(
        self,
        *,
        name: str,
        description: str,
        spec: dict[str, Any],
        change_note: str = "Initial version",
        strategy_id: str | None = None,
    ) -> dict[str, Any]:
        sid = strategy_id or f"cs-{uuid4().hex[:10]}"
        now = datetime.now(UTC).isoformat()
        spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO custom_strategies "
                "(strategy_id, name, description, current_version, spec_json, "
                "created_at_utc, updated_at_utc) VALUES (?, ?, ?, 1, ?, ?, ?)",
                (sid, name, description, spec_json, now, now),
            )
            conn.execute(
                "INSERT INTO custom_strategy_versions "
                "(strategy_id, version, spec_json, change_note, created_at_utc) "
                "VALUES (?, 1, ?, ?, ?)",
                (sid, spec_json, change_note, now),
            )
        out = self.get_custom_strategy(sid)
        assert out is not None
        return out

    def update_custom_strategy(
        self,
        strategy_id: str,
        *,
        name: str,
        description: str,
        spec: dict[str, Any],
        change_note: str = "Updated parameters/rules",
    ) -> dict[str, Any] | None:
        now = datetime.now(UTC).isoformat()
        spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=False)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT current_version FROM custom_strategies WHERE strategy_id = ?",
                (strategy_id,),
            ).fetchone()
            if row is None:
                return None
            next_ver = int(row["current_version"]) + 1
            conn.execute(
                "UPDATE custom_strategies SET name = ?, description = ?, "
                "current_version = ?, spec_json = ?, updated_at_utc = ? "
                "WHERE strategy_id = ?",
                (name, description, next_ver, spec_json, now, strategy_id),
            )
            conn.execute(
                "INSERT INTO custom_strategy_versions "
                "(strategy_id, version, spec_json, change_note, created_at_utc) "
                "VALUES (?, ?, ?, ?, ?)",
                (strategy_id, next_ver, spec_json, change_note, now),
            )
        return self.get_custom_strategy(strategy_id)

    def get_custom_strategy(
        self, strategy_id: str, version: int | None = None
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT strategy_id, name, description, current_version, spec_json, "
                "created_at_utc, updated_at_utc FROM custom_strategies WHERE strategy_id = ?",
                (strategy_id,),
            ).fetchone()
            if row is None:
                return None
            target_ver = int(row["current_version"]) if version is None else int(version)
            vrow = conn.execute(
                "SELECT version, spec_json, change_note, created_at_utc "
                "FROM custom_strategy_versions WHERE strategy_id = ? AND version = ?",
                (strategy_id, target_ver),
            ).fetchone()
            if vrow is None:
                return None
            spec = json.loads(str(vrow["spec_json"]))
            return {
                "strategy_id": str(row["strategy_id"]),
                "full_strategy_id": f"custom:{row['strategy_id']}",
                "versioned_strategy_id": f"custom:{row['strategy_id']}@v{target_ver}",
                "name": str(spec.get("name", row["name"])),
                "description": str(spec.get("description", row["description"])),
                "current_version": int(row["current_version"]),
                "loaded_version": target_ver,
                "change_note": str(vrow["change_note"]),
                "spec": spec,
                "spec_sha256": self._spec_sha256(spec),
                "created_at_utc": str(row["created_at_utc"]),
                "updated_at_utc": str(row["updated_at_utc"]),
            }

    def list_custom_strategies(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT strategy_id, name, description, current_version, spec_json, "
                "created_at_utc, updated_at_utc FROM custom_strategies "
                "ORDER BY updated_at_utc DESC, strategy_id ASC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                spec = json.loads(str(r["spec_json"]))
                ver = int(r["current_version"])
                out.append(
                    {
                        "strategy_id": str(r["strategy_id"]),
                        "full_strategy_id": f"custom:{r['strategy_id']}",
                        "versioned_strategy_id": f"custom:{r['strategy_id']}@v{ver}",
                        "name": str(r["name"]),
                        "description": str(r["description"]),
                        "current_version": ver,
                        "spec": spec,
                        "spec_sha256": self._spec_sha256(spec),
                        "created_at_utc": str(r["created_at_utc"]),
                        "updated_at_utc": str(r["updated_at_utc"]),
                    }
                )
            return out

    def list_custom_strategy_versions(self, strategy_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT version, spec_json, change_note, created_at_utc "
                "FROM custom_strategy_versions WHERE strategy_id = ? "
                "ORDER BY version DESC",
                (strategy_id,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                spec = json.loads(str(r["spec_json"]))
                out.append(
                    {
                        "strategy_id": strategy_id,
                        "version": int(r["version"]),
                        "versioned_strategy_id": f"custom:{strategy_id}@v{int(r['version'])}",
                        "change_note": str(r["change_note"]),
                        "spec": spec,
                        "spec_sha256": self._spec_sha256(spec),
                        "created_at_utc": str(r["created_at_utc"]),
                    }
                )
            return out

    def duplicate_custom_strategy(
        self, strategy_id: str, new_name: str | None = None
    ) -> dict[str, Any] | None:
        src = self.get_custom_strategy(strategy_id)
        if src is None:
            return None
        spec = dict(src["spec"])
        cloned_name = (new_name or f"{src['name']} (副本)").strip()[:80]
        spec["name"] = cloned_name
        return self.create_custom_strategy(
            name=cloned_name,
            description=str(spec.get("description", src["description"])),
            spec=spec,
            change_note=f"Duplicated from {strategy_id} v{src['current_version']}",
        )

    def delete_custom_strategy(self, strategy_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM custom_strategies WHERE strategy_id = ?", (strategy_id,)
            )
            return cur.rowcount > 0
