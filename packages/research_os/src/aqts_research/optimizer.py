"""Bounded parameter research: Grid, Random, Bayesian surrogate, Walk-Forward, Monte Carlo."""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

Q4 = Decimal("0.0001")
_EULER_GAMMA = 0.5772156649015329


@dataclass(frozen=True)
class TrialOutcome:
    params: dict[str, int]
    in_sample_score: Decimal
    out_of_sample_score: Decimal | None = None


@dataclass(frozen=True)
class OptimizationSummary:
    method: str
    total_trials: int
    budget_limit: int
    best_in_sample: TrialOutcome
    oos_evaluated_once: bool
    oos_return_pct: Decimal | None
    all_trials: tuple[TrialOutcome, ...]


@dataclass(frozen=True)
class WalkForwardFold:
    fold_index: int
    train_size: int
    test_size: int
    chosen_params: dict[str, int]
    is_score: Decimal
    oos_score: Decimal


@dataclass(frozen=True)
class MonteCarloRiskSummary:
    simulations: int
    seed: int
    median_return_pct: Decimal
    p05_return_pct: Decimal
    p95_return_pct: Decimal
    worst_drawdown_pct: Decimal


def run_grid_search(
    param_grid: dict[str, list[int]],
    is_evaluator: Callable[[dict[str, int]], Decimal],
    oos_evaluator: Callable[[dict[str, int]], Decimal] | None = None,
    max_budget: int = 25,
) -> OptimizationSummary:
    """Bounded grid search on IN-SAMPLE only; optional single-shot OOS check on winner."""
    keys = sorted(param_grid)
    size = math.prod(len(param_grid[k]) for k in keys)
    if size > max_budget:
        raise ValueError(
            f"Grid size {size} exceeds budget {max_budget}; unconstrained search blocked."
        )
    trials = tuple(
        TrialOutcome(
            params=dict(zip(keys, c, strict=True)),
            in_sample_score=is_evaluator(dict(zip(keys, c, strict=True))),
        )
        for c in itertools.product(*(param_grid[k] for k in keys))
    )
    best = max(trials, key=lambda t: t.in_sample_score)
    oos_val = oos_evaluator(best.params) if oos_evaluator is not None else None
    return OptimizationSummary(
        method="GRID_SEARCH",
        total_trials=len(trials),
        budget_limit=max_budget,
        best_in_sample=best,
        oos_evaluated_once=oos_evaluator is not None,
        oos_return_pct=oos_val,
        all_trials=trials,
    )


def run_random_search(
    param_bounds: dict[str, tuple[int, int]],
    is_evaluator: Callable[[dict[str, int]], Decimal],
    n_trials: int = 10,
    seed: int = 42,
) -> OptimizationSummary:
    rng = random.Random(seed)  # noqa: S311
    trials: list[TrialOutcome] = []
    for _ in range(n_trials):
        p = {k: rng.randint(lo, hi) for k, (lo, hi) in sorted(param_bounds.items())}
        trials.append(TrialOutcome(params=p, in_sample_score=is_evaluator(p)))
    best = max(trials, key=lambda t: t.in_sample_score)
    return OptimizationSummary(
        method="RANDOM_SEARCH",
        total_trials=len(trials),
        budget_limit=n_trials,
        best_in_sample=best,
        oos_evaluated_once=False,
        oos_return_pct=None,
        all_trials=tuple(trials),
    )


def run_bounded_bayesian_search(
    param_bounds: dict[str, tuple[int, int]],
    is_evaluator: Callable[[dict[str, int]], Decimal],
    n_trials: int = 12,
    seed: int = 42,
) -> OptimizationSummary:
    """Lightweight bounded exploit-explore surrogate search (no heavy external optimizer needed)."""
    rng = random.Random(seed)  # noqa: S311
    init_n = max(4, n_trials // 3)
    trials: list[TrialOutcome] = []
    for i in range(n_trials):
        if i < init_n or not trials:
            p = {k: rng.randint(lo, hi) for k, (lo, hi) in sorted(param_bounds.items())}
        else:
            incumbent = max(trials, key=lambda t: t.in_sample_score).params
            p = {
                k: max(lo, min(hi, incumbent[k] + rng.choice([-2, -1, 0, 1, 2])))
                for k, (lo, hi) in sorted(param_bounds.items())
            }
        trials.append(TrialOutcome(params=p, in_sample_score=is_evaluator(p)))
    best = max(trials, key=lambda t: t.in_sample_score)
    return OptimizationSummary(
        method="BOUNDED_BAYESIAN_SURROGATE",
        total_trials=len(trials),
        budget_limit=n_trials,
        best_in_sample=best,
        oos_evaluated_once=False,
        oos_return_pct=None,
        all_trials=tuple(trials),
    )


def run_walk_forward(
    total_len: int,
    train_window: int,
    test_window: int,
    candidates: list[dict[str, int]],
    slice_evaluator: Callable[[int, int, dict[str, int]], Decimal],
) -> tuple[WalkForwardFold, ...]:
    """Anchored/rolling walk-forward validation keeping test slices strictly out-of-sample."""
    if train_window <= 0 or test_window <= 0:
        raise ValueError("Walk-forward windows must be positive")
    folds: list[WalkForwardFold] = []
    start = 0
    idx = 0
    while start + train_window + test_window <= total_len:
        tr_end = start + train_window
        te_end = tr_end + test_window
        scored = [(slice_evaluator(start, tr_end, p), p) for p in candidates]
        best_is, best_p = max(scored, key=lambda x: x[0])
        oos_sc = slice_evaluator(tr_end, te_end, best_p)
        folds.append(WalkForwardFold(idx, train_window, test_window, best_p, best_is, oos_sc))
        start += test_window
        idx += 1
    return tuple(folds)


def run_monte_carlo_bootstrap(
    daily_returns: list[float], simulations: int = 200, seed: int = 42
) -> MonteCarloRiskSummary:
    """Bootstrap daily return paths to estimate tail risk and worst drawdown distribution."""
    if len(daily_returns) < 2:
        raise ValueError("Need at least 2 return observations for Monte Carlo analysis")
    rng = random.Random(seed)  # noqa: S311
    n = len(daily_returns)
    final_rets: list[float] = []
    worst_dd = 0.0
    for _ in range(simulations):
        eq = 1.0
        peak = 1.0
        for _ in range(n):
            r = daily_returns[rng.randrange(n)]
            eq *= 1.0 + r
            peak = max(peak, eq)
            dd = (eq - peak) / peak
            if dd < worst_dd:
                worst_dd = dd
        final_rets.append((eq - 1.0) * 100.0)
    final_rets.sort()
    p05 = final_rets[int(0.05 * (simulations - 1))]
    med = final_rets[simulations // 2]
    p95 = final_rets[int(0.95 * (simulations - 1))]
    return MonteCarloRiskSummary(
        simulations=simulations,
        seed=seed,
        median_return_pct=Decimal(str(round(med, 4))).quantize(Q4, rounding=ROUND_HALF_UP),
        p05_return_pct=Decimal(str(round(p05, 4))).quantize(Q4, rounding=ROUND_HALF_UP),
        p95_return_pct=Decimal(str(round(p95, 4))).quantize(Q4, rounding=ROUND_HALF_UP),
        worst_drawdown_pct=Decimal(str(round(worst_dd * 100.0, 4))).quantize(
            Q4, rounding=ROUND_HALF_UP
        ),
    )


@dataclass(frozen=True)
class SurvivorshipBiasDisclosure:
    """Explicit disclosure of survivorship and point-in-time constituent limitations."""

    has_delisted_coverage: bool = False
    has_historical_constituents: bool = False
    disclosure: str = (
        "WARNING: Historical delisted securities and point-in-time index constituent "
        "coverage are absent. Backtest results are subject to survivorship bias and may "
        "overstate historical performance."
    )
    limitations: tuple[str, ...] = (
        "Delisted or merged symbols may be absent from historical research datasets.",
        "Point-in-time index/universe constituent membership is not enforced.",
    )

    def __post_init__(self) -> None:
        if not self.disclosure.strip():
            raise ValueError("disclosure must be a non-empty string")
        if not (self.has_delisted_coverage and self.has_historical_constituents):
            lowered = self.disclosure.lower()
            forbidden_claims = (
                "survivorship-free",
                "survivorship free",
                "free of survivorship bias",
                "no survivorship bias",
            )
            if any(claim in lowered for claim in forbidden_claims):
                raise ValueError(
                    "Cannot claim survivorship-free coverage when delisted or historical "
                    "constituent coverage is False."
                )


@dataclass(frozen=True)
class MultipleTestingReport:
    """Multiple-testing correction and survivorship disclosure summary."""

    raw_p_values: tuple[float, ...]
    bonferroni_p_values: tuple[float, ...]
    bh_fdr_q_values: tuple[float, ...]
    n_trials: int
    deflated_sharpe_prob: float
    significant_after_correction: bool
    survivorship_disclosure: SurvivorshipBiasDisclosure = field(
        default_factory=SurvivorshipBiasDisclosure
    )


def _validate_p_values(p_values: Sequence[float]) -> tuple[float, ...]:
    validated: list[float] = []
    for idx, p in enumerate(p_values):
        if isinstance(p, bool) or not isinstance(p, (int, float)):
            raise TypeError(f"p_values[{idx}] must be numeric, got {type(p).__name__}")
        val = float(p)
        if not math.isfinite(val) or val < 0.0 or val > 1.0:
            raise ValueError(f"p_values[{idx}] must be in [0.0, 1.0], got {p!r}")
        validated.append(val)
    return tuple(validated)


def bonferroni_adjusted_p(p_values: Sequence[float]) -> tuple[float, ...]:
    """Apply family-wise Bonferroni correction: min(1.0, p_i * m)."""
    validated = _validate_p_values(p_values)
    m = len(validated)
    if m == 0:
        return ()
    return tuple(min(1.0, p * m) for p in validated)


def benjamini_hochberg_fdr(p_values: Sequence[float]) -> tuple[float, ...]:
    """Apply Benjamini-Hochberg step-up FDR correction, preserving input order."""
    validated = _validate_p_values(p_values)
    m = len(validated)
    if m == 0:
        return ()
    order = sorted(range(m), key=lambda i: validated[i])
    q_sorted = [0.0] * m
    running_min = 1.0
    for rev_pos in range(m - 1, -1, -1):
        rank = rev_pos + 1
        raw_q = validated[order[rev_pos]] * m / rank
        running_min = min(running_min, raw_q, 1.0)
        q_sorted[rev_pos] = running_min
    result = [0.0] * m
    for sorted_pos, orig_idx in enumerate(order):
        result[orig_idx] = q_sorted[sorted_pos]
    return tuple(result)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation for the standard normal inverse CDF."""
    if not (0.0 < p < 1.0):
        raise ValueError(f"Probability must be in (0, 1), got {p!r}")
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
            * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def deflated_sharpe_check(
    observed_sharpe: float,
    n_trials: int,
    n_observations: int,
    skewness: float = 0.0,
    excess_kurtosis: float = 0.0,
    benchmark_sharpe: float = 0.0,
) -> tuple[float, bool]:
    """Compute Bailey & López de Prado style Probabilistic/Deflated Sharpe Ratio check."""
    if isinstance(n_trials, bool) or not isinstance(n_trials, int) or n_trials < 1:
        raise ValueError(f"n_trials must be a positive integer, got {n_trials!r}")
    if (
        isinstance(n_observations, bool)
        or not isinstance(n_observations, int)
        or n_observations < 2
    ):
        raise ValueError(f"n_observations must be an integer >= 2, got {n_observations!r}")
    for name, val in (
        ("observed_sharpe", observed_sharpe),
        ("skewness", skewness),
        ("excess_kurtosis", excess_kurtosis),
        ("benchmark_sharpe", benchmark_sharpe),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"{name} must be a finite number, got {val!r}")

    if n_trials == 1:
        expected_max_sr = 0.0
    else:
        p1 = 1.0 - 1.0 / n_trials
        p2 = 1.0 - 1.0 / (n_trials * math.e)
        expected_max_sr = (1.0 - _EULER_GAMMA) * _norm_ppf(p1) + _EULER_GAMMA * _norm_ppf(p2)

    sr_threshold = float(benchmark_sharpe) + expected_max_sr
    sr_obs = float(observed_sharpe)
    variance_term = (
        1.0 - float(skewness) * sr_obs + ((float(excess_kurtosis) + 2.0) / 4.0) * (sr_obs * sr_obs)
    )
    if variance_term <= 1e-12:
        variance_term = 1e-12
    sr_std = math.sqrt(variance_term / (n_observations - 1))
    z_score = (sr_obs - sr_threshold) / sr_std
    prob = max(0.0, min(1.0, _norm_cdf(z_score)))
    return (prob, prob >= 0.95)
