"""Partitioned, atomic, SHA-256 verified local Parquet data lake."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from aqts_core.data_models import (
    BarInterval,
    DataOriginTag,
    NormalizedBar,
    QualityIssue,
    QualityStatus,
)
from aqts_core.types import Currency, Market
from aqts_data.storage_guard import assert_safe_local_db_path

BAR_SCHEMA = pa.schema(
    [
        ("instrument_uid", pa.string()),
        ("symbol", pa.string()),
        ("market", pa.string()),
        ("currency", pa.string()),
        ("interval", pa.string()),
        ("provider", pa.string()),
        ("origin_tag", pa.string()),
        ("timestamp_utc", pa.string()),
        ("market_date", pa.string()),
        ("exchange_tz", pa.string()),
        ("ingested_at_utc", pa.string()),
        ("available_at_utc", pa.string()),
        ("data_version", pa.string()),
        ("open_raw", pa.string()),
        ("high_raw", pa.string()),
        ("low_raw", pa.string()),
        ("close_raw", pa.string()),
        ("volume", pa.int64()),
        ("adj_factor", pa.string()),
        ("close_adj", pa.string()),
        ("tick_size", pa.string()),
        ("is_closed", pa.bool_()),
        ("quality_status", pa.string()),
    ]
)


def _safe_segment(value: str, label: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    if (
        normalized in ("", ".")
        or any(token in normalized for token in ("/", chr(92), "..", chr(0)))
        or len(value.encode("utf-8")) > 239
    ):
        raise ValueError(f"Unsafe or invalid path segment for {label}")

    return value


def _ensure_within(target: Path, base_dir: Path) -> Path:
    # The lake is local and owned by the writer. Reject pre-existing linked components.
    for part in (target, *target.parents):
        if part.is_symlink():
            raise ValueError("Unsafe symlink in data lake")
        if part == base_dir:
            break
    if not target.resolve().is_relative_to(base_dir.resolve()):
        raise ValueError("Unsafe path outside data lake")
    return target


@contextmanager
def _atomic_target(path: Path) -> Iterator[Path]:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class ParquetDataLake:
    """Manages raw, normalized, quarantine, manifests, and frozen snapshots."""

    SUBDIRS = (
        "raw",
        "normalized",
        "corporate_actions",
        "calendars",
        "quarantine",
        "manifests",
        "snapshots",
    )

    def __init__(self, root_dir: str | Path) -> None:
        self.root = assert_safe_local_db_path(root_dir)
        for sub in self.SUBDIRS:
            _ensure_within(self.root / sub, self.root).mkdir(parents=True, exist_ok=True)
        self._manifest_path = self.root / "manifests" / "lake_manifest.json"
        if not self._manifest_path.exists():
            self._write_json_atomic(self._manifest_path, {"files": {}})

    def _write_json_atomic(self, path: Path, payload: dict[str, object]) -> None:
        with _atomic_target(_ensure_within(path, self.root)) as tmp:
            tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

    @staticmethod
    def _bars_to_table(bars: tuple[NormalizedBar, ...]) -> pa.Table:
        rows = {
            "instrument_uid": [b.instrument_uid for b in bars],
            "symbol": [b.symbol for b in bars],
            "market": [b.market.value for b in bars],
            "currency": [b.currency.value for b in bars],
            "interval": [b.interval.value for b in bars],
            "provider": [b.provider for b in bars],
            "origin_tag": [b.origin_tag.value for b in bars],
            "timestamp_utc": [b.timestamp_utc.isoformat() for b in bars],
            "market_date": [b.market_date.isoformat() for b in bars],
            "exchange_tz": [b.exchange_tz for b in bars],
            "ingested_at_utc": [b.ingested_at_utc.isoformat() for b in bars],
            "available_at_utc": [b.available_at_utc.isoformat() for b in bars],
            "data_version": [b.data_version for b in bars],
            "open_raw": [str(b.open_raw) for b in bars],
            "high_raw": [str(b.high_raw) for b in bars],
            "low_raw": [str(b.low_raw) for b in bars],
            "close_raw": [str(b.close_raw) for b in bars],
            "volume": [b.volume for b in bars],
            "adj_factor": [str(b.adj_factor) for b in bars],
            "close_adj": [str(b.close_adj) if b.close_adj is not None else "" for b in bars],
            "tick_size": [str(b.tick_size) for b in bars],
            "is_closed": [b.is_closed for b in bars],
            "quality_status": [b.quality_status.value for b in bars],
        }
        return pa.Table.from_pydict(rows, schema=BAR_SCHEMA)

    @staticmethod
    def _table_to_bars(table: pa.Table) -> tuple[NormalizedBar, ...]:
        pydict = table.to_pydict()
        n = table.num_rows
        out: list[NormalizedBar] = []
        for i in range(n):
            ca_str = pydict["close_adj"][i]
            out.append(
                NormalizedBar(
                    instrument_uid=pydict["instrument_uid"][i],
                    symbol=pydict["symbol"][i],
                    market=Market(pydict["market"][i]),
                    currency=Currency(pydict["currency"][i]),
                    interval=BarInterval(pydict["interval"][i]),
                    provider=pydict["provider"][i],
                    origin_tag=DataOriginTag(pydict["origin_tag"][i]),
                    timestamp_utc=datetime.fromisoformat(pydict["timestamp_utc"][i]),
                    market_date=date.fromisoformat(pydict["market_date"][i]),
                    exchange_tz=pydict["exchange_tz"][i],
                    ingested_at_utc=datetime.fromisoformat(pydict["ingested_at_utc"][i]),
                    available_at_utc=datetime.fromisoformat(pydict["available_at_utc"][i]),
                    data_version=pydict["data_version"][i],
                    open_raw=Decimal(pydict["open_raw"][i]),
                    high_raw=Decimal(pydict["high_raw"][i]),
                    low_raw=Decimal(pydict["low_raw"][i]),
                    close_raw=Decimal(pydict["close_raw"][i]),
                    volume=int(pydict["volume"][i]),
                    adj_factor=Decimal(pydict["adj_factor"][i]),
                    close_adj=Decimal(ca_str) if ca_str else None,
                    tick_size=Decimal(pydict["tick_size"][i]),
                    is_closed=bool(pydict["is_closed"][i]),
                    quality_status=QualityStatus(pydict["quality_status"][i]),
                )
            )
        return tuple(out)

    def _partition_path(self, layer: str, bar: NormalizedBar) -> Path:
        return (
            self.root
            / layer
            / f"market={bar.market.value}"
            / f"symbol={_safe_segment(bar.symbol, 'symbol')}"
            / f"interval={bar.interval.value}"
            / f"year={bar.market_date.year}"
            / "data.parquet"
        )

    def _register_file(self, path: Path, origin_tag: str, provider: str) -> str:
        rel = str(path.relative_to(self.root))
        digest = _sha256_file(path)
        manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        files_map = manifest["files"]
        files_map[rel] = {
            "sha256": digest,
            "size_bytes": path.stat().st_size,
            "origin_tag": origin_tag,
            "provider": provider,
            "updated_at_utc": datetime.now(UTC).isoformat(),
        }
        self._write_json_atomic(self._manifest_path, manifest)
        return digest

    def write_raw_immutable(self, batch_id: str, payload: dict[str, object]) -> Path:
        """Write immutable raw batch; refuses to overwrite an existing batch_id."""
        safe_id = _safe_segment(batch_id, "batch_id")
        target = _ensure_within(self.root / "raw" / f"{safe_id}.json", self.root / "raw")
        if target.exists():
            raise FileExistsError(f"Raw batch {batch_id!r} is immutable and already exists.")
        self._write_json_atomic(target, payload)
        self._register_file(
            target,
            str(payload.get("origin_tag", "UNKNOWN")),
            str(payload.get("provider", "UNKNOWN")),
        )
        return target

    def write_normalized_incremental(self, bars: tuple[NormalizedBar, ...]) -> list[Path]:
        """Partition, deduplicate, atomically write Parquet, and update SHA-256 manifest."""
        grouped: dict[Path, list[NormalizedBar]] = {}
        for b in bars:
            grouped.setdefault(self._partition_path("normalized", b), []).append(b)

        written: list[Path] = []
        for path, new_bars in grouped.items():
            _ensure_within(path, self.root)
            path.parent.mkdir(parents=True, exist_ok=True)
            existing: tuple[NormalizedBar, ...] = ()
            if path.exists():
                existing = self._table_to_bars(pq.read_table(path))
            # Deduplicate by (instrument_uid, timestamp_utc, data_version)
            merged: dict[tuple[str, str, str], NormalizedBar] = {}
            for b in existing:
                merged[(b.instrument_uid, b.timestamp_utc.isoformat(), b.data_version)] = b
            for b in new_bars:
                merged[(b.instrument_uid, b.timestamp_utc.isoformat(), b.data_version)] = b
            final_bars = tuple(
                sorted(merged.values(), key=lambda x: (x.timestamp_utc, x.data_version))
            )
            table = self._bars_to_table(final_bars)
            with _atomic_target(path) as tmp:
                pq.write_table(table, tmp)
            self._register_file(path, final_bars[0].origin_tag.value, final_bars[0].provider)
            written.append(path)
        return written

    def write_quarantine(
        self, batch_id: str, quarantined: tuple[tuple[NormalizedBar, QualityIssue], ...]
    ) -> Path:
        safe_id = _safe_segment(batch_id, "batch_id")
        target = _ensure_within(
            self.root / "quarantine" / f"{safe_id}_quarantine.json", self.root / "quarantine"
        )
        records = [
            {
                "symbol": bar.symbol,
                "market_date": bar.market_date.isoformat(),
                "timestamp_utc": bar.timestamp_utc.isoformat(),
                "issue_code": issue.code.value,
                "message": issue.message,
                "raw_record": issue.raw_record,
            }
            for bar, issue in quarantined
        ]
        self._write_json_atomic(target, {"batch_id": batch_id, "records": records})
        return target

    def read_normalized(self, symbol: str | None = None) -> tuple[NormalizedBar, ...]:
        norm_dir = self.root / "normalized"
        out: list[NormalizedBar] = []
        if symbol is not None:
            safe_sym = _safe_segment(symbol, "symbol")
            files = sorted(norm_dir.glob(f"market=*/symbol={safe_sym}/**/*.parquet"))
        else:
            files = sorted(norm_dir.rglob("*.parquet"))
        for pq_file in files:
            bars = self._table_to_bars(pq.read_table(pq_file))
            if symbol is not None:
                bars = tuple(b for b in bars if b.symbol == symbol)
            out.extend(bars)
        return tuple(sorted(out, key=lambda b: (b.symbol, b.timestamp_utc)))

    def verify_integrity(self) -> list[str]:
        """Verify SHA-256 and Parquet readability for every tracked file."""
        manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        errors: list[str] = []
        for rel, meta in manifest["files"].items():
            fp = self.root / rel
            if not fp.exists():
                errors.append(f"MISSING:{rel}")
                continue
            actual = _sha256_file(fp)
            if actual != meta["sha256"]:
                errors.append(f"CORRUPTED_HASH:{rel}")
                continue
            if fp.suffix == ".parquet":
                try:
                    pq.read_table(fp)
                except Exception as exc:
                    errors.append(f"CORRUPTED_PARQUET:{rel}:{exc}")
        return errors

    def rebuild_manifest(self) -> dict[str, Any]:
        """Atomically rebuild lake_manifest.json from verified files on disk without relaxing checks."""
        files_map: dict[str, dict[str, Any]] = {}
        now_iso = datetime.now(UTC).isoformat()
        norm_count = 0
        raw_count = 0

        norm_dir = self.root / "normalized"
        for pq_file in sorted(norm_dir.rglob("*.parquet")):
            _ensure_within(pq_file, self.root)
            table = pq.read_table(pq_file)
            origin_tag = "UNKNOWN"
            provider = "UNKNOWN"
            if table.num_rows > 0:
                if "origin_tag" in table.column_names:
                    origin_tag = str(table.column("origin_tag")[0].as_py() or "UNKNOWN")
                if "provider" in table.column_names:
                    provider = str(table.column("provider")[0].as_py() or "UNKNOWN")
            rel = str(pq_file.relative_to(self.root))
            files_map[rel] = {
                "sha256": _sha256_file(pq_file),
                "size_bytes": pq_file.stat().st_size,
                "origin_tag": origin_tag,
                "provider": provider,
                "updated_at_utc": now_iso,
            }
            norm_count += 1

        raw_dir = self.root / "raw"
        if raw_dir.exists():
            for raw_file in sorted(raw_dir.rglob("*.json")):
                _ensure_within(raw_file, self.root)
                origin_tag = "UNKNOWN"
                provider = "UNKNOWN"
                try:
                    payload = json.loads(raw_file.read_text(encoding="utf-8"))
                    if isinstance(payload, dict):
                        origin_tag = str(payload.get("origin_tag", "UNKNOWN"))
                        provider = str(payload.get("provider", "UNKNOWN"))
                except (OSError, json.JSONDecodeError):
                    pass
                rel = str(raw_file.relative_to(self.root))
                files_map[rel] = {
                    "sha256": _sha256_file(raw_file),
                    "size_bytes": raw_file.stat().st_size,
                    "origin_tag": origin_tag,
                    "provider": provider,
                    "updated_at_utc": now_iso,
                }
                raw_count += 1

        self._write_json_atomic(self._manifest_path, {"files": files_map})
        return {
            "files_indexed": len(files_map),
            "normalized_files": norm_count,
            "raw_files": raw_count,
            "manifest_path": str(self._manifest_path),
        }

    def create_snapshot(self, snapshot_id: str) -> Path:
        """Freeze an immutable research snapshot of normalized Parquet partitions."""
        safe_id = _safe_segment(snapshot_id, "snapshot_id")
        snap_dir = _ensure_within(self.root / "snapshots" / safe_id, self.root / "snapshots")
        if snap_dir.exists():
            raise FileExistsError(f"Snapshot {snapshot_id!r} already exists.")
        snap_dir.mkdir(parents=True, exist_ok=False)
        files_meta: dict[str, str] = {}
        for pq_file in sorted((self.root / "normalized").rglob("*.parquet")):
            _ensure_within(pq_file, self.root)
            rel = pq_file.relative_to(self.root / "normalized")
            dst = snap_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pq_file, dst)
            files_meta[str(rel)] = _sha256_file(dst)
        self._write_json_atomic(
            snap_dir / "snapshot_manifest.json",
            {
                "snapshot_id": snapshot_id,
                "created_at_utc": datetime.now(UTC).isoformat(),
                "files": files_meta,
            },
        )
        return snap_dir
