"""Integration tests for AQTS Stage G3 Offline Autonomy & Fault-Injection Suite."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import run_offline_autonomy_suite as suite  # noqa: E402


def test_g3_offline_autonomy_suite_all_nine_scenarios_pass() -> None:
    summary = suite.run_suite(repeats=3, soak_cycles=15, seed=20261204)

    assert summary["mode"] == "OFFLINE_REPLAY"
    assert summary["overall_status"] == "PASS"
    assert summary["total_runs"] == 27
    assert summary["passed_runs"] == 27
    assert summary["failed_runs"] == 0
    assert summary["hard_failures"] == 0
    assert summary["duplicate_effective_orders"] == 0
    assert summary["max_accounting_error"] == "0.00"
    assert summary["external_network_requests_allowed"] == 0
    assert summary["external_network_requests_attempted"] >= 6
    assert summary["risk_rejections"] > 0
    assert summary["peak_rss_kb"] > 0

    scenarios = {s["scenario"]: s for s in summary["scenarios"]}
    expected_names = {
        "normal_historical_replay",
        "network_disconnected",
        "multi_agent_conflict",
        "abnormal_quotes_missing_fx_stale",
        "restart_and_crash_recovery",
        "backup_and_isolated_restore",
        "unknown_partial_out_of_order",
        "malformed_timeout_prompt_injection_model",
        "extended_offline_soak",
    }
    assert set(scenarios) == expected_names
    for name in expected_names:
        assert scenarios[name]["status"] == "PASS"
        assert scenarios[name]["passed_repeats"] == 3
        assert scenarios[name]["failed_repeats"] == 0

    soak_detail = scenarios["extended_offline_soak"]["runs"][0]["detail"]
    assert soak_detail["soak_kind"] == "accelerated_multi_cycle_offline_replay_soak"
    assert soak_detail["soak_cycles_completed"] == 15


def test_offline_network_guard_allows_loopback_blocks_external() -> None:
    with suite.OfflineNetworkGuard() as guard:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                pass
        assert guard.loopback_connections_allowed >= 1
        assert guard.external_network_requests_allowed == 0

        with pytest.raises(PermissionError, match="OFFLINE_EGRESS_BLOCKED"):
            socket.create_connection(("8.8.8.8", 53), timeout=0.2)
        assert guard.external_network_requests_attempted == 1
        assert guard.external_network_requests_allowed == 0


def test_g3_offline_autonomy_cli_outputs_json_and_markdown(tmp_path: Path) -> None:
    json_out = tmp_path / "summary.json"
    md_out = tmp_path / "OFFLINE_AUTONOMY_REPORT.md"

    rc = suite.main(
        [
            "--repeats",
            "1",
            "--soak-cycles",
            "5",
            "--json-out",
            str(json_out),
            "--md-out",
            str(md_out),
        ]
    )
    assert rc == 0
    assert json_out.is_file()
    assert md_out.is_file()

    parsed = json.loads(json_out.read_text(encoding="utf-8"))
    assert parsed["overall_status"] == "PASS"
    assert parsed["total_runs"] == 9
    assert parsed["passed_runs"] == 9
    assert parsed["external_network_requests_allowed"] == 0

    md_text = md_out.read_text(encoding="utf-8")
    assert "accelerated multi-cycle offline replay soak" in md_text
    assert "`normal_historical_replay`" in md_text
    assert "`extended_offline_soak`" in md_text
