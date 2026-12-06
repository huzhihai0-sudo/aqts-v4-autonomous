"""Phase 3 Unified Adapter Gateway contract, isolation, and cross-engine comparison tests."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_core.runtime_mode import RuntimeMode
from aqts_core.types import Market
from aqts_research.adapter_gateway import (
    AdapterGatewayRegistry,
    AdapterRequest,
    ExternalResearchAdapter,
    _sanitized_subprocess_env,
    compare_backtest_with_aqts,
    make_synthetic_validation_bars,
    serialize_bars_for_adapter,
)

ISOLATED_ENVS = Path(os.environ.get("AQTS_ISOLATED_ENVS_DIR", "/opt/aqts/isolated_envs"))


def _make_req(project_id: str, market: str = "US", symbol: str = "SYN_CMP.US") -> AdapterRequest:
    mkt = Market(market)
    bars = make_synthetic_validation_bars(symbol=symbol, market=mkt, n_days=45)
    return AdapterRequest(
        request_id=f"REQ-{project_id}",
        project_id=project_id,
        project_version="1.0",
        strategy_version="1.0",
        dataset_snapshot_id="snap-test-001",
        market=market,
        symbol=symbol,
        bar_interval="1d",
        timezone="America/New_York" if market == "US" else "Asia/Hong_Kong",
        as_of_utc=datetime(2026, 3, 15, 21, 0, tzinfo=UTC),
        run_mode="OFFLINE_REPLAY",
        config_hash="cfg-sha-001",
        bars=serialize_bars_for_adapter(bars),
        params={"strategy_id": "buy_and_hold", "fast_period": 5, "slow_period": 15},
        initial_cash="100000.00",
        commission_rate="0.0",
    )


def test_adapter_contract_validation_and_security_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LONGPORT_ACCESS_TOKEN", "secret-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-openai-key")
    clean_env = _sanitized_subprocess_env()
    assert "LONGPORT_ACCESS_TOKEN" not in clean_env
    assert "OPENAI_API_KEY" not in clean_env
    assert clean_env["AQTS_ADAPTER_READONLY"] == "1"

    # Disallowed run_mode rejected upfront
    with pytest.raises(ValueError, match="Disallowed run_mode"):
        AdapterRequest(
            request_id="R1",
            project_id="backtrader",
            project_version="1.0",
            strategy_version="1.0",
            dataset_snapshot_id="s1",
            market="US",
            symbol="NVDA.US",
            bar_interval="1d",
            timezone="America/New_York",
            as_of_utc=datetime(2026, 1, 5, tzinfo=UTC),
            run_mode="LIVE",
            config_hash="h1",
        )

    # Naive datetime rejected upfront
    with pytest.raises(ValueError):
        AdapterRequest(
            request_id="R2",
            project_id="backtrader",
            project_version="1.0",
            strategy_version="1.0",
            dataset_snapshot_id="s1",
            market="US",
            symbol="NVDA.US",
            bar_interval="1d",
            timezone="America/New_York",
            as_of_utc=datetime(2026, 1, 5),
            run_mode="OFFLINE_REPLAY",
            config_hash="h1",
        )

    reg = AdapterGatewayRegistry(envs_root=ISOLATED_ENVS)
    # Policy-blocked & unlicensed repos must be rejected loudly
    with pytest.raises(PermissionError, match="LICENSE_REVIEW_REQUIRED"):
        reg.get("ai-trader")
    with pytest.raises(PermissionError, match="RESEARCH_ONLY"):
        reg.get("freqtrade")

    # Every adapter implements the 11-method ExternalResearchAdapter protocol
    for pid in (
        "backtrader",
        "nautilus_trader",
        "zipline-reloaded",
        "qlib",
        "vnpy",
        "tradingagents",
    ):
        adp = reg.get(pid)
        assert isinstance(adp, ExternalResearchAdapter)
        ok, errs = adp.validate_config({"market": "US", "run_mode": "OFFLINE_REPLAY"})
        assert ok is True and errs == ()
        bad_ok, bad_errs = adp.validate_config({"market": "US", "enable_live_trading": True})
        assert bad_ok is False and len(bad_errs) == 1
        caps = adp.get_capabilities()
        assert caps.core_trading_write_allowed is False


@pytest.mark.skipif(
    not (ISOLATED_ENVS / "backtrader" / "bin" / "python").exists(),
    reason="Isolated open-source venvs not installed in this environment",
)
def test_all_6_isolated_adapters_real_execution_and_lifecycle(tmp_path: Path) -> None:
    reg = AdapterGatewayRegistry(envs_root=ISOLATED_ENVS)
    expected_pids = (
        "backtrader",
        "nautilus_trader",
        "zipline-reloaded",
        "qlib",
        "vnpy",
        "tradingagents",
    )
    for pid in expected_pids:
        adp = reg.get(pid)
        health = adp.health_check()
        assert health.healthy is True, health
        req = _make_req(pid)
        resp = adp.run_research_job(req)
        assert resp.status == "SUCCEEDED", (pid, resp.error_code, resp.error_message)
        assert resp.project_id == pid
        assert adp.get_job_status(resp.job_id) == "SUCCEEDED"
        assert adp.get_result(resp.job_id).job_id == resp.job_id
        exported = adp.export_artifacts(resp.job_id, tmp_path / pid)
        assert len(exported) == 1 and exported[0].exists()
        payload = json.loads(exported[0].read_text(encoding="utf-8"))
        assert payload["status"] == "SUCCEEDED"
        assert adp.cancel_job(resp.job_id) is True
        assert adp.get_job_status(resp.job_id) == "CANCELLED"
        adp.shutdown()
        assert adp.health_check().healthy is False


@pytest.mark.skipif(
    not (ISOLATED_ENVS / "backtrader" / "bin" / "python").exists(),
    reason="Isolated open-source venvs not installed in this environment",
)
def test_aqts_vs_backtrader_and_nautilus_cross_engine_comparison(tmp_path: Path) -> None:
    reg = AdapterGatewayRegistry(envs_root=ISOLATED_ENVS)
    bars_us = make_synthetic_validation_bars("NVDA.US", Market.US, n_days=45)
    cmp_bh = compare_backtest_with_aqts(
        bars=bars_us,
        symbol="NVDA.US",
        market=Market.US,
        strategy_id="buy_and_hold",
        referee_project_id="backtrader",
        initial_cash=Decimal("100000.00"),
        registry=reg,
    )
    assert cmp_bh["aqts_engine"]["accounting_identity_ok"] is True
    assert cmp_bh["referee_adapter"]["status"] == "SUCCEEDED"
    assert float(cmp_bh["aqts_engine"]["final_nav"]) > 100000.0
    assert float(cmp_bh["referee_adapter"]["metrics"]["final_nav"]) > 100000.0

    cmp_sma = compare_backtest_with_aqts(
        bars=bars_us,
        symbol="NVDA.US",
        market=Market.US,
        strategy_id="sma_crossover",
        referee_project_id="backtrader",
        initial_cash=Decimal("100000.00"),
        registry=reg,
    )
    assert cmp_sma["referee_adapter"]["status"] == "SUCCEEDED"

    cmp_naut = compare_backtest_with_aqts(
        bars=bars_us,
        symbol="NVDA.US",
        market=Market.US,
        strategy_id="buy_and_hold",
        referee_project_id="nautilus_trader",
        initial_cash=Decimal("100000.00"),
        registry=reg,
    )
    assert cmp_naut["referee_adapter"]["status"] == "SUCCEEDED"
    assert cmp_naut["referee_adapter"]["metrics"]["bars_ingested"] == 45

    # FastAPI /api/v2/adapters router integration
    os.environ["AQTS_ISOLATED_ENVS_DIR"] = str(ISOLATED_ENVS)
    app = create_app(state_dir=tmp_path / "api_state", runtime_mode=RuntimeMode.OFFLINE_REPLAY)
    with TestClient(app) as client:
        r_list = client.get("/api/v2/adapters")
        assert r_list.status_code == 200
        body = r_list.json()
        assert len(body["adapters"]) == 6
        assert all(a["healthy"] is True for a in body["adapters"])
        assert "ai-trader" in body["policy_blocked_projects"]

        r_cmp = client.post(
            "/api/v2/adapters/compare-backtest",
            json={
                "symbol": "SYN_CMP.US",
                "market": "US",
                "strategy_id": "buy_and_hold",
                "referee": "backtrader",
            },
        )
        assert r_cmp.status_code == 200
        assert r_cmp.json()["referee_adapter"]["status"] == "SUCCEEDED"

        r_qlib = client.post(
            "/api/v2/adapters/research-job",
            json={"project_id": "qlib", "symbol": "SYN_CMP.US", "market": "US"},
        )
        assert r_qlib.status_code == 200
        assert r_qlib.json()["status"] == "SUCCEEDED"

        r_blk = client.post(
            "/api/v2/adapters/research-job",
            json={"project_id": "ai-trader", "symbol": "SYN_CMP.US", "market": "US"},
        )
        assert r_blk.status_code == 403
