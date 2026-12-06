"""Fetch, triangulate, cross-validate, and checksum official ECB USD/HKD PIT FX data."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ECB_HIST_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml"
FRED_DEXHKUS_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXHKUS"
HKMA_EERI_URL = (
    "https://api.hkma.gov.hk/public/market-data-and-statistics/"
    "monthly-statistical-bulletin/er-ir/er-eeri-daily?pagesize=60&offset=0"
)
ECB_TZ = ZoneInfo("Europe/Berlin")
Q6 = Decimal("0.000001")


def _http_get_bytes(url: str, timeout: int = 20) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"Only HTTPS endpoints are permitted: {url!r}")
    req = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": "AQTS-V2-PIT-FX-Audit/1.0"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


def fetch_ecb_usdhkd(
    start_date: date = date(2024, 12, 20),
    end_date: date = date(2026, 12, 4),
) -> tuple[list[dict[str, Any]], str]:
    raw_xml = _http_get_bytes(ECB_HIST_URL, timeout=30)
    retrieval_time_utc = datetime.now(UTC).replace(microsecond=0).isoformat()
    if b"<!DOCTYPE" in raw_xml or b"<!ENTITY" in raw_xml:
        raise ValueError("Refusing XML payload containing DOCTYPE/ENTITY declarations")
    root = ET.fromstring(raw_xml)  # noqa: S314
    ns = {"ex": "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"}

    rows: list[tuple[date, Decimal]] = []
    for day_cube in root.findall(".//ex:Cube[@time]", ns):
        t_str = day_cube.attrib.get("time", "").strip()
        if not t_str:
            continue
        obs_date = date.fromisoformat(t_str)
        if obs_date < start_date or obs_date > end_date:
            continue
        rates_map: dict[str, Decimal] = {}
        for c in day_cube.findall("ex:Cube[@currency][@rate]", ns):
            ccy = c.attrib["currency"].strip().upper()
            if ccy in ("USD", "HKD"):
                rates_map[ccy] = Decimal(c.attrib["rate"].strip())
        if "USD" not in rates_map or "HKD" not in rates_map:
            continue
        if rates_map["USD"] <= Decimal("0") or rates_map["HKD"] <= Decimal("0"):
            continue
        usdhkd = (rates_map["HKD"] / rates_map["USD"]).quantize(Q6, rounding=ROUND_HALF_UP)
        if not (Decimal("7.70") <= usdhkd <= Decimal("7.90")):
            raise ValueError(f"Out-of-band ECB triangulated USD/HKD={usdhkd} on {obs_date}")
        rows.append((obs_date, usdhkd))

    rows.sort(key=lambda x: x[0])
    if not rows:
        raise RuntimeError("No ECB USD/HKD records parsed in requested range")

    data_version = f"ecb-eurofxref-{rows[0][0].isoformat()}_to_{rows[-1][0].isoformat()}"
    records: list[dict[str, Any]] = []
    for obs_date, usdhkd in rows:
        # ECB reference rates are published ~16:00 CET/CEST; apply +15m conservative buffer.
        avail_dt = datetime(
            obs_date.year, obs_date.month, obs_date.day, 16, 15, tzinfo=ECB_TZ
        ).astimezone(UTC)
        records.append(
            {
                "base_currency": "USD",
                "quote_currency": "HKD",
                "rate": f"{usdhkd:.6f}",
                "observation_date": obs_date.isoformat(),
                "available_at_utc": avail_dt.isoformat(),
                "source_name": "ECB_EUROFXREF_HIST",
                "source_url": ECB_HIST_URL,
                "retrieval_time_utc": retrieval_time_utc,
                "data_version": data_version,
            }
        )
    return records, retrieval_time_utc


def fetch_fred_dexhkus(start_date: date, end_date: date) -> dict[date, Decimal]:
    raw_csv = _http_get_bytes(FRED_DEXHKUS_URL, timeout=20).decode("utf-8")
    out: dict[date, Decimal] = {}
    reader = csv.reader(io.StringIO(raw_csv))
    header = next(reader, None)
    if not header:
        return out
    for row in reader:
        if len(row) < 2:
            continue
        d_str, val_str = row[0].strip(), row[1].strip()
        if not d_str or not val_str or val_str == ".":
            continue
        d = date.fromisoformat(d_str)
        if start_date <= d <= end_date:
            out[d] = Decimal(val_str).quantize(Q6, rounding=ROUND_HALF_UP)
    return out


def fetch_hkma_eeri_daily(start_date: date, end_date: date) -> dict[date, Decimal]:
    raw_json = json.loads(_http_get_bytes(HKMA_EERI_URL, timeout=20).decode("utf-8"))
    out: dict[date, Decimal] = {}
    for rec in raw_json.get("result", {}).get("records", []):
        d_str = str(rec.get("end_of_day") or "").strip()
        usd_val = rec.get("usd")
        if not d_str or usd_val is None:
            continue
        d = date.fromisoformat(d_str)
        if start_date <= d <= end_date:
            out[d] = Decimal(str(usd_val)).quantize(Q6, rounding=ROUND_HALF_UP)
    return out


def _compare_series(
    ecb_by_date: dict[date, Decimal], ref_by_date: dict[date, Decimal]
) -> dict[str, Any]:
    overlap = sorted(set(ecb_by_date) & set(ref_by_date))
    if not overlap:
        return {"overlap_count": 0}
    abs_diffs = [abs(ecb_by_date[d] - ref_by_date[d]) for d in overlap]
    rel_bps = [
        (abs(ecb_by_date[d] - ref_by_date[d]) / ref_by_date[d] * Decimal("10000")) for d in overlap
    ]
    mean_diff = sum(abs_diffs) / Decimal(len(overlap))
    return {
        "overlap_count": len(overlap),
        "first_overlap_date": overlap[0].isoformat(),
        "last_overlap_date": overlap[-1].isoformat(),
        "max_abs_diff_hkd": f"{max(abs_diffs):.6f}",
        "mean_abs_diff_hkd": f"{mean_diff:.6f}",
        "max_rel_diff_bps": f"{max(rel_bps):.2f}",
    }


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    out_path = repo_root / "data" / "fx" / "usdhkd_pit.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    records, retrieval_time_utc = fetch_ecb_usdhkd()
    ecb_by_date = {date.fromisoformat(r["observation_date"]): Decimal(r["rate"]) for r in records}

    fred_map = fetch_fred_dexhkus(date(2024, 12, 20), date(2026, 12, 4))
    hkma_map = fetch_hkma_eeri_daily(date(2024, 12, 20), date(2026, 12, 4))

    legacy_path = Path(
        os.environ.get(
            "AQTS_LEGACY_FX_PATH",
            "/var/lib/aqts/parquet_lake/fx/usdhkd_pit.json",
        )
    )
    legacy_cmp: dict[str, Any] = {"available": legacy_path.exists()}
    if legacy_path.exists():
        legacy_raw = json.loads(legacy_path.read_text(encoding="utf-8"))
        legacy_map = {
            date.fromisoformat(item["date"]): Decimal(str(item["usdhkd"]))
            for item in legacy_raw.get("rates", [])
        }
        legacy_cmp = {
            "legacy_record_count": len(legacy_map),
            **_compare_series(ecb_by_date, legacy_map),
        }

    av_times = [datetime.fromisoformat(r["available_at_utc"]) for r in records]
    gaps_hours = [
        (av_times[i] - av_times[i - 1]).total_seconds() / 3600.0 for i in range(1, len(av_times))
    ]
    max_gap_hours = round(max(gaps_hours), 2) if gaps_hours else 0.0

    canonical_records = json.dumps(records, separators=(",", ":"), sort_keys=True).encode("utf-8")
    records_sha256 = hashlib.sha256(canonical_records).hexdigest()

    payload = {
        "schema_version": "aqts-pit-fx-v2",
        "data_version": records[0]["data_version"],
        "source_name": "ECB_EUROFXREF_HIST",
        "source_url": ECB_HIST_URL,
        "retrieval_time_utc": retrieval_time_utc,
        "pit_verification_level": "SCHEDULE_DERIVED_CONSERVATIVE",
        "pit_timestamp_basis": (
            "observation_date 16:15 Europe/Berlin "
            "(ECB daily reference rates published ~16:00 CET/CEST +15m buffer)"
        ),
        "pit_limitation_disclosure": (
            "ECB XML does not embed per-row wire-receipt timestamps; timestamps use ECB official "
            "16:00 CET/CEST publication schedule +15m buffer (consequently unavailable at "
            "16:00 HKT=08:00Z same day, visible by US 16:00 ET close)."
        ),
        "base_currency": "USD",
        "quote_currency": "HKD",
        "max_staleness_hours": 168,
        "max_observed_gap_hours": max_gap_hours,
        "record_count": len(records),
        "first_observation_date": records[0]["observation_date"],
        "last_observation_date": records[-1]["observation_date"],
        "records_sha256": records_sha256,
        "cross_validation_summary": {
            "fred_dexhkus": _compare_series(ecb_by_date, fred_map),
            "hkma_er_eeri_daily": _compare_series(ecb_by_date, hkma_map),
            "vs_legacy_snapshot_014_18pt": legacy_cmp,
        },
        "records": records,
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "written_path": str(out_path),
                "record_count": len(records),
                "first_date": records[0]["observation_date"],
                "last_date": records[-1]["observation_date"],
                "max_observed_gap_hours": max_gap_hours,
                "records_sha256": records_sha256,
                "cross_validation_summary": payload["cross_validation_summary"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
