"""End-to-end API, single-ledger consistency, and zero-CDN offline checks for V0.1 Web."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import create_app


def test_v01_web_api_end_to_end_and_offline_guarantees() -> None:
    client = TestClient(create_app())

    # 1. Health & status
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["broker_live_trading_enabled"] is False
    assert h.json()["external_cdn_required"] is False

    st = client.get("/api/status")
    assert st.status_code == 200
    assert st.json()["registered_strategies"] >= 6

    # 2. Watchlist, strategies, market data, quality, tasks
    assert client.get("/api/watchlist").status_code == 200
    assert len(client.get("/api/strategies").json()) >= 6
    bars = client.get("/api/market-data/bars?symbol=SYN_AAPL.US&market=US").json()
    assert bars["origin_tag"] == "SYNTHETIC"
    assert len(bars["bars"]) > 50
    assert client.get("/api/data-quality").status_code == 200
    assert client.get("/api/tasks").status_code == 200

    # 3. Run interactive backtest & verify progress, result, experiment list, HTML export
    run_res = client.post(
        "/api/backtests/run",
        json={
            "symbols": ["SYN_AAPL.US"],
            "market": "US",
            "strategy_id": "sma_crossover",
            "params": {"fast": 5, "slow": 15},
            "initial_cash": "100000.00",
            "cost_mode": "BASE",
        },
    )
    assert run_res.status_code == 200
    body = run_res.json()
    rid = body["run_id"]
    assert body["status"] == "COMPLETED"
    assert client.get(f"/api/backtests/{rid}/progress").json()["progress_pct"] == 100
    assert client.get(f"/api/backtests/{rid}").json()["metrics"] == body["metrics"]
    assert client.get(f"/api/reports/{rid}").status_code == 200
    assert any(e["run_id"] == rid for e in client.get("/api/experiments").json())

    # 4. Multi-strategy comparison
    cmp_res = client.post(
        "/api/backtests/compare",
        json={"symbol": "SYN_AAPL.US", "strategy_ids": ["buy_and_hold", "sma_crossover"]},
    )
    assert cmp_res.status_code == 200
    assert len(cmp_res.json()["comparisons"]) == 2

    # 5. Offline static assets: zero external CDN references
    static_root = Path(__file__).resolve().parents[2] / "apps" / "web" / "static"
    for f in static_root.rglob("*"):
        if f.is_file():
            txt = f.read_text(encoding="utf-8")
            assert "cdn." not in txt.lower()
            assert "https://" not in txt.lower()
            assert "http://" not in txt.lower()
