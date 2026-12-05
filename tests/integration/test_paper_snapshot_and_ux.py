"""Tests for read-only /api/paper-snapshot and synced watchlist ordering."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import create_app


def test_paper_snapshot_absent_by_default_and_reads_local_snapshot(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    empty_resp = client.get("/api/paper-snapshot")
    assert empty_resp.status_code == 200
    empty_data = empty_resp.json()
    assert empty_data["available"] is False
    assert empty_data["holdings"] == []

    snap = {
        "available": True,
        "mode": "SHADOW_ONLINE_LOCAL_COPY",
        "masked_account_id": "lb_papertrading_****6299",
        "region": "HK",
        "write_calls_made": 0,
        "balances": [{"currency": "HKD", "total_cash": "1000.00", "net_assets": "2000.00"}],
        "holdings": [{"symbol": "NVDA.US", "quantity": "10"}],
        "sync_summary": {"equities_synced_count": 1},
    }
    (tmp_path / "longbridge_paper_snapshot.json").write_text(json.dumps(snap), encoding="utf-8")
    pop_resp = client.get("/api/paper-snapshot")
    assert pop_resp.status_code == 200
    pop_data = pop_resp.json()
    assert pop_data["available"] is True
    assert pop_data["masked_account_id"] == "lb_papertrading_****6299"
    assert pop_data["holdings"][0]["symbol"] == "NVDA.US"


def test_watchlist_prioritizes_licensed_synced_holdings_over_synthetic(tmp_path: Path) -> None:
    from aqts_core.local_store import LocalStateStore

    app = create_app(tmp_path)
    store = LocalStateStore(tmp_path / "aqts_state.db")
    store.upsert_watchlist("ZZZ.US", "US", "Zebra Inc", "50.00", "LICENSED_DATA")
    store.upsert_watchlist("NVDA.US", "US", "[持仓] NVIDIA", "180.00", "LICENSED_DATA")

    client = TestClient(app)
    wl = client.get("/api/watchlist").json()
    symbols = [row["symbol"] for row in wl]
    assert symbols.index("NVDA.US") < symbols.index("ZZZ.US")
    assert symbols.index("ZZZ.US") < symbols.index("SYN_AAPL.US")


def test_create_app_respects_aqts_state_dir_env(tmp_path: Path, monkeypatch: object) -> None:
    custom_state = tmp_path / "custom_env_state"
    monkeypatch.setenv("AQTS_STATE_DIR", str(custom_state))  # type: ignore[attr-defined]
    client = TestClient(create_app())
    assert client.get("/api/health").status_code == 200
    assert (custom_state / "aqts_state.db").exists()
