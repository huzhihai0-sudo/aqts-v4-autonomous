"""Core domain contracts, Decimal financial types, and read-only protocols."""

from aqts_core.protocols import BacktestEngine, DataProvider, Strategy
from aqts_core.types import (
    BacktestResult,
    CorporateAction,
    CorporateActionType,
    Currency,
    DataLineage,
    Instrument,
    Market,
    MarketBar,
    MarketCalendar,
    PortfolioState,
    RiskAction,
    RiskDecision,
    Side,
    Signal,
    TradeRecord,
)

__all__ = [
    "BacktestEngine",
    "BacktestResult",
    "CorporateAction",
    "CorporateActionType",
    "Currency",
    "DataLineage",
    "DataProvider",
    "Instrument",
    "Market",
    "MarketBar",
    "MarketCalendar",
    "PortfolioState",
    "RiskAction",
    "RiskDecision",
    "Side",
    "Signal",
    "Strategy",
    "TradeRecord",
]
