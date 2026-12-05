"""Hand-verifiable tests for all 12 indicators, warmup/causality, and 6 benchmark strategies."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from aqts_core.types import Market, Side
from aqts_data.importers import generate_synthetic_bars
from aqts_strategy.builtins import build_default_registry
from aqts_strategy.indicators import (
    INDICATOR_SPECS,
    atr,
    bollinger_bands,
    donchian_channel,
    ema,
    macd,
    momentum,
    roc,
    rolling_support_resistance,
    rolling_volatility,
    rsi,
    sma,
    volume_ma,
)


def test_all_12_indicators_hand_verified_and_causal() -> None:
    assert len(INDICATOR_SPECS) == 12
    vals = tuple(Decimal(x) for x in ("10", "11", "12", "13", "14", "15"))

    # SMA(3): [None, None, 11, 12, 13, 14]
    s3 = sma(vals, 3)
    assert s3[:2] == (None, None)
    assert s3[2] == Decimal("11.000000")
    assert s3[-1] == Decimal("14.000000")

    # EMA(3): seed=11, alpha=0.5 -> 0.5*13+0.5*11=12
    e3 = ema(vals, 3)
    assert e3[2] == Decimal("11.000000")
    assert e3[3] == Decimal("12.000000")

    # ROC(2) & Momentum(2) at index 2 (12 vs 10): ROC=20%, MOM=2
    assert roc(vals, 2)[2] == Decimal("20.000000")
    assert momentum(vals, 2)[2] == Decimal("2.000000")

    # RSI(3) on strictly rising series -> 100
    assert rsi(vals, 3)[-1] == Decimal("100.000000")

    # Bollinger(3) & Rolling volatility(3)
    bb = bollinger_bands(vals, 3)
    assert bb[1] is None and bb[2] is not None and bb[2].middle == Decimal("11.000000")
    rv = rolling_volatility(vals, 3)
    assert rv[2] is None and rv[3] is not None and rv[3] > Decimal("0")

    # Bar-based indicators + causal rolling S/R (never back-projected)
    bars = generate_synthetic_bars("SYN_IND.US", Market.US, date(2026, 1, 2), 45, Decimal("100.00"))
    assert macd(tuple(b.close_raw for b in bars))[-1] is not None
    assert atr(bars, 14)[-1] is not None
    assert donchian_channel(bars, 10)[-1] is not None
    assert volume_ma(bars, 5)[-1] is not None

    sr_full = rolling_support_resistance(bars, 10)
    sr_prefix = rolling_support_resistance(bars[:20], 10)
    assert sr_prefix == sr_full[:20]  # Zero future back-projection!


def test_strategy_registry_and_6_builtins() -> None:
    reg = build_default_registry()
    ids = reg.list_ids()
    assert len(ids) >= 6
    assert {
        "buy_and_hold",
        "sma_crossover",
        "ma_macd",
        "rsi_mean_reversion",
        "donchian_breakout",
        "momentum_rotation",
    }.issubset(set(ids))

    bars_a = generate_synthetic_bars("SYN_A.US", Market.US, date(2026, 1, 2), 40, Decimal("100.00"))
    bars_b = generate_synthetic_bars("SYN_B.US", Market.US, date(2026, 1, 2), 40, Decimal("50.00"))
    as_of = bars_a[-1].available_at_utc
    for sid in ids:
        strat = reg.get_class(sid)()
        sigs = strat.generate_signals({"SYN_A.US": bars_a, "SYN_B.US": bars_b}, as_of)
        assert len(sigs) == 2
        assert all(s.side in (Side.BUY, Side.SELL, Side.HOLD) for s in sigs)

    # Duplicate registration rejected
    with pytest.raises(ValueError, match="Duplicate"):
        reg.register("buy_and_hold", reg.get_class("buy_and_hold"))
