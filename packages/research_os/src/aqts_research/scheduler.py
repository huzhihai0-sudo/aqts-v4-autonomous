"""Local research task queue, SQLite persistence, and strategy drift monitor."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from aqts_core.types import require_decimal, require_tz_aware
from aqts_data.storage_guard import assert_safe_local_db_path


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    PAUSED = "PAUSED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


def _make_unregistered_task(job_id: str, task_name: str) -> Callable[[], dict[str, object]]:
    def _missing_task() -> dict[str, object]:
        raise RuntimeError(
            f"No callable registered for restored job {job_id!r} (task_name={task_name!r})."
        )

    return _missing_task


@dataclass
class ResearchJob:
    job_id: str
    priority: int
    task_fn: Callable[[], dict[str, object]]
    max_retries: int = 1
    status: JobStatus = JobStatus.QUEUED
    attempts: int = 0
    result: dict[str, object] | None = None
    error: str | None = None
    task_name: str = ""
    updated_at_utc: str = ""


@dataclass
class LocalResearchScheduler:
    """Priority queue scheduler with retry, cancel, deterministic clock, and SQLite persistence."""

    max_concurrency: int = 1
    jobs: list[ResearchJob] = field(default_factory=list)
    logs: list[dict[str, str]] = field(default_factory=list)
    db_path: Path | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    task_registry: dict[str, Callable[[], dict[str, object]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.db_path is not None:
            safe_path = assert_safe_local_db_path(self.db_path)
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = safe_path
            self._init_db()
            if not self.jobs and not self.logs:
                self._load_from_db()

    def _now_iso(self) -> str:
        now = self.clock()
        require_tz_aware(now, "clock()")
        return now.isoformat()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path is None:
            raise RuntimeError("SQLite connection requested without db_path configured.")
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_scheduler_jobs (
                    job_id TEXT PRIMARY KEY,
                    priority INTEGER NOT NULL,
                    task_name TEXT NOT NULL,
                    max_retries INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    result_json TEXT,
                    error TEXT,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_scheduler_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_utc TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                """
            )

    def _load_from_db(self) -> None:
        with closing(self._connect()) as conn:
            job_rows = conn.execute(
                """
                SELECT job_id, priority, task_name, max_retries, status, attempts,
                       result_json, error, updated_at_utc
                FROM research_scheduler_jobs
                ORDER BY priority ASC, rowid ASC
                """
            ).fetchall()
            log_rows = conn.execute(
                """
                SELECT timestamp_utc, job_id, message
                FROM research_scheduler_logs
                ORDER BY id ASC
                """
            ).fetchall()

        for row in job_rows:
            job_id = str(row["job_id"])
            task_name = str(row["task_name"])
            task_fn = self.task_registry.get(task_name) or _make_unregistered_task(
                job_id, task_name
            )
            raw_result = row["result_json"]
            parsed_result: dict[str, object] | None = (
                json.loads(str(raw_result)) if raw_result is not None else None
            )
            self.jobs.append(
                ResearchJob(
                    job_id=job_id,
                    priority=int(row["priority"]),
                    task_fn=task_fn,
                    max_retries=int(row["max_retries"]),
                    status=JobStatus(str(row["status"])),
                    attempts=int(row["attempts"]),
                    result=parsed_result,
                    error=str(row["error"]) if row["error"] is not None else None,
                    task_name=task_name,
                    updated_at_utc=str(row["updated_at_utc"]),
                )
            )
        for row in log_rows:
            self.logs.append(
                {
                    "timestamp_utc": str(row["timestamp_utc"]),
                    "job_id": str(row["job_id"]),
                    "message": str(row["message"]),
                }
            )

    def _persist_job(self, job: ResearchJob) -> None:
        if self.db_path is None:
            return
        result_json = (
            json.dumps(job.result, ensure_ascii=False, default=str)
            if job.result is not None
            else None
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO research_scheduler_jobs (
                    job_id, priority, task_name, max_retries, status, attempts,
                    result_json, error, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    priority = excluded.priority,
                    task_name = excluded.task_name,
                    max_retries = excluded.max_retries,
                    status = excluded.status,
                    attempts = excluded.attempts,
                    result_json = excluded.result_json,
                    error = excluded.error,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    job.job_id,
                    job.priority,
                    job.task_name,
                    job.max_retries,
                    job.status.value,
                    job.attempts,
                    result_json,
                    job.error,
                    job.updated_at_utc,
                ),
            )

    def register_task(self, task_name: str, task_fn: Callable[[], dict[str, object]]) -> None:
        """Register or rebind a named task callable for restored queued jobs."""
        self.task_registry[task_name] = task_fn
        for job in self.jobs:
            if job.task_name == task_name and job.status == JobStatus.QUEUED:
                job.task_fn = task_fn

    def submit(self, job: ResearchJob) -> None:
        if not job.task_name:
            job.task_name = getattr(job.task_fn, "__name__", "anonymous_task")
        now_iso = self._now_iso()
        job.updated_at_utc = now_iso
        self.jobs.append(job)
        self.jobs.sort(key=lambda j: j.priority)
        self._persist_job(job)
        self._log(job.job_id, "QUEUED", timestamp_utc=now_iso)

    def pause_job(self, job_id: str) -> bool:
        for j in self.jobs:
            if j.job_id == job_id and j.status == JobStatus.QUEUED:
                now_iso = self._now_iso()
                j.status = JobStatus.PAUSED
                j.updated_at_utc = now_iso
                self._persist_job(j)
                self._log(job_id, "PAUSED", timestamp_utc=now_iso)
                return True
        return False

    def resume_job(self, job_id: str) -> bool:
        for j in self.jobs:
            if j.job_id == job_id and j.status == JobStatus.PAUSED:
                now_iso = self._now_iso()
                j.status = JobStatus.QUEUED
                j.updated_at_utc = now_iso
                self._persist_job(j)
                self._log(job_id, "RESUMED", timestamp_utc=now_iso)
                return True
        return False

    def cancel(self, job_id: str) -> bool:
        for j in self.jobs:
            if j.job_id == job_id and j.status in (JobStatus.QUEUED, JobStatus.PAUSED):
                now_iso = self._now_iso()
                j.status = JobStatus.CANCELLED
                j.updated_at_utc = now_iso
                self._persist_job(j)
                self._log(job_id, "CANCELLED", timestamp_utc=now_iso)
                return True
        return False

    def run_pending(self) -> dict[str, int]:
        completed = 0
        failed = 0
        for job in self.jobs:
            if job.status != JobStatus.QUEUED:
                continue
            job.status = JobStatus.RUNNING
            job.updated_at_utc = self._now_iso()
            self._persist_job(job)
            while job.attempts <= job.max_retries:
                job.attempts += 1
                try:
                    job.result = job.task_fn()
                    now_iso = self._now_iso()
                    job.status = JobStatus.COMPLETED
                    job.error = None
                    job.updated_at_utc = now_iso
                    self._persist_job(job)
                    completed += 1
                    self._log(
                        job.job_id, f"COMPLETED on attempt {job.attempts}", timestamp_utc=now_iso
                    )
                    break
                except Exception as exc:
                    now_iso = self._now_iso()
                    job.error = str(exc)
                    job.updated_at_utc = now_iso
                    if job.attempts > job.max_retries:
                        job.status = JobStatus.FAILED
                        failed += 1
                    self._persist_job(job)
                    self._log(
                        job.job_id,
                        f"ATTEMPT_{job.attempts}_FAILED: {exc}",
                        timestamp_utc=now_iso,
                    )
        return {"completed": completed, "failed": failed}

    def _log(self, job_id: str, msg: str, timestamp_utc: str | None = None) -> None:
        entry = {
            "timestamp_utc": timestamp_utc if timestamp_utc is not None else self._now_iso(),
            "job_id": job_id,
            "message": msg,
        }
        self.logs.append(entry)
        if self.db_path is not None:
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    """
                    INSERT INTO research_scheduler_logs (timestamp_utc, job_id, message)
                    VALUES (?, ?, ?)
                    """,
                    (entry["timestamp_utc"], entry["job_id"], entry["message"]),
                )


@dataclass(frozen=True)
class DriftCheckResult:
    """Result of comparing realized performance against research expectations."""

    strategy_id: str
    status: str
    reasons: tuple[str, ...]
    expected_annual_return_pct: Decimal
    realized_return_pct: Decimal
    expected_max_drawdown_pct: Decimal
    realized_drawdown_pct: Decimal
    checked_at_utc: datetime


@dataclass
class DriftMonitor:
    """Evaluate realized performance drift against research expectations."""

    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def evaluate_drift(
        self,
        strategy_id: str,
        expected_annual_return_pct: Decimal,
        expected_max_drawdown_pct: Decimal,
        realized_return_pct: Decimal,
        realized_drawdown_pct: Decimal,
        return_tolerance_pct: Decimal = Decimal("10.0"),
        drawdown_multiplier: Decimal = Decimal("1.5"),
    ) -> DriftCheckResult:
        if not strategy_id.strip():
            raise ValueError("strategy_id must be non-empty")
        for name, val in (
            ("expected_annual_return_pct", expected_annual_return_pct),
            ("expected_max_drawdown_pct", expected_max_drawdown_pct),
            ("realized_return_pct", realized_return_pct),
            ("realized_drawdown_pct", realized_drawdown_pct),
            ("return_tolerance_pct", return_tolerance_pct),
            ("drawdown_multiplier", drawdown_multiplier),
        ):
            require_decimal(val, name)
        if return_tolerance_pct < Decimal("0"):
            raise ValueError("return_tolerance_pct must be non-negative")
        if drawdown_multiplier <= Decimal("0"):
            raise ValueError("drawdown_multiplier must be positive")

        checked_at = self.clock()
        require_tz_aware(checked_at, "clock()")

        reasons: list[str] = []
        return_diff = abs(realized_return_pct - expected_annual_return_pct)
        if return_diff > return_tolerance_pct:
            reasons.append(
                f"Return drift {return_diff}% exceeds tolerance {return_tolerance_pct}% "
                f"(expected={expected_annual_return_pct}%, realized={realized_return_pct}%)."
            )

        expected_dd_mag = abs(expected_max_drawdown_pct)
        realized_dd_mag = abs(realized_drawdown_pct)
        dd_limit = expected_dd_mag * drawdown_multiplier
        if realized_dd_mag > dd_limit:
            reasons.append(
                f"Drawdown magnitude {realized_dd_mag}% exceeds limit {dd_limit}% "
                f"({drawdown_multiplier}x expected {expected_dd_mag}%)."
            )

        status = "DRIFT_ALERT" if reasons else "OK"
        return DriftCheckResult(
            strategy_id=strategy_id,
            status=status,
            reasons=tuple(reasons),
            expected_annual_return_pct=expected_annual_return_pct,
            realized_return_pct=realized_return_pct,
            expected_max_drawdown_pct=expected_max_drawdown_pct,
            realized_drawdown_pct=realized_drawdown_pct,
            checked_at_utc=checked_at,
        )
