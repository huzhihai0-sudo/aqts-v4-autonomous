"""Unit tests for V0.5 13-strategy library, optimizers, walk-forward, and portfolio."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from aqts_core.types import Market, Side
from aqts_data.importers import generate_synthetic_bars
from aqts_portfolio.optimizer import optimize_portfolio
from aqts_research.optimizer import (
    run_bounded_bayesian_search,
    run_grid_search,
    run_monte_carlo_bootstrap,
    run_random_search,
    run_walk_forward,
)
from aqts_strategy.builtins import build_default_registry


def test_13_registered_strategies_and_pending_fundamental() -> None:
    reg = build_default_registry()
    ids = reg.list_ids()
    assert len(ids) == 16
    b1 = generate_synthetic_bars("SYN_P1.US", Market.US, date(2026, 1, 2), 35, Decimal("100.00"))
    b2 = generate_synthetic_bars("SYN_P2.US", Market.US, date(2026, 1, 2), 35, Decimal("80.00"))
    as_of = b1[-1].available_at_utc
    for sid in ids:
        strat = reg.get_class(sid)()
        sigs = strat.generate_signals({"SYN_P1.US": b1, "SYN_P2.US": b2}, as_of)
        assert len(sigs) == 2
    fund_sigs = reg.get_class("multifactor_fundamental")().generate_signals(
        {"SYN_P1.US": b1}, as_of
    )
    assert fund_sigs[0].side == Side.HOLD
    assert "PENDING" in fund_sigs[0].reason


def test_parameter_optimizers_walk_forward_and_monte_carlo() -> None:
    def score_fn(p: dict[str, int]) -> Decimal:
        return Decimal(str(10 - abs(p["fast"] - 5) - abs(p["slow"] - 15)))

    g = run_grid_search(
        {"fast": [3, 5], "slow": [12, 15]}, score_fn, oos_evaluator=score_fn, max_budget=10
    )
    assert g.best_in_sample.params == {"fast": 5, "slow": 15}
    assert g.oos_evaluated_once is True

    with pytest.raises(ValueError, match="exceeds budget"):
        run_grid_search({"fast": [1, 2, 3], "slow": [10, 20]}, score_fn, max_budget=4)

    r = run_random_search({"fast": (2, 8), "slow": (10, 20)}, score_fn, n_trials=6, seed=7)
    assert r.total_trials == 6
    b = run_bounded_bayesian_search(
        {"fast": (2, 8), "slow": (10, 20)}, score_fn, n_trials=8, seed=7
    )
    assert b.total_trials == 8

    folds = run_walk_forward(
        total_len=30,
        train_window=10,
        test_window=5,
        candidates=[{"fast": 5, "slow": 15}, {"fast": 3, "slow": 12}],
        slice_evaluator=lambda s, e, p: score_fn(p),
    )
    assert len(folds) == 4

    mc = run_monte_carlo_bootstrap(
        [0.01, -0.005, 0.008, -0.012, 0.004, 0.006], simulations=100, seed=42
    )
    assert mc.simulations == 100
    assert mc.p05_return_pct <= mc.median_return_pct <= mc.p95_return_pct


def test_portfolio_optimization_methods_and_caps() -> None:
    rets = {
        "A.US": [0.01, -0.02, 0.015, 0.005, -0.01, 0.02, -0.005, 0.012],
        "B.US": [0.003, -0.004, 0.002, 0.004, -0.002, 0.003, -0.001, 0.002],
        "C.HK": [-0.01, 0.015, -0.008, 0.01, 0.006, -0.012, 0.009, -0.003],
    }
    for method in (
        "EQUAL_WEIGHT",
        "RISK_PARITY",
        "MIN_VARIANCE",
        "MAX_DIVERSIFICATION",
        "VOLATILITY_TARGET",
    ):
        res = optimize_portfolio(rets, method=method, max_single_weight=0.60)
        assert all(w <= Decimal("0.600001") for w in res.weights.values())
        assert len(res.warnings) >= 1  # <60 obs estimation warning
