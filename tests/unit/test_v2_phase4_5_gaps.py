"""Phase 4-5 regression tests: HKEX board-lots, scheduler pause/resume, RBAC/CSRF, and V2 UI."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.runtime_mode import RuntimeMode
from aqts_data.hk_board_lots import (
    UnknownHkBoardLotError,
    canonicalize_hk_symbol,
    resolve_hk_board_lot,
)
from aqts_research.scheduler import JobStatus, LocalResearchScheduler, ResearchJob

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_hk_board_lot_resolution_and_api(tmp_path: Path) -> None:
    assert canonicalize_hk_symbol("0700.HK") == "700.HK"
    assert canonicalize_hk_symbol("00700.HK") == "700.HK"
    assert canonicalize_hk_symbol("01810.hk") == "1810.HK"

    xiaomi = resolve_hk_board_lot("1810.HK")
    assert xiaomi.lot_size == 200
    assert xiaomi.canonical_symbol == "1810.HK"

    tencent = resolve_hk_board_lot("0700.HK")
    assert tencent.lot_size == 100
    assert tencent.canonical_symbol == "700.HK"

    jd = resolve_hk_board_lot("9618.HK")
    assert jd.lot_size == 50
    assert jd.canonical_symbol == "9618.HK"

    app = create_app(state_dir=tmp_path / "lot_state", runtime_mode=RuntimeMode.OFFLINE_REPLAY)
    with TestClient(app) as client:
        for sym, expected in [("1810.HK", 200), ("0700.HK", 100), ("9618.HK", 50), ("SYN_0700.HK", 100)]:
            resp = client.get(f"/api/market-data/board-lots?symbol={sym}&market=HK")
            assert resp.status_code == 200
            data = resp.json()
            assert data["market"] == "HK"
            assert data["lot_size"] == expected
            assert data["effective_date"] == "2026-12-01"

        # BUG-003: unknown HK symbols MUST fail closed rather than defaulting to 100
        with pytest.raises(UnknownHkBoardLotError):
            resolve_hk_board_lot("UNKNOWN999.HK")
        with pytest.raises(UnknownHkBoardLotError):
            resolve_hk_board_lot("99999.HK")

        unk_resp = client.get("/api/market-data/board-lots?symbol=UNKNOWN999.HK&market=HK")
        assert unk_resp.status_code == 422
        assert "fail-closed" in unk_resp.json()["detail"].lower()

        unk_order = client.post(
            "/api/sim/orders",
            json={
                "symbol": "UNKNOWN999.HK",
                "market": "HK",
                "side": "BUY",
                "quantity": 100,
                "price": "50.00",
                "idempotency_key": "bug003-unk-hk-1",
            },
        )
        assert unk_order.status_code == 422
        assert "board-lot" in unk_order.json()["detail"].lower()

    from datetime import date
    from decimal import Decimal
    from aqts_backtest.cost_model import CostMode, VersionedCostModel
    from aqts_backtest.event_engine import EventDrivenBacktestEngine
    from aqts_core.types import Currency, Market
    from aqts_data.parquet_lake import ParquetDataLake
    from aqts_data.importers import generate_synthetic_bars
    from aqts_strategy.builtins import BuyAndHoldStrategy

    unk_bars = generate_synthetic_bars(
        "UNKNOWN999.HK", Market.HK, date(2026, 1, 2), 15, Decimal("50.00")
    )
    ParquetDataLake(tmp_path / "lot_state" / "parquet_lake").write_normalized_incremental(unk_bars)
    with TestClient(app) as client:
        unk_bt = client.post(
            "/api/backtests/run",
            json={
                "symbols": ["UNKNOWN999.HK"],
                "market": "HK",
                "strategy_id": "buy_and_hold",
                "start_date": "2026-01-02",
                "end_date": "2026-06-30",
            },
        )
        assert unk_bt.status_code == 422
        assert "board-lot" in unk_bt.json()["detail"].lower()

    eng = EventDrivenBacktestEngine(cost_model=VersionedCostModel(CostMode.BASE))
    with pytest.raises(UnknownHkBoardLotError):
        eng.run(
            bars_by_symbol={"UNKNOWN999.HK": unk_bars},
            strategy=BuyAndHoldStrategy(),
            initial_cash_by_currency={Currency.HKD: Decimal("100000.00")},
            base_currency=Currency.HKD,
        )


def test_scheduler_pause_resume_sqlite_persistence_and_api(tmp_path: Path) -> None:
    db_path = tmp_path / "scheduler.db"
    calls: list[str] = []

    def _ok_task() -> dict[str, object]:
        calls.append("ran")
        return {"status": "ok"}

    sched1 = LocalResearchScheduler(
        db_path=db_path,
        task_registry={"ok_task": _ok_task},
    )
    sched1.submit(
        ResearchJob(job_id="J-PAUSE-1", priority=1, task_fn=_ok_task, task_name="ok_task")
    )
    assert sched1.pause_job("J-PAUSE-1") is True
    summary_paused = sched1.run_pending()
    assert summary_paused["completed"] == 0
    assert calls == []

    # Re-open scheduler from SQLite to confirm PAUSED persisted across restart
    sched2 = LocalResearchScheduler(
        db_path=db_path,
        task_registry={"ok_task": _ok_task},
    )
    job_loaded = next(j for j in sched2.jobs if j.job_id == "J-PAUSE-1")
    assert job_loaded.status == JobStatus.PAUSED
    assert sched2.resume_job("J-PAUSE-1") is True
    assert job_loaded.status == JobStatus.QUEUED
    summary_resumed = sched2.run_pending()
    assert summary_resumed["completed"] == 1
    assert calls == ["ran"]

    app = create_app(state_dir=tmp_path / "sched_state", runtime_mode=RuntimeMode.OFFLINE_REPLAY)
    with TestClient(app) as client:
        created = client.post(
            "/api/scheduler/jobs",
            json={
                "name": "pause-resume-e2e",
                "task_type": "AI_RESEARCH",
                "payload": {"symbol": "SYN_SCH.US", "strategy_id": "buy_and_hold"},
            },
        )
        assert created.status_code == 200
        job_id = created.json()["job_id"]
        assert created.json()["status"] == "PENDING"

        paused = client.post(f"/api/scheduler/jobs/{job_id}/pause")
        assert paused.status_code == 200
        assert paused.json()["status"] == "PAUSED"

        run_while_paused = client.post(f"/api/scheduler/jobs/{job_id}/run")
        assert run_while_paused.status_code == 400

        resumed = client.post(f"/api/scheduler/jobs/{job_id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "PENDING"

        ran = client.post(f"/api/scheduler/jobs/{job_id}/run")
        assert ran.status_code == 200


def test_opt_in_rbac_csrf_and_security_posture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens = {"v_tok": "viewer", "r_tok": "researcher", "a_tok": "admin"}
    monkeypatch.setenv("AQTS_API_ROLE_TOKENS", json.dumps(tokens))
    monkeypatch.setenv("AQTS_CSRF_PROTECT", "1")
    monkeypatch.setenv(
        "AQTS_ISOLATED_ENVS_DIR",
        os.environ.get("AQTS_ISOLATED_ENVS_DIR", "/opt/aqts/isolated_envs"),
    )

    app = create_app(state_dir=tmp_path / "sec_state", runtime_mode=RuntimeMode.OFFLINE_REPLAY)
    with TestClient(app) as client:
        # /api/health remains exempt from RBAC
        assert client.get("/api/health").status_code == 200

        # Missing / invalid token rejected with 401
        assert client.get("/api/security/posture").status_code == 401
        assert (
            client.get("/api/security/posture", headers={"X-AQTS-Token": "wrong"}).status_code
            == 401
        )

        # Viewer can read security posture but cannot mutate
        posture_resp = client.get(
            "/api/security/posture", headers={"Authorization": "Bearer v_tok"}
        )
        assert posture_resp.status_code == 200
        posture = posture_resp.json()
        assert posture["rbac_enabled"] is True
        assert posture["csrf_protect_enabled"] is True
        assert posture["live_trading_allowed"] is False
        assert posture["broker_paper_write_enabled"] is False
        assert posture["ai_trader_quarantined"] is True
        assert posture["isolated_adapters_count"] == 6

        viewer_mut = client.post(
            "/api/scheduler/jobs",
            headers={"X-AQTS-Token": "v_tok", "X-AQTS-CSRF": "ok"},
            json={"name": "v-denied", "task_type": "BACKTEST", "payload": {}},
        )
        assert viewer_mut.status_code == 403

        # Researcher can run research-job with CSRF header, but blocked by CSRF without it
        no_csrf = client.post(
            "/api/v2/adapters/research-job",
            headers={"X-AQTS-Token": "r_tok"},
            json={"project_id": "qlib", "symbol": "SYN_SEC.US", "market": "US"},
        )
        assert no_csrf.status_code == 403

        with_csrf = client.post(
            "/api/v2/adapters/research-job",
            headers={"X-AQTS-Token": "r_tok", "X-AQTS-CSRF": "ok"},
            json={"project_id": "qlib", "symbol": "SYN_SEC.US", "market": "US"},
        )
        assert with_csrf.status_code == 200

        # Researcher cannot invoke ops backup
        res_backup = client.post(
            "/api/ops/backup",
            headers={"X-AQTS-Token": "r_tok", "X-AQTS-CSRF": "ok"},
        )
        assert res_backup.status_code == 403

        # Admin can invoke ops backup
        adm_backup = client.post(
            "/api/ops/backup",
            headers={"X-AQTS-Token": "a_tok", "X-AQTS-CSRF": "ok"},
        )
        assert adm_backup.status_code == 200

    # Malformed AQTS_API_ROLE_TOKENS must fail closed (500), never fail open (200)
    monkeypatch.setenv("AQTS_API_ROLE_TOKENS", "{bad-json")
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        bad_cfg = client.get("/api/security/posture")
        assert bad_cfg.status_code == 500


def test_frontend_v2_ai_research_and_adapter_contract() -> None:
    core_js = (REPO_ROOT / "apps/web/static/core.js").read_text(encoding="utf-8")
    assert 'label: "AI 决策记录"' in core_js
    assert 'label: "策略实验室"' in core_js

    page_ops_js = (REPO_ROOT / "apps/web/static/pages/page_ops.js").read_text(encoding="utf-8")
    assert "/api/agents/research/run" in page_ops_js
    assert "/api/v2/adapters/compare-backtest" in page_ops_js
    assert "btn-v2-agent-run" in page_ops_js
    assert "btn-adapter-compare" in page_ops_js
    assert "adapter-inventory-table" in page_ops_js
    assert 'data-no-paginate="1"' in page_ops_js


def test_default_isolated_envs_root_has_no_scratch_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqts_research.adapter_gateway import default_isolated_envs_root

    monkeypatch.delenv("AQTS_ISOLATED_ENVS_DIR", raising=False)
    root = default_isolated_envs_root()
    assert str(root) == "/opt/aqts/isolated_envs"
    assert ".gemini" not in str(root)
