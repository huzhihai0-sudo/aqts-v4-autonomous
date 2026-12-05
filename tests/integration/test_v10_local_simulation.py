"""Integration tests for V1.0 risk engine, local OMS, local paper account, and adapters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aqts_broker.contracts import (
    BrokerAuthorizationError,
    LocalPaperBrokerAdapter,
    LongbridgeReadonlyContract,
    MockBrokerAdapter,
)
from aqts_core.types import Currency, Market, Side
from aqts_trading.local_oms import LocalOrderState, LocalSimulationAccount


def test_local_oms_risk_gates_idempotency_and_reconciliation() -> None:
    acc = LocalSimulationAccount(initial_usd=Decimal("100000.00"))
    broker = LocalPaperBrokerAdapter(account=acc)
    now = datetime.now(UTC)

    # 1. Valid local paper BUY (within 25% single order cap)
    o1 = broker.submit_local_paper_order(
        "CID-001", "SYN_AAPL.US", Market.US, Currency.USD, Side.BUY, 100, Decimal("200.00"), now
    )
    assert o1.state == LocalOrderState.FILLED
    assert o1.filled_qty == 100

    # 2. Duplicate client_order_id blocked by SQLite PK
    with pytest.raises(ValueError, match="Duplicate client_order_id"):
        broker.submit_local_paper_order(
            "CID-001", "SYN_AAPL.US", Market.US, Currency.USD, Side.BUY, 10, Decimal("200.00"), now
        )

    # 3. Single order > 25% NAV rejected by independent risk engine
    o_big = broker.submit_local_paper_order(
        "CID-002", "SYN_AAPL.US", Market.US, Currency.USD, Side.BUY, 200, Decimal("200.00"), now
    )
    assert o_big.state == LocalOrderState.RISK_REJECTED
    assert o_big.reason == "SINGLE_ORDER_LIMIT"

    # 4. Stale quote rejected
    o_stale = broker.submit_local_paper_order(
        "CID-003",
        "SYN_AAPL.US",
        Market.US,
        Currency.USD,
        Side.BUY,
        10,
        Decimal("200.00"),
        now - timedelta(minutes=15),
    )
    assert o_stale.state == LocalOrderState.RISK_REJECTED
    assert o_stale.reason == "STALE_MARKET_DATA"

    # 5. Partial fill supported
    o_part = acc.submit_local_order(
        "CID-004",
        "SYN_AAPL.US",
        Market.US,
        Currency.USD,
        Side.SELL,
        40,
        Decimal("205.00"),
        Decimal("205.00"),
        now,
        fill_ratio=Decimal("0.5"),
    )
    assert o_part.state == LocalOrderState.PARTIALLY_FILLED
    assert o_part.filled_qty == 20

    # 6. Reconciliation & KillSwitch manual recovery
    rec = acc.reconcile({"SYN_AAPL.US": Decimal("205.00")})
    assert rec["reconciled"] is True
    assert rec["accounting_error"] == "0.00"

    acc.risk_engine.trigger_kill_switch("OPERATOR_TEST")
    o_ks = broker.submit_local_paper_order(
        "CID-005", "SYN_AAPL.US", Market.US, Currency.USD, Side.SELL, 10, Decimal("205.00"), now
    )
    assert o_ks.state == LocalOrderState.RISK_REJECTED
    with pytest.raises(PermissionError):
        acc.risk_engine.reset_kill_switch_manual("WRONG_TOKEN")
    acc.risk_engine.reset_kill_switch_manual("CONFIRM_MANUAL_RESUME")
    assert acc.risk_engine.kill_switch_active is False

    # 7. Unknown order freezes account; fail-closed Longbridge contract blocks live access
    acc.mark_unknown_and_freeze("CID-004")
    assert acc.frozen is True
    assert MockBrokerAdapter().verify_environment()["live_allowed"] is False
    with pytest.raises(BrokerAuthorizationError):
        LongbridgeReadonlyContract().assert_not_live()
