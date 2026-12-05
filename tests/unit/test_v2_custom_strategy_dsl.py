"""Tests for Wave 6 Safe Declarative Custom Strategy DSL, versioning & API integration."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side
from aqts_strategy.dsl_strategy import DeclarativeDslStrategy, validate_dsl_spec


def _sample_spec(
    *,
    name: str = "Safe_SMA_RSI_Strategy",
    position_weight: str = "0.60",
    take_profit_pct: str | None = "12.0",
    stop_loss_pct: str | None = "5.0",
) -> dict[str, object]:
    return {
        "schema_version": "aqts-dsl-v1",
        "name": name,
        "description": "Multi-indicator declarative strategy",
        "markets": ["US", "HK"],
        "position_weight": position_weight,
        "take_profit_pct": take_profit_pct,
        "stop_loss_pct": stop_loss_pct,
        "buy_rules": {
            "logic": "AND",
            "conditions": [
                {
                    "left": {"kind": "INDICATOR", "indicator": "SMA", "period": 3},
                    "op": "CROSS_ABOVE",
                    "right": {"kind": "INDICATOR", "indicator": "SMA", "period": 6},
                },
                {
                    "left": {"kind": "INDICATOR", "indicator": "RSI", "period": 5},
                    "op": "<",
                    "right": {"kind": "CONSTANT", "value": "85"},
                },
            ],
        },
        "sell_rules": {
            "logic": "OR",
            "conditions": [
                {
                    "left": {"kind": "INDICATOR", "indicator": "SMA", "period": 3},
                    "op": "CROSS_BELOW",
                    "right": {"kind": "INDICATOR", "indicator": "SMA", "period": 6},
                },
                {
                    "left": {"kind": "INDICATOR", "indicator": "RSI", "period": 5},
                    "op": ">",
                    "right": {"kind": "CONSTANT", "value": "90"},
                },
            ],
        },
    }


def _make_bars(closes: list[str]) -> tuple[NormalizedBar, ...]:
    start = date(2026, 1, 2)
    out: list[NormalizedBar] = []
    cur = start
    idx = 0
    while idx < len(closes):
        if cur.weekday() < 5:
            c = Decimal(closes[idx])
            ts = datetime(cur.year, cur.month, cur.day, 14, 30, tzinfo=UTC)
            avail = ts + timedelta(hours=7)
            out.append(
                NormalizedBar(
                    instrument_uid="US:SYN_TEST.US",
                    symbol="SYN_TEST.US",
                    market=Market.US,
                    currency=Currency.USD,
                    interval=BarInterval.D1,
                    provider="LOCAL_TEST",
                    origin_tag=DataOriginTag.SYNTHETIC,
                    timestamp_utc=ts,
                    market_date=cur,
                    exchange_tz="America/New_York",
                    ingested_at_utc=avail,
                    available_at_utc=avail,
                    data_version="test-v1",
                    open_raw=c,
                    high_raw=c + Decimal("1"),
                    low_raw=c - Decimal("1"),
                    close_raw=c,
                    volume=100_000,
                )
            )
            idx += 1
        cur += timedelta(days=1)
    return tuple(out)


def test_dsl_security_and_validation_rejects_code_or_invalid_bounds() -> None:
    bad_code = _sample_spec(name="evil __import__('os').system('id')")
    with pytest.raises(ValueError, match="forbidden code fragment"):
        validate_dsl_spec(bad_code)

    bad_eval = _sample_spec()
    bad_eval["description"] = "uses eval(x) inside text"
    with pytest.raises(ValueError, match="forbidden code fragment"):
        validate_dsl_spec(bad_eval)

    extra_field = _sample_spec()
    extra_field["python_hook"] = "lambda x: x"
    with pytest.raises(ValueError):
        validate_dsl_spec(extra_field)

    bad_weight = _sample_spec(position_weight="1.5")
    with pytest.raises(ValueError, match="position_weight"):
        validate_dsl_spec(bad_weight)

    bad_sl = _sample_spec(stop_loss_pct="100")
    with pytest.raises(ValueError, match="stop_loss_pct"):
        validate_dsl_spec(bad_sl)


def test_dsl_strategy_signals_tp_sl_and_pit_guard() -> None:
    spec = validate_dsl_spec(
        {
            "schema_version": "aqts-dsl-v1",
            "name": "TP_Trigger_Test",
            "position_weight": "0.50",
            "take_profit_pct": "10",
            "stop_loss_pct": "5",
            "buy_rules": {
                "logic": "AND",
                "conditions": [
                    {
                        "left": {"kind": "INDICATOR", "indicator": "CLOSE"},
                        "op": ">",
                        "right": {"kind": "CONSTANT", "value": "100"},
                    }
                ],
            },
            "sell_rules": {
                "logic": "AND",
                "conditions": [
                    {
                        "left": {"kind": "INDICATOR", "indicator": "CLOSE"},
                        "op": "<",
                        "right": {"kind": "CONSTANT", "value": "10"},
                    }
                ],
            },
        }
    )
    strat = DeclarativeDslStrategy(spec, strategy_id="custom:tp1", version="v1")
    # Bar 0: 105 -> BUY signal (recorded entry_bar_idx=0; T+1 open=106)
    # Bar 1: 106 -> HOLD (< 106 * 1.10 = 116.6)
    # Bar 2: 120 -> Take profit triggered (>= 116.6)
    bars = _make_bars(["105", "106", "120"])

    sig0 = strat.generate_signals({"SYN_TEST.US": bars[:1]}, bars[0].available_at_utc)
    assert sig0[0].side == Side.BUY

    sig1 = strat.generate_signals({"SYN_TEST.US": bars[:2]}, bars[1].available_at_utc)
    assert sig1[0].side == Side.HOLD

    sig2 = strat.generate_signals({"SYN_TEST.US": bars[:3]}, bars[2].available_at_utc)
    assert sig2[0].side == Side.SELL
    assert "take_profit" in sig2[0].reason

    # Look-ahead rejection
    with pytest.raises(ValueError, match="Look-ahead violation"):
        strat.generate_signals({"SYN_TEST.US": bars}, bars[0].available_at_utc)


def test_custom_strategy_api_crud_versioning_duplicate_export_backtest_compare(
    tmp_path: Path,
) -> None:
    app = create_app(state_dir=tmp_path)
    client = TestClient(app)

    # 1. Empty initial list
    r_list0 = client.get("/api/custom-strategies")
    assert r_list0.status_code == 200
    assert r_list0.json() == []

    # 2. Reject dangerous payload via API
    r_bad = client.post(
        "/api/custom-strategies",
        json={"spec": _sample_spec(name="bad eval(1)"), "change_note": "bad"},
    )
    assert r_bad.status_code == 422

    # 3. Create strategy (v1)
    r_create = client.post(
        "/api/custom-strategies",
        json={"spec": _sample_spec(), "change_note": "Create v1"},
    )
    assert r_create.status_code == 200
    created = r_create.json()
    cid = created["strategy_id"]
    full_id = created["full_strategy_id"]
    assert full_id == f"custom:{cid}"
    assert created["current_version"] == 1
    assert created["spec"]["position_weight"] == "0.60"
    assert created["spec"]["take_profit_pct"] == "12.0"
    assert created["spec"]["stop_loss_pct"] == "5.0"

    # 4. Update -> creates v2 while preserving v1 history
    updated_spec = _sample_spec(
        name="Safe_SMA_RSI_Strategy",
        position_weight="0.45",
        take_profit_pct="18.0",
        stop_loss_pct="4.0",
    )
    r_upd = client.put(
        f"/api/custom-strategies/{cid}",
        json={"spec": updated_spec, "change_note": "Tighten weight and widen TP"},
    )
    assert r_upd.status_code == 200
    v2 = r_upd.json()
    assert v2["current_version"] == 2
    assert v2["spec"]["position_weight"] == "0.45"

    r_vers = client.get(f"/api/custom-strategies/{cid}/versions")
    assert r_vers.status_code == 200
    vers = r_vers.json()
    assert [v["version"] for v in vers] == [2, 1]

    # Load v1 specifically
    r_v1 = client.get(f"/api/custom-strategies/{cid}?version=1")
    assert r_v1.status_code == 200
    assert r_v1.json()["spec"]["position_weight"] == "0.60"

    # 5. Duplicate strategy
    r_dup = client.post(f"/api/custom-strategies/{cid}/duplicate")
    assert r_dup.status_code == 200
    dup = r_dup.json()
    assert dup["strategy_id"] != cid
    assert dup["current_version"] == 1
    assert "(副本)" in dup["name"]

    # 6. Export strategy JSON with deterministic SHA-256
    r_exp = client.get(f"/api/custom-strategies/{cid}/export?version=1")
    assert r_exp.status_code == 200
    assert f"{cid}_v1.json" in r_exp.headers.get("content-disposition", "")
    exp_body = r_exp.json()
    canonical = json.dumps(
        exp_body["spec"], sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == exp_body["spec_sha256"]

    # 7. Run backtest on custom strategy (v2 & pinned v1) + check trades/orders
    r_bt_v2 = client.post(
        "/api/backtests/run",
        json={
            "symbols": ["SYN_AAPL.US"],
            "market": "US",
            "strategy_id": full_id,
            "start_date": "2026-01-02",
            "end_date": "2026-06-30",
            "initial_cash": "100000.00",
            "cost_mode": "BASE",
        },
    )
    assert r_bt_v2.status_code == 200
    bt2 = r_bt_v2.json()
    assert bt2["status"] == "COMPLETED"
    assert bt2["strategy_version"] == "v2"
    assert isinstance(bt2["orders"], list)
    # Position weight 0.45 is tighter than default 0.95 -> max concentration cannot exceed ~55%
    assert float(bt2["metrics"]["max_position_concentration_pct"]) <= 55.0

    r_bt_v1 = client.post(
        "/api/backtests/run",
        json={
            "symbols": ["SYN_AAPL.US"],
            "market": "US",
            "strategy_id": f"{full_id}@v1",
            "start_date": "2026-01-02",
            "end_date": "2026-06-30",
        },
    )
    assert r_bt_v1.status_code == 200
    assert r_bt_v1.json()["strategy_version"] == "v1"

    # 8. Compare custom strategy alongside built-in benchmarks
    r_cmp = client.post(
        "/api/backtests/compare",
        json={
            "symbol": "SYN_AAPL.US",
            "strategy_ids": [full_id, "buy_and_hold", "sma_crossover"],
        },
    )
    assert r_cmp.status_code == 200
    rows = r_cmp.json()["comparisons"]
    assert [row["strategy_id"] for row in rows] == [full_id, "buy_and_hold", "sma_crossover"]
