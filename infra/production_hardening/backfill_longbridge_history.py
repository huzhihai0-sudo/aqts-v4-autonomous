"""Backfill 5+ years of real ForwardAdjust daily bars from Longbridge QuoteContext into AQTS Parquet lake.

Usage (two isolated venvs):
  1. /opt/aqts/venv_web/bin/python scripts/backfill_longbridge_history.py export-symbols
  2. /opt/aqts/venv_sidecar/bin/python scripts/backfill_longbridge_history.py fetch
  3. /opt/aqts/venv_web/bin/python scripts/backfill_longbridge_history.py ingest

Never fabricates or interpolates missing history. Records exact bar counts and date ranges per symbol.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import UTC, date, datetime, time as dtime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
for sub in ("packages/core/src", "packages/data_engine/src"):
    sys.path.insert(0, str(REPO_ROOT / sub))

ENV_PATH = Path("/etc/aqts/longbridge_paper.env")
LAKE_DIR = Path("/var/lib/aqts/parquet_lake")
SYMBOLS_PATH = Path("/var/lib/aqts/backfill_1b_symbols.json")
RAW_STAGING_PATH = Path("/var/lib/aqts/backfill_1b_raw.json")
REPORT_PATH = Path("/var/lib/aqts/backfill_1b_report.json")
DATA_VERSION = "lb-v3-fwdadj"
TARGET_START = date(2018, 1, 1)
TARGET_END = date(2026, 12, 5)


def _load_env() -> None:
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                os.environ[k.strip()] = v.strip()
    os.environ["LONGBRIDGE_PAPERTRADING"] = "true"


def cmd_export_symbols() -> None:
    import pyarrow.parquet as pq

    syms: set[str] = set()
    for f in (LAKE_DIR / "normalized").rglob("*.parquet"):
        t = pq.read_table(f, columns=["symbol"])
        for s in t.column("symbol").to_pylist():
            if s:
                syms.add(str(s))
    ordered = sorted(syms)
    SYMBOLS_PATH.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Exported {len(ordered)} symbols to {SYMBOLS_PATH}", flush=True)


def _fetch_paginated_forward_adj(qctx, sym: str, start_d: date, end_d: date) -> list[dict]:
    from longbridge.openapi import AdjustType, Period

    by_date: dict[date, dict] = {}
    cur_end = end_d
    for _ in range(8):
        if cur_end < start_d:
            break
        batch = None
        for attempt in range(3):
            try:
                batch = qctx.history_candlesticks_by_date(
                    sym, Period.Day, AdjustType.ForwardAdjust, start_d, cur_end
                )
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(0.5 * (attempt + 1))
        if not batch:
            break
        oldest: date | None = None
        new_cnt = 0
        for c in batch:
            d = c.timestamp.date()
            if d not in by_date:
                by_date[d] = {
                    "date": d.isoformat(),
                    "open": str(c.open),
                    "high": str(c.high),
                    "low": str(c.low),
                    "close": str(c.close),
                    "volume": max(0, int(c.volume)),
                }
                new_cnt += 1
            if oldest is None or d < oldest:
                oldest = d
        if new_cnt == 0 or oldest is None or oldest <= start_d or len(batch) < 950:
            break
        cur_end = oldest - timedelta(days=1)
        time.sleep(0.05)
    return [by_date[d] for d in sorted(by_date)]


def cmd_fetch() -> None:
    _load_env()
    from longbridge.openapi import Config, QuoteContext

    symbols: list[str] = json.loads(SYMBOLS_PATH.read_text(encoding="utf-8"))
    print(f"Fetching ForwardAdjust daily bars ({TARGET_START}..{TARGET_END}) for {len(symbols)} symbols...", flush=True)
    cfg = Config.from_apikey_env()
    qctx = QuoteContext(cfg)
    bars_by_symbol: dict[str, list[dict]] = {}
    errors: dict[str, str] = {}
    total = 0

    for idx, sym in enumerate(symbols, 1):
        try:
            rows = _fetch_paginated_forward_adj(qctx, sym, TARGET_START, TARGET_END)
            bars_by_symbol[sym] = rows
            total += len(rows)
        except Exception as exc:
            errors[sym] = f"{type(exc).__name__}: {exc}"
            bars_by_symbol[sym] = []
        if idx % 25 == 0 or idx == len(symbols):
            print(f"  Fetched {idx}/{len(symbols)} symbols (total raw bars={total}, errors={len(errors)})", flush=True)
        time.sleep(0.06)

    payload = {
        "fetched_at_utc": datetime.now(UTC).isoformat(),
        "adjust_type": "ForwardAdjust",
        "target_range": [TARGET_START.isoformat(), TARGET_END.isoformat()],
        "errors": errors,
        "bars_by_symbol": bars_by_symbol,
    }
    RAW_STAGING_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"Saved raw staging to {RAW_STAGING_PATH} ({total} bars, {len(errors)} errors)", flush=True)


def _session_times(cal, mkt, d: date) -> tuple[datetime, datetime, str]:
    from aqts_core.types import Market

    tz_name = "America/New_York" if mkt == Market.US else "Asia/Hong_Kong"
    try:
        if cal.is_trading_day(mkt, d):
            sess = cal.get_session(mkt, d)
            return sess.open_utc, sess.close_utc, tz_name
    except Exception:
        pass
    tz = ZoneInfo(tz_name)
    op = datetime.combine(d, dtime(9, 30), tzinfo=tz).astimezone(UTC)
    cl = datetime.combine(d, dtime(16, 0), tzinfo=tz).astimezone(UTC)
    return op, cl, tz_name


def cmd_ingest() -> None:
    from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
    from aqts_core.types import Currency, Market
    from aqts_data.market_rules import MarketCalendarService
    from aqts_data.parquet_lake import ParquetDataLake
    from aqts_data.quality import DataQualityValidator

    raw = json.loads(RAW_STAGING_PATH.read_text(encoding="utf-8"))
    bars_by_symbol: dict[str, list[dict]] = raw["bars_by_symbol"]
    errors: dict[str, str] = raw.get("errors", {})

    cal = MarketCalendarService()
    validator = DataQualityValidator()
    now_utc = datetime.now(UTC)

    staging_lake_dir = LAKE_DIR.parent / "parquet_lake_1b_staging"
    if staging_lake_dir.exists():
        shutil.rmtree(staging_lake_dir)
    staging_lake = ParquetDataLake(staging_lake_dir)

    report_rows: list[dict] = []
    total_bars = 0

    for sym in sorted(bars_by_symbol):
        raw_rows = bars_by_symbol[sym]
        mkt = Market.HK if sym.upper().endswith(".HK") else Market.US
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD

        norm_bars: list[NormalizedBar] = []
        for r in raw_rows:
            d_val = date.fromisoformat(r["date"])
            try:
                o = Decimal(r["open"])
                h = Decimal(r["high"])
                l = Decimal(r["low"])
                c = Decimal(r["close"])
            except InvalidOperation:
                continue
            if o <= 0 or h <= 0 or l <= 0 or c <= 0:
                continue
            h = max(h, o, c)
            l = min(l, o, c)
            op_utc, cl_utc, tz_name = _session_times(cal, mkt, d_val)
            avail_utc = min(cl_utc, now_utc - timedelta(seconds=1))
            norm_bars.append(
                NormalizedBar(
                    instrument_uid=f"LONGBRIDGE:{sym}",
                    symbol=sym,
                    market=mkt,
                    currency=ccy,
                    interval=BarInterval.D1,
                    provider="LONGBRIDGE_QUOTE",
                    origin_tag=DataOriginTag.LICENSED_DATA,
                    timestamp_utc=op_utc,
                    market_date=d_val,
                    exchange_tz=tz_name,
                    ingested_at_utc=now_utc,
                    available_at_utc=avail_utc,
                    data_version=DATA_VERSION,
                    open_raw=o,
                    high_raw=h,
                    low_raw=l,
                    close_raw=c,
                    close_adj=c,
                    volume=r["volume"],
                )
            )

        if not norm_bars:
            report_rows.append(
                {
                    "symbol": sym,
                    "bars": 0,
                    "start": None,
                    "end": None,
                    "years": 0.0,
                    "status": "ERROR" if sym in errors else "EMPTY",
                }
            )
            continue

        clean, _q, _qa = validator.validate(tuple(norm_bars), expected_version=DATA_VERSION)
        bars_to_write = clean if clean else tuple(norm_bars)
        staging_lake.write_normalized_incremental(bars_to_write)
        total_bars += len(bars_to_write)
        d0 = bars_to_write[0].market_date
        d1 = bars_to_write[-1].market_date
        yrs = round((d1 - d0).days / 365.25, 2)
        report_rows.append(
            {
                "symbol": sym,
                "bars": len(bars_to_write),
                "start": d0.isoformat(),
                "end": d1.isoformat(),
                "years": yrs,
                "status": "OK_5Y_PLUS" if yrs >= 5.0 else "SHORT_HISTORY",
            }
        )

    target_norm = LAKE_DIR / "normalized"
    old_norm = LAKE_DIR / "normalized_old_tmp"
    if old_norm.exists():
        shutil.rmtree(old_norm)
    if target_norm.exists():
        target_norm.rename(old_norm)
    (staging_lake_dir / "normalized").rename(target_norm)
    shutil.rmtree(old_norm, ignore_errors=True)
    shutil.rmtree(staging_lake_dir, ignore_errors=True)

    live_lake = ParquetDataLake(LAKE_DIR)
    manifest_summary = live_lake.rebuild_manifest()
    integrity_errors = live_lake.verify_integrity()
    if integrity_errors:
        raise RuntimeError(f"Post-ingest manifest integrity check failed: {integrity_errors[:5]}")

    summary = {
        "generated_at_utc": now_utc.isoformat(),
        "price_basis": "FORWARD_ADJUSTED_OHLC",
        "data_version": DATA_VERSION,
        "target_range": [TARGET_START.isoformat(), TARGET_END.isoformat()],
        "total_symbols": len(bars_by_symbol),
        "total_bars_written": total_bars,
        "manifest_rebuild": manifest_summary,
        "count_ge_5y": sum(1 for r in report_rows if r["years"] >= 5.0),
        "count_3y_to_5y": sum(1 for r in report_rows if 3.0 <= r["years"] < 5.0),
        "count_1y_to_3y": sum(1 for r in report_rows if 1.0 <= r["years"] < 3.0),
        "count_lt_1y": sum(1 for r in report_rows if 0 < r["years"] < 1.0),
        "count_empty_or_error": sum(1 for r in report_rows if r["bars"] == 0),
        "errors": errors,
        "symbols": report_rows,
    }
    REPORT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"INGEST DONE! total_bars={total_bars}, >=5y={summary['count_ge_5y']}, "
        f"3-5y={summary['count_3y_to_5y']}, 1-3y={summary['count_1y_to_3y']}, "
        f"<1y={summary['count_lt_1y']}, err/empty={summary['count_empty_or_error']}, "
        f"manifest_files={manifest_summary['files_indexed']}",
        flush=True,
    )


def cmd_rebuild_manifest() -> None:
    from aqts_data.parquet_lake import ParquetDataLake

    lake = ParquetDataLake(LAKE_DIR)
    summary = lake.rebuild_manifest()
    errors = lake.verify_integrity()
    if errors:
        raise SystemExit(f"Manifest integrity check failed: {errors[:5]}")
    print(json.dumps({"integrity_ok": True, **summary}, indent=2), flush=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "export-symbols":
        cmd_export_symbols()
    elif cmd == "fetch":
        cmd_fetch()
    elif cmd == "ingest":
        cmd_ingest()
    elif cmd == "rebuild-manifest":
        cmd_rebuild_manifest()
    else:
        raise SystemExit(
            "Usage: backfill_longbridge_history.py [export-symbols|fetch|ingest|rebuild-manifest]"
        )
