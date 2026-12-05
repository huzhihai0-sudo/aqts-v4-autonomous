"""Integration tests for V2.0 AI ModelProvider, 10-role workflow, AST sandbox, and scheduler."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_core.types import Market
from aqts_research.autonomous_workflow import (
    AGENT_ROLES,
    AutonomousResearchWorkflow,
    AutonomousStrategyState,
    validate_generated_strategy_code,
)
from aqts_research.model_provider import (
    CloudModelAdapter,
    LocalModelAdapter,
    MockModelProvider,
    redact_sensitive_text,
)
from aqts_research.scheduler import JobStatus, LocalResearchScheduler, ResearchJob


def test_model_provider_guards_and_code_sandbox() -> None:
    assert "***REDACTED***" in redact_sensitive_text("token sk-1234567890abcdefghij")
    with pytest.raises(PermissionError):
        CloudModelAdapter().generate_structured("research", "test")
    with pytest.raises(RuntimeError):
        LocalModelAdapter().generate_structured("research", "test")

    bad_code = "import os\nimport longbridge\nopen('/etc/passwd')"
    v = validate_generated_strategy_code(bad_code)
    assert len(v) >= 2
    assert validate_generated_strategy_code("def signal(x):\n    return x > 0") == []


def test_10_role_autonomous_workflow_and_scheduler() -> None:
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_backtest_demo

    bars = run_backtest_demo.generate_oscillating_synthetic_bars(
        "SYN_AI.US", Market.US, date(2026, 1, 2), 80, Decimal("200.00")
    )
    wf = AutonomousResearchWorkflow(MockModelProvider())
    outcome = wf.run_cycle("WF-001", "SYN_AI.US", bars, split_date=bars[49].market_date)
    assert outcome.roles_executed == AGENT_ROLES
    assert outcome.model_is_mock is True
    assert outcome.lifecycle_state in (
        AutonomousStrategyState.VALIDATED,
        AutonomousStrategyState.REJECTED,
    )

    # Scheduler priority, retry, cancel
    sched = LocalResearchScheduler()
    sched.submit(ResearchJob("J-CANCEL", priority=2, task_fn=lambda: {"ok": True}))
    assert sched.cancel("J-CANCEL") is True
    sched.submit(ResearchJob("J-OK", priority=1, task_fn=lambda: {"verdict": outcome.verdict}))
    summary = sched.run_pending()
    assert summary == {"completed": 1, "failed": 0}
    assert sched.jobs[0].status == JobStatus.COMPLETED
