"""Unit tests for STEP 06 core domain contracts and protocols."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from aqts_backtest.state_machine import DecimalStateMachineBacktestEngine
from aqts_core import (
    BacktestEngine,
    CorporateAction,
    CorporateActionType,
    Currency,
    DataLineage,
    DataProvider,
    Instrument,
    Market,
    MarketBar,
    MarketCalendar,
    PortfolioState,
    RiskAction,
    RiskDecision,
    Side,
    Signal,
    Strategy,
    TradeRecord,
)
from aqts_data.fixture_provider import JsonFixtureDataProvider
from aqts_strategy.deterministic_signal import ScheduleSignalStrategy


def test_instrument_and_calendar() -> None:
    inst = Instrument(symbol="0700.HK", market=Market.HK, currency=Currency.HKD, lot_size=100)
    assert inst.lot_size == 100
    cal = MarketCalendar(
        market=Market.HK,
        exchange_tz="Asia/Hong_Kong",
        trading_dates=(date(2026, 1, 2), date(2026, 1, 5)),
    )
    assert cal.is_trading_day(date(2026, 1, 2))
    assert cal.next_trading_day(date(2026, 1, 2)) == date(2026, 1, 5)


def test_corporate_action_and_risk_decision() -> None:
    inst = Instrument(symbol="AAPL.US", market=Market.US, currency=Currency.USD)
    lineage = DataLineage(source="FIXTURE", data_version="v1", snapshot_sha256="abc123")
    ca = CorporateAction(
        instrument=inst,
        action_type=CorporateActionType.DIVIDEND,
        ex_date=date(2026, 2, 10),
        available_at=datetime(2026, 2, 1, 21, 0, tzinfo=UTC),
        ratio_or_amount=Decimal("0.25"),
        lineage=lineage,
    )
    assert ca.ratio_or_amount == Decimal("0.25")
    rd = RiskDecision(
        action=RiskAction.APPROVE,
        decided_at=datetime(2026, 2, 1, 21, 0, tzinfo=UTC),
        policy_version="v0.1",
        reason="ok",
    )
    assert rd.action == RiskAction.APPROVE


def test_protocol_conformance() -> None:
    assert isinstance(DecimalStateMachineBacktestEngine(), BacktestEngine)
    assert isinstance(ScheduleSignalStrategy({}), Strategy)
    assert isinstance(JsonFixtureDataProvider("tests/fixtures/poc_6bars_us.json"), DataProvider)


def test_trade_record_rejects_same_bar_fill() -> None:
    ts = datetime(2026, 1, 5, 21, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="strictly after"):
        TradeRecord(
            trade_id="T1",
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.BUY,
            signal_time=ts,
            fill_time=ts,
            quantity=10,
            fill_price_raw=Decimal("100.00"),
            commission=Decimal("1.00"),
            slippage_cost=Decimal("0.05"),
            cash_after=Decimal("8999.00"),
        )


def test_signal_and_portfolio_state() -> None:
    t0 = datetime(2026, 1, 5, 21, 0, tzinfo=UTC)
    sig = Signal(
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        decision_time=t0,
        effective_after=t0,
        strategy_version="v1",
    )
    assert sig.side == Side.BUY
    ps = PortfolioState(
        as_of=t0,
        base_currency=Currency.USD,
        cash=Decimal("5000.00"),
        positions={"AAPL.US": 50},
        market_value=Decimal("5000.00"),
        nav=Decimal("10000.00"),
    )
    assert ps.accounting_identity_error() == Decimal("0.00")


def test_market_bar_rejects_inverted_high_low() -> None:
    inst = Instrument(symbol="AAPL.US", market=Market.US, currency=Currency.USD)
    lineage = DataLineage(source="FIXTURE", data_version="v1", snapshot_sha256="abc123")
    with pytest.raises(ValueError, match="cannot exceed high"):
        MarketBar(
            instrument=inst,
            timestamp=datetime(2026, 1, 2, 14, 30, tzinfo=UTC),
            available_at=datetime(2026, 1, 2, 21, 0, tzinfo=UTC),
            open=Decimal("100.00"),
            high=Decimal("99.00"),
            low=Decimal("101.00"),
            close=Decimal("100.00"),
            volume=100,
            lineage=lineage,
        )
