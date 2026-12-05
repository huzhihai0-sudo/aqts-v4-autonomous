"""Strategy plugin contract, lifecycle metadata, and registry (strictly read-only)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Market, Signal


class StrategyLifecycle(StrEnum):
    DRAFT = "DRAFT"
    RESEARCH_BENCHMARK = "RESEARCH_BENCHMARK"
    CANDIDATE = "CANDIDATE"
    DEPRECATED = "DEPRECATED"


@dataclass(frozen=True)
class StrategyMetadata:
    strategy_id: str
    version: str
    name: str
    warmup_bars: int
    required_fields: tuple[str, ...]
    markets: tuple[Market, ...]
    intervals: tuple[BarInterval, ...]
    lifecycle: StrategyLifecycle
    params: dict[str, object]


@runtime_checkable
class StrategyPlugin(Protocol):
    """Pure signal plugin. Cannot mutate accounts, cash, or positions."""

    @property
    def metadata(self) -> StrategyMetadata: ...

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]: ...


class StrategyRegistry:
    """Central registry for reproducible strategy lookup by unique strategy_id."""

    def __init__(self) -> None:
        self._plugins: dict[str, type[StrategyPlugin]] = {}

    def register(self, strategy_id: str, cls: type[StrategyPlugin]) -> None:
        if strategy_id in self._plugins:
            raise ValueError(f"Duplicate strategy_id registration: {strategy_id!r}")
        self._plugins[strategy_id] = cls

    def list_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._plugins))

    def get_class(self, strategy_id: str) -> type[StrategyPlugin]:
        if strategy_id not in self._plugins:
            raise KeyError(f"Unknown strategy_id: {strategy_id!r}")
        return self._plugins[strategy_id]
