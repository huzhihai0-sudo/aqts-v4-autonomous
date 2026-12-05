"""Exact Decimal accounting identity checks."""

from __future__ import annotations

from decimal import Decimal

from aqts_core.types import PortfolioState


def verify_portfolio_identity(state: PortfolioState) -> Decimal:
    """Verify cash + market_value == nav with zero Decimal tolerance."""
    err = state.accounting_identity_error()
    if err != Decimal("0"):
        raise AssertionError(f"Accounting identity violated: error={err} on {state}")
    return err
