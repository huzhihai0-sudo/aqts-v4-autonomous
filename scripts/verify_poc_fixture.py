"""Run the minimal 6-bar synthetic PoC verification (STEP 09)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from aqts_backtest.state_machine import DecimalStateMachineBacktestEngine
from aqts_core.types import Side
from aqts_data.fixture_provider import JsonFixtureDataProvider
from aqts_strategy.deterministic_signal import ScheduleSignalStrategy


def main() -> int:
    fixture_path = Path(__file__).resolve().parent.parent / "tests/fixtures/poc_6bars_us.json"
    provider = JsonFixtureDataProvider(fixture_path)
    bars = provider.read_bars("SYNUS.US", as_of=datetime(2026, 12, 31, tzinfo=UTC))
    strategy = ScheduleSignalStrategy(
        signal_by_date={"2026-01-05": Side.BUY, "2026-01-07": Side.SELL}
    )
    engine = DecimalStateMachineBacktestEngine()
    res = engine.run(bars=bars, strategy=strategy, initial_cash=Decimal("10000.00"))
    summary = {
        "run_id": res.run_id,
        "execution_policy": res.execution_policy,
        "initial_cash": str(res.initial_cash),
        "final_cash": str(res.final_cash),
        "final_nav": str(res.final_nav),
        "max_accounting_error": str(res.max_accounting_error),
        "trade_count": len(res.trades),
    }
    print(json.dumps(summary, indent=2))
    assert res.final_nav == Decimal("9721.70"), f"Unexpected final_nav: {res.final_nav}"
    assert res.max_accounting_error == Decimal("0.00")
    return 0


if __name__ == "__main__":
    sys.exit(main())
