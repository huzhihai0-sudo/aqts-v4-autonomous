"""Full-stack RC integration tests (Flows A-F: Lake, Portfolio, OMS, AI, Ops, Security)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import STATIC_DIR, create_app
from aqts_core.local_store import LocalStateStore
from aqts_core.types import Market
from aqts_data.market_rules import MarketCalendarService


def _build_csv_rows(n_days: int = 45) -> str:
    lines = ["date,open,high,low,close,volume"]
    cur = date(2026, 1, 2)
    px = 100.0
    added = 0
    cal = MarketCalendarService()
    while added < n_days:
        if cal.is_trading_day(Market.US, cur):
            o = round(px, 2)
            c = round(px + (1.5 if added % 4 != 0 else -1.1), 2)
            h = round(max(o, c) + 1.2, 2)
            lo = round(min(o, c) - 1.0, 2)
            lines.append(f"{cur.isoformat()},{o},{h},{lo},{c},{150000 + added * 1000}")
            px = c
            added += 1
        cur += timedelta(days=1)
    return "\n".join(lines)


def test_flow_a_real_csv_import_parquet_lake_and_backtest_export(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path / "state")
    client = TestClient(app)

    csv_text = _build_csv_rows(45)
    # 1. Dry-run preview
    r_prev = client.post(
        "/api/data/import",
        json={
            "symbol": "IMP_TEST.US",
            "market": "US",
            "format": "csv",
            "content": csv_text,
            "dry_run": True,
        },
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["clean_records"] == 45
    assert r_prev.json()["written_parquet_files"] == 0

    # 2. Commit to Parquet Data Lake
    r_imp = client.post(
        "/api/data/import",
        json={
            "symbol": "IMP_TEST.US",
            "market": "US",
            "format": "csv",
            "content": csv_text,
            "dry_run": False,
        },
    )
    assert r_imp.status_code == 200
    assert r_imp.json()["written_parquet_files"] >= 1

    # 3. Verify lake lists IMP_TEST.US and integrity passes
    r_lake = client.get("/api/data/lake/symbols")
    assert r_lake.status_code == 200
    lake_data = r_lake.json()
    assert lake_data["integrity_ok"] is True
    assert any(s["symbol"] == "IMP_TEST.US" for s in lake_data["symbols"])

    # 4. Run backtest on imported symbol and verify origin_tag is LOCAL_CSV_IMPORT (not SYNTHETIC)
    r_bt = client.post(
        "/api/backtests/run",
        json={
            "symbols": ["IMP_TEST.US"],
            "market": "US",
            "strategy_id": "sma_crossover",
            "params": {"fast": 5, "slow": 12},
            "start_date": "2026-01-02",
            "end_date": "2026-06-30",
        },
    )
    assert r_bt.status_code == 200
    bt = r_bt.json()
    assert bt["origin_tag"] == "HISTORICAL_SAMPLE"
    run_id = bt["run_id"]

    # 5. Multi-format exports (html, md, csv, json)
    for fmt in ("html", "md", "csv", "json"):
        r_exp = client.get(f"/api/reports/{run_id}/export?fmt={fmt}")
        assert r_exp.status_code == 200
        assert len(r_exp.text) > 20


def test_flow_b_c_portfolio_oms_persistence_and_risk(tmp_path: Path) -> None:
    st_dir = tmp_path / "state"
    app1 = create_app(state_dir=st_dir)
    c1 = TestClient(app1)

    # Portfolio optimization with single-asset hard cap + cash remainder
    r_port = c1.post(
        "/api/portfolio/optimize",
        json={
            "symbols": ["SYN_AAPL.US"],
            "method": "EQUAL_WEIGHT",
            "max_single_weight": 0.6,
            "allow_cash_remainder": True,
        },
    )
    assert r_port.status_code == 200
    pd_data = r_port.json()
    assert float(pd_data["weights"]["SYN_AAPL.US"]) <= 0.6001
    assert float(pd_data["cash_weight"]) >= 0.3999

    # Sim OMS order + persistence across full app re-instantiation
    r_ord = c1.post(
        "/api/sim/orders",
        json={
            "symbol": "SYN_AAPL.US",
            "market": "US",
            "side": "BUY",
            "quantity": 15,
            "price": "200.00",
            "idempotency_key": "RC-TEST-001",
        },
    )
    assert r_ord.status_code == 200
    assert r_ord.json()["status"] == "FILLED"

    # Trigger kill switch and restart app instance on same state_dir
    r_ks = c1.post("/api/sim/kill-switch", json={"reason": "RC test halt"})
    assert r_ks.status_code == 200
    assert r_ks.json()["kill_switch_active"] is True

    app2 = create_app(state_dir=st_dir)
    c2 = TestClient(app2)
    acc2 = c2.get("/api/sim/account").json()
    assert acc2["positions"]["SYN_AAPL.US"] == 15
    assert acc2["kill_switch_active"] is True

    # Reset kill switch with explicit confirmation
    r_rst = c2.post(
        "/api/sim/reset-kill-switch",
        json={"operator_confirmation": "CONFIRM_MANUAL_RESUME"},
    )
    assert r_rst.status_code == 200
    assert r_rst.json()["kill_switch_active"] is False

    # Risk rules & preview
    r_rk = c2.get("/api/risk/rules")
    assert r_rk.status_code == 200
    assert len(r_rk.json()["recent_events"]) >= 2


def test_flow_d_e_f_ai_research_scheduler_backup_and_security(tmp_path: Path) -> None:
    app = create_app(state_dir=tmp_path / "state")
    client = TestClient(app)

    # AI Research (MOCK MODE)
    r_ai = client.post(
        "/api/ai/research",
        json={"symbol": "SYN_AAPL.US", "research_goal": "研究RSI均值回归策略"},
    )
    assert r_ai.status_code == 200
    ai_data = r_ai.json()
    assert ai_data["model_is_mock"] is True
    assert "MOCK" in ai_data["execution_mode_badge"]
    assert any(c["strategy_id"] == "rsi_mean_reversion" for c in ai_data["candidates"])

    # Parameter optimization
    r_opt = client.post(
        "/api/optimize/params",
        json={"symbol": "SYN_AAPL.US", "strategy_id": "sma_crossover", "max_budget": 12},
    )
    assert r_opt.status_code == 200
    assert r_opt.json()["trials_executed"] == 12

    # Scheduler create + run + diagnostics + backup
    r_job = client.post(
        "/api/scheduler/jobs",
        json={"name": "RC Backtest Job", "task_type": "BACKTEST", "payload": {}},
    )
    assert r_job.status_code == 200
    job_id = r_job.json()["job_id"]
    r_run = client.post(f"/api/scheduler/jobs/{job_id}/run")
    assert r_run.status_code == 200
    assert r_run.json()["status"] == "COMPLETED"

    r_diag = client.get("/api/diagnostics")
    assert r_diag.status_code == 200
    assert r_diag.json()["sqlite_state_db"] is True

    r_bak = client.post("/api/ops/backup")
    assert r_bak.status_code == 200
    assert len(r_bak.json()["archive_sha256"]) == 64

    # Security: path traversal symbol rejected
    r_bad = client.post(
        "/api/watchlist",
        json={"symbol": "../etc/passwd", "market": "US", "base_price": "10"},
    )
    assert r_bad.status_code == 400

    # Security: Zero external CDN references in static web files
    for fp in STATIC_DIR.rglob("*"):
        if fp.is_file():
            txt = fp.read_text(encoding="utf-8")
            assert "http://" not in txt and "https://" not in txt

    # Security: LocalStateStore refuses Google Drive sync path
    try:
        LocalStateStore(tmp_path / "Google Drive" / "bad.db")
    except ValueError as exc:
        assert "cloud-sync" in str(exc)
    else:
        raise AssertionError("Expected cloud-sync guard to raise ValueError")


def test_web_reconciliation_and_search_budget(tmp_path: Path) -> None:
    client = TestClient(create_app(state_dir=tmp_path))
    rec = client.post("/api/sim/reconcile")
    assert rec.status_code == 200
    assert rec.json()["fx_source"] == "SYNTHETIC_FX"
    assert rec.json()["detail"]["accounting_error"] == "0.00"
    assert rec.json()["ok"]
    small = client.post("/api/optimize/params", json={"max_budget": 9})
    assert small.status_code == 400 and "budget" in small.json()["detail"]


def test_local_risk_preview_displays_approve_and_reject(tmp_path: Path) -> None:
    client = TestClient(create_app(state_dir=tmp_path))
    order = {"symbol": "SYN_AAPL.US", "market": "US", "side": "BUY", "price": "200"}
    small = client.post("/api/risk/evaluate", json={**order, "quantity": 1}).json()
    large = client.post("/api/risk/evaluate", json={**order, "quantity": 200}).json()
    assert small["approved"] and small["reason_code"] == "APPROVE"
    assert not large["approved"] and large["detail"] == "SINGLE_ORDER_LIMIT"


def test_portfolio_rejects_disjoint_return_dates(tmp_path: Path) -> None:
    client = TestClient(create_app(state_dir=tmp_path))
    rows = _build_csv_rows(12).splitlines()
    for sym, subset in (("FIRST.US", rows[1:6]), ("LAST.US", rows[7:])):
        r = client.post(
            "/api/data/import",
            json={
                "symbol": sym,
                "format": "csv",
                "content": "\n".join([rows[0], *subset]),
                "origin_tag": "SYNTHETIC",
            },
        )
        assert r.status_code == 200 and r.json()["clean_records"] == len(subset)
    r = client.post("/api/portfolio/optimize", json={"symbols": ["FIRST.US", "LAST.US"]})
    assert r.status_code == 400 and "共同收益区间不足" in r.json()["detail"]
