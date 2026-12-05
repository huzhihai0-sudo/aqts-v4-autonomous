"""Task 8: Regime-segmented performance breakdown (BULL/BEAR/SIDEWAYS) and square-root market impact model."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from aqts_portfolio.multi_currency_ledger import DailyPortfolioSnapshot


@dataclass(frozen=True)
class RegimeStats:
    regime: str  # BULL | BEAR | SIDEWAYS
    days: int
    cumulative_return_pct: float | None
    annualized_sharpe: float | None
    max_drawdown_pct: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime,
            "days": self.days,
            "cumulative_return_pct": self.cumulative_return_pct,
            "annualized_sharpe": self.annualized_sharpe,
            "max_drawdown_pct": self.max_drawdown_pct,
        }


def compute_regime_performance(
    daily_snapshots: tuple[DailyPortfolioSnapshot, ...],
    benchmark_closes: tuple[Decimal, ...],
    *,
    lookback: int = 20,
    bull_threshold: float = 0.03,
    bear_threshold: float = -0.03,
) -> dict[str, RegimeStats]:
    """Classify each day using strictly trailing benchmark return and compute per-regime stats."""
    n = min(len(daily_snapshots), len(benchmark_closes))
    buckets: dict[str, list[float]] = {"BULL": [], "BEAR": [], "SIDEWAYS": []}

    for i in range(max(1, lookback), n):
        b_prev = float(benchmark_closes[i - lookback])
        b_cur = float(benchmark_closes[i])
        nav_prev = float(daily_snapshots[i - 1].nav_base)
        nav_cur = float(daily_snapshots[i].nav_base)
        if b_prev <= 0 or nav_prev <= 0:
            continue
        trail_ret = (b_cur / b_prev) - 1.0
        day_ret = (nav_cur / nav_prev) - 1.0
        if trail_ret > bull_threshold:
            buckets["BULL"].append(day_ret)
        elif trail_ret < bear_threshold:
            buckets["BEAR"].append(day_ret)
        else:
            buckets["SIDEWAYS"].append(day_ret)

    out: dict[str, RegimeStats] = {}
    for regime, rets in buckets.items():
        if len(rets) < 2:
            out[regime] = RegimeStats(regime, len(rets), None, None, None)
            continue
        eq = 1.0
        peak = 1.0
        mdd = 0.0
        for r in rets:
            eq *= 1.0 + r
            if eq > peak:
                peak = eq
            dd = (eq - peak) / peak
            if dd < mdd:
                mdd = dd
        mean_r = sum(rets) / len(rets)
        var = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
        std_r = math.sqrt(var)
        sharpe = round((mean_r / std_r) * math.sqrt(252.0), 4) if std_r > 1e-12 else None
        out[regime] = RegimeStats(
            regime=regime,
            days=len(rets),
            cumulative_return_pct=round((eq - 1.0) * 100.0, 4),
            annualized_sharpe=sharpe,
            max_drawdown_pct=round(mdd * 100.0, 4),
        )
    return out


def compute_square_root_market_impact_bps(
    *,
    order_qty: int,
    adv_shares: int,
    daily_volatility: Decimal,
    impact_coeff: Decimal = Decimal("0.10"),
    max_impact_bps: Decimal = Decimal("250.00"),
) -> Decimal:
    """Square-root liquidity market-impact model: impact_bps = coeff * daily_vol * sqrt(Q / ADV) * 10000."""
    if order_qty <= 0 or daily_volatility <= Decimal("0"):
        return Decimal("0.00")
    if adv_shares <= 0:
        return max_impact_bps
    participation = order_qty / float(adv_shares)
    bps = float(impact_coeff) * float(daily_volatility) * math.sqrt(participation) * 10000.0
    dec_bps = Decimal(str(bps)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return min(dec_bps, max_impact_bps)
