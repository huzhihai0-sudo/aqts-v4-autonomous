"""PIT-strict technical indicator engine (12 indicators, zero look-ahead, Decimal output)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from aqts_core.data_models import NormalizedBar

Q6 = Decimal("0.000001")


def _q(val: Decimal) -> Decimal:
    return val.quantize(Q6, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class IndicatorSpec:
    name: str
    min_periods: int
    formula: str


@dataclass(frozen=True)
class MACDPoint:
    macd: Decimal
    signal: Decimal
    histogram: Decimal


@dataclass(frozen=True)
class BollingerPoint:
    middle: Decimal
    upper: Decimal
    lower: Decimal


@dataclass(frozen=True)
class ChannelPoint:
    high: Decimal
    low: Decimal
    mid: Decimal


INDICATOR_SPECS: dict[str, IndicatorSpec] = {
    "SMA": IndicatorSpec("SMA", 1, "sum(close[t-n+1..t]) / n"),
    "EMA": IndicatorSpec("EMA", 1, "alpha*close[t] + (1-alpha)*EMA[t-1], alpha=2/(n+1)"),
    "MACD": IndicatorSpec("MACD", 34, "EMA(fast)-EMA(slow), Signal=EMA(MACD,sig), Hist=MACD-Sig"),
    "RSI": IndicatorSpec("RSI", 15, "Wilder smoothed RS: 100 - 100/(1 + avg_gain/avg_loss)"),
    "BOLLINGER": IndicatorSpec("BOLLINGER", 20, "SMA(n) +/- k * population_std(close, n)"),
    "ATR": IndicatorSpec("ATR", 14, "Wilder smoothed True Range over n periods"),
    "ROC": IndicatorSpec("ROC", 2, "(close[t] / close[t-n] - 1) * 100"),
    "MOMENTUM": IndicatorSpec("MOMENTUM", 2, "close[t] - close[t-n]"),
    "ROLLING_VOL": IndicatorSpec("ROLLING_VOL", 2, "sample_std(daily_returns, n) * sqrt(252)"),
    "DONCHIAN": IndicatorSpec("DONCHIAN", 20, "max(high[t-n+1..t]), min(low[t-n+1..t])"),
    "VOLUME_MA": IndicatorSpec("VOLUME_MA", 1, "sum(volume[t-n+1..t]) / n"),
    "ROLLING_SR": IndicatorSpec("ROLLING_SR", 2, "rolling support=min(low), resistance=max(high)"),
}


def sma(values: tuple[Decimal, ...], period: int) -> tuple[Decimal | None, ...]:
    """Simple Moving Average. Returns None during warmup (index < period - 1)."""
    if period <= 0:
        raise ValueError("period must be > 0")
    out: list[Decimal | None] = []
    running = Decimal("0")
    for i, v in enumerate(values):
        running += v
        if i >= period:
            running -= values[i - period]
        if i < period - 1:
            out.append(None)
        else:
            out.append(_q(running / Decimal(period)))
    return tuple(out)


def ema(values: tuple[Decimal, ...], period: int) -> tuple[Decimal | None, ...]:
    """Exponential Moving Average seeded with initial SMA(period)."""
    if period <= 0:
        raise ValueError("period must be > 0")
    out: list[Decimal | None] = []
    alpha = Decimal("2") / Decimal(period + 1)
    one_minus = Decimal("1") - alpha
    prev: Decimal | None = None
    for i, v in enumerate(values):
        if i < period - 1:
            out.append(None)
        elif i == period - 1:
            prev = sum(values[:period], Decimal("0")) / Decimal(period)
            out.append(_q(prev))
        else:
            assert prev is not None
            prev = alpha * v + one_minus * prev
            out.append(_q(prev))
    return tuple(out)


def macd(
    values: tuple[Decimal, ...],
    fast: int = 12,
    slow: int = 26,
    signal_period: int = 9,
) -> tuple[MACDPoint | None, ...]:
    """MACD(fast, slow, signal) strictly using past/current values only."""
    if fast <= 0 or slow <= fast or signal_period <= 0:
        raise ValueError("Require 0 < fast < slow and signal_period > 0")
    fast_ema = ema(values, fast)
    slow_ema = ema(values, slow)
    macd_line: list[Decimal | None] = []
    valid_macd: list[Decimal] = []
    valid_indices: list[int] = []
    for i in range(len(values)):
        f_val, s_val = fast_ema[i], slow_ema[i]
        if f_val is None or s_val is None:
            macd_line.append(None)
        else:
            m = _q(f_val - s_val)
            macd_line.append(m)
            valid_macd.append(m)
            valid_indices.append(i)

    sig_on_valid = ema(tuple(valid_macd), signal_period)
    out: list[MACDPoint | None] = [None] * len(values)
    for idx_in_valid, orig_i in enumerate(valid_indices):
        sig = sig_on_valid[idx_in_valid]
        m_val = macd_line[orig_i]
        if sig is not None and m_val is not None:
            out[orig_i] = MACDPoint(macd=m_val, signal=sig, histogram=_q(m_val - sig))
    return tuple(out)


def rsi(values: tuple[Decimal, ...], period: int = 14) -> tuple[Decimal | None, ...]:
    """Wilder Relative Strength Index. Warmup is `period` deltas (index < period)."""
    if period <= 0:
        raise ValueError("period must be > 0")
    if len(values) <= period:
        return tuple(None for _ in values)
    out: list[Decimal | None] = [None] * period
    gains: list[Decimal] = []
    losses: list[Decimal] = []
    for i in range(1, period + 1):
        delta = values[i] - values[i - 1]
        gains.append(delta if delta > 0 else Decimal("0"))
        losses.append(-delta if delta < 0 else Decimal("0"))
    avg_gain = sum(gains, Decimal("0")) / Decimal(period)
    avg_loss = sum(losses, Decimal("0")) / Decimal(period)

    def _calc(ag: Decimal, al: Decimal) -> Decimal:
        if al == Decimal("0"):
            return Decimal("100.000000") if ag > Decimal("0") else Decimal("50.000000")
        rs = ag / al
        return _q(Decimal("100") - (Decimal("100") / (Decimal("1") + rs)))

    out.append(_calc(avg_gain, avg_loss))
    for i in range(period + 1, len(values)):
        delta = values[i] - values[i - 1]
        g = delta if delta > 0 else Decimal("0")
        lo = -delta if delta < 0 else Decimal("0")
        avg_gain = (avg_gain * Decimal(period - 1) + g) / Decimal(period)
        avg_loss = (avg_loss * Decimal(period - 1) + lo) / Decimal(period)
        out.append(_calc(avg_gain, avg_loss))
    return tuple(out)


def bollinger_bands(
    values: tuple[Decimal, ...], period: int = 20, num_std: Decimal = Decimal("2")
) -> tuple[BollingerPoint | None, ...]:
    """Bollinger Bands using rolling population standard deviation."""
    if period <= 1:
        raise ValueError("period must be > 1")
    means = sma(values, period)
    out: list[BollingerPoint | None] = []
    for i in range(len(values)):
        mid = means[i]
        if mid is None:
            out.append(None)
            continue
        window = values[i - period + 1 : i + 1]
        var = sum((x - mid) ** 2 for x in window) / Decimal(period)
        std = Decimal(str(math.sqrt(float(var))))
        out.append(
            BollingerPoint(
                middle=mid,
                upper=_q(mid + num_std * std),
                lower=_q(mid - num_std * std),
            )
        )
    return tuple(out)


def atr(bars: tuple[NormalizedBar, ...], period: int = 14) -> tuple[Decimal | None, ...]:
    """Average True Range (Wilder smoothing)."""
    if period <= 0:
        raise ValueError("period must be > 0")
    if not bars:
        return ()
    trs: list[Decimal] = []
    for i, b in enumerate(bars):
        if i == 0:
            tr = b.high_raw - b.low_raw
        else:
            prev_c = bars[i - 1].close_adj if bars[i - 1].close_adj is not None else bars[i - 1].close_raw
            tr = max(b.high_raw - b.low_raw, abs(b.high_raw - prev_c), abs(b.low_raw - prev_c))
        trs.append(tr)
    out: list[Decimal | None] = []
    prev_atr: Decimal | None = None
    for i, tr in enumerate(trs):
        if i < period - 1:
            out.append(None)
        elif i == period - 1:
            prev_atr = sum(trs[:period], Decimal("0")) / Decimal(period)
            out.append(_q(prev_atr))
        else:
            assert prev_atr is not None
            prev_atr = (prev_atr * Decimal(period - 1) + tr) / Decimal(period)
            out.append(_q(prev_atr))
    return tuple(out)


def roc(values: tuple[Decimal, ...], period: int = 10) -> tuple[Decimal | None, ...]:
    """Rate of Change (%) = (close[t] / close[t-period] - 1) * 100."""
    if period <= 0:
        raise ValueError("period must be > 0")
    out: list[Decimal | None] = []
    for i, v in enumerate(values):
        if i < period or values[i - period] == Decimal("0"):
            out.append(None)
        else:
            out.append(_q((v / values[i - period] - Decimal("1")) * Decimal("100")))
    return tuple(out)


def momentum(values: tuple[Decimal, ...], period: int = 10) -> tuple[Decimal | None, ...]:
    """Price Momentum = close[t] - close[t-period]."""
    if period <= 0:
        raise ValueError("period must be > 0")
    out: list[Decimal | None] = []
    for i, v in enumerate(values):
        out.append(None if i < period else _q(v - values[i - period]))
    return tuple(out)


def rolling_volatility(
    values: tuple[Decimal, ...], period: int = 20, annualization: int = 252
) -> tuple[Decimal | None, ...]:
    """Annualized rolling sample standard deviation of simple returns."""
    if period <= 1:
        raise ValueError("period must be > 1")
    rets: list[Decimal | None] = [None]
    for i in range(1, len(values)):
        prev = values[i - 1]
        rets.append(None if prev == Decimal("0") else (values[i] - prev) / prev)
    out: list[Decimal | None] = []
    sqrt_ann = Decimal(str(math.sqrt(annualization)))
    for i in range(len(values)):
        if i < period:
            out.append(None)
            continue
        win = [r for r in rets[i - period + 1 : i + 1] if r is not None]
        if len(win) < period:
            out.append(None)
            continue
        mean = sum(win, Decimal("0")) / Decimal(len(win))
        var = sum((r - mean) ** 2 for r in win) / Decimal(len(win) - 1)
        std = Decimal(str(math.sqrt(float(var))))
        out.append(_q(std * sqrt_ann))
    return tuple(out)


def donchian_channel(
    bars: tuple[NormalizedBar, ...], period: int = 20
) -> tuple[ChannelPoint | None, ...]:
    """Rolling Donchian Channel using only bars[t-period+1 .. t]."""
    if period <= 0:
        raise ValueError("period must be > 0")
    out: list[ChannelPoint | None] = []
    for i in range(len(bars)):
        if i < period - 1:
            out.append(None)
        else:
            win = bars[i - period + 1 : i + 1]
            hi = max(b.high_raw for b in win)
            lo = min(b.low_raw for b in win)
            out.append(ChannelPoint(high=_q(hi), low=_q(lo), mid=_q((hi + lo) / Decimal("2"))))
    return tuple(out)


def volume_ma(bars: tuple[NormalizedBar, ...], period: int = 20) -> tuple[Decimal | None, ...]:
    """Simple moving average of bar volume."""
    vols = tuple(Decimal(b.volume) for b in bars)
    return sma(vols, period)


def rolling_support_resistance(
    bars: tuple[NormalizedBar, ...], period: int = 60
) -> tuple[ChannelPoint | None, ...]:
    """Strictly causal rolling support/resistance (never back-projected from end-of-period)."""
    return donchian_channel(bars, period=period)
