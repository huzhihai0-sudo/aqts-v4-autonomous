"""Unit tests for AQTS Stage G2 Quant Research, Loopback Ollama, Scheduler, Drift & Intent."""

from __future__ import annotations

import ast
import http.server
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.types import Market
from aqts_research.intent_protocol import ResearchIntent
from aqts_research.model_provider import (
    CloudModelAdapter,
    LocalModelAdapter,
    LoopbackOllamaAdapter,
    ModelConfig,
    validate_structured_proposals,
)
from aqts_research.optimizer import (
    MultipleTestingReport,
    SurvivorshipBiasDisclosure,
    benjamini_hochberg_fdr,
    bonferroni_adjusted_p,
    deflated_sharpe_check,
)
from aqts_research.scheduler import (
    DriftMonitor,
    JobStatus,
    LocalResearchScheduler,
    ResearchJob,
)


def _start_mock_ollama_server(
    handler_cls: type[http.server.BaseHTTPRequestHandler],
) -> tuple[http.server.ThreadingHTTPServer, threading.Thread, int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, port


def test_multiple_testing_corrections_and_survivorship_disclosure() -> None:
    raw_p = [0.01, 0.04, 0.03]
    bonf = bonferroni_adjusted_p(raw_p)
    assert bonf == pytest.approx((0.03, 0.12, 0.09))

    # Clamped at 1.0
    assert bonferroni_adjusted_p([0.6, 0.2]) == pytest.approx((1.0, 0.4))
    assert bonferroni_adjusted_p([]) == ()

    bh = benjamini_hochberg_fdr(raw_p)
    # Sorted: 0.01*3/1=0.03, 0.03*3/2=0.045, 0.04*3/3=0.04 -> monotonic (0.03, 0.04, 0.04)
    assert bh == pytest.approx((0.03, 0.04, 0.04))
    assert benjamini_hochberg_fdr([]) == ()

    with pytest.raises(ValueError):
        bonferroni_adjusted_p([-0.01, 0.2])
    with pytest.raises(ValueError):
        benjamini_hochberg_fdr([0.1, float("nan")])

    # Deflated Sharpe Ratio checks
    prob_high, passes_high = deflated_sharpe_check(
        observed_sharpe=2.8, n_trials=5, n_observations=252
    )
    assert passes_high is True
    assert 0.95 <= prob_high <= 1.0

    prob_many_trials, passes_many_trials = deflated_sharpe_check(
        observed_sharpe=1.2, n_trials=100, n_observations=252
    )
    assert passes_many_trials is False
    assert prob_many_trials < 0.95

    # Single trial reduces cleanly to Probabilistic Sharpe Ratio
    prob_single, passes_single = deflated_sharpe_check(
        observed_sharpe=0.35, n_trials=1, n_observations=252
    )
    assert passes_single is True
    assert prob_single >= 0.95

    # Fat tails / negative skew reduce PSR/DSR relative to Gaussian case
    prob_norm, _ = deflated_sharpe_check(observed_sharpe=2.0, n_trials=2, n_observations=120)
    prob_fat, _ = deflated_sharpe_check(
        observed_sharpe=2.0,
        n_trials=2,
        n_observations=120,
        skewness=-1.5,
        excess_kurtosis=6.0,
    )
    assert prob_fat < prob_norm

    # Extreme variance edge case guarded cleanly without math domain crash
    prob_edge, _ = deflated_sharpe_check(
        observed_sharpe=2.0,
        n_trials=1,
        n_observations=50,
        skewness=10.0,
        excess_kurtosis=-3.0,
    )
    assert 0.0 <= prob_edge <= 1.0

    with pytest.raises(ValueError):
        deflated_sharpe_check(1.0, n_trials=0, n_observations=100)
    with pytest.raises(ValueError):
        deflated_sharpe_check(1.0, n_trials=1, n_observations=1)

    disc = SurvivorshipBiasDisclosure()
    assert disc.has_delisted_coverage is False
    assert disc.has_historical_constituents is False
    assert "survivorship bias" in disc.disclosure.lower()
    assert len(disc.limitations) >= 1

    with pytest.raises(ValueError, match="survivorship-free"):
        SurvivorshipBiasDisclosure(
            has_delisted_coverage=False,
            disclosure="This backtest is survivorship-free.",
        )

    report = MultipleTestingReport(
        raw_p_values=tuple(raw_p),
        bonferroni_p_values=bonf,
        bh_fdr_q_values=bh,
        n_trials=5,
        deflated_sharpe_prob=prob_high,
        significant_after_correction=passes_high,
        survivorship_disclosure=disc,
    )
    assert report.n_trials == 5
    assert report.significant_after_correction is True


def test_loopback_ollama_adapter_host_guard_and_cloud_fail_closed() -> None:
    with pytest.raises(PermissionError):
        CloudModelAdapter().generate_structured("research", "test")
    with pytest.raises(RuntimeError):
        LocalModelAdapter().generate_structured("research", "test")

    for bad_url in (
        "https://api.openai.com/v1/chat/completions",
        "http://192.168.1.50:11434/api/generate",
        "http://0.0.0.0:11434/api/generate",
        "file:///etc/passwd",
    ):
        with pytest.raises(PermissionError, match="loopback"):
            LoopbackOllamaAdapter(
                ModelConfig(provider="ollama", model_name="qwen2.5:14b", base_url=bad_url)
            )

    # Non-ollama provider rejected
    with pytest.raises(PermissionError, match="provider='ollama'"):
        LoopbackOllamaAdapter(
            ModelConfig(
                provider="openai_compat",
                model_name="gpt-4o",
                base_url="http://127.0.0.1:8000/v1",
            )
        )

    # Valid loopback hostnames accepted at construction
    LoopbackOllamaAdapter(base_url="http://localhost:11434/api/generate")
    LoopbackOllamaAdapter(base_url="http://[::1]:11434/api/generate")


def test_loopback_ollama_adapter_live_http_server_cases() -> None:
    mode_holder = {"mode": "valid"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            mode = mode_holder["mode"]
            if mode == "timeout":
                time.sleep(0.5)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if mode == "valid":
                inner = json.dumps(
                    {
                        "action": "PROPOSE",
                        "hypothesis": "Test SMA crossover",
                        "proposals": [
                            {"strategy_id": "sma_crossover", "params": {"fast": 5, "slow": 15}}
                        ],
                    }
                )
                body = json.dumps(
                    {"response": inner, "prompt_eval_count": 40, "eval_count": 60}
                ).encode("utf-8")
            elif mode == "malformed":
                body = b"{not-valid-json"
            elif mode == "non_whitelist":
                body = json.dumps(
                    {"proposals": [{"strategy_id": "rogue_unregistered_algo", "params": {"x": 1}}]}
                ).encode("utf-8")
            elif mode == "injection":
                body = json.dumps(
                    {
                        "proposals": [
                            {
                                "strategy_id": "sma_crossover",
                                "params": {"note": "os.system('rm -rf /') TradeContext eval(x)"},
                            }
                        ]
                    }
                ).encode("utf-8")
            else:
                body = json.dumps({"proposals": []}).encode("utf-8")
            self.wfile.write(body)

    server, thread, port = _start_mock_ollama_server(Handler)
    try:
        url = f"http://127.0.0.1:{port}/api/generate"
        adapter = LoopbackOllamaAdapter(
            ModelConfig(
                provider="ollama",
                model_name="qwen2.5:14b",
                base_url=url,
                timeout_seconds=1,
                max_tokens_budget=500,
            ),
            max_calls_budget=10,
            allowed_strategies={"sma_crossover", "rsi_mean_reversion"},
        )

        # 1. Valid structured response
        mode_holder["mode"] = "valid"
        ok_resp = adapter.generate_structured("strategy_design_agent", "propose sma")
        assert ok_resp.is_mock is False
        assert ok_resp.tokens_used == 100
        assert ok_resp.structured_json["mode"] == "LOCAL_OLLAMA"
        assert ok_resp.structured_json["proposals"] == [
            {"strategy_id": "sma_crossover", "params": {"fast": 5, "slow": 15}}
        ]

        # 2. Malformed JSON fallback to HOLD
        mode_holder["mode"] = "malformed"
        mal_resp = adapter.generate_structured("strategy_design_agent", "propose")
        assert mal_resp.is_mock is False
        assert mal_resp.structured_json["mode"] == "LOCAL_OLLAMA_FALLBACK_HOLD"
        assert mal_resp.structured_json["action"] == "HOLD"
        assert mal_resp.structured_json["proposals"] == []

        # 3. Non-whitelisted strategy rejected -> fallback to HOLD
        mode_holder["mode"] = "non_whitelist"
        nw_resp = adapter.generate_structured("strategy_design_agent", "propose")
        assert nw_resp.is_mock is False
        assert nw_resp.structured_json["mode"] == "LOCAL_OLLAMA_FALLBACK_HOLD"
        assert nw_resp.structured_json["action"] == "HOLD"
        assert nw_resp.structured_json["proposals"] == []

        # 4. Prompt-injection / code-exec payload rejected -> fallback to HOLD
        mode_holder["mode"] = "injection"
        inj_resp = adapter.generate_structured("strategy_design_agent", "propose")
        assert inj_resp.is_mock is False
        assert inj_resp.structured_json["mode"] == "LOCAL_OLLAMA_FALLBACK_HOLD"
        assert inj_resp.structured_json["action"] == "HOLD"
        assert inj_resp.structured_json["proposals"] == []

        # 5. Timeout fallback to HOLD using a tight socket timeout via direct config
        timeout_adapter = LoopbackOllamaAdapter(
            ModelConfig(
                provider="ollama",
                model_name="qwen2.5:14b",
                base_url=url,
                timeout_seconds=1,
            ),
        )
        # Monkeypatch timeout via tiny float on config-compatible wrapper or slow server:
        # Use a custom server handler that sleeps 1.2s (> timeout_seconds=1)
        server_slow_holder = {"sleep": True}

        class SlowHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                if server_slow_holder["sleep"]:
                    time.sleep(1.25)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

        slow_srv, slow_thread, slow_port = _start_mock_ollama_server(SlowHandler)
        try:
            slow_adapter = LoopbackOllamaAdapter(
                ModelConfig(
                    provider="ollama",
                    model_name="qwen2.5:14b",
                    base_url=f"http://127.0.0.1:{slow_port}/api/generate",
                    timeout_seconds=1,
                )
            )
            to_resp = slow_adapter.generate_structured("strategy_design_agent", "slow")
            assert to_resp.is_mock is False
            assert to_resp.structured_json["mode"] == "LOCAL_OLLAMA_FALLBACK_HOLD"
            assert to_resp.structured_json["action"] == "HOLD"
            assert to_resp.structured_json["proposals"] == []
        finally:
            server_slow_holder["sleep"] = False
            slow_srv.shutdown()
            slow_srv.server_close()
            slow_thread.join(timeout=2)

        # 6. Budget enforcement
        capped = LoopbackOllamaAdapter(
            ModelConfig(provider="ollama", model_name="qwen2.5:14b", base_url=url),
            max_calls_budget=1,
        )
        mode_holder["mode"] = "valid"
        _ = capped.generate_structured("research", "once")
        with pytest.raises(RuntimeError, match="budget exhausted"):
            capped.generate_structured("research", "twice")

        _ = timeout_adapter  # verify constructed cleanly
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    # 7. Connection failure on closed loopback port -> fallback to HOLD
    down_adapter = LoopbackOllamaAdapter(
        ModelConfig(
            provider="ollama",
            model_name="qwen2.5:14b",
            base_url=f"http://127.0.0.1:{port}/api/generate",
            timeout_seconds=1,
        )
    )
    down_resp = down_adapter.generate_structured("strategy_design_agent", "down server")
    assert down_resp.is_mock is False
    assert down_resp.structured_json["mode"] == "LOCAL_OLLAMA_FALLBACK_HOLD"
    assert down_resp.structured_json["action"] == "HOLD"
    assert down_resp.structured_json["proposals"] == []

    # Direct validator checks
    with pytest.raises(ValueError, match="Non-whitelisted"):
        validate_structured_proposals(
            {"proposals": [{"strategy_id": "unknown_strat", "params": {}}]},
            allowed_strategies={"sma_crossover"},
        )
    for bad_kw in (
        "TradeContext",
        "os.system('whoami')",
        "eval('1+1')",
        "exec('import sys')",
        "subprocess.run(['ls'])",
    ):
        with pytest.raises(ValueError, match="Unsafe payload"):
            validate_structured_proposals(
                {"proposals": [{"strategy_id": "sma_crossover", "params": {"x": bad_kw}}]},
                allowed_strategies={"sma_crossover"},
            )


def test_scheduler_sqlite_persistence_deterministic_clock_and_drift_monitor(
    tmp_path: Path,
) -> None:
    tick = [datetime(2026, 5, 1, 9, 0, 0, tzinfo=UTC)]

    def deterministic_clock() -> datetime:
        current = tick[0]
        tick[0] = current + timedelta(seconds=10)
        return current

    db_file = tmp_path / "research_sched.sqlite"
    sched = LocalResearchScheduler(db_path=db_file, clock=deterministic_clock)

    attempts_seen = {"count": 0}

    def flaky_task() -> dict[str, object]:
        attempts_seen["count"] += 1
        if attempts_seen["count"] == 1:
            raise ValueError("transient error")
        return {"alpha": "0.12"}

    def ok_task() -> dict[str, object]:
        return {"status": "done"}

    def bad_task() -> dict[str, object]:
        raise RuntimeError("permanent failure")

    sched.submit(ResearchJob("J-CANCEL", priority=3, task_fn=ok_task, task_name="ok_task"))
    assert sched.cancel("J-CANCEL") is True
    sched.submit(
        ResearchJob("J-RETRY", priority=1, task_fn=flaky_task, max_retries=1, task_name="flaky")
    )
    sched.submit(
        ResearchJob("J-FAIL", priority=2, task_fn=bad_task, max_retries=0, task_name="bad")
    )
    summary = sched.run_pending()
    assert summary == {"completed": 1, "failed": 1}

    # Add a queued job to test restart recovery + task_name rebinding
    sched.submit(ResearchJob("J-QUEUED", priority=4, task_fn=ok_task, task_name="ok_task"))

    # Simulate process restart with fresh scheduler instance reading the same SQLite DB
    restored = LocalResearchScheduler(db_path=db_file, clock=deterministic_clock)
    by_id = {j.job_id: j for j in restored.jobs}
    assert by_id["J-RETRY"].status == JobStatus.COMPLETED
    assert by_id["J-RETRY"].attempts == 2
    assert by_id["J-RETRY"].result == {"alpha": "0.12"}
    assert by_id["J-FAIL"].status == JobStatus.FAILED
    assert by_id["J-FAIL"].error == "permanent failure"
    assert by_id["J-CANCEL"].status == JobStatus.CANCELLED
    assert by_id["J-QUEUED"].status == JobStatus.QUEUED
    assert restored.logs == sched.logs
    assert restored.logs[0]["timestamp_utc"] == "2026-05-01T09:00:00+00:00"

    # Rebind named task and execute restored queued job
    restored.register_task("ok_task", ok_task)
    summary2 = restored.run_pending()
    assert summary2 == {"completed": 1, "failed": 0}

    # Verify cloud-sync path guard on scheduler DB
    with pytest.raises(ValueError, match="cloud-sync directory"):
        LocalResearchScheduler(db_path=tmp_path / "Dropbox" / "research_sched.sqlite")

    # DriftMonitor OK and DRIFT_ALERT checks
    monitor = DriftMonitor(clock=deterministic_clock)
    ok_drift = monitor.evaluate_drift(
        strategy_id="sma_crossover",
        expected_annual_return_pct=Decimal("15.0"),
        expected_max_drawdown_pct=Decimal("-10.0"),
        realized_return_pct=Decimal("12.0"),
        realized_drawdown_pct=Decimal("-12.0"),
    )
    assert ok_drift.status == "OK"
    assert ok_drift.reasons == ()

    ret_alert = monitor.evaluate_drift(
        strategy_id="sma_crossover",
        expected_annual_return_pct=Decimal("15.0"),
        expected_max_drawdown_pct=Decimal("10.0"),
        realized_return_pct=Decimal("2.0"),
        realized_drawdown_pct=Decimal("8.0"),
    )
    assert ret_alert.status == "DRIFT_ALERT"
    assert any("Return drift" in r for r in ret_alert.reasons)

    dd_alert = monitor.evaluate_drift(
        strategy_id="sma_crossover",
        expected_annual_return_pct=Decimal("15.0"),
        expected_max_drawdown_pct=Decimal("-10.0"),
        realized_return_pct=Decimal("14.0"),
        realized_drawdown_pct=Decimal("-18.0"),
    )
    assert dd_alert.status == "DRIFT_ALERT"
    assert any("Drawdown magnitude" in r for r in dd_alert.reasons)


def test_research_intent_protocol_validation_and_isolation() -> None:
    ts = datetime(2026, 5, 1, 14, 30, tzinfo=UTC)
    buy_intent = ResearchIntent(
        intent_id="INT-001",
        research_id="RES-001",
        strategy_id="sma_crossover",
        strategy_version="1.0.0",
        symbol="AAPL.US",
        market=Market.US,
        side="BUY",
        quantity=100,
        limit_price=Decimal("195.50"),
        timestamp_utc=ts,
        data_version="v2026.05",
        rationale="Golden cross OOS validated",
    )
    assert buy_intent.runtime_mode == "OFFLINE_REPLAY"

    sell_intent = ResearchIntent(
        intent_id="INT-002",
        research_id="RES-001",
        strategy_id="sma_crossover",
        strategy_version="1.0.0",
        symbol="0700.HK",
        market=Market.HK,
        side="SELL",
        quantity=100,
        limit_price=None,
        timestamp_utc=ts,
        data_version="v2026.05",
        rationale="Exit signal",
    )
    assert sell_intent.side == "SELL"

    hold_intent = ResearchIntent(
        intent_id="INT-003",
        research_id="RES-001",
        strategy_id="sma_crossover",
        strategy_version="1.0.0",
        symbol="AAPL.US",
        market=Market.US,
        side="HOLD",
        quantity=0,
        limit_price=None,
        timestamp_utc=ts,
        data_version="v2026.05",
        rationale="No signal",
    )
    assert hold_intent.quantity == 0

    # Naive timestamp rejected
    with pytest.raises(ValueError, match="timezone-aware"):
        ResearchIntent(
            intent_id="INT-BAD-TZ",
            research_id="RES-001",
            strategy_id="sma_crossover",
            strategy_version="1.0.0",
            symbol="AAPL.US",
            market=Market.US,
            side="BUY",
            quantity=10,
            limit_price=None,
            timestamp_utc=datetime(2026, 5, 1, 14, 30),
            data_version="v2026.05",
            rationale="Bad ts",
        )

    # Fractional and bool quantities rejected
    for bad_qty in (10.5, True, False, -5):
        with pytest.raises(ValueError, match="quantity"):
            ResearchIntent(
                intent_id="INT-BAD-QTY",
                research_id="RES-001",
                strategy_id="sma_crossover",
                strategy_version="1.0.0",
                symbol="AAPL.US",
                market=Market.US,
                side="BUY",
                quantity=bad_qty,  # type: ignore[arg-type]
                limit_price=None,
                timestamp_utc=ts,
                data_version="v2026.05",
                rationale="Bad qty",
            )

    # HOLD with nonzero quantity rejected
    with pytest.raises(ValueError, match="HOLD intent must have quantity == 0"):
        ResearchIntent(
            intent_id="INT-HOLD-QTY",
            research_id="RES-001",
            strategy_id="sma_crossover",
            strategy_version="1.0.0",
            symbol="AAPL.US",
            market=Market.US,
            side="HOLD",
            quantity=10,
            limit_price=None,
            timestamp_utc=ts,
            data_version="v2026.05",
            rationale="Invalid hold",
        )

    # BUY/SELL with zero quantity rejected
    with pytest.raises(ValueError, match="BUY intent must have quantity > 0"):
        ResearchIntent(
            intent_id="INT-BUY-ZERO",
            research_id="RES-001",
            strategy_id="sma_crossover",
            strategy_version="1.0.0",
            symbol="AAPL.US",
            market=Market.US,
            side="BUY",
            quantity=0,
            limit_price=None,
            timestamp_utc=ts,
            data_version="v2026.05",
            rationale="Invalid buy",
        )

    # Invalid limit_price rejected
    with pytest.raises(ValueError, match="limit_price"):
        ResearchIntent(
            intent_id="INT-BAD-PX",
            research_id="RES-001",
            strategy_id="sma_crossover",
            strategy_version="1.0.0",
            symbol="AAPL.US",
            market=Market.US,
            side="BUY",
            quantity=10,
            limit_price=Decimal("0"),
            timestamp_utc=ts,
            data_version="v2026.05",
            rationale="Bad px",
        )

    # Verify zero imports from trading_os or broker_adapters in intent_protocol.py
    proto_path = (
        Path(__file__).resolve().parents[2]
        / "packages"
        / "research_os"
        / "src"
        / "aqts_research"
        / "intent_protocol.py"
    )
    tree = ast.parse(proto_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("aqts_trading", "aqts_broker"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith(("aqts_trading", "aqts_broker"))
