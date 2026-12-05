"""Unit tests for US/HK versioned cost model and multi-currency USD/HKD portfolio ledger."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_core.types import Currency, Market, Side, Signal
from aqts_portfolio.multi_currency_ledger import (
    FxRateQuote,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
    detect_signal_conflicts,
)


def test_cost_model_zero_base_stress_and_hk_stamp_ceiling() -> None:
    zero = VersionedCostModel(CostMode.ZERO).calculate(
        Market.HK, Side.BUY, Decimal("50.00"), 100, date(2026, 3, 2)
    )
    assert zero.total_all_in_cost == Decimal("0.00")

    base_hk = VersionedCostModel(CostMode.BASE).calculate(
        Market.HK, Side.BUY, Decimal("10.10"), 100, date(2026, 3, 2)
    )
    # 0.1% of ~1011 HKD = ~1.011 HKD -> ceiling integer = 2.00 HKD
    assert base_hk.stamp_duty == Decimal("2.00")

    # ETF stamp exempt
    etf_hk = VersionedCostModel(CostMode.BASE).calculate(
        Market.HK, Side.BUY, Decimal("10.10"), 100, date(2026, 3, 2), stamp_exempt=True
    )
    assert etf_hk.stamp_duty == Decimal("0.00")

    stress_us = VersionedCostModel(CostMode.STRESS_2X).calculate(
        Market.US, Side.SELL, Decimal("100.00"), 100, date(2026, 3, 2)
    )
    base_us = VersionedCostModel(CostMode.BASE).calculate(
        Market.US, Side.SELL, Decimal("100.00"), 100, date(2026, 3, 2)
    )
    assert stress_us.total_all_in_cost > base_us.total_all_in_cost


def test_multi_currency_ledger_pit_fx_dividends_and_guards() -> None:
    ledger = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
    ledger.deposit(Currency.USD, Decimal("10000.00"))
    ledger.deposit(Currency.HKD, Decimal("78000.00"))

    fx = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128205"),
                datetime(2026, 3, 2, 10, 0, tzinfo=UTC),
                "FRED:DEXHKUS",
            ),
        )
    )
    # Missing FX rate before quote available_at must raise LookupError (never default 1:1)
    with pytest.raises(LookupError, match="1:1 conversion is prohibited"):
        fx.get_rate(Currency.HKD, Currency.USD, datetime(2026, 3, 1, 0, 0, tzinfo=UTC))

    # Buy US & HK positions
    ledger.apply_fill(
        "US1.US", Market.US, Currency.USD, Side.BUY, 50, Decimal("100.00"), Decimal("1.00")
    )
    ledger.apply_fill(
        "HK1.HK", Market.HK, Currency.HKD, Side.BUY, 100, Decimal("100.00"), Decimal("25.00")
    )

    # Negative cash prohibited
    with pytest.raises(ValueError, match="Insufficient USD cash"):
        ledger.apply_fill(
            "US1.US", Market.US, Currency.USD, Side.BUY, 100, Decimal("100.00"), Decimal("1.00")
        )

    # Ex-date receivable -> pay-date cash settlement
    ledger.record_dividend_ex_date("US1.US", Decimal("1.00"), date(2026, 3, 3), date(2026, 3, 10))
    snap_ex = ledger.snapshot(
        datetime(2026, 3, 3, 21, 0, tzinfo=UTC),
        date(2026, 3, 3),
        {"US1.US": Decimal("102.00"), "HK1.HK": Decimal("100.00")},
        fx,
    )
    assert snap_ex.receivables_base == Decimal("50.00")
    assert snap_ex.accounting_error == Decimal("0.00")

    ledger.settle_dividends_on(date(2026, 3, 10))
    assert ledger.receivables == []
    assert ledger.cash[Currency.USD] == Decimal("5049.00")

    # Signal conflict detection
    ts = datetime(2026, 3, 3, 21, 0, tzinfo=UTC)
    conflicts = detect_signal_conflicts(
        (
            Signal("US1.US", Market.US, Side.BUY, ts, ts, "s1"),
            Signal("US1.US", Market.US, Side.SELL, ts, ts, "s2"),
        )
    )
    assert len(conflicts) == 1


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
def test_hkscc_ordinary_exchange_trade_schedule(side: Side) -> None:
    model = VersionedCostModel()
    for day, qty, expected in (
        (date(2025, 6, 27), 100, "2.00"),
        (date(2025, 6, 27), 1000000, "100.00"),
        (date(2025, 6, 30), 100, "0.42"),
    ):
        result = model.calculate(Market.HK, side, Decimal("100"), qty, day)
        assert result.settlement_fee == Decimal(expected)
        assert "ASSUMPTION" in result.rule_version
        assert result.total_explicit_fees == sum(
            (
                result.commission,
                result.fixed_fee,
                result.exchange_fee,
                result.regulatory_fee,
                result.stamp_duty,
                result.fx_conversion_fee,
                result.settlement_fee,
            )
        )
