"""Portfolio optimization with strict hard weight/sector caps and explicit cash remainder."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import numpy as np

Q6 = Decimal("0.000001")


@dataclass(frozen=True)
class PortfolioOptimizationResult:
    method: str
    weights: dict[str, Decimal]
    cash_weight: Decimal
    risk_contributions: dict[str, Decimal]
    expected_annual_vol: Decimal
    equal_weight_benchmark_vol: Decimal
    correlation_matrix: dict[str, dict[str, Decimal]]
    warnings: tuple[str, ...]


def _enforce_hard_caps(
    raw: np.ndarray[tuple[int, ...], np.dtype[np.float64]],
    max_single_weight: float,
    allow_cash_remainder: bool,
) -> tuple[np.ndarray[tuple[int, ...], np.dtype[np.float64]], float]:
    """Enforce 0 <= w_i <= max_single_weight and sum(w_i) + cash == 1.0 strictly."""
    n = len(raw)
    if max_single_weight <= 0.0 or max_single_weight > 1.0:
        raise ValueError(f"max_single_weight must be in (0, 1], got {max_single_weight}")

    max_investable = n * max_single_weight
    if max_investable + 1e-12 < 1.0:
        if not allow_cash_remainder:
            raise ValueError(
                f"Infeasible weight constraint: {n} asset(s) with max_single_weight="
                f"{max_single_weight} can hold at most {max_investable:.4f} < 1.0 "
                "(set allow_cash_remainder=True to retain unallocated cash)."
            )
        w = np.full(n, max_single_weight, dtype=np.float64)
        return w, max(0.0, 1.0 - float(w.sum()))

    w = np.clip(np.asarray(raw, dtype=np.float64), 0.0, None)
    if float(w.sum()) <= 0.0:
        w = np.ones(n, dtype=np.float64) / float(n)
    else:
        w = w / float(w.sum())

    # Water-filling redistribution strictly respecting max_single_weight
    for _ in range(n + 5):
        over = w > max_single_weight + 1e-12
        if not np.any(over):
            break
        excess = float((w[over] - max_single_weight).sum())
        w[over] = max_single_weight
        under = w < max_single_weight - 1e-12
        if not np.any(under):
            break
        room = max_single_weight - w[under]
        total_room = float(room.sum())
        if total_room <= 1e-12:
            break
        w[under] += excess * (room / total_room)

    w = np.clip(w, 0.0, max_single_weight)
    cash = max(0.0, 1.0 - float(w.sum()))
    return np.asarray(w, dtype=np.float64), cash


def optimize_portfolio(
    returns_by_symbol: dict[str, list[float]],
    method: str = "RISK_PARITY",
    max_single_weight: float = 0.60,
    target_annual_vol: float = 0.15,
    annualization: int = 252,
    allow_cash_remainder: bool = True,
    sector_by_symbol: dict[str, str] | None = None,
    max_sector_weight: float | None = None,
) -> PortfolioOptimizationResult:
    """Optimize long-only weights with strict single-asset and sector concentration caps."""
    syms = sorted(returns_by_symbol)
    if not syms:
        raise ValueError("returns_by_symbol must not be empty")
    n_obs = min(len(returns_by_symbol[s]) for s in syms)
    if n_obs < 3:
        raise ValueError("Need at least 3 return observations for covariance estimation")

    mat = np.array([returns_by_symbol[s][-n_obs:] for s in syms], dtype=np.float64)
    if not np.all(np.isfinite(mat)):
        raise ValueError("Invalid covariance input: returns contain NaN or Inf.")

    warnings: list[str] = []
    if n_obs < 60:
        warnings.append(
            f"ESTIMATION_ERROR_WARNING: only {n_obs} observations (<60); covariance unstable."
        )

    cov = np.cov(mat) * annualization
    if cov.ndim == 0:
        cov = np.array([[float(cov)]], dtype=np.float64)
    if not np.all(np.isfinite(cov)):
        raise ValueError("Invalid covariance matrix: contains non-finite values.")

    # Detect zero-variance series or extreme correlation
    raw_vols = np.sqrt(np.maximum(np.diag(cov), 0.0))
    if np.any(raw_vols <= 1e-12):
        warnings.append("ZERO_VARIANCE_ASSET_DETECTED: diagonal shrinkage applied.")
    cov_reg = cov + np.eye(len(syms), dtype=np.float64) * 1e-6
    vols = np.sqrt(np.diag(cov_reg))

    if len(syms) > 1:
        with np.errstate(divide="ignore", invalid="ignore"):
            raw_corr = np.corrcoef(mat)
        corr = np.atleast_2d(np.asarray(np.nan_to_num(raw_corr, nan=0.0), dtype=np.float64))
        np.fill_diagonal(corr, 1.0)
    else:
        corr = np.array([[1.0]], dtype=np.float64)

    n = len(syms)
    ew = np.ones(n, dtype=np.float64) / float(n)
    ew_vol = float(np.sqrt(ew @ cov_reg @ ew))

    m_upper = method.upper()
    if m_upper == "EQUAL_WEIGHT":
        raw_w = ew
    elif m_upper == "RISK_PARITY":
        raw_w = 1.0 / np.maximum(vols, 1e-6)
    elif m_upper == "MIN_VARIANCE":
        inv_cov = np.linalg.pinv(cov_reg)
        raw_w = np.maximum(inv_cov @ np.ones(n, dtype=np.float64), 0.0)
    elif m_upper == "MAX_DIVERSIFICATION":
        inv_cov = np.linalg.pinv(cov_reg)
        raw_w = np.maximum(inv_cov @ vols, 0.0)
    elif m_upper == "VOLATILITY_TARGET":
        raw_w = 1.0 / np.maximum(vols, 1e-6)
    else:
        raise ValueError(f"Unknown optimization method: {method}")

    w, cash = _enforce_hard_caps(raw_w, max_single_weight, allow_cash_remainder)

    # Apply optional sector concentration cap (excess moves to cash, never breaks single cap)
    if sector_by_symbol and max_sector_weight is not None:
        if max_sector_weight <= 0.0 or max_sector_weight > 1.0:
            raise ValueError("max_sector_weight must be in (0, 1]")
        sectors: dict[str, list[int]] = {}
        for idx, s in enumerate(syms):
            sec = sector_by_symbol.get(s, "UNCLASSIFIED")
            sectors.setdefault(sec, []).append(idx)
        for idxs in sectors.values():
            sec_sum = float(w[idxs].sum())
            if sec_sum > max_sector_weight + 1e-12:
                if not allow_cash_remainder:
                    raise ValueError(
                        f"Infeasible sector cap: sector weight {sec_sum:.4f} > {max_sector_weight}"
                    )
                scale = max_sector_weight / sec_sum
                w[idxs] *= scale
        cash = max(0.0, 1.0 - float(w.sum()))

    port_vol = float(np.sqrt(w @ cov_reg @ w))
    if m_upper == "VOLATILITY_TARGET" and port_vol > target_annual_vol and port_vol > 0.0:
        scale = target_annual_vol / port_vol
        w = w * scale
        cash = max(0.0, 1.0 - float(w.sum()))
        port_vol = float(np.sqrt(w @ cov_reg @ w))

    if cash > 1e-6:
        warnings.append(f"CASH_REMAINDER_HELD: {cash:.4%} retained in cash under hard weight caps.")

    mrc = (cov_reg @ w) / max(port_vol, 1e-9)
    rc = (w * mrc) / max(port_vol, 1e-9)

    w_dec = {
        syms[i]: Decimal(str(round(float(w[i]), 6))).quantize(Q6, rounding=ROUND_HALF_UP)
        for i in range(n)
    }
    cash_dec = (Decimal("1.000000") - sum(w_dec.values(), Decimal("0"))).quantize(
        Q6, rounding=ROUND_HALF_UP
    )
    if cash_dec < Decimal("0"):
        cash_dec = Decimal("0.000000")

    # Post-condition invariant assertion: NEVER silently violate max_single_weight
    cap_dec = Decimal(str(round(max_single_weight, 6))).quantize(Q6, rounding=ROUND_HALF_UP)
    for sym, wv in w_dec.items():
        if wv > cap_dec:
            raise AssertionError(f"Hard cap violated for {sym}: {wv} > {cap_dec}")

    corr_dict = {
        syms[i]: {
            syms[j]: Decimal(str(round(float(corr[i, j]), 6))).quantize(Q6, rounding=ROUND_HALF_UP)
            for j in range(n)
        }
        for i in range(n)
    }
    return PortfolioOptimizationResult(
        method=m_upper,
        weights=w_dec,
        cash_weight=cash_dec,
        risk_contributions={
            syms[i]: Decimal(str(round(float(rc[i]), 6))).quantize(Q6, rounding=ROUND_HALF_UP)
            for i in range(n)
        },
        expected_annual_vol=Decimal(str(round(port_vol, 6))).quantize(Q6, rounding=ROUND_HALF_UP),
        equal_weight_benchmark_vol=Decimal(str(round(ew_vol, 6))).quantize(
            Q6, rounding=ROUND_HALF_UP
        ),
        correlation_matrix=corr_dict,
        warnings=tuple(warnings),
    )
