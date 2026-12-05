"""Unit and API tests for BROKER_PAPER automated trading engine and Kill-Switch."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app
from aqts_broker.contracts import (
    BrokerAuthorizationError,
    MockLongbridgePaperTransport,
)
from aqts_broker.paper_autotrader import DEFAULT_PAPER_HOLDING_EQUITIES, PaperAutoTrader
from aqts_broker.paper_sidecar_transport import HttpLongbridgePaperTransport


def _make_trader(
    tmp_path: Path,
    *,
    transport: MockLongbridgePaperTransport | None = None,
    quotes: list[dict[str, Any]] | None = None,
    signal_side: str = "BUY",
    holdings: list[dict[str, Any]] | None = None,
) -> tuple[PaperAutoTrader, MockLongbridgePaperTransport]:
    tx = transport or MockLongbridgePaperTransport()
    now_iso = datetime.now(UTC).isoformat()
    q_list = (
        quotes
        if quotes is not None
        else [
            {
                "symbol": "NVDA.US",
                "last_price": "140.00",
                "market_session_state": "OPEN",
                "received_at_utc": now_iso,
            },
            {
                "symbol": "700.HK",
                "last_price": "340.00",
                "market_session_state": "CLOSED",
                "received_at_utc": now_iso,
            },
        ]
    )
    acct_payload: dict[str, Any] = {
        "equity_symbols": ["NVDA.US", "700.HK", "TSLA.US"],
        "excluded_option_symbols": ["TSLA270115C400000.US"],
        "holdings": holdings
        if holdings is not None
        else [
            {"symbol": "NVDA.US", "available_quantity": 200, "is_option": False},
            {"symbol": "700.HK", "available_quantity": 100, "is_option": False},
        ],
    }

    trader = PaperAutoTrader(
        db_path=tmp_path / "modes" / "broker_paper" / "paper_auto.db",
        transport=tx,
        fetch_quotes=lambda _syms: q_list,
        evaluate_signal=lambda _sym, _strat, _px: {"signal": signal_side, "reason": "test_sig"},
        resolve_lot_size=lambda sym: 100 if sym.endswith(".HK") else 1,
        fetch_account=lambda: acct_payload,
    )
    return trader, tx


def test_default_posture_is_paused_and_standard_tier(tmp_path: Path) -> None:
    trader, _ = _make_trader(tmp_path)
    st = trader.get_status()
    cfg = st["config"]
    assert cfg["armed"] is False
    assert cfg["kill_switch_active"] is True
    assert cfg["live_trading_forbidden"] is True
    assert cfg["max_order_notional"] == "20000"
    assert cfg["max_cumulative_notional"] == "100000"
    assert cfg["max_open_orders"] == 10
    assert cfg["max_daily_loss_pct"] == "0.03"
    assert cfg["interval_seconds"] == 300
    assert cfg["allowed_symbols"] == list(DEFAULT_PAPER_HOLDING_EQUITIES)

    # Running non-dry-run while disarmed must submit 0 orders
    run = trader.run_cycle(dry_run=False)
    assert run["status"] == "BLOCKED_PAUSED_OR_KILL_SWITCH"
    assert run["submitted_count"] == 0


def test_arm_requires_explicit_confirm_and_verified_paper_token(tmp_path: Path) -> None:
    trader, _ = _make_trader(tmp_path)
    with pytest.raises(BrokerAuthorizationError):
        trader.arm(confirm_paper_only=False)

    # Live token must be rejected fail-closed
    live_tx = MockLongbridgePaperTransport(simulate_live_token_error=True)
    trader_live, _ = _make_trader(tmp_path / "live_case", transport=live_tx)
    with pytest.raises(BrokerAuthorizationError):
        trader_live.arm(confirm_paper_only=True)


def test_rth_gate_and_limit_order_execution_and_kill_switch(tmp_path: Path) -> None:
    trader, tx = _make_trader(tmp_path, signal_side="BUY")
    trader.arm(confirm_paper_only=True)

    # Sync holdings filters out options
    synced = trader.sync_holdings_symbols()
    assert "TSLA270115C400000.US" not in synced["synced_symbols"]
    assert "NVDA.US" in synced["synced_symbols"]

    run = trader.run_cycle(dry_run=False)
    assert run["status"] == "COMPLETED"
    # NVDA.US is OPEN -> submitted; 700.HK is CLOSED -> SKIPPED_OUTSIDE_RTH
    assert run["submitted_count"] == 1
    assert tx.submitted_calls == 1
    actions = {d["symbol"]: d["action"] for d in run["decisions"]}
    assert actions["NVDA.US"] == "SUBMITTED"
    assert actions["700.HK"] == "SKIPPED_OUTSIDE_RTH"

    # Trigger Kill-Switch halts trading and persists across reload
    ks = trader.trigger_kill_switch(reason="TEST_HALT", cancel_open_orders=True)
    assert ks["kill_switch_active"] is True
    assert ks["armed"] is False

    reloaded, _ = _make_trader(tmp_path)
    assert reloaded.get_status()["config"]["armed"] is False
    assert reloaded.get_status()["config"]["kill_switch_active"] is True


def test_sell_without_position_is_blocked_no_shorting(tmp_path: Path) -> None:
    trader, tx = _make_trader(tmp_path, signal_side="SELL", holdings=[])
    trader.arm(confirm_paper_only=True)
    run = trader.run_cycle(dry_run=False)
    assert run["submitted_count"] == 0
    assert tx.submitted_calls == 0
    actions = {d["symbol"]: d["action"] for d in run["decisions"]}
    assert actions["NVDA.US"] == "SKIPPED_NO_POSITION_NO_SHORT"


def test_http_transport_rejects_non_localhost_urls() -> None:
    with pytest.raises(BrokerAuthorizationError):
        HttpLongbridgePaperTransport(base_url="https://api.longbridge.com")
    with pytest.raises(BrokerAuthorizationError):
        HttpLongbridgePaperTransport(base_url="http://192.168.1.50:8013")
    tx = HttpLongbridgePaperTransport(base_url="http://127.0.0.1:8013")
    assert tx.base_url == "http://127.0.0.1:8013"


def test_paper_auto_api_routes_and_config_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AQTS_ENABLE_LEGACY_PAPER_AUTO", "1")
    app = create_app(state_dir=tmp_path / "state")
    client = TestClient(app)

    r_st = client.get("/api/paper-auto/status")
    assert r_st.status_code == 200
    body = r_st.json()
    assert body["live_trading_forbidden"] is True
    assert body["config"]["armed"] is False

    r_cfg = client.post(
        "/api/paper-auto/config",
        json={
            "strategy_id": "ema_crossover",
            "interval_seconds": 300,
            "allowed_symbols": ["NVDA.US", "700.HK", "TSLA270115C400000.US"],
            "max_order_notional": "15000",
        },
    )
    assert r_cfg.status_code == 200
    cfg = r_cfg.json()["config"]
    assert cfg["strategy_id"] == "ema_crossover"
    assert cfg["allowed_symbols"] == ["NVDA.US", "700.HK"]
    assert Decimal(cfg["max_order_notional"]) == Decimal("15000")

    # Dry-run tick works cleanly even when disarmed
    r_tick = client.post("/api/paper-auto/tick", json={"dry_run": True})
    assert r_tick.status_code == 200
    assert r_tick.json()["run"]["dry_run"] is True
