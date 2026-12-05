"""Read-only financial projections used in snapshot 009."""

from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from aqts_api.app import create_app


def test_sim_valuation_reads_existing_ledger(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    before = client.get("/api/sim/account").json()
    valuation = client.get("/api/sim/valuation").json()
    reconciliation = client.post("/api/sim/reconcile").json()
    assert valuation["nav"] == reconciliation["detail"]["nav_base"]
    assert valuation["exposure"] == "0.00"
    assert valuation["lots"] == []
    assert valuation["price_basis"] == "LOCAL_POSITION_AVERAGE_COST"
    assert valuation["fx_source"] == "SYNTHETIC_FX"
    assert client.get("/api/sim/account").json() == before


def test_monthly_view_uses_saved_nav_and_preserves_run(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    run = client.post("/api/backtests/run", json={}).json()
    base = "/api/backtests/" + run["run_id"]
    months = client.get(base + "/months").json()
    series = run["series"]
    previous = Decimal(run["metrics"]["initial_capital"])
    assert len(months) == len({d[:7] for d in series["dates"]}) == 6
    for row in months:
        indices = [i for i, d in enumerate(series["dates"]) if d.startswith(row["month"])]
        last = Decimal(str(series["nav"][indices[-1]]))
        assert Decimal(row["return_pct"]) == ((last / previous - 1) * 100).quantize(Decimal(".01"))
        previous = last
    assert client.get(base).json() == run
    assert client.get("/api/backtests/missing/months").status_code == 404
