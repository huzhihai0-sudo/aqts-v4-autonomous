"""V0.5 advanced strategy library: ETF rotation, vol targeting, multi-TF, regime, pairs, factor."""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal

from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Market, Side, Signal
from aqts_strategy.builtins import _assert_pit, _closes
from aqts_strategy.indicators import roc, rolling_volatility, sma
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata


class EtfRotationStrategy:
    def __init__(self, lookback: int = 20) -> None:
        self._lookback = lookback
        self._meta = StrategyMetadata(
            strategy_id="etf_rotation",
            version="0.5.0",
            name="ETF Dual-Momentum Rotation",
            warmup_bars=lookback + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"lookback": lookback},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        scores: dict[str, Decimal] = {}
        markets: dict[str, Market] = {}
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            markets[sym] = bars[-1].market
            r = roc(_closes(bars), self._lookback)[-1]
            if r is not None:
                scores[sym] = r
        best = max(scores, key=lambda s: scores[s]) if scores else None
        winner = best if (best is not None and scores[best] > Decimal("0")) else None
        return tuple(
            Signal(
                symbol=sym,
                market=markets[sym],
                side=Side.BUY if sym == winner else (Side.SELL if sym in scores else Side.HOLD),
                decision_time=as_of_utc,
                effective_after=as_of_utc,
                strategy_version=self._meta.version,
                reason="etf_top_positive_momentum" if sym == winner else "defensive_cash_or_rotate",
            )
            for sym in sorted(markets)
        )


class RiskAdjustedMomentumStrategy:
    def __init__(self, lookback: int = 20) -> None:
        self._lookback = lookback
        self._meta = StrategyMetadata(
            strategy_id="risk_adjusted_momentum",
            version="0.5.0",
            name="Risk-Adjusted Momentum (Return / Vol)",
            warmup_bars=lookback + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"lookback": lookback},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            c = _closes(bars)
            r = roc(c, self._lookback)[-1]
            v = rolling_volatility(c, self._lookback)[-1]
            side, reason = Side.HOLD, "warmup"
            if r is not None and v is not None and v > Decimal("0"):
                ratio = r / (v * Decimal("100"))
                if ratio > Decimal("0.20"):
                    side, reason = Side.BUY, f"positive_risk_adj_mom:{ratio:.4f}"
                elif ratio < Decimal("-0.10"):
                    side, reason = Side.SELL, f"negative_risk_adj_mom:{ratio:.4f}"
            out.append(
                Signal(sym, bars[-1].market, side, as_of_utc, as_of_utc, self._meta.version, reason)
            )
        return tuple(out)


class VolatilityTargetingStrategy:
    def __init__(self, period: int = 20, max_annual_vol: Decimal = Decimal("0.35")) -> None:
        if period <= 1 or max_annual_vol <= Decimal("0"):
            raise ValueError("Require period > 1 and max_annual_vol > 0")
        self._period = period
        self._max_vol = max_annual_vol
        self._meta = StrategyMetadata(
            strategy_id="volatility_targeting",
            version="0.5.0",
            name="Volatility Regime Targeting",
            warmup_bars=period + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"period": period, "max_annual_vol": str(max_annual_vol)},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            v = rolling_volatility(_closes(bars), self._period)[-1]
            side, reason = Side.HOLD, "warmup"
            if v is not None:
                if v <= self._max_vol:
                    side, reason = Side.BUY, f"vol_within_target:{v:.4f}"
                else:
                    side, reason = Side.SELL, f"vol_exceeds_cap:{v:.4f}"
            out.append(
                Signal(sym, bars[-1].market, side, as_of_utc, as_of_utc, self._meta.version, reason)
            )
        return tuple(out)


class MultiTimeframeTrendStrategy:
    """Combines daily SMA with trailing-anchored weekly-resampled trend filter."""

    def __init__(self, daily_ma: int = 5, weekly_step: int = 5, weekly_ma: int = 4) -> None:
        if daily_ma <= 0 or weekly_step <= 0 or weekly_ma <= 0:
            raise ValueError("Require daily_ma, weekly_step, weekly_ma > 0")
        self._daily_ma = daily_ma
        self._weekly_step = weekly_step
        self._weekly_ma = weekly_ma
        self._meta = StrategyMetadata(
            strategy_id="multi_timeframe_trend",
            version="2.0.0",
            name="Multi-Timeframe Trend (Daily + Weekly)",
            warmup_bars=weekly_step * weekly_ma,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"daily_ma": daily_ma, "weekly_step": weekly_step, "weekly_ma": weekly_ma},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            c = _closes(bars)
            d_ma = sma(c, self._daily_ma)[-1]
            # Trailing-anchor resampling ensures c[-1] is always the latest weekly observation.
            weekly_c = c[:: -self._weekly_step][::-1]
            w_ma = sma(weekly_c, self._weekly_ma)[-1] if len(weekly_c) >= self._weekly_ma else None
            side, reason = Side.HOLD, "warmup"
            if d_ma is not None and w_ma is not None:
                if c[-1] > d_ma and c[-1] > w_ma:
                    side, reason = Side.BUY, "daily_and_weekly_uptrend_aligned"
                elif c[-1] < w_ma:
                    side, reason = Side.SELL, "weekly_trend_broken"
            out.append(
                Signal(sym, bars[-1].market, side, as_of_utc, as_of_utc, self._meta.version, reason)
            )
        return tuple(out)


class MarketRegimeStrategy:
    """Classifies regime into BULL_LOW_VOL, RANGE, or BEAR_HIGH_VOL before emitting signals."""

    def __init__(self, ma_period: int = 20, vol_period: int = 20) -> None:
        self._ma = ma_period
        self._vol = vol_period
        self._meta = StrategyMetadata(
            strategy_id="market_regime_filter",
            version="0.5.0",
            name="Market Regime Classifier",
            warmup_bars=max(ma_period, vol_period) + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"ma_period": ma_period, "vol_period": vol_period},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            c = _closes(bars)
            m = sma(c, self._ma)[-1]
            v = rolling_volatility(c, self._vol)[-1]
            side, reason = Side.HOLD, "warmup"
            if m is not None and v is not None:
                if c[-1] > m and v < Decimal("0.30"):
                    side, reason = Side.BUY, "regime:BULL_LOW_VOL"
                elif c[-1] < m or v >= Decimal("0.40"):
                    side, reason = Side.SELL, "regime:BEAR_OR_HIGH_VOL"
                else:
                    side, reason = Side.HOLD, "regime:NEUTRAL_RANGE"
            out.append(
                Signal(sym, bars[-1].market, side, as_of_utc, as_of_utc, self._meta.version, reason)
            )
        return tuple(out)


class PairsTradingResearchStrategy:
    """Statistical arbitrage / pairs trading z-score research strategy (2 symbols)."""

    def __init__(self, window: int = 15, entry_z: float = 1.5) -> None:
        self._window = window
        self._entry_z = entry_z
        self._meta = StrategyMetadata(
            strategy_id="pairs_trading_zscore",
            version="0.5.0",
            name="Pairs Trading Z-Score Research",
            warmup_bars=window + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"window": window, "entry_z": entry_z},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        syms = sorted(visible_bars_by_symbol)
        if len(syms) < 2:
            return tuple(
                Signal(
                    s,
                    visible_bars_by_symbol[s][-1].market,
                    Side.HOLD,
                    as_of_utc,
                    as_of_utc,
                    self._meta.version,
                    "requires_pair",
                )
                for s in syms
                if visible_bars_by_symbol[s]
            )
        s1, s2 = syms[0], syms[1]
        b1, b2 = visible_bars_by_symbol[s1], visible_bars_by_symbol[s2]
        _assert_pit(b1, as_of_utc)
        _assert_pit(b2, as_of_utc)
        if not b1 or not b2:
            return tuple(
                Signal(
                    sym,
                    bars[-1].market,
                    Side.HOLD,
                    as_of_utc,
                    as_of_utc,
                    self._meta.version,
                    "warmup",
                )
                for sym, bars in ((s1, b1), (s2, b2))
                if bars
            )
        right = {
            bar.market_date: (bar.close_adj if bar.close_adj is not None else bar.close_raw)
            for bar in b2
        }
        aligned = [
            (bar.close_adj if bar.close_adj is not None else bar.close_raw, right[bar.market_date])
            for bar in b1
            if bar.market_date in right
        ]
        n = len(aligned)
        if n < self._window:
            return (
                Signal(
                    s1, b1[-1].market, Side.HOLD, as_of_utc, as_of_utc, self._meta.version, "warmup"
                ),
                Signal(
                    s2, b2[-1].market, Side.HOLD, as_of_utc, as_of_utc, self._meta.version, "warmup"
                ),
            )
        ratios = [left / right_price for left, right_price in aligned[-self._window :]]
        mean = sum(ratios, Decimal("0")) / Decimal(len(ratios))
        var = sum(((x - mean) ** 2 for x in ratios), Decimal("0")) / Decimal(
            max(1, len(ratios) - 1)
        )
        std = math.sqrt(float(var))
        z = float(ratios[-1] - mean) / std if std > 1e-12 else 0.0
        if z < -self._entry_z:
            return (
                Signal(
                    s1,
                    b1[-1].market,
                    Side.BUY,
                    as_of_utc,
                    as_of_utc,
                    self._meta.version,
                    f"pair_z:{z:.2f}",
                ),
                Signal(
                    s2,
                    b2[-1].market,
                    Side.SELL,
                    as_of_utc,
                    as_of_utc,
                    self._meta.version,
                    f"pair_z:{z:.2f}",
                ),
            )
        if z > self._entry_z:
            return (
                Signal(
                    s1,
                    b1[-1].market,
                    Side.SELL,
                    as_of_utc,
                    as_of_utc,
                    self._meta.version,
                    f"pair_z:{z:.2f}",
                ),
                Signal(
                    s2,
                    b2[-1].market,
                    Side.BUY,
                    as_of_utc,
                    as_of_utc,
                    self._meta.version,
                    f"pair_z:{z:.2f}",
                ),
            )
        return (
            Signal(
                s1,
                b1[-1].market,
                Side.HOLD,
                as_of_utc,
                as_of_utc,
                self._meta.version,
                f"pair_neutral:{z:.2f}",
            ),
            Signal(
                s2,
                b2[-1].market,
                Side.HOLD,
                as_of_utc,
                as_of_utc,
                self._meta.version,
                f"pair_neutral:{z:.2f}",
            ),
        )


def _solve_ridge_4x4(
    x_rows: list[tuple[float, float, float, float]],
    y_vals: list[float],
    ridge_lambda: float,
) -> tuple[float, float, float, float] | None:
    """Solve (X^T X + diag(0, lam, lam, lam)) w = X^T y via partial-pivoting elimination."""
    n = len(x_rows)
    if n == 0 or n != len(y_vals):
        return None
    dim = 4
    a = [[0.0] * dim for _ in range(dim)]
    b = [0.0] * dim
    for row, y in zip(x_rows, y_vals, strict=True):
        for i in range(dim):
            b[i] += row[i] * y
            for j in range(dim):
                a[i][j] += row[i] * row[j]
    for i in range(1, dim):
        a[i][i] += ridge_lambda

    aug = [a[i][:] + [b[i]] for i in range(dim)]
    for col in range(dim):
        piv = max(range(col, dim), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-12:
            return None
        aug[col], aug[piv] = aug[piv], aug[col]
        div = aug[col][col]
        for j in range(col, dim + 1):
            aug[col][j] /= div
        for r in range(dim):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                for j in range(col, dim + 1):
                    aug[r][j] -= factor * aug[col][j]
    return (aug[0][4], aug[1][4], aug[2][4], aug[3][4])


class LinearAlphaModelStrategy:
    """Walk-forward Ridge linear predictor on strictly causal momentum, mean-reversion, and vol."""

    def __init__(
        self,
        mom_period: int = 5,
        rev_period: int = 10,
        train_window: int = 15,
        ridge_lambda: Decimal = Decimal("1.0"),
        entry_threshold: Decimal = Decimal("0.001"),
    ) -> None:
        if mom_period <= 1 or rev_period <= 1 or train_window < 5:
            raise ValueError("Require mom_period > 1, rev_period > 1, train_window >= 5")
        if ridge_lambda < Decimal("0") or entry_threshold < Decimal("0"):
            raise ValueError("Require ridge_lambda >= 0 and entry_threshold >= 0")
        self._mom_period = mom_period
        self._rev_period = rev_period
        self._train_window = train_window
        self._ridge_lambda = float(ridge_lambda)
        self._entry_threshold = float(entry_threshold)
        feat_warm = max(mom_period, rev_period)
        self._meta = StrategyMetadata(
            strategy_id="linear_alpha_model",
            version="2.0.0",
            name="Walk-Forward Linear Alpha Model (Ridge)",
            warmup_bars=feat_warm + train_window + 2,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={
                "mom_period": mom_period,
                "rev_period": rev_period,
                "train_window": train_window,
                "ridge_lambda": str(ridge_lambda),
                "entry_threshold": str(entry_threshold),
            },
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def _features_at(self, closes_f: list[float], idx: int) -> tuple[float, float, float, float]:
        c_u = closes_f[idx]
        c_prev = closes_f[idx - self._mom_period]
        mom = (c_u / c_prev - 1.0) if c_prev > 0.0 else 0.0
        rev_win = closes_f[idx - self._rev_period + 1 : idx + 1]
        sma_u = sum(rev_win) / len(rev_win)
        rev = ((c_u - sma_u) / sma_u) if sma_u > 0.0 else 0.0
        rets = [
            (closes_f[k] / closes_f[k - 1] - 1.0)
            for k in range(idx - self._rev_period + 1, idx + 1)
            if closes_f[k - 1] > 0.0
        ]
        if len(rets) >= 2:
            m_ret = sum(rets) / len(rets)
            vol = math.sqrt(sum((r - m_ret) ** 2 for r in rets) / (len(rets) - 1))
        else:
            vol = 0.0
        return (1.0, mom, rev, vol)

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        feat_warm = max(self._mom_period, self._rev_period)
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            closes_f = [float(x) for x in _closes(bars)]
            t = len(closes_f) - 1
            side, reason = Side.HOLD, "warmup"
            if t >= feat_warm + self._train_window:
                x_rows: list[tuple[float, float, float, float]] = []
                y_vals: list[float] = []
                # Strictly causal training window: u in [t - train_window .. t - 1], so u+1 <= t.
                for u in range(t - self._train_window, t):
                    if closes_f[u] <= 0.0:
                        continue
                    x_rows.append(self._features_at(closes_f, u))
                    y_vals.append(closes_f[u + 1] / closes_f[u] - 1.0)
                weights = _solve_ridge_4x4(x_rows, y_vals, self._ridge_lambda)
                if weights is not None:
                    x_t = self._features_at(closes_f, t)
                    pred = sum(w * x for w, x in zip(weights, x_t, strict=True))
                    if pred > self._entry_threshold:
                        side = Side.BUY
                        reason = f"ridge_alpha_buy:{pred:.5f}"
                    elif pred < -self._entry_threshold:
                        side = Side.SELL
                        reason = f"ridge_alpha_sell:{pred:.5f}"
                    else:
                        reason = f"ridge_alpha_neutral:{pred:.5f}"
            out.append(
                Signal(sym, bars[-1].market, side, as_of_utc, as_of_utc, self._meta.version, reason)
            )
        return tuple(out)


class MultifactorFundamentalPlaceholderStrategy:
    """Fundamental multi-factor interface. Status=PENDING until licensed PIT fundamentals exist."""

    def __init__(self) -> None:
        self._meta = StrategyMetadata(
            strategy_id="multifactor_fundamental",
            version="0.5.0-pending-data",
            name="Multi-Factor Fundamental (PIT Data PENDING)",
            warmup_bars=1,
            required_fields=("pit_pe", "pit_roe", "pit_filing_date"),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.DRAFT,
            params={"data_status": "PENDING_LICENSED_PIT_FUNDAMENTALS"},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        return tuple(
            Signal(
                sym,
                bars[-1].market,
                Side.HOLD,
                as_of_utc,
                as_of_utc,
                self._meta.version,
                "PENDING: licensed PIT fundamental data unavailable",
            )
            for sym, bars in sorted(visible_bars_by_symbol.items())
            if bars
        )
