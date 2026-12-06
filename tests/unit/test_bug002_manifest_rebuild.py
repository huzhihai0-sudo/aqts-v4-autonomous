"""BUG-002 regression tests: strict manifest rebuild and automatic backfill sync."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.parquet_lake import ParquetDataLake


def _bar(symbol: str, d: date, version: str = "lb-v3-fwdadj") -> NormalizedBar:
    ts = datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC)
    return NormalizedBar(
        instrument_uid=f"LONGBRIDGE:{symbol}",
        symbol=symbol,
        market=Market.US,
        currency=Currency.USD,
        interval=BarInterval.D1,
        provider="LONGBRIDGE_QUOTE",
        origin_tag=DataOriginTag.LICENSED_DATA,
        timestamp_utc=ts,
        market_date=d,
        exchange_tz="America/New_York",
        ingested_at_utc=ts,
        available_at_utc=ts,
        data_version=version,
        open_raw=Decimal("100.00"),
        high_raw=Decimal("102.00"),
        low_raw=Decimal("99.00"),
        close_raw=Decimal("101.00"),
        close_adj=Decimal("101.00"),
        volume=1_000_000,
    )


def test_rebuild_manifest_restores_integrity_without_weakening_checks(tmp_path: Path) -> None:
    lake = ParquetDataLake(tmp_path / "lake")
    raw_path = lake.write_raw_immutable(
        "batch_001", {"origin_tag": "LICENSED_DATA", "provider": "LONGBRIDGE_QUOTE"}
    )
    pq_paths = lake.write_normalized_incremental((_bar("NVDA.US", date(2025, 1, 2)),))
    assert raw_path.exists()
    assert len(pq_paths) == 1
    assert lake.verify_integrity() == []

    # Simulate stale manifest after an out-of-band file overwrite
    manifest_file = lake.root / "manifests" / "lake_manifest.json"
    stale = json.loads(manifest_file.read_text(encoding="utf-8"))
    rel_pq = str(pq_paths[0].relative_to(lake.root))
    stale["files"][rel_pq]["sha256"] = "0" * 64
    manifest_file.write_text(json.dumps(stale), encoding="utf-8")
    assert any(err.startswith("CORRUPTED_HASH:") for err in lake.verify_integrity())

    # Rebuild manifest atomically -> integrity passes again
    summary = lake.rebuild_manifest()
    assert summary["normalized_files"] == 1
    assert summary["raw_files"] == 1
    assert summary["files_indexed"] == 2
    assert lake.verify_integrity() == []

    # Subsequent tampering with the parquet file MUST still fail verification
    pq_paths[0].write_bytes(b"corrupted-bytes")
    assert lake.verify_integrity()


def test_backfill_cmd_ingest_auto_rebuilds_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / "infra" / "production_hardening" / "backfill_longbridge_history.py"
    spec = importlib.util.spec_from_file_location("backfill_mod", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    lake_dir = tmp_path / "parquet_lake"
    old_lake = ParquetDataLake(lake_dir)
    old_lake.write_normalized_incremental((_bar("NVDA.US", date(2025, 1, 2), version="v1"),))

    raw_staging = tmp_path / "backfill_1b_raw.json"
    report_path = tmp_path / "backfill_1b_report.json"
    raw_staging.write_text(
        json.dumps(
            {
                "errors": {},
                "bars_by_symbol": {
                    "NVDA.US": [
                        {
                            "date": "2025-01-02",
                            "open": "100.00",
                            "high": "102.00",
                            "low": "99.00",
                            "close": "101.50",
                            "volume": 1200000,
                        }
                    ],
                    "AAPL.US": [
                        {
                            "date": "2025-01-03",
                            "open": "220.00",
                            "high": "222.00",
                            "low": "219.00",
                            "close": "221.00",
                            "volume": 900000,
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(mod, "LAKE_DIR", lake_dir)
    monkeypatch.setattr(mod, "RAW_STAGING_PATH", raw_staging)
    monkeypatch.setattr(mod, "REPORT_PATH", report_path)

    mod.cmd_ingest()

    refreshed_lake = ParquetDataLake(lake_dir)
    assert refreshed_lake.verify_integrity() == []
    manifest = json.loads((lake_dir / "manifests" / "lake_manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 2
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["manifest_rebuild"]["files_indexed"] == 2
