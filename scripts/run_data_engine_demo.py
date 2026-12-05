"""End-to-end V0.1 offline data engine demo producing an interactive HTML report."""

from __future__ import annotations

import csv
import json
import shutil
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import plotly.graph_objects as go

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.corporate_actions import (
    ActionKind,
    CorporateActionEvent,
    CorporateActionProcessor,
)
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.importers import generate_synthetic_bars, import_from_csv
from aqts_data.parquet_lake import ParquetDataLake
from aqts_data.quality import DataQualityValidator


def run_demo(output_dir: Path) -> dict[str, object]:
    output_dir.mkdir(parents=True, exist_ok=True)
    lake_dir = output_dir / "demo_lake"
    if lake_dir.exists():
        shutil.rmtree(lake_dir)
    lake = ParquetDataLake(lake_dir)

    # 1. Generate explicitly tagged SYNTHETIC US & HK bars
    us_bars = generate_synthetic_bars(
        symbol="SYN_AAPL.US",
        market=Market.US,
        start_date=date(2026, 3, 2),
        num_days=15,
        base_price=Decimal("200.00"),
    )
    hk_bars = generate_synthetic_bars(
        symbol="SYN_0700.HK",
        market=Market.HK,
        start_date=date(2026, 3, 2),
        num_days=15,
        base_price=Decimal("380.00"),
    )

    # 2. Export US bars to CSV and inject 1 bad OHLC bar + 1 duplicate to demonstrate quarantine
    csv_path = output_dir / "synthetic_us_input.csv"
    bad_bar = NormalizedBar(
        instrument_uid=us_bars[0].instrument_uid,
        symbol=us_bars[0].symbol,
        market=Market.US,
        currency=Currency.USD,
        interval=BarInterval.D1,
        provider="LOCAL_SYNTHETIC_GENERATOR",
        origin_tag=DataOriginTag.SYNTHETIC,
        timestamp_utc=us_bars[2].timestamp_utc,
        market_date=us_bars[2].market_date,
        exchange_tz="America/New_York",
        ingested_at_utc=us_bars[2].ingested_at_utc,
        available_at_utc=us_bars[2].available_at_utc,
        data_version="syn-v1",
        open_raw=Decimal("205.00"),
        high_raw=Decimal("190.00"),  # intentional OHLC violation
        low_raw=Decimal("210.00"),
        close_raw=Decimal("200.00"),
        volume=-100,
    )
    all_raw = (*us_bars, bad_bar, us_bars[0])
    fieldnames = [
        "instrument_uid",
        "symbol",
        "market",
        "currency",
        "interval",
        "provider",
        "origin_tag",
        "timestamp_utc",
        "market_date",
        "exchange_tz",
        "ingested_at_utc",
        "available_at_utc",
        "data_version",
        "open_raw",
        "high_raw",
        "low_raw",
        "close_raw",
        "volume",
        "is_closed",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for b in all_raw:
            w.writerow(
                {
                    "instrument_uid": b.instrument_uid,
                    "symbol": b.symbol,
                    "market": b.market.value,
                    "currency": b.currency.value,
                    "interval": b.interval.value,
                    "provider": b.provider,
                    "origin_tag": b.origin_tag.value,
                    "timestamp_utc": b.timestamp_utc.isoformat(),
                    "market_date": b.market_date.isoformat(),
                    "exchange_tz": b.exchange_tz,
                    "ingested_at_utc": b.ingested_at_utc.isoformat(),
                    "available_at_utc": b.available_at_utc.isoformat(),
                    "data_version": b.data_version,
                    "open_raw": str(b.open_raw),
                    "high_raw": str(b.high_raw),
                    "low_raw": str(b.low_raw),
                    "close_raw": str(b.close_raw),
                    "volume": str(b.volume),
                    "is_closed": "true",
                }
            )

    imported_us = import_from_csv(csv_path, DataOriginTag.SYNTHETIC)

    # 3. Validate quality & quarantine anomalies
    validator = DataQualityValidator()
    clean_us, q_us, report_us = validator.validate(imported_us, expected_version="syn-v1")
    clean_hk, q_hk, report_hk = validator.validate(hk_bars, expected_version="syn-v1")

    # 4. Apply PIT corporate action (cash dividend on US 10th trading day)
    ca_proc = CorporateActionProcessor()
    div_event = CorporateActionEvent(
        instrument_uid=clean_us[0].instrument_uid,
        symbol="SYN_AAPL.US",
        kind=ActionKind.CASH_DIVIDEND,
        ex_date=clean_us[10].market_date,
        available_at_utc=datetime(2026, 3, 10, 21, 0, tzinfo=UTC),
        value=Decimal("1.50"),
    )
    adj_us = ca_proc.apply_pit_research_adjustment(
        clean_us, (div_event,), as_of_utc=datetime(2026, 3, 31, 23, 0, tzinfo=UTC)
    )

    # 5. Store into Parquet lake, verify integrity, freeze snapshot
    lake.write_normalized_incremental(adj_us)
    lake.write_normalized_incremental(clean_hk)
    lake.write_quarantine("demo_us_batch", q_us)
    integrity_errors = lake.verify_integrity()
    snap_dir = lake.create_snapshot("DEMO_SNAP_001")

    # 6. DuckDB SQL & PIT verification
    db = DuckDBAnalyticsEngine(lake_dir)
    pit_mid = db.query_pit_bars(
        as_of_utc=datetime(2026, 3, 10, 22, 0, tzinfo=UTC), symbols=("SYN_AAPL.US",)
    )
    rolling = db.query_rolling_stats(
        "SYN_AAPL.US", as_of_utc=datetime(2026, 3, 31, 23, 0, tzinfo=UTC), window=5
    )
    aligned = db.query_cross_market_alignment(
        "SYN_AAPL.US", "SYN_0700.HK", as_of_utc=datetime(2026, 3, 31, 23, 0, tzinfo=UTC)
    )
    summary_rows = db.query_quality_summary()
    db.close()

    # 7. Render interactive HTML report with Plotly
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=[r["market_date"] for r in rolling],
            y=[r["close_raw"] for r in rolling],
            mode="lines+markers",
            name="SYN_AAPL.US Close (SYNTHETIC)",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[r["market_date"] for r in rolling],
            y=[r["rolling_ma"] for r in rolling],
            mode="lines",
            name="5-Day Rolling MA (DuckDB)",
        )
    )
    fig.update_layout(
        title="AQTS V0.1 Offline Data Engine Demo — SYNTHETIC US/HK Pipeline",
        xaxis_title="Market Date",
        yaxis_title="Price (USD, SYNTHETIC)",
        template="plotly_white",
    )
    chart_html = fig.to_html(full_html=False, include_plotlyjs="cdn")

    html_path = output_dir / "data_engine_demo_report.html"
    html_content = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>AQTS V0.1 离线金融数据引擎演示报告</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 24px; color: #1f2937; }}
.badge {{ display: inline-block; padding: 3px 10px; border-radius: 12px;
  font-size: 12px; font-weight: 600; background: #fef3c7; color: #92400e; }}
.ok {{ background: #dcfce7; color: #166534; }}
table {{ border-collapse: collapse; width: 100%; margin: 16px 0; }}
th, td {{ border: 1px solid #d1d5db; padding: 8px 10px; text-align: left; font-size: 14px; }}
th {{ background: #f3f4f6; }}
</style>
</head>
<body>
<h1>AQTS V0.1 离线金融数据引擎端到端运行报告</h1>
<p><span class="badge">数据来源标签：SYNTHETIC（合成演示数据，非真实金融行情）</span>
<span class="badge ok">Parquet 完整性校验：{len(integrity_errors)} 异常</span></p>
<h2>1. 管道执行摘要</h2>
<table>
<tr><th>检查维度</th><th>结果</th></tr>
<tr><td>美股 CSV 导入与质量检测（含注入 2 条异常）</td>
<td>总 {report_us.total_records} / 通过 {report_us.clean_records}
/ 隔离 {report_us.quarantined_records} / 评分 {report_us.quality_score}</td></tr>
<tr><td>港股合成日线质量检测</td>
<td>总 {report_hk.total_records} / 通过 {report_hk.clean_records}
/ 隔离 {report_hk.quarantined_records} / 评分 {report_hk.quality_score}</td></tr>
<tr><td>DuckDB PIT 查询（截至 2026-03-10 22:00 UTC）</td>
<td>返回 {len(pit_mid)} 条（严格排除 03-11 后未来数据）</td></tr>
<tr><td>跨市场（US/HK）交易日对齐行数</td><td>{len(aligned)} 个对齐日期</td></tr>
<tr><td>冻结快照目录</td><td>{snap_dir.name}</td></tr>
</table>
<h2>2. DuckDB 滚动均线与合成价格可视化</h2>
{chart_html}
<h2>3. 数据湖质量汇总（DuckDB SQL 输出）</h2>
<pre>{json.dumps(summary_rows, indent=2, ensure_ascii=False)}</pre>
</body>
</html>"""
    html_path.write_text(html_content, encoding="utf-8")

    return {
        "us_quality_score": str(report_us.quality_score),
        "us_quarantined": report_us.quarantined_records,
        "hk_quality_score": str(report_hk.quality_score),
        "pit_mid_count": len(pit_mid),
        "aligned_days": len(aligned),
        "integrity_errors": len(integrity_errors),
        "html_report": str(html_path),
    }


def main() -> int:
    out = Path(__file__).resolve().parent.parent / "artifacts" / "demo_run"
    result = run_demo(out)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
