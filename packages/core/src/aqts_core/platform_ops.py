"""V3.0 platform diagnostics, JSONL logging, and SHA-256 verified backup/restore."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import NoReturn

_SQLITE_SUFFIXES = {".db", ".sqlite"}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unlink_quietly(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _raise_contextual_io_error(exc: OSError, action: str, target: Path) -> NoReturn:
    if isinstance(exc, PermissionError):
        raise PermissionError(f"Permission denied while {action} ({target}): {exc}") from exc
    if exc.errno is not None:
        raise OSError(
            exc.errno, f"I/O error while {action} ({target}): {exc.strerror or exc}"
        ) from exc
    raise OSError(f"I/O error while {action} ({target}): {exc}") from exc


def diagnose_system_health(data_dir: str | Path) -> dict[str, object]:
    """Collect local runtime diagnostics without touching any external network or broker."""
    p = Path(data_dir)
    p.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(p)
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "python_version": sys.version.split()[0],
        "cpu_count": os.cpu_count() or 1,
        "disk_free_mb": round(usage.free / (1024 * 1024), 2),
        "disk_total_mb": round(usage.total / (1024 * 1024), 2),
        "status": "HEALTHY" if usage.free > 100 * 1024 * 1024 else "LOW_DISK_WARNING",
    }


class StructuredEventLogger:
    """Appends structured JSONL audit events to a local file."""

    def __init__(self, log_path: str | Path) -> None:
        self._path = Path(log_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, component: str, level: str, event: str, detail: dict[str, object]) -> None:
        entry = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "component": component,
            "level": level,
            "event": event,
            "detail": detail,
        }
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _backup_sqlite_file(src_db: Path, dst_db: Path) -> None:
    """Snapshot a SQLite database (including WAL state) using sqlite3.Connection.backup."""
    if not os.access(src_db, os.R_OK):
        raise PermissionError(f"Permission denied reading SQLite database: {src_db}")
    dst_db.parent.mkdir(parents=True, exist_ok=True)

    def _run_backup(src_conn: sqlite3.Connection) -> None:
        # Probe read lock first because sqlite3.Connection.backup retries SQLITE_BUSY indefinitely.
        src_conn.execute("PRAGMA schema_version").fetchone()
        timer = threading.Timer(10.0, src_conn.interrupt)
        timer.daemon = True
        timer.start()
        try:
            with closing(sqlite3.connect(str(dst_db))) as dst_conn:
                src_conn.backup(dst_conn)
                if dst_conn.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError(f"SQLite backup integrity failure: {src_db.name}")
        finally:
            timer.cancel()

    try:
        with closing(sqlite3.connect(str(src_db), timeout=1.0)) as src_conn:
            _run_backup(src_conn)
    except sqlite3.OperationalError as exc:
        if "readonly" in str(exc).lower():
            uri = src_db.resolve().as_uri() + "?mode=ro"
            try:
                with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as ro_conn:
                    _run_backup(ro_conn)
                return
            except sqlite3.Error as ro_exc:
                raise OSError(f"SQLite backup failed for {src_db.name}: {ro_exc}") from ro_exc
        raise OSError(f"SQLite lock/backup failure for {src_db.name}: {exc}") from exc
    except sqlite3.Error as exc:
        raise OSError(f"SQLite backup failure for {src_db.name}: {exc}") from exc


def backup_directory_verified(
    source_dir: str | Path, archive_path: str | Path
) -> dict[str, object]:
    """Create a SHA-256 verified ZIP backup atomically without leaving partial archives."""
    src = Path(source_dir)
    dst = Path(archive_path)
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _raise_contextual_io_error(exc, "creating backup directory", dst.parent)

    pending: Path | None = None
    manifest: dict[str, str] = {}
    try:
        with tempfile.NamedTemporaryFile(
            dir=dst.parent,
            prefix=f".{dst.name}.",
            suffix=".partial",
            delete=False,
        ) as tmp_fh:
            pending = Path(tmp_fh.name)

        with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fp in sorted(src.rglob("*")):
                if fp.is_file():
                    rel = fp.relative_to(src).as_posix()
                    raw = fp.read_bytes()
                    manifest[rel] = _sha256_bytes(raw)
                    zf.writestr(rel, raw)
            zf.writestr("BACKUP_MANIFEST.json", json.dumps(manifest, indent=2, sort_keys=True))

        archive_sha256 = _sha256_bytes(pending.read_bytes())
        pending.replace(dst)
        pending = None
    except OSError as exc:
        _unlink_quietly(pending)
        _raise_contextual_io_error(exc, "writing verified backup archive", dst)
    except Exception:
        _unlink_quietly(pending)
        raise

    return {
        "archive_path": str(dst),
        "file_count": len(manifest),
        "archive_sha256": archive_sha256,
    }


def backup_application_state(state: str | Path, archive: str | Path) -> dict[str, object]:
    """Stage a consistent SQLite online backup and local Parquet lake into a verified zip."""
    state_path = Path(state)
    archive_path = Path(archive)
    if not state_path.is_dir():
        raise FileNotFoundError(f"Application state directory does not exist: {state_path}")
    try:
        archive_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _raise_contextual_io_error(exc, "preparing backup destination", archive_path.parent)

    with tempfile.TemporaryDirectory(prefix="aqts_backup_stage_") as tmp:
        staging = Path(tmp)
        try:
            for fp in sorted(state_path.rglob("*")):
                if not fp.is_file():
                    continue
                rel = fp.relative_to(state_path)
                if rel.parts and rel.parts[0] == "backups":
                    continue
                if fp.suffix.lower() in _SQLITE_SUFFIXES:
                    _backup_sqlite_file(fp, staging / rel)

            parquet_dir = state_path / "parquet_lake"
            if parquet_dir.exists():
                shutil.copytree(parquet_dir, staging / "parquet_lake")
        except OSError as exc:
            _raise_contextual_io_error(exc, "staging application state backup", state_path)

        return backup_directory_verified(staging, archive_path)


def restore_directory_verified(archive_path: str | Path, target_dir: str | Path) -> int:
    """Restore backup while checking path traversal and per-file SHA-256 integrity."""
    arc = Path(archive_path)
    tgt = Path(target_dir)
    if not arc.is_file():
        raise FileNotFoundError(f"Backup archive not found: {arc}")
    try:
        tgt.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _raise_contextual_io_error(exc, "creating restore target directory", tgt)
    abs_tgt = tgt.resolve()

    verified_entries: list[tuple[Path, bytes]] = []
    with zipfile.ZipFile(arc, "r") as zf:
        manifest: dict[str, str] = json.loads(zf.read("BACKUP_MANIFEST.json").decode("utf-8"))
        for rel, expected_sha in manifest.items():
            if (
                not rel
                or rel in (".", "..")
                or rel.startswith("/")
                or "\\" in rel
                or ".." in PurePosixPath(rel).parts
                or ".." in PureWindowsPath(rel).parts
            ):
                raise ValueError(f"Path traversal blocked in backup member: {rel!r}")
            raw = zf.read(rel)
            if _sha256_bytes(raw) != expected_sha:
                raise ValueError(f"Backup integrity mismatch for {rel!r}")
            out_fp = (abs_tgt / rel).resolve()
            if out_fp == abs_tgt or not out_fp.is_relative_to(abs_tgt):
                raise ValueError(f"Unsafe target path: {out_fp}")
            verified_entries.append((out_fp, raw))

    try:
        for out_fp, raw in verified_entries:
            out_fp.parent.mkdir(parents=True, exist_ok=True)
            out_fp.write_bytes(raw)
    except OSError as exc:
        _raise_contextual_io_error(exc, "restoring backup files", abs_tgt)
    return len(verified_entries)


restore_application_state = restore_directory_verified
