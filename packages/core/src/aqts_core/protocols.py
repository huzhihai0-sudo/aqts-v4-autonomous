"""Abstract interfaces for V0.1 read-only research modules."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from aqts_core.types import BacktestResult, MarketBar, Signal


@runtime_checkable
class DataProvider(Protocol):
    """Read-only historical market data provider."""

    def read_bars(self, symbol: str, as_of: datetime) -> tuple[MarketBar, ...]: ...


@runtime_checkable
class Strategy(Protocol):
    """Pure signal generator consuming only bars visible at or before as_of."""

    version: str

    def evaluate(self, visible_bars: tuple[MarketBar, ...], as_of: datetime) -> Signal: ...


@runtime_checkable
class BacktestEngine(Protocol):
    """Deterministic offline backtest engine contract."""

    def run(
        self,
        bars: tuple[MarketBar, ...],
        strategy: Strategy,
        initial_cash: Decimal,
    ) -> BacktestResult: ...
