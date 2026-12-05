"""Strict Decimal precision and timezone-awareness enforcement tests."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from aqts_core.types import Currency, DataLineage, Instrument, Market, MarketBar, PortfolioState


def test_naive_timestamp_is_rejected() -> None:
    inst = Instrument(symbol="AAPL.US", market=Market.US, currency=Currency.USD)
    lineage = DataLineage(source="FIXTURE", data_version="v1", snapshot_sha256="abc")
    with pytest.raises(ValueError, match="timezone-aware"):
        MarketBar(
            instrument=inst,
            timestamp=datetime(2026, 1, 2, 14, 30),  # naive
            available_at=datetime(2026, 1, 2, 21, 0, tzinfo=UTC),
            open=Decimal("100.00"),
            high=Decimal("101.00"),
            low=Decimal("99.00"),
            close=Decimal("100.50"),
            volume=100,
            lineage=lineage,
        )


def test_float_financial_amount_is_rejected() -> None:
    float_cash: Any = 10000.0
    with pytest.raises(TypeError, match="must be Decimal"):
        PortfolioState(
            as_of=datetime(2026, 1, 2, 21, 0, tzinfo=UTC),
            base_currency=Currency.USD,
            cash=float_cash,
            market_value=Decimal("0.00"),
            nav=Decimal("10000.00"),
        )
