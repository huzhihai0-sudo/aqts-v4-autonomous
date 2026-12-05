"""Hand-verifiable tests for corporate actions, PIT safety, and double-count guard."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from aqts_core.types import Market
from aqts_data.corporate_actions import (
    ActionKind,
    CorporateActionEvent,
    CorporateActionProcessor,
    SymbolChangeMapping,
)
from aqts_data.importers import generate_synthetic_bars


def test_split_and_dividend_pit_adjustment_and_no_future_leak() -> None:
    bars = generate_synthetic_bars(
        symbol="SYN_SPLIT.US",
        market=Market.US,
        start_date=date(2026, 3, 2),
        num_days=5,
        base_price=Decimal("200.00"),
    )
    proc = CorporateActionProcessor()
    split_event = CorporateActionEvent(
        instrument_uid=bars[0].instrument_uid,
        symbol="SYN_SPLIT.US",
        kind=ActionKind.SPLIT,
        ex_date=bars[3].market_date,
        available_at_utc=datetime(2026, 3, 4, 21, 0, tzinfo=UTC),
        value=Decimal("2"),  # 2-for-1 split
    )

    # Before ex_date (as_of = 2026-03-03), future split must NOT affect historical bars
    pre_adj = proc.apply_pit_research_adjustment(
        bars, (split_event,), as_of_utc=datetime(2026, 3, 3, 21, 0, tzinfo=UTC)
    )
    assert all(b.adj_factor == Decimal("1.000000") for b in pre_adj)

    # After ex_date, bars strictly before ex_date get adj_factor = 0.5; raw price stays untouched
    post_adj = proc.apply_pit_research_adjustment(
        bars, (split_event,), as_of_utc=datetime(2026, 3, 10, 21, 0, tzinfo=UTC)
    )
    assert post_adj[0].adj_factor == Decimal("0.500000")
    assert post_adj[0].close_raw == bars[0].close_raw
    assert post_adj[3].adj_factor == Decimal("1.000000")


def test_cash_dividend_credit_and_double_counting_blocked() -> None:
    proc = CorporateActionProcessor()
    div = CorporateActionEvent(
        instrument_uid="SYN:US:SYN_DIV.US",
        symbol="SYN_DIV.US",
        kind=ActionKind.CASH_DIVIDEND,
        ex_date=date(2026, 3, 5),
        available_at_utc=datetime(2026, 3, 1, 21, 0, tzinfo=UTC),
        value=Decimal("0.50"),
    )
    impact = proc.compute_position_impact(shares_held=200, action=div)
    assert impact.shares_after == 200
    assert impact.cash_dividend_credited == Decimal("100.00")

    with pytest.raises(ValueError, match="double-counting prohibited"):
        proc.compute_position_impact(
            shares_held=200, action=div, already_using_total_return_adj_price=True
        )


def test_symbol_change_mapping() -> None:
    proc = CorporateActionProcessor()
    m = SymbolChangeMapping(
        instrument_uid="US:1001",
        old_symbol="OLD.US",
        new_symbol="NEW.US",
        effective_date=date(2026, 6, 1),
    )
    assert proc.resolve_symbol("OLD.US", date(2026, 5, 31), (m,)) == "OLD.US"
    assert proc.resolve_symbol("OLD.US", date(2026, 6, 1), (m,)) == "NEW.US"
