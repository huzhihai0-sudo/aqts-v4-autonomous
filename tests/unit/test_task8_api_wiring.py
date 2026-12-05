"""Task 8 API wiring tests: backward-compatible regime_breakdown & impact_cost_summary on POST /api/backtests/run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.parquet_lake import ParquetDataLake


def test_backtests_run_includes_regime_breakdown_and_impact_cost_backward_compatibly(
    tmp_path: Path,
) -> None:
    app = create_app(state_dir=tmp_path / "state")
    client = TestClient(app)

    resp = client.post(
        "/api/backtests/run",
        json={
            "strategy_id": "sma_crossover",
            "symbols": ["SYN_AAPL.US"],
            "start_date": "2025-01-02",
            "end_date": "2026-06-30",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    # All legacy keys remain intact (backward compatible)
    assert "run_id" in body and "metrics" in body and "series" in body and "orders" in body
    # New Task 8 keys present
    assert set(body["regime_breakdown"].keys()) == {"BULL", "BEAR", "SIDEWAYS"}
    for reg in ("BULL", "BEAR", "SIDEWAYS"):
        assert "days" in body["regime_breakdown"][reg]
        assert "cumulative_return_pct" in body["regime_breakdown"][reg]
        assert "annualized_sharpe" in body["regime_breakdown"][reg]
        assert "max_drawdown_pct" in body["regime_breakdown"][reg]
    assert "impact_cost_summary" in body
    assert "estimated_impact_bps" in body["impact_cost_summary"]
    assert "reason" in body["impact_cost_summary"]


def test_backtests_run_returns_dash_when_volume_missing_never_default(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    lake = ParquetDataLake(state_dir / "parquet_lake")
    # Write a symbol with 0 volume bars to verify missing-volume -> "—", never fills a default!
    bars = []
    d = date(2025, 1, 2)
    px = Decimal("100.00")
    for i in range(60):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        px = px + (Decimal("1.50") if i % 3 != 0 else Decimal("-0.80"))
        ts = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        bars.append(
            NormalizedBar(
                instrument_uid="US:NOVOL.US",
                symbol="NOVOL.US",
                market=Market.US,
                currency=Currency.USD,
                interval=BarInterval.D1,
                provider="UNIT_TEST",
                origin_tag=DataOriginTag.SYNTHETIC,
                timestamp_utc=ts,
                market_date=d,
                exchange_tz="America/New_York",
                ingested_at_utc=ts,
                available_at_utc=ts,
                data_version="v1",
                open_raw=px,
                high_raw=px + Decimal("1"),
                low_raw=px - Decimal("1"),
                close_raw=px,
                close_adj=px,
                volume=0,  # Missing / zero volume!
                is_closed=True,
            )
        )
        d += timedelta(days=1)
    lake.write_normalized_incremental(tuple(bars))

    app = create_app(state_dir=state_dir)
    client = TestClient(app)
    resp = client.post(
        "/api/backtests/run",
        json={
            "strategy_id": "sma_crossover",
            "symbols": ["NOVOL.US"],
            "start_date": "2025-01-02",
            "end_date": "2025-05-01",
        },
    )
    assert resp.status_code == 200
    imp = resp.json()["impact_cost_summary"]
    assert imp["available"] is False
    assert imp["estimated_impact_bps"] == "—"
    assert imp["adv_20d_shares"] == "—"
    assert "成交量数据缺失" in imp["reason"]
