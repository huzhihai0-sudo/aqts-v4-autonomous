"""P0 regression tests for FIX-001 (caps), FIX-002 (SQLite restart), FIX-004 (AI DSL)."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.types import Currency, Market, Side
from aqts_portfolio.optimizer import optimize_portfolio
from aqts_research.autonomous_workflow import AutonomousResearchWorkflow
from aqts_research.model_provider import (
    ConfigurableHttpModelAdapter,
    MockModelProvider,
    ModelConfig,
)
from aqts_trading.local_oms import LocalOrderState, LocalSimulationAccount


def test_fix001_portfolio_hard_weight_caps_and_infeasibility() -> None:
    # Exact ChatGPT repro: single asset with max_single_weight=0.6 MUST NOT return 1.0!
    res = optimize_portfolio(
        {"SYN_A.US": [0.01, -0.01, 0.02, -0.02]},
        method="EQUAL_WEIGHT",
        max_single_weight=0.6,
        allow_cash_remainder=True,
    )
    assert res.weights["SYN_A.US"] == Decimal("0.600000")
    assert res.cash_weight == Decimal("0.400000")

    # Reject infeasible full investment when allow_cash_remainder=False
    with pytest.raises(ValueError, match="Infeasible weight constraint"):
        optimize_portfolio(
            {"SYN_A.US": [0.01, -0.01, 0.02, -0.02]},
            method="EQUAL_WEIGHT",
            max_single_weight=0.6,
            allow_cash_remainder=False,
        )

    # Sector cap + extreme correlation + NaN rejection
    res_sec = optimize_portfolio(
        {
            "A.US": [0.01, -0.02, 0.03, -0.01],
            "B.US": [0.01, -0.02, 0.03, -0.01],  # +1.0 correlation
            "C.HK": [-0.01, 0.02, -0.03, 0.01],  # -1.0 correlation
        },
        method="RISK_PARITY",
        max_single_weight=0.40,
        sector_by_symbol={"A.US": "TECH", "B.US": "TECH", "C.HK": "FIN"},
        max_sector_weight=0.50,
    )
    assert res_sec.weights["A.US"] + res_sec.weights["B.US"] <= Decimal("0.500001")
    assert sum(res_sec.weights.values(), Decimal("0")) + res_sec.cash_weight == Decimal("1.000000")

    with pytest.raises(ValueError, match="NaN or Inf"):
        optimize_portfolio({"BAD.US": [0.01, float("nan"), 0.02, -0.01]})


def test_fix002_persistent_sqlite_oms_real_process_restart_recovery(tmp_path: Path) -> None:
    db_file = tmp_path / "oms_state.sqlite"
    acc = LocalSimulationAccount(initial_usd=Decimal("100000.00"), db_path=db_file)
    now = datetime.now(UTC)
    ord1 = acc.submit_local_order(
        "PERSIST-001",
        "SYN_AAPL.US",
        Market.US,
        Currency.USD,
        Side.BUY,
        50,
        Decimal("200.00"),
        Decimal("200.00"),
        now,
    )
    assert ord1.state == LocalOrderState.FILLED
    acc.trigger_kill_switch("PERSIST_TEST")
    acc.close()

    # Spawn a brand-new OS child process to verify true restart recovery
    code = (
        "from decimal import Decimal; from aqts_trading.local_oms import LocalSimulationAccount; "
        f"a = LocalSimulationAccount(db_path={str(db_file)!r}); "
        "assert a.risk_engine.kill_switch_active is True; "
        "assert 'PERSIST-001' in a.orders; "
        "assert a.ledger.positions['SYN_AAPL.US'].quantity == 50; "
        "rec = a.reconcile({'SYN_AAPL.US': Decimal('200.00')}); "
        "assert rec['reconciled'] is True and rec['persisted'] is True; "
        "a.close()"
    )
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            str(Path(__file__).resolve().parents[2] / p)
            for p in (
                "packages/core/src",
                "packages/data_engine/src",
                "packages/portfolio/src",
                "packages/governance_risk_os/src",
                "packages/trading_os/src",
            )
        ),
    }
    subprocess.check_call([sys.executable, "-c", code], env=env)  # noqa: S603


def test_fix004_model_driven_strategy_selection_and_multi_provider_payloads() -> None:
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_backtest_demo

    bars = run_backtest_demo.generate_oscillating_synthetic_bars(
        "SYN_AI2.US", Market.US, date(2026, 1, 2), 80, Decimal("200.00")
    )
    wf = AutonomousResearchWorkflow(MockModelProvider())
    out_rsi = wf.run_cycle(
        "WF-RSI", "SYN_AI2.US", bars, bars[49].market_date, research_goal="研究RSI均值回归策略"
    )
    out_brk = wf.run_cycle(
        "WF-BRK", "SYN_AI2.US", bars, bars[49].market_date, research_goal="研究Donchian突破策略"
    )
    assert {c.strategy_id for c in out_rsi.candidates_evaluated} != {
        c.strategy_id for c in out_brk.candidates_evaluated
    }
    assert "rsi_mean_reversion" in {c.strategy_id for c in out_rsi.candidates_evaluated}
    assert "donchian_breakout" in {c.strategy_id for c in out_brk.candidates_evaluated}

    # Verify Gemini, OpenAI-compat, Anthropic, Ollama payload formatting
    for prov in ("gemini", "openai_compat", "anthropic", "ollama"):
        ad = ConfigurableHttpModelAdapter(ModelConfig(provider=prov, model_name="test-model"))
        req = ad.build_request_payload("analyst", "check sk-1234567890abcdef")
        assert "endpoint" in req and "***REDACTED***" in str(req["body"])
