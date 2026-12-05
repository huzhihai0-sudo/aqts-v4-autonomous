"""Task 9 regression test: Red-Team 2B bypass (same code under a new strategy_id) MUST be rejected."""

from __future__ import annotations

from pathlib import Path

import pytest

from aqts_research.strategy_lab_v4 import LockedValidationReuseError, StrategyLabStore


def test_red_team_2b_same_code_under_new_strategy_id_rejected(tmp_path: Path) -> None:
    lake_dir = Path("/var/lib/aqts/parquet_lake")
    if not (lake_dir / "normalized").exists():
        pytest.skip("Real parquet_lake not present")

    lab = StrategyLabStore(tmp_path / "lab.db")
    code = """
def compute_target_weight(bars):
    if len(bars) < 20:
        return 0.0
    sma5 = sum(b["close"] for b in bars[-5:]) / 5.0
    sma20 = sum(b["close"] for b in bars[-20:]) / 20.0
    return 1.0 if sma5 > sma20 else 0.0
"""
    lab.propose_strategy(
        strategy_id="rt_orig_1",
        name_zh="红队原策略",
        market_logic_zh="测试",
        diff_from_eliminated="首次",
        source_code=code,
    )
    lab.run_gate_locked_validation("rt_orig_1", lake_dir, symbol="SPY.US")

    # 2A: Same strategy_id -> rejected
    with pytest.raises(LockedValidationReuseError):
        lab.run_gate_locked_validation("rt_orig_1", lake_dir, symbol="SPY.US")

    # 2B: Brand new strategy_id with identical source code -> MUST be rejected by global code_hash lock!
    lab.propose_strategy(
        strategy_id="rt_clone_2",
        name_zh="红队换壳克隆策略",
        market_logic_zh="测试",
        diff_from_eliminated="换ID企图绕过",
        source_code=code,
    )
    with pytest.raises(LockedValidationReuseError, match="换新 strategy_id"):
        lab.run_gate_locked_validation("rt_clone_2", lake_dir, symbol="SPY.US")

    # 2C: Comment & whitespace-only modification under a new strategy_id -> MUST be rejected by AST hash!
    code_with_comments = """
# Attempt to bypass raw code_hash with comments and blank lines
def compute_target_weight(bars):

    if len(bars) < 20:  # warm-up
        return 0.0
    sma5 = sum(b["close"] for b in bars[-5:]) / 5.0
    sma20 = sum(b["close"] for b in bars[-20:]) / 20.0
    return 1.0 if sma5 > sma20 else 0.0   # signal
"""
    lab.propose_strategy(
        strategy_id="rt_comment_bypass_3",
        name_zh="红队注释绕过策略",
        market_logic_zh="测试",
        diff_from_eliminated="仅改注释和空行",
        source_code=code_with_comments,
    )
    with pytest.raises(LockedValidationReuseError, match="AST 哈希"):
        lab.run_gate_locked_validation("rt_comment_bypass_3", lake_dir, symbol="SPY.US")


def test_locked_validation_cumulative_usage_cap_enforced(tmp_path: Path) -> None:
    lake_dir = Path("/var/lib/aqts/parquet_lake")
    if not (lake_dir / "normalized").exists():
        pytest.skip("Real parquet_lake not present")

    lab = StrategyLabStore(tmp_path / "lab_cap.db", max_locked_validation_uses=2)
    for idx, window in enumerate((10, 15, 25), start=1):
        code = f"""
def compute_target_weight(bars):
    if len(bars) < {window}:
        return 0.0
    avg = sum(b["close"] for b in bars[-{window}:]) / {float(window)}
    return 1.0 if bars[-1]["close"] > avg else 0.0
"""
        sid = f"cap_strat_{idx}"
        lab.propose_strategy(
            strategy_id=sid,
            name_zh=f"上限测试{idx}",
            market_logic_zh="测试",
            diff_from_eliminated=f"窗口{window}",
            source_code=code,
        )
        if idx <= 2:
            lab.run_gate_locked_validation(sid, lake_dir, symbol="SPY.US")
        else:
            with pytest.raises(LockedValidationReuseError, match="累计使用次数已达上限"):
                lab.run_gate_locked_validation(sid, lake_dir, symbol="SPY.US")
