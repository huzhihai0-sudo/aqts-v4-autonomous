"""Deterministic signal strategy for reproducible engineering verification."""

from __future__ import annotations

from datetime import datetime

from aqts_core.types import MarketBar, Side, Signal, require_tz_aware


class ScheduleSignalStrategy:
    """Emits BUY/SELL/HOLD signals based strictly on the latest visible bar date."""

    def __init__(self, signal_by_date: dict[str, Side], version: str = "poc-schedule-1.0") -> None:
        self._signal_by_date = dict(signal_by_date)
        self.version = version

    def evaluate(self, visible_bars: tuple[MarketBar, ...], as_of: datetime) -> Signal:
        require_tz_aware(as_of, "as_of")
        if not visible_bars:
            raise ValueError("visible_bars must not be empty")
        # Enforce no-future-data invariant at strategy boundary
        for bar in visible_bars:
            if bar.available_at > as_of:
                raise ValueError(
                    f"Look-ahead violation: bar available_at {bar.available_at} > as_of {as_of}"
                )
        latest = visible_bars[-1]
        bar_date_key = latest.timestamp.date().isoformat()
        side = self._signal_by_date.get(bar_date_key, Side.HOLD)
        return Signal(
            symbol=latest.instrument.symbol,
            market=latest.instrument.market,
            side=side,
            decision_time=as_of,
            effective_after=as_of,
            strategy_version=self.version,
            reason=f"scheduled_signal:{side.value}",
        )
