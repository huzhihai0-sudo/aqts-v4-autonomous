"""Unit tests for V2 deterministic matching, Schema V3 double-entry OMS, & 3-mode isolation."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aqts_api.routes_oms_modes import (
    compute_true_sim_valuation,
    create_oms_modes_router,
)
from aqts_broker.contracts import (
    BrokerAuthorizationError,
    MockLongbridgePaperTransport,
    PaperAccountProof,
    PaperOrderRequest,
    PaperRunAuthorization,
)
from aqts_core.mode_manager import ModeIsolatedRuntimeManager
from aqts_core.runtime_mode import ModeIsolationError, RuntimeMode
from aqts_core.types import Currency, Market, RiskAction, Side
from aqts_portfolio.multi_currency_ledger import FxRateQuote, PitFxRateTable
from aqts_trading.local_oms import LocalOrderState, LocalSimulationAccount
from aqts_trading.matching_engine import (
    DeterministicMatchingEngine,
    OrderType,
    QuoteTick,
)


def _fx_table() -> PitFxRateTable:
    ts = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    return PitFxRateTable(
        (
            FxRateQuote(Currency.HKD, Currency.USD, Decimal("0.128205"), ts, "TEST_FX"),
            FxRateQuote(Currency.USD, Currency.HKD, Decimal("7.800000"), ts, "TEST_FX"),
        )
    )


def test_matching_engine_market_limit_hk_lot_rounding_and_itemized_fees() -> None:
    eng = DeterministicMatchingEngine()
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)

    # BUY uses ask; SELL uses bid; fallback to last_price
    us_quote = QuoteTick(
        symbol="AAPL.US",
        market=Market.US,
        currency=Currency.USD,
        bid=Decimal("199.50"),
        ask=Decimal("200.00"),
        last_price=Decimal("199.80"),
        available_volume=35,
        quote_ts_utc=now,
        price_source="TEST_L1",
    )
    buy_res = eng.match_order(
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        order_type=OrderType.MARKET,
        remaining_qty=50,
        limit_or_ref_price=Decimal("200.00"),
        quote=us_quote,
        trade_date=now.date(),
    )
    assert buy_res.matched is True
    assert buy_res.fill_qty == 35
    assert buy_res.remaining_qty == 15
    assert buy_res.raw_fill_price == Decimal("200.0000")
    assert buy_res.commission >= Decimal("1.00")
    assert buy_res.slippage > Decimal("0.00")
    assert buy_res.total_explicit_fee == (
        buy_res.commission
        + buy_res.fixed_fee
        + buy_res.exchange_fee
        + buy_res.settlement_fee
        + buy_res.regulatory_fee
        + buy_res.stamp_duty
        + buy_res.fx_conversion_fee
    )

    # LIMIT order not crossed returns matched=False
    no_cross = eng.match_order(
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        order_type=OrderType.LIMIT,
        remaining_qty=10,
        limit_or_ref_price=Decimal("199.00"),
        quote=us_quote,
        trade_date=now.date(),
    )
    assert no_cross.matched is False
    assert no_cross.reason == "LIMIT_NOT_CROSSED"

    # HK partial fill rounds down to 100-share lot (BUG-SIM-02) & charges itemized HK fees
    hk_quote = QuoteTick(
        symbol="0700.HK",
        market=Market.HK,
        currency=Currency.HKD,
        bid=Decimal("340.00"),
        ask=Decimal("341.00"),
        last_price=Decimal("340.50"),
        available_volume=250,
        quote_ts_utc=now,
        price_source="HK_L2",
    )
    hk_res = eng.match_order(
        symbol="0700.HK",
        market=Market.HK,
        side=Side.BUY,
        order_type=OrderType.LIMIT,
        remaining_qty=300,
        limit_or_ref_price=Decimal("342.00"),
        quote=hk_quote,
        trade_date=now.date(),
    )
    assert hk_res.matched is True
    assert hk_res.fill_qty == 200  # 250 rounded down to HK 100-share lot
    assert hk_res.remaining_qty == 100
    assert hk_res.fixed_fee == Decimal("15.00")
    assert hk_res.stamp_duty > Decimal("0.00")
    assert hk_res.exchange_fee > Decimal("0.00")
    assert hk_res.settlement_fee > Decimal("0.00")
    assert hk_res.regulatory_fee > Decimal("0.00")


def test_v1_v2_to_v3_upgrade_preserves_state_and_passes_invariants(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v2.sqlite"
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at_utc TEXT NOT NULL
            );
            CREATE TABLE account_state (
                account_id TEXT PRIMARY KEY,
                usd_cash TEXT NOT NULL,
                hkd_cash TEXT NOT NULL,
                frozen INTEGER NOT NULL,
                kill_switch_active INTEGER NOT NULL,
                kill_switch_reason TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL,
                peak_nav_base TEXT,
                day_start_nav_base TEXT,
                day_start_date TEXT
            );
            CREATE TABLE positions (
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                currency TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                avg_cost TEXT NOT NULL,
                realized_pnl TEXT NOT NULL,
                PRIMARY KEY (account_id, symbol)
            );
            CREATE TABLE position_cost_basis (
                account_id TEXT NOT NULL, symbol TEXT NOT NULL, amount TEXT NOT NULL,
                PRIMARY KEY (account_id, symbol)
            );
            CREATE TABLE order_intents (
                client_order_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                currency TEXT NOT NULL,
                side TEXT NOT NULL,
                requested_qty INTEGER NOT NULL,
                filled_qty INTEGER NOT NULL,
                price TEXT NOT NULL,
                state TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            CREATE TABLE event_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                event_type TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            """
        )
        conn.execute("INSERT INTO schema_migrations VALUES (1, ?)", (now.isoformat(),))
        conn.execute("INSERT INTO schema_migrations VALUES (2, ?)", (now.isoformat(),))
        conn.execute(
            "INSERT INTO account_state VALUES (?, ?, ?, 0, 0, '', ?, ?, ?, ?)",
            (
                "LOCAL_SIM_001",
                "80000.00",
                "100000.00",
                now.isoformat(),
                "112820.50",
                "112820.50",
                now.date().isoformat(),
            ),
        )
        conn.execute(
            "INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("LOCAL_SIM_001", "AAPL.US", "US", "USD", 100, "200.0000", "0.00"),
        )
        conn.execute(
            "INSERT INTO position_cost_basis VALUES (?, ?, ?)",
            ("LOCAL_SIM_001", "AAPL.US", "20000.00"),
        )
        conn.execute(
            "INSERT INTO order_intents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "V2-ORD-1",
                "LOCAL_SIM_001",
                "AAPL.US",
                "US",
                "USD",
                "BUY",
                100,
                100,
                "200.00",
                "FILLED",
                "manual_sim",
                now.isoformat(),
                "local_sim_matched",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    acc = LocalSimulationAccount(db_path=db_file, initial_fx_table=_fx_table())
    try:
        assert acc.ledger.cash[Currency.USD] == Decimal("80000.00")
        assert acc.ledger.cash[Currency.HKD] == Decimal("100000.00")
        assert acc.ledger.positions["AAPL.US"].quantity == 100
        assert acc.get_order("V2-ORD-1") is not None
        invariants = acc.verify_double_entry_invariants()
        assert invariants["balanced"] is True
        assert invariants["ledger_available_cash"] == {
            "USD": "80000.00",
            "HKD": "100000.00",
        }
    finally:
        acc.close()


def test_oms_limit_freeze_partial_fill_cancel_fx_mtm_and_restart_persistence(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "oms_v3.db"
    fx = _fx_table()
    now = datetime.now(UTC)

    acc = LocalSimulationAccount(
        initial_usd=Decimal("100000.00"),
        initial_hkd=Decimal("200000.00"),
        db_path=db_file,
        initial_fx_table=fx,
    )
    try:
        # BUG-OPS-01: dual-currency watermarks seeded cleanly when initial_fx_table supplied
        assert acc.peak_nav_base == Decimal("125641.00")
        assert acc.day_start_nav_base == Decimal("125641.00")

        # BUG-SIM-04: SELL with 0 shares must be RISK_REJECTED, never crash with ValueError
        sell_zero = acc.submit_local_order(
            client_order_id="SELL-EMPTY-01",
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.SELL,
            quantity=10,
            price=Decimal("200.00"),
            reference_price=Decimal("200.00"),
            quote_ts_utc=now,
            fx_table=fx,
        )
        assert sell_zero.state == LocalOrderState.RISK_REJECTED
        assert sell_zero.reason == "INSUFFICIENT_POSITION"

        # 1. Resting BUY LIMIT order freezes cash and lowers available_cash
        lim_buy = acc.submit_local_order(
            client_order_id="LIM-BUY-01",
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.BUY,
            quantity=50,
            price=Decimal("190.00"),
            reference_price=Decimal("200.00"),
            quote_ts_utc=now,
            fx_table=fx,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_ask=Decimal("200.00"),
        )
        assert lim_buy.state == LocalOrderState.SUBMITTED_LOCAL
        assert lim_buy.frozen_amount == Decimal("9501.00")
        assert acc.frozen_cash[Currency.USD] == Decimal("9501.00")
        assert acc.available_cash(Currency.USD) == Decimal("90499.00")
        assert acc.verify_double_entry_invariants()["balanced"] is True

        # 2. Partial match against quote (available_volume=20 @ ask 189.00)
        partial_fills = acc.match_resting_orders(
            {
                "AAPL.US": QuoteTick(
                    symbol="AAPL.US",
                    market=Market.US,
                    currency=Currency.USD,
                    bid=Decimal("188.50"),
                    ask=Decimal("189.00"),
                    last_price=Decimal("188.90"),
                    available_volume=20,
                    quote_ts_utc=now,
                    price_source="LIVE_QUOTE",
                )
            },
            fx_table=fx,
        )
        assert len(partial_fills) == 1
        assert partial_fills[0]["fill_qty"] == 20
        assert partial_fills[0]["state"] == LocalOrderState.PARTIALLY_FILLED
        assert acc.ledger.positions["AAPL.US"].quantity == 20

        # 3. Cancel remaining 30 shares -> releases remaining frozen cash
        cancelled = acc.cancel_order("LIM-BUY-01")
        assert cancelled.state == LocalOrderState.CANCELLED
        assert cancelled.remaining_qty == 0
        assert acc.frozen_cash[Currency.USD] == Decimal("0.00")
        assert acc.available_cash(Currency.USD) == acc.ledger.cash[Currency.USD]
        assert acc.verify_double_entry_invariants()["balanced"] is True

        # 4. Resting SELL LIMIT freezes shares and blocks over-selling via second SELL order
        lim_sell = acc.submit_local_order(
            client_order_id="LIM-SELL-01",
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.SELL,
            quantity=15,
            price=Decimal("210.00"),
            reference_price=Decimal("205.00"),
            quote_ts_utc=now,
            fx_table=fx,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_bid=Decimal("205.00"),
        )
        assert lim_sell.state == LocalOrderState.SUBMITTED_LOCAL
        assert acc.frozen_positions["AAPL.US"] == 15
        assert acc.available_position_qty("AAPL.US") == 5

        over_sell = acc.submit_local_order(
            client_order_id="SELL-OVER-01",
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.SELL,
            quantity=10,
            price=Decimal("205.00"),
            reference_price=Decimal("205.00"),
            quote_ts_utc=now,
            fx_table=fx,
        )
        assert over_sell.state == LocalOrderState.RISK_REJECTED
        assert over_sell.reason == "INSUFFICIENT_POSITION"

        # Cancel resting SELL LIMIT -> releases frozen shares
        acc.cancel_order("LIM-SELL-01")
        assert acc.available_position_qty("AAPL.US") == 20

        # 5. SELL 5 shares @ 210.00 -> realizes PnL and itemized fees
        sell_ok = acc.submit_local_order(
            client_order_id="MKT-SELL-01",
            symbol="AAPL.US",
            market=Market.US,
            currency=Currency.USD,
            side=Side.SELL,
            quantity=5,
            price=Decimal("210.00"),
            reference_price=Decimal("210.00"),
            quote_ts_utc=now,
            fx_table=fx,
            use_cost_model=True,
        )
        assert sell_ok.state == LocalOrderState.FILLED
        assert acc.ledger.positions["AAPL.US"].quantity == 15
        assert acc.ledger.positions["AAPL.US"].realized_pnl != Decimal("0.00")

        # 6. USD -> HKD FX conversion & HK BUY with itemized stamp duty
        fx_res = acc.convert_fx(
            Currency.USD,
            Currency.HKD,
            Decimal("10000.00"),
            Decimal("7.800000"),
            fx_source="TEST_FX",
        )
        assert fx_res["amount_out"] == "78000.00"
        assert acc.verify_double_entry_invariants()["balanced"] is True

        hk_buy = acc.submit_local_order(
            client_order_id="HK-BUY-01",
            symbol="0700.HK",
            market=Market.HK,
            currency=Currency.HKD,
            side=Side.BUY,
            quantity=100,
            price=Decimal("350.00"),
            reference_price=Decimal("350.00"),
            quote_ts_utc=now,
            fx_table=fx,
            use_cost_model=True,
        )
        assert hk_buy.state == LocalOrderState.FILLED

        # 7. Real MTM valuation (BUG-SIM-01): price move yields non-zero unrealized PnL
        val = compute_true_sim_valuation(
            acc,
            mark_prices={"AAPL.US": Decimal("220.00"), "0700.HK": Decimal("370.00")},
            fx_table=fx,
            price_basis="LIVE_QUOTE",
        )
        assert Decimal(val["unrealized_pnl"]) > Decimal("0.00")
        assert Decimal(val["realized_pnl"]) != Decimal("0.00")
        assert val["stale_mark"] is False

        snap_rec = acc.record_nav_snapshot(
            {"AAPL.US": Decimal("220.00"), "0700.HK": Decimal("370.00")},
            fx_table=fx,
            price_basis="LIVE_QUOTE",
        )
        assert snap_rec["accounting_error"] == "0.00"
        assert len(acc.get_fills()) == 3
        assert len(acc.get_nav_history()) >= 1
        assert acc.verify_double_entry_invariants()["balanced"] is True
        usd_fees_before = acc.ledger.total_fees_by_currency[Currency.USD]
        hkd_fees_before = acc.ledger.total_fees_by_currency[Currency.HKD]
        assert usd_fees_before > Decimal("0.00")
        assert hkd_fees_before > Decimal("15.00")
    finally:
        acc.close()

    # Restart persistence check (double-entry + fees + fills + nav_history survive)
    restarted = LocalSimulationAccount(db_path=db_file, initial_fx_table=fx)
    try:
        assert restarted.verify_double_entry_invariants()["balanced"] is True
        assert restarted.ledger.total_fees_by_currency[Currency.USD] == usd_fees_before
        assert restarted.ledger.total_fees_by_currency[Currency.HKD] == hkd_fees_before
        assert len(restarted.get_fills()) == 3
        assert len(restarted.get_nav_history()) >= 1
        assert restarted.ledger.positions["AAPL.US"].quantity == 15
        assert restarted.ledger.positions["0700.HK"].quantity == 100
    finally:
        restarted.close()


def test_buy_insufficient_available_cash_rejected_not_crashed(tmp_path: Path) -> None:
    acc = LocalSimulationAccount(
        initial_usd=Decimal("1000.00"),
        db_path=tmp_path / "cash_guard.db",
    )
    try:
        now = datetime.now(UTC)
        # 200 <= 25% of 1000? Wait: 200/1000 = 20% <= 25%, so single order passes,
        # then another resting order or higher price: let's test direct insufficient cash
        # with quantity=2 @ 200 (within 25% = 400? Wait: 600 > 250).
        # Let's lower cash via a small fill first or check evaluate_local_risk directly:
        dec = acc.evaluate_local_risk(
            "AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            2,
            Decimal("600.00"),
            Decimal("600.00"),
            now,
            now,
            "manual_sim",
            estimated_fee=Decimal("1.00"),
        )
        assert dec.action == RiskAction.REJECT
        # Either SINGLE_ORDER_LIMIT or INSUFFICIENT_CASH; test explicit INSUFFICIENT_CASH
        # when NAV is boosted by a held position but cash is low:
        acc.submit_local_order(
            "BUY-POS",
            "AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            1,
            Decimal("200.00"),
            Decimal("200.00"),
            now,
        )
        # Freeze 750 USD via resting BUY LIMIT -> available_cash drops to 49.00 while NAV=999
        acc.submit_local_order(
            "BUY-LOCK-1",
            "MSFT.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            1,
            Decimal("240.00"),
            Decimal("250.00"),
            now,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_ask=Decimal("250.00"),
        )
        acc.submit_local_order(
            "BUY-LOCK-2",
            "NVDA.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            1,
            Decimal("240.00"),
            Decimal("250.00"),
            now,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_ask=Decimal("250.00"),
        )
        acc.submit_local_order(
            "BUY-LOCK-3",
            "GOOG.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            1,
            Decimal("240.00"),
            Decimal("250.00"),
            now,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_ask=Decimal("250.00"),
        )
        # Available cash is now ~76 USD; buying 1 @ 200 passes concentration (20% NAV)
        # and MUST reject cleanly as INSUFFICIENT_CASH instead of crashing!
        over_cash = acc.submit_local_order(
            "BUY-OVER-CASH",
            "TSLA.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            1,
            Decimal("200.00"),
            Decimal("200.00"),
            now,
        )
        assert over_cash.state == LocalOrderState.RISK_REJECTED
        assert over_cash.reason == "INSUFFICIENT_CASH"
    finally:
        acc.close()


def test_mode_isolated_runtime_manager_and_routes(tmp_path: Path) -> None:
    snap_path = tmp_path / "longbridge_paper_snapshot.json"
    snap_path.write_text(
        json.dumps(
            {
                "available": True,
                "mode": "SHADOW_ONLINE_LOCAL_COPY",
                "masked_account_id": "lb_papertrading_****6299",
                "region": "HK",
                "write_calls_made": 0,
                "balances": [{"currency": "HKD", "total_cash": "7577132.52"}],
                "holdings": [{"symbol": "700.HK", "quantity": "1000"}],
                "sync_summary": {"holdings_total": 1},
            }
        ),
        encoding="utf-8",
    )

    for forbidden in ("LIVE", "live", "REAL", "real", "PRODUCTION"):
        with pytest.raises(ModeIsolationError):
            ModeIsolatedRuntimeManager(tmp_path, initial_mode=forbidden)

    fx = _fx_table()
    mgr = ModeIsolatedRuntimeManager(
        tmp_path,
        initial_mode=RuntimeMode.OFFLINE_REPLAY,
        initial_usd=Decimal("100000.00"),
        initial_fx_table=fx,
    )
    try:
        p_off = mgr.paths_for(RuntimeMode.OFFLINE_REPLAY)
        p_shd = mgr.paths_for(RuntimeMode.SHADOW_ONLINE)
        p_pap = mgr.paths_for(RuntimeMode.BROKER_PAPER)
        assert p_off.oms_db_path == tmp_path.resolve() / "modes/offline_replay/offline_oms.db"
        assert p_shd.oms_db_path == tmp_path.resolve() / "modes/shadow_online/shadow_oms.db"
        assert p_pap.oms_db_path == tmp_path.resolve() / "modes/broker_paper/paper_oms.db"
        assert len({p_off.oms_db_path, p_shd.oms_db_path, p_pap.oms_db_path}) == 3

        # Cross-mode replay blocked
        with pytest.raises(ModeIsolationError):
            mgr.assert_no_cross_mode_replay(RuntimeMode.OFFLINE_REPLAY, RuntimeMode.SHADOW_ONLINE)
        with pytest.raises(ModeIsolationError):
            mgr.assert_no_cross_mode_replay(RuntimeMode.OFFLINE_REPLAY, RuntimeMode.BROKER_PAPER)

        # OFFLINE_REPLAY order stays in offline_oms.db only
        now = datetime.now(UTC)
        off_oms = mgr.get_oms(RuntimeMode.OFFLINE_REPLAY)
        off_oms.submit_local_order(
            "OFF-ORD-1",
            "AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            10,
            Decimal("200.00"),
            Decimal("200.00"),
            now,
            fx_table=fx,
        )
        shd_oms = mgr.get_oms(RuntimeMode.SHADOW_ONLINE)
        assert shd_oms.get_order("OFF-ORD-1") is None
        with pytest.raises(ModeIsolationError):
            shd_oms.submit_local_order(
                "REPLAY-BLOCK-1",
                "AAPL.US",
                Market.US,
                Currency.USD,
                Side.BUY,
                10,
                Decimal("200.00"),
                Decimal("200.00"),
                now,
                origin_mode=RuntimeMode.OFFLINE_REPLAY,
            )

        # SHADOW_ONLINE records prediction vs realized price with zero broker orders
        with pytest.raises(ModeIsolationError):
            mgr.record_shadow_prediction(
                symbol="AAPL.US", side=Side.BUY, reference_price=Decimal("200.00")
            )
        mgr.switch_mode(RuntimeMode.SHADOW_ONLINE)
        pred = mgr.record_shadow_prediction(
            symbol="AAPL.US",
            side=Side.BUY,
            reference_price=Decimal("200.00"),
            predicted_return_pct=Decimal("0.02"),
        )
        assert pred["broker_order_submitted"] is False
        settled = mgr.settle_shadow_prediction(str(pred["prediction_id"]), Decimal("204.00"))
        assert settled["direction_correct"] is True
        assert settled["realized_change_pct"] == "0.020000"
        assert settled["broker_order_submitted"] is False

        # BROKER_PAPER read-only mirror & write execution blocked unless approved
        mgr.switch_mode(RuntimeMode.BROKER_PAPER)
        mirror = mgr.load_broker_paper_mirror()
        assert mirror["available"] is True
        assert mirror["mode"] == "BROKER_PAPER"
        assert mirror["read_only"] is True
        assert mirror["write_execution_blocked"] is True
        assert mirror["write_calls_made"] == 0

        req = PaperOrderRequest(
            intent_id="PAP-001",
            symbol="AAPL.US",
            market=Market.US,
            side=Side.BUY,
            order_type="LIMIT",
            quantity=1,
            limit_price=Decimal("200.00"),
            quote_timestamp_utc=now - timedelta(seconds=5),
            data_version="v1",
            origin_mode=RuntimeMode.BROKER_PAPER,
        )
        with pytest.raises(BrokerAuthorizationError, match="bypass protection"):
            mgr.submit_broker_paper_order(req, now_utc=now)

        from aqts_risk.safety_foundation import (
            AccountRiskSnapshot,
            OrderProposal,
            PaperAccountIdentity,
            ProposalAction,
            SafetyGatekeeper,
            SafetyPolicyConfig,
        )

        gk = SafetyGatekeeper(
            tmp_path / "mode_safety.db",
            initial_policy=SafetyPolicyConfig(dry_run=False, allowed_symbols=("AAPL.US",)),
            env_trading_mode="paper",
        )
        prop = OrderProposal(
            symbol="AAPL.US",
            market=Market.US,
            action=ProposalAction.BUY,
            quantity=1,
            order_price=Decimal("200.00"),
            client_order_id="PAP-001",
        )
        eval_res = gk.evaluate_proposal(
            prop,
            AccountRiskSnapshot(account_nav=Decimal("100000"), available_cash=Decimal("50000")),
            PaperAccountIdentity(),
            now_epoch=now.timestamp(),
        )
        test_key = "unit-test-ephemeral-signing-key-only"
        tok = gk.issue_approval_token(prop, eval_res, signing_key=test_key, now_epoch=now.timestamp())

        proof = PaperAccountProof(
            provider="LONGBRIDGE",
            masked_account_id="LB****6299",
            region="HK",
            paper_header_enforced=True,
            server_verified_paper_token=True,
            verified_at_utc=now - timedelta(seconds=30),
            proof_source="broker_paper_account_api",
        )
        auth = PaperRunAuthorization(
            approved=True,
            allowed_symbols=("AAPL.US",),
            valid_from_utc=now - timedelta(minutes=5),
            valid_until_utc=now + timedelta(minutes=10),
            max_order_notional=Decimal("500.00"),
            max_cumulative_notional=Decimal("1000.00"),
            max_quantity=5,
            max_attempts=2,
            max_open_orders=2,
            max_daily_loss_pct=Decimal("0.05"),
            max_drawdown_pct=Decimal("0.10"),
            max_requests_per_minute=10,
        )
        transport = MockLongbridgePaperTransport(account_proof=proof)
        status = mgr.submit_broker_paper_order(
            req,
            authorization=auth,
            transport=transport,
            account_proof=proof,
            now_utc=now,
            gatekeeper=gk,
            approval_token=tok,
            signing_key=test_key,
        )
        assert status.is_paper is True
        assert transport.submitted_calls == 1

        # FastAPI router tests
        mgr.switch_mode(RuntimeMode.OFFLINE_REPLAY)
        marks: dict[str, Decimal] = {"AAPL.US": Decimal("215.00")}
        test_app = FastAPI()
        test_app.include_router(
            create_oms_modes_router(
                mode_manager=mgr,
                get_mark_prices=lambda: marks,
                get_fx_table=lambda: fx,
                include_valuation_route=True,
            )
        )
        client = TestClient(test_app)

        assert client.get("/api/mode").json()["active_mode"] == "OFFLINE_REPLAY"
        assert client.post("/api/mode", json={"mode": "LIVE"}).status_code == 403
        assert client.post("/api/mode", json={"mode": "REAL"}).status_code == 403
        assert client.post("/api/mode", json={"mode": "SHADOW_ONLINE"}).status_code == 200
        assert client.get("/api/mode").json()["active_mode"] == "SHADOW_ONLINE"
        assert client.post("/api/mode", json={"mode": "OFFLINE_REPLAY"}).status_code == 200

        # Place resting BUY LIMIT in OFFLINE_REPLAY OMS, match & check API endpoints
        off_oms.submit_local_order(
            "API-LIM-1",
            "AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            10,
            Decimal("195.00"),
            Decimal("200.00"),
            now,
            fx_table=fx,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_ask=Decimal("200.00"),
        )
        cancel_resp = client.post("/api/sim/orders/API-LIM-1/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "CANCELLED"
        assert cancel_resp.json()["frozen_cash"]["USD"] == "0.00"

        # Another resting BUY LIMIT, matched via POST /api/sim/match-resting
        off_oms.submit_local_order(
            "API-LIM-2",
            "AAPL.US",
            Market.US,
            Currency.USD,
            Side.BUY,
            10,
            Decimal("195.00"),
            Decimal("200.00"),
            now,
            fx_table=fx,
            order_type=OrderType.LIMIT,
            use_cost_model=True,
            quote_ask=Decimal("200.00"),
        )
        match_resp = client.post(
            "/api/sim/match-resting",
            json={"quotes": {"AAPL.US": {"ask": "194.00", "last_price": "210.00"}}},
        )
        assert match_resp.status_code == 200
        assert match_resp.json()["matched_count"] == 1
        assert Decimal(match_resp.json()["valuation"]["unrealized_pnl"]) != Decimal("0.00")

        assert client.get("/api/sim/fills").json()["count"] >= 2
        ledger_resp = client.get("/api/sim/ledger").json()
        assert ledger_resp["invariants"]["balanced"] is True
        assert client.get("/api/sim/nav-history").json()["count"] >= 1

        fx_conv = client.post(
            "/api/sim/convert-fx",
            json={
                "from_currency": "USD",
                "to_currency": "HKD",
                "amount": "500.00",
                "fx_rate": "7.800000",
                "fx_source": "API_FX",
            },
        )
        assert fx_conv.status_code == 200
        assert fx_conv.json()["amount_out"] == "3900.00"
        assert client.get("/api/sim/valuation").status_code == 200
        assert client.get("/api/mode/broker-paper/mirror").json()["read_only"] is True
    finally:
        mgr.close()
