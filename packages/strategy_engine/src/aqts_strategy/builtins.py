"""Six benchmark strategies for V0.1 engineering verification and comparative research."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Market, Side, Signal, require_tz_aware
from aqts_strategy.indicators import bollinger_bands, donchian_channel, ema, macd, roc, rsi, sma
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata, StrategyRegistry


def _assert_pit(bars: tuple[NormalizedBar, ...], as_of_utc: datetime) -> None:
    require_tz_aware(as_of_utc, "as_of_utc")
    for b in bars:
        if b.available_at_utc > as_of_utc:
            raise ValueError(f"Look-ahead violation: {b.symbol} {b.available_at_utc} > {as_of_utc}")


def _closes(bars: tuple[NormalizedBar, ...]) -> tuple[Decimal, ...]:
    return tuple(b.close_adj if b.close_adj is not None else b.close_raw for b in bars)


class BuyAndHoldStrategy:
    def __init__(self) -> None:
        self._meta = StrategyMetadata(
            strategy_id="buy_and_hold",
            version="1.0.0",
            name="Buy and Hold",
            warmup_bars=1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            # Always emit BUY so skipped/halted day-1 sessions retry until position is held.
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=Side.BUY,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason="buy_and_hold_target_long",
                )
            )
        return tuple(out)


class SmaCrossoverStrategy:
    def __init__(self, fast: int = 5, slow: int = 15) -> None:
        if fast <= 0 or slow <= fast:
            raise ValueError("Require 0 < fast < slow")
        self._fast = fast
        self._slow = slow
        self._meta = StrategyMetadata(
            strategy_id="sma_crossover",
            version="1.0.0",
            name="SMA Crossover",
            warmup_bars=slow + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"fast": fast, "slow": slow},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            closes = _closes(bars)
            f_vals = sma(closes, self._fast)
            s_vals = sma(closes, self._slow)
            side = Side.HOLD
            reason = "warmup_or_no_cross"
            if len(bars) >= self._slow + 1:
                f_prev, f_cur = f_vals[-2], f_vals[-1]
                s_prev, s_cur = s_vals[-2], s_vals[-1]
                if (
                    f_prev is not None
                    and f_cur is not None
                    and s_prev is not None
                    and s_cur is not None
                ):
                    if f_prev <= s_prev and f_cur > s_cur:
                        side = Side.BUY
                        reason = f"sma_{self._fast}_crossed_above_sma_{self._slow}"
                    elif f_prev >= s_prev and f_cur < s_cur:
                        side = Side.SELL
                        reason = f"sma_{self._fast}_crossed_below_sma_{self._slow}"
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


class MaMacdStrategy:
    def __init__(
        self, fast_ma: int = 10, slow_ma: int = 30, macd_fast: int = 12, macd_slow: int = 26
    ) -> None:
        if fast_ma <= 0 or slow_ma <= fast_ma or macd_fast <= 0 or macd_slow <= macd_fast:
            raise ValueError("Require 0 < fast_ma < slow_ma and 0 < macd_fast < macd_slow")
        self._fast_ma = fast_ma
        self._slow_ma = slow_ma
        self._macd_fast = macd_fast
        self._macd_slow = macd_slow
        self._meta = StrategyMetadata(
            strategy_id="ma_macd",
            version="1.0.0",
            name="MA + MACD",
            warmup_bars=max(slow_ma, macd_slow + 9),
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"fast_ma": fast_ma, "slow_ma": slow_ma},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            closes = _closes(bars)
            fma = sma(closes, self._fast_ma)[-1]
            sma_val = sma(closes, self._slow_ma)[-1]
            m_pt = macd(closes, self._macd_fast, self._macd_slow, 9)[-1]
            side = Side.HOLD
            reason = "no_ma_macd_confirmation"
            if fma is not None and sma_val is not None and m_pt is not None:
                if fma > sma_val and m_pt.histogram > Decimal("0"):
                    side = Side.BUY
                    reason = "ma_bullish_and_macd_positive"
                elif fma < sma_val or m_pt.histogram < Decimal("0"):
                    side = Side.SELL
                    reason = "ma_bearish_or_macd_negative"
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


class RsiMeanReversionStrategy:
    def __init__(
        self,
        period: int = 14,
        oversold: Decimal = Decimal("30"),
        overbought: Decimal = Decimal("70"),
    ) -> None:
        if period <= 0 or not (Decimal("0") < oversold < overbought < Decimal("100")):
            raise ValueError("Require period > 0 and 0 < oversold < overbought < 100")
        self._period = period
        self._oversold = oversold
        self._overbought = overbought
        self._meta = StrategyMetadata(
            strategy_id="rsi_mean_reversion",
            version="1.0.0",
            name="RSI Mean Reversion",
            warmup_bars=period + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"period": period, "oversold": str(oversold), "overbought": str(overbought)},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            r_val = rsi(_closes(bars), self._period)[-1]
            side = Side.HOLD
            reason = "rsi_neutral_or_warmup"
            if r_val is not None:
                if r_val <= self._oversold:
                    side = Side.BUY
                    reason = f"rsi_oversold:{r_val}"
                elif r_val >= self._overbought:
                    side = Side.SELL
                    reason = f"rsi_overbought:{r_val}"
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


class DonchianBreakoutStrategy:
    def __init__(self, entry_period: int = 20, exit_period: int = 10) -> None:
        if entry_period <= 0 or exit_period <= 0:
            raise ValueError("Require entry_period > 0 and exit_period > 0")
        self._entry = entry_period
        self._exit = exit_period
        self._meta = StrategyMetadata(
            strategy_id="donchian_breakout",
            version="1.0.0",
            name="Donchian Breakout",
            warmup_bars=max(entry_period, exit_period) + 1,
            required_fields=("high_raw", "low_raw", "close_raw"),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"entry_period": entry_period, "exit_period": exit_period},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            side = Side.HOLD
            reason = "inside_channel_or_warmup"
            if len(bars) >= self._entry + 1:
                if any(b.adj_factor != Decimal("1") or b.close_adj is not None for b in bars):
                    entry_win = bars[-1 - self._entry : -1]
                    exit_win = bars[-1 - self._exit : -1]
                    prev_high = max(b.high_raw * b.adj_factor for b in entry_win)
                    exit_low = min(b.low_raw * b.adj_factor for b in exit_win)
                else:
                    prev_ch = donchian_channel(bars[:-1], self._entry)[-1]
                    exit_ch = donchian_channel(bars[:-1], self._exit)[-1]
                    prev_high = prev_ch.high if prev_ch is not None else Decimal("0")
                    exit_low = exit_ch.low if exit_ch is not None else Decimal("0")
                cur_c = bars[-1].close_adj if bars[-1].close_adj is not None else bars[-1].close_raw
                if cur_c > prev_high and prev_high > Decimal("0"):
                    side = Side.BUY
                    reason = "breakout_above_donchian_high"
                elif cur_c < exit_low and exit_low > Decimal("0"):
                    side = Side.SELL
                    reason = "breakdown_below_donchian_exit_low"
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


class MomentumRotationStrategy:
    """Cross-sectional momentum rotation: buys top-1 positive ROC symbol, sells others."""

    def __init__(self, lookback: int = 10) -> None:
        if lookback <= 0:
            raise ValueError("Require lookback > 0")
        self._lookback = lookback
        self._meta = StrategyMetadata(
            strategy_id="momentum_rotation",
            version="1.0.0",
            name="Momentum Rotation",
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
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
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

        winner: str | None = None
        if scores:
            best_sym = max(scores, key=lambda s: scores[s])
            if scores[best_sym] > Decimal("0"):
                winner = best_sym

        out: list[Signal] = []
        for sym in sorted(markets):
            if sym not in scores:
                side, reason = Side.HOLD, "warmup"
            elif sym == winner:
                side, reason = Side.BUY, f"top_positive_roc:{scores[sym]}"
            else:
                side, reason = Side.SELL, f"not_top_momentum:{scores[sym]}"
            out.append(
                Signal(
                    symbol=sym,
                    market=markets[sym],
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


class EmaCrossoverStrategy:
    """Exponential moving average crossover strategy."""

    def __init__(self, fast: int = 8, slow: int = 21) -> None:
        if fast <= 0 or slow <= fast:
            raise ValueError("Require 0 < fast < slow")
        self._fast = fast
        self._slow = slow
        self._meta = StrategyMetadata(
            strategy_id="ema_crossover",
            version="2.0.0",
            name="EMA Crossover",
            warmup_bars=slow + 1,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"fast": fast, "slow": slow},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            closes = _closes(bars)
            f_vals = ema(closes, self._fast)
            s_vals = ema(closes, self._slow)
            side = Side.HOLD
            reason = "warmup_or_no_cross"
            if len(bars) >= self._slow + 1:
                f_prev, f_cur = f_vals[-2], f_vals[-1]
                s_prev, s_cur = s_vals[-2], s_vals[-1]
                if (
                    f_prev is not None
                    and f_cur is not None
                    and s_prev is not None
                    and s_cur is not None
                ):
                    if f_prev <= s_prev and f_cur > s_cur:
                        side = Side.BUY
                        reason = f"ema_{self._fast}_crossed_above_ema_{self._slow}"
                    elif f_prev >= s_prev and f_cur < s_cur:
                        side = Side.SELL
                        reason = f"ema_{self._fast}_crossed_below_ema_{self._slow}"
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


class BollingerReversionStrategy:
    """Bollinger Bands mean-reversion strategy."""

    def __init__(self, period: int = 20, num_std: Decimal = Decimal("2")) -> None:
        if period <= 1 or num_std <= Decimal("0"):
            raise ValueError("Require period > 1 and num_std > 0")
        self._period = period
        self._num_std = num_std
        self._meta = StrategyMetadata(
            strategy_id="bollinger_reversion",
            version="2.0.0",
            name="Bollinger Bands Mean Reversion",
            warmup_bars=period,
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.RESEARCH_BENCHMARK,
            params={"period": period, "num_std": str(num_std)},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            closes = _closes(bars)
            band = bollinger_bands(closes, self._period, self._num_std)[-1]
            side = Side.HOLD
            reason = "inside_bollinger_bands_or_warmup"
            if band is not None:
                cur = closes[-1]
                if cur <= band.lower:
                    side = Side.BUY
                    reason = f"bollinger_lower_touch:{cur}<={band.lower}"
                elif cur >= band.upper:
                    side = Side.SELL
                    reason = f"bollinger_upper_touch:{cur}>={band.upper}"
            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)


def build_default_registry() -> StrategyRegistry:
    reg = StrategyRegistry()
    reg.register("buy_and_hold", BuyAndHoldStrategy)
    reg.register("sma_crossover", SmaCrossoverStrategy)
    reg.register("ema_crossover", EmaCrossoverStrategy)
    reg.register("ma_macd", MaMacdStrategy)
    reg.register("rsi_mean_reversion", RsiMeanReversionStrategy)
    reg.register("donchian_breakout", DonchianBreakoutStrategy)
    reg.register("bollinger_reversion", BollingerReversionStrategy)
    reg.register("momentum_rotation", MomentumRotationStrategy)
    from aqts_strategy.advanced_strategies import (
        EtfRotationStrategy,
        LinearAlphaModelStrategy,
        MarketRegimeStrategy,
        MultifactorFundamentalPlaceholderStrategy,
        MultiTimeframeTrendStrategy,
        PairsTradingResearchStrategy,
        RiskAdjustedMomentumStrategy,
        VolatilityTargetingStrategy,
    )

    reg.register("etf_rotation", EtfRotationStrategy)
    reg.register("risk_adjusted_momentum", RiskAdjustedMomentumStrategy)
    reg.register("volatility_targeting", VolatilityTargetingStrategy)
    reg.register("multi_timeframe_trend", MultiTimeframeTrendStrategy)
    reg.register("market_regime_filter", MarketRegimeStrategy)
    reg.register("pairs_trading_zscore", PairsTradingResearchStrategy)
    reg.register("linear_alpha_model", LinearAlphaModelStrategy)
    reg.register("multifactor_fundamental", MultifactorFundamentalPlaceholderStrategy)
    return reg
