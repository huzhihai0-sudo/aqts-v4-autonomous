"""Integration tests for Parquet lake, incremental dedup, corruption check, DuckDB PIT, and demo."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.data_models import DataOriginTag
from aqts_core.types import Market
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.importers import (
    LongbridgeReadonlyPlaceholder,
    generate_synthetic_bars,
    import_from_json,
    import_from_parquet,
)
from aqts_data.parquet_lake import ParquetDataLake


def test_parquet_lake_incremental_idempotency_and_corruption_detection(tmp_path: Path) -> None:
    lake = ParquetDataLake(tmp_path / "local_lake")
    bars = generate_synthetic_bars(
        symbol="SYN_LAKE.US",
        market=Market.US,
        start_date=date(2026, 3, 2),
        num_days=6,
        base_price=Decimal("150.00"),
    )

    # Raw immutability
    lake.write_raw_immutable("batch_001", {"origin_tag": "SYNTHETIC", "provider": "LOCAL"})
    with pytest.raises(FileExistsError):
        lake.write_raw_immutable("batch_001", {"origin_tag": "SYNTHETIC"})

    # Incremental write + duplicate write must be idempotent
    paths1 = lake.write_normalized_incremental(bars[:4])
    lake.write_normalized_incremental(bars[2:])
    lake.write_normalized_incremental(bars)
    read_back = lake.read_normalized("SYN_LAKE.US")
    assert len(read_back) == 6
    assert lake.verify_integrity() == []

    # Parquet direct importer check
    imported = import_from_parquet(paths1[0])
    assert len(imported) == 6

    # JSON importer check
    jpath = tmp_path / "sample.json"
    jpath.write_text(
        json.dumps(
            {
                "bars": [
                    {
                        "instrument_uid": bars[0].instrument_uid,
                        "symbol": bars[0].symbol,
                        "market": "US",
                        "currency": "USD",
                        "interval": "1d",
                        "provider": "LOCAL",
                        "origin_tag": "SYNTHETIC",
                        "timestamp_utc": bars[0].timestamp_utc.isoformat(),
                        "market_date": bars[0].market_date.isoformat(),
                        "exchange_tz": "America/New_York",
                        "ingested_at_utc": bars[0].ingested_at_utc.isoformat(),
                        "available_at_utc": bars[0].available_at_utc.isoformat(),
                        "data_version": "syn-v1",
                        "open_raw": str(bars[0].open_raw),
                        "high_raw": str(bars[0].high_raw),
                        "low_raw": str(bars[0].low_raw),
                        "close_raw": str(bars[0].close_raw),
                        "volume": str(bars[0].volume),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert len(import_from_json(jpath, DataOriginTag.SYNTHETIC)) == 1

    # Snapshot creation
    snap = lake.create_snapshot("SNAP_TEST_01")
    assert (snap / "snapshot_manifest.json").exists()

    # Corrupt a parquet file and verify detection
    paths1[0].write_bytes(b"CORRUPTED_BYTES")
    errs = lake.verify_integrity()
    assert any(e.startswith("CORRUPTED_HASH:") for e in errs)


def test_duckdb_pit_prevents_future_leak_and_supports_cross_market(tmp_path: Path) -> None:
    lake = ParquetDataLake(tmp_path / "analytics_lake")
    us = generate_synthetic_bars("SYN_US.US", Market.US, date(2026, 3, 2), 8, Decimal("100.00"))
    hk = generate_synthetic_bars("SYN_HK.HK", Market.HK, date(2026, 3, 2), 8, Decimal("50.00"))
    lake.write_normalized_incremental(us)
    lake.write_normalized_incremental(hk)

    db = DuckDBAnalyticsEngine(tmp_path / "analytics_lake")
    # Query at 2026-03-04 22:00 UTC: must only return bars with available_at_utc <= cutoff
    pit_rows = db.query_pit_bars(
        as_of_utc=datetime(2026, 3, 4, 22, 0, tzinfo=UTC), symbols=("SYN_US.US",)
    )
    assert len(pit_rows) == 3
    assert all(r["market_date"] <= "2026-03-04" for r in pit_rows)

    rolling = db.query_rolling_stats("SYN_US.US", datetime(2026, 3, 31, 0, 0, tzinfo=UTC), window=3)
    assert len(rolling) == 8
    aligned = db.query_cross_market_alignment(
        "SYN_US.US", "SYN_HK.HK", datetime(2026, 3, 31, 0, 0, tzinfo=UTC)
    )
    assert len(aligned) >= 8
    db.close()


def test_longbridge_placeholder_blocks_live_and_demo_runs_end_to_end(tmp_path: Path) -> None:
    ph = LongbridgeReadonlyPlaceholder()
    assert ph.supports_order_write is False
    with pytest.raises(NotImplementedError):
        ph.read_bars("AAPL.US", datetime(2026, 3, 1, tzinfo=UTC))

    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_data_engine_demo

    res = run_data_engine_demo.run_demo(tmp_path / "demo_out")
    assert res["integrity_errors"] == 0
    assert res["us_quarantined"] == 2
    assert Path(str(res["html_report"])).exists()


def test_offline_daily_quote_normalization() -> None:
    from dataclasses import dataclass

    from aqts_data.longbridge_quotes import normalize_daily_quote

    @dataclass
    class MockCandle:
        open: Decimal = Decimal("10")
        high: Decimal = Decimal("11")
        low: Decimal = Decimal("9")
        close: Decimal = Decimal("10.50")
        volume: int = 1000

    published = datetime(2026, 3, 2, 8, 10, tzinfo=UTC)
    bar = normalize_daily_quote(
        MockCandle(),
        symbol="MOCK.HK",
        market=Market.HK,
        session_date=published.date(),
        available_at=published,
        received_at=published,
        revision="mock-v1",
        origin=DataOriginTag.SYNTHETIC,
    )
    assert bar.close_raw == Decimal("10.50") and bar.available_at_utc == published
    assert bar.origin_tag == DataOriginTag.SYNTHETIC and bar.exchange_tz == "Asia/Hong_Kong"
