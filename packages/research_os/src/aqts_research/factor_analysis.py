"""Clean-room factor evaluation & tearsheet engine (IC, Rank IC, quantiles, turnover)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from aqts_core.data_models import NormalizedBar

Q4 = Decimal("0.0001")
Q6 = Decimal("0.000001")


def _q4(val: float) -> Decimal:
    if not math.isfinite(val):
        return Decimal("0.0000")
    q = Decimal(str(round(val, 6))).quantize(Q4, rounding=ROUND_HALF_UP)
    return Decimal("0.0000") if q == Decimal("0") else q


def _q6(val: float) -> Decimal:
    if not math.isfinite(val):
        return Decimal("0.000000")
    q = Decimal(str(round(val, 8))).quantize(Q6, rounding=ROUND_HALF_UP)
    return Decimal("0.000000") if q == Decimal("0") else q


def _average_ranks(values: list[float]) -> list[float]:
    """Compute 1-based average ranks with tie handling (for Spearman correlation)."""
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i + 1
        while j < len(indexed) and indexed[j][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[indexed[k][0]] = avg_rank
        i = j
    return ranks


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    vx = sum(a * a for a in dx)
    vy = sum(b * b for b in dy)
    if vx <= 1e-18 or vy <= 1e-18:
        return None
    cov = sum(a * b for a, b in zip(dx, dy, strict=True))
    return max(-1.0, min(1.0, cov / math.sqrt(vx * vy)))


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2 or len(xs) != len(ys):
        return None
    return _pearson(_average_ranks(xs), _average_ranks(ys))


@dataclass(frozen=True)
class DailyFactorIC:
    market_date: date
    pearson_ic: Decimal | None
    rank_ic: Decimal | None
    n_assets: int


@dataclass(frozen=True)
class FactorTearsheet:
    factor_name: str
    n_dates: int
    n_quantiles: int
    mean_ic: Decimal
    ic_std: Decimal
    ic_ir: Decimal
    ic_positive_pct: Decimal
    mean_rank_ic: Decimal
    rank_ic_std: Decimal
    rank_ic_ir: Decimal
    rank_ic_positive_pct: Decimal
    quantile_returns: dict[str, Decimal]
    q5_minus_q1_spread: Decimal
    quantile_turnover: dict[str, Decimal]
    mean_turnover: Decimal
    rank_autocorrelation: Decimal
    first_half_mean_ic: Decimal
    second_half_mean_ic: Decimal
    first_half_rank_ic: Decimal
    second_half_rank_ic: Decimal
    ic_sign_consistent: bool
    stability_score: Decimal
    ic_series: tuple[DailyFactorIC, ...]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor_name": self.factor_name,
            "n_dates": self.n_dates,
            "n_quantiles": self.n_quantiles,
            "ic_summary": {
                "mean_ic": str(self.mean_ic),
                "ic_std": str(self.ic_std),
                "ic_ir": str(self.ic_ir),
                "ic_positive_pct": str(self.ic_positive_pct),
                "mean_rank_ic": str(self.mean_rank_ic),
                "rank_ic_std": str(self.rank_ic_std),
                "rank_ic_ir": str(self.rank_ic_ir),
                "rank_ic_positive_pct": str(self.rank_ic_positive_pct),
            },
            "quantile_returns": {k: str(v) for k, v in self.quantile_returns.items()},
            "q5_minus_q1_spread": str(self.q5_minus_q1_spread),
            "turnover": {
                "quantile_turnover": {k: str(v) for k, v in self.quantile_turnover.items()},
                "mean_turnover": str(self.mean_turnover),
                "rank_autocorrelation": str(self.rank_autocorrelation),
            },
            "stability": {
                "first_half_mean_ic": str(self.first_half_mean_ic),
                "second_half_mean_ic": str(self.second_half_mean_ic),
                "first_half_rank_ic": str(self.first_half_rank_ic),
                "second_half_rank_ic": str(self.second_half_rank_ic),
                "ic_sign_consistent": self.ic_sign_consistent,
                "stability_score": str(self.stability_score),
            },
            "ic_series": [
                {
                    "market_date": item.market_date.isoformat(),
                    "pearson_ic": str(item.pearson_ic) if item.pearson_ic is not None else None,
                    "rank_ic": str(item.rank_ic) if item.rank_ic is not None else None,
                    "n_assets": item.n_assets,
                }
                for item in self.ic_series
            ],
            "warnings": list(self.warnings),
        }


def _summarize_ic(vals: list[float]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    if not vals:
        return (Decimal("0.0000"), Decimal("0.0000"), Decimal("0.0000"), Decimal("0.0000"))
    mean_v = sum(vals) / len(vals)
    if len(vals) >= 2:
        var = sum((x - mean_v) ** 2 for x in vals) / (len(vals) - 1)
        std_v = math.sqrt(var)
    else:
        std_v = 0.0
    ir_v = (mean_v / std_v) if std_v > 1e-12 else 0.0
    pos_pct = (sum(1 for x in vals if x > 0.0) / len(vals)) * 100.0
    return (_q4(mean_v), _q4(std_v), _q4(ir_v), _q4(pos_pct))


def compute_factor_tearsheet(
    factor_values_by_date: Mapping[date, Mapping[str, Decimal | float]],
    forward_returns_by_date: Mapping[date, Mapping[str, Decimal | float]],
    n_quantiles: int = 5,
    factor_name: str = "factor",
) -> FactorTearsheet:
    """Compute Pearson IC, Spearman Rank IC, Q1..Qn returns/spread, turnover, and stability."""
    if n_quantiles < 2:
        raise ValueError("n_quantiles must be >= 2")
    common_dates = sorted(set(factor_values_by_date) & set(forward_returns_by_date))
    if not common_dates:
        raise ValueError("No overlapping dates between factor values and forward returns")

    warnings: list[str] = []
    ic_series: list[DailyFactorIC] = []
    pearson_vals: list[float] = []
    rank_vals: list[float] = []

    q_labels = [f"Q{idx + 1}" for idx in range(n_quantiles)]
    quantile_daily_rets: dict[str, list[float]] = {q: [] for q in q_labels}
    prev_q_members: dict[str, set[str]] | None = None
    quantile_turnovers: dict[str, list[float]] = {q: [] for q in q_labels}
    prev_factor_map: dict[str, float] | None = None
    rank_autocorrs: list[float] = []

    for d in common_dates:
        fmap_raw = factor_values_by_date[d]
        rmap_raw = forward_returns_by_date[d]
        syms = sorted(set(fmap_raw) & set(rmap_raw))
        valid_pairs: list[tuple[str, float, float]] = []
        for s in syms:
            fv = float(fmap_raw[s])
            rv = float(rmap_raw[s])
            if math.isfinite(fv) and math.isfinite(rv):
                valid_pairs.append((s, fv, rv))

        if len(valid_pairs) < 2:
            ic_series.append(DailyFactorIC(d, None, None, len(valid_pairs)))
            continue

        f_vec = [p[1] for p in valid_pairs]
        r_vec = [p[2] for p in valid_pairs]
        p_ic = _pearson(f_vec, r_vec)
        r_ic = _spearman(f_vec, r_vec)
        if p_ic is not None:
            pearson_vals.append(p_ic)
        if r_ic is not None:
            rank_vals.append(r_ic)
        ic_series.append(
            DailyFactorIC(
                market_date=d,
                pearson_ic=_q4(p_ic) if p_ic is not None else None,
                rank_ic=_q4(r_ic) if r_ic is not None else None,
                n_assets=len(valid_pairs),
            )
        )

        # Rank autocorrelation vs previous cross-section
        cur_fmap = {s: fv for s, fv, _ in valid_pairs}
        if prev_factor_map is not None:
            shared = sorted(set(cur_fmap) & set(prev_factor_map))
            if len(shared) >= 2:
                ac = _spearman([prev_factor_map[s] for s in shared], [cur_fmap[s] for s in shared])
                if ac is not None:
                    rank_autocorrs.append(ac)
        prev_factor_map = cur_fmap

        # Quantile assignment (ascending: Q1 = lowest factor, Qn = highest factor)
        if len(valid_pairs) >= n_quantiles:
            ordered_pairs = sorted(valid_pairs, key=lambda x: (x[1], x[0]))
            n_tot = len(ordered_pairs)
            cur_q_members: dict[str, set[str]] = {}
            for qi, q_label in enumerate(q_labels):
                lo = (qi * n_tot) // n_quantiles
                hi = ((qi + 1) * n_tot) // n_quantiles
                bucket = ordered_pairs[lo:hi]
                if bucket:
                    mean_ret = sum(item[2] for item in bucket) / len(bucket)
                    quantile_daily_rets[q_label].append(mean_ret)
                    cur_q_members[q_label] = {item[0] for item in bucket}
                else:
                    cur_q_members[q_label] = set()

            if prev_q_members is not None:
                for q_label in q_labels:
                    cur_set = cur_q_members[q_label]
                    prev_set = prev_q_members.get(q_label, set())
                    if cur_set:
                        retained = len(cur_set & prev_set)
                        quantile_turnovers[q_label].append(1.0 - retained / len(cur_set))
            prev_q_members = cur_q_members

    if not pearson_vals:
        warnings.append("INSUFFICIENT_CROSS_SECTION: fewer than 2 non-degenerate IC dates.")
    if all(len(v) == 0 for v in quantile_daily_rets.values()):
        warnings.append(
            f"INSUFFICIENT_ASSETS_FOR_QUANTILES: cross-section size < {n_quantiles} quantiles."
        )

    mean_ic, ic_std, ic_ir, ic_pos_pct = _summarize_ic(pearson_vals)
    mean_ric, ric_std, ric_ir, ric_pos_pct = _summarize_ic(rank_vals)

    quantile_returns = {
        q: _q6(sum(vals) / len(vals)) if vals else Decimal("0.000000")
        for q, vals in quantile_daily_rets.items()
    }
    top_q = q_labels[-1]
    spread = (quantile_returns[top_q] - quantile_returns["Q1"]).quantize(Q6, rounding=ROUND_HALF_UP)

    quantile_turnover = {
        q: _q4(sum(vals) / len(vals)) if vals else Decimal("0.0000")
        for q, vals in quantile_turnovers.items()
    }
    non_empty_to = [v for vals in quantile_turnovers.values() for v in vals]
    mean_to = _q4(sum(non_empty_to) / len(non_empty_to)) if non_empty_to else Decimal("0.0000")
    mean_ac = (
        _q4(sum(rank_autocorrs) / len(rank_autocorrs)) if rank_autocorrs else Decimal("0.0000")
    )

    # Period stability across first half vs second half
    mid_p = max(1, len(pearson_vals) // 2)
    h1_ic = sum(pearson_vals[:mid_p]) / len(pearson_vals[:mid_p]) if pearson_vals else 0.0
    h2_ic = (
        sum(pearson_vals[mid_p:]) / len(pearson_vals[mid_p:])
        if len(pearson_vals) > mid_p
        else h1_ic
    )
    mid_r = max(1, len(rank_vals) // 2)
    h1_ric = sum(rank_vals[:mid_r]) / len(rank_vals[:mid_r]) if rank_vals else 0.0
    h2_ric = sum(rank_vals[mid_r:]) / len(rank_vals[mid_r:]) if len(rank_vals) > mid_r else h1_ric

    sign_consistent = (
        (h1_ic > 0 and h2_ic > 0) or (h1_ic < 0 and h2_ic < 0) or (h1_ic == 0 and h2_ic == 0)
    )
    stability = max(0.0, 1.0 - abs(h1_ic - h2_ic))

    return FactorTearsheet(
        factor_name=factor_name,
        n_dates=len(ic_series),
        n_quantiles=n_quantiles,
        mean_ic=mean_ic,
        ic_std=ic_std,
        ic_ir=ic_ir,
        ic_positive_pct=ic_pos_pct,
        mean_rank_ic=mean_ric,
        rank_ic_std=ric_std,
        rank_ic_ir=ric_ir,
        rank_ic_positive_pct=ric_pos_pct,
        quantile_returns=quantile_returns,
        q5_minus_q1_spread=spread,
        quantile_turnover=quantile_turnover,
        mean_turnover=mean_to,
        rank_autocorrelation=mean_ac,
        first_half_mean_ic=_q4(h1_ic),
        second_half_mean_ic=_q4(h2_ic),
        first_half_rank_ic=_q4(h1_ric),
        second_half_rank_ic=_q4(h2_ric),
        ic_sign_consistent=sign_consistent,
        stability_score=_q4(stability),
        ic_series=tuple(ic_series),
        warnings=tuple(warnings),
    )


def build_factor_and_forward_returns_from_bars(
    bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
    factor_kind: str = "momentum",
    lookback: int = 10,
    forward_horizon: int = 5,
) -> tuple[dict[date, dict[str, Decimal]], dict[date, dict[str, Decimal]]]:
    """Build strictly PIT factor scores (t) and forward returns (t -> t+h) from OHLCV bars."""
    if lookback < 2 or forward_horizon < 1:
        raise ValueError("Require lookback >= 2 and forward_horizon >= 1")
    kind = factor_kind.strip().lower()
    if kind not in {"momentum", "mean_reversion", "volatility", "composite"}:
        raise ValueError(f"Unsupported factor_kind: {factor_kind!r}")

    factor_by_date: dict[date, dict[str, Decimal]] = {}
    fwd_by_date: dict[date, dict[str, Decimal]] = {}

    for sym, blist in sorted(bars_by_symbol.items()):
        ordered = sorted(blist, key=lambda b: b.market_date)
        closes = [float(b.close_adj if b.close_adj is not None else b.close_raw) for b in ordered]
        for i in range(lookback, len(ordered) - forward_horizon):
            c_t = closes[i]
            c_prev = closes[i - lookback]
            c_fwd = closes[i + forward_horizon]
            if c_t <= 0.0 or c_prev <= 0.0 or c_fwd <= 0.0:
                continue

            mom = c_t / c_prev - 1.0
            win = closes[i - lookback + 1 : i + 1]
            sma_val = sum(win) / len(win)
            mean_rev = -(c_t / sma_val - 1.0) if sma_val > 0.0 else 0.0
            rets = [
                closes[k] / closes[k - 1] - 1.0
                for k in range(i - lookback + 1, i + 1)
                if closes[k - 1] > 0.0
            ]
            m_ret = sum(rets) / len(rets)
            vol = math.sqrt(sum((r - m_ret) ** 2 for r in rets) / max(1, len(rets) - 1))

            if kind == "momentum":
                score = mom
            elif kind == "mean_reversion":
                score = mean_rev
            elif kind == "volatility":
                score = -vol
            else:
                score = 0.5 * mom + 0.3 * mean_rev - 0.2 * vol

            d = ordered[i].market_date
            factor_by_date.setdefault(d, {})[sym] = _q6(score)
            fwd_by_date.setdefault(d, {})[sym] = _q6(c_fwd / c_t - 1.0)

    return factor_by_date, fwd_by_date
