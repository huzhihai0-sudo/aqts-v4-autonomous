"""Unit tests for G2 three-mode isolation and G4 Longbridge paper execution gate contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aqts_broker.contracts import (
    BrokerAuthorizationError,
    LongbridgeReadonlyContract,
    MockBrokerAdapter,
    MockLongbridgePaperTransport,
    PaperAccountProof,
    PaperOrderRequest,
    PaperOrderStatus,
    PaperRunAuthorization,
    ShadowReadonlyProbe,
    SinglePaperExecutionGateway,
)
from aqts_core.runtime_mode import (
    ModeIsolationError,
    RuntimeMode,
    assert_isolated_mode_storage,
    assert_no_offline_queue_replay,
    parse_runtime_mode,
)
from aqts_core.types import Market, Side

NOW = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)


def _valid_proof(region: str = "HK") -> PaperAccountProof:
    return PaperAccountProof(
        provider="LONGBRIDGE",
        masked_account_id="LB****8888",
        region=region,
        paper_header_enforced=True,
        server_verified_paper_token=True,
        verified_at_utc=NOW - timedelta(minutes=1),
        proof_source="broker_paper_account_api",
    )


def _valid_auth(**overrides: object) -> PaperRunAuthorization:
    base: dict[str, object] = {
        "approved": True,
        "allowed_symbols": ("AAPL.US", "0700.HK"),
        "allowed_order_types": ("LIMIT",),
        "allowed_sides": ("BUY", "SELL"),
        "allow_margin": False,
        "allow_short": False,
        "allow_derivatives": False,
        "allow_extended_hours": False,
        "valid_from_utc": NOW - timedelta(minutes=10),
        "valid_until_utc": NOW + timedelta(minutes=30),
        "max_order_notional": Decimal("500.00"),
        "max_cumulative_notional": Decimal("1000.00"),
        "max_quantity": 5,
        "max_attempts": 2,
        "max_open_orders": 1,
        "max_daily_loss_pct": Decimal("0.02"),
        "max_drawdown_pct": Decimal("0.05"),
        "max_requests_per_minute": 5,
    }
    base.update(overrides)
    return PaperRunAuthorization(**base)  # type: ignore[arg-type]


def _valid_request(**overrides: object) -> PaperOrderRequest:
    base: dict[str, object] = {
        "intent_id": "INTENT-001",
        "symbol": "AAPL.US",
        "market": Market.US,
        "side": Side.BUY,
        "order_type": "LIMIT",
        "quantity": 1,
        "limit_price": Decimal("200.00"),
        "quote_timestamp_utc": NOW - timedelta(seconds=10),
        "data_version": "paper_q_v1",
        "origin_mode": RuntimeMode.BROKER_PAPER,
        "is_regular_hours": True,
        "is_margin": False,
        "is_short": False,
        "is_derivative": False,
    }
    base.update(overrides)
    return PaperOrderRequest(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# G2 Three-Mode Isolation Tests
# ---------------------------------------------------------------------------


def test_runtime_mode_enum_and_strict_parsing() -> None:
    assert {m.value for m in RuntimeMode} == {
        "OFFLINE_REPLAY",
        "SHADOW_ONLINE",
        "BROKER_PAPER",
    }
    assert parse_runtime_mode("OFFLINE_REPLAY") is RuntimeMode.OFFLINE_REPLAY
    assert parse_runtime_mode("SHADOW_ONLINE") is RuntimeMode.SHADOW_ONLINE
    assert parse_runtime_mode("BROKER_PAPER") is RuntimeMode.BROKER_PAPER

    for forbidden in ("REAL", "real", "LIVE", "live", "PRODUCTION", "UNKNOWN", "", "  "):
        with pytest.raises(ModeIsolationError):
            parse_runtime_mode(forbidden)


def test_assert_isolated_mode_storage_enforces_physical_separation(tmp_path: Path) -> None:
    assert_isolated_mode_storage(
        RuntimeMode.OFFLINE_REPLAY,
        db_path=tmp_path / "offline_replay" / "oms.sqlite",
        config_path=tmp_path / "offline_replay" / "config.yaml",
        cred_store_path=None,
    )
    assert_isolated_mode_storage(
        RuntimeMode.SHADOW_ONLINE,
        db_path=tmp_path / "shadow_online" / "oms.sqlite",
        config_path=tmp_path / "shadow_online" / "config.yaml",
        cred_store_path=tmp_path / "shadow_online" / "creds.json",
    )
    assert_isolated_mode_storage(
        RuntimeMode.BROKER_PAPER,
        db_path=tmp_path / "broker_paper" / "oms.sqlite",
        config_path=tmp_path / "broker_paper" / "config.yaml",
        cred_store_path=tmp_path / "broker_paper" / "creds.json",
    )

    # OFFLINE_REPLAY forbids cred_store_path
    with pytest.raises(ModeIsolationError, match="cred_store_path"):
        assert_isolated_mode_storage(
            RuntimeMode.OFFLINE_REPLAY,
            db_path=tmp_path / "offline_replay" / "oms.sqlite",
            cred_store_path=tmp_path / "offline_replay" / "creds.json",
        )

    # Reject placing OFFLINE_REPLAY DB in paper or live paths, or unscoped shared path
    for bad_db in (
        tmp_path / "paper" / "oms.sqlite",
        tmp_path / "broker_paper" / "oms.sqlite",
        tmp_path / "live" / "oms.sqlite",
        tmp_path / "real" / "oms.sqlite",
        tmp_path / "shared" / "oms.sqlite",
    ):
        with pytest.raises(ModeIsolationError):
            assert_isolated_mode_storage(RuntimeMode.OFFLINE_REPLAY, db_path=bad_db)

    # Reject sharing same DB directory across modes
    with pytest.raises(ModeIsolationError):
        assert_isolated_mode_storage(
            RuntimeMode.BROKER_PAPER,
            db_path=tmp_path / "offline_replay" / "oms.sqlite",
        )

    # Reject cloud-sync paths
    with pytest.raises(ModeIsolationError, match="cloud-sync"):
        assert_isolated_mode_storage(
            RuntimeMode.BROKER_PAPER,
            db_path=Path("/Users/demo/Google Drive/broker_paper/oms.sqlite"),
        )


def test_assert_no_offline_queue_replay() -> None:
    assert_no_offline_queue_replay(RuntimeMode.OFFLINE_REPLAY, RuntimeMode.OFFLINE_REPLAY)
    assert_no_offline_queue_replay(RuntimeMode.BROKER_PAPER, RuntimeMode.BROKER_PAPER)

    for online_mode in (RuntimeMode.SHADOW_ONLINE, RuntimeMode.BROKER_PAPER):
        with pytest.raises(ModeIsolationError):
            assert_no_offline_queue_replay(RuntimeMode.OFFLINE_REPLAY, online_mode)


# ---------------------------------------------------------------------------
# G4 PaperAccountProof & PaperRunAuthorization Fail-Closed Gates
# ---------------------------------------------------------------------------


def test_backward_compatible_contracts_intact() -> None:
    assert MockBrokerAdapter().verify_environment()["live_allowed"] is False
    with pytest.raises(BrokerAuthorizationError):
        LongbridgeReadonlyContract().assert_not_live()


def test_paper_run_authorization_default_disabled() -> None:
    default_auth = PaperRunAuthorization()
    assert default_auth.approved is False
    assert default_auth.max_order_notional == Decimal("0")
    assert default_auth.max_cumulative_notional == Decimal("0")
    assert default_auth.max_quantity == 0
    assert default_auth.max_attempts == 0
    assert default_auth.max_open_orders == 0
    assert default_auth.max_daily_loss_pct == Decimal("0")
    assert default_auth.max_drawdown_pct == Decimal("0")
    assert default_auth.max_requests_per_minute == 0

    with pytest.raises(BrokerAuthorizationError, match="NOT approved"):
        default_auth.validate(NOW)


def test_paper_account_proof_validation_gates() -> None:
    _valid_proof(region="HK").validate()
    _valid_proof(region="SG").validate()

    # Reject LBUS / US (Longbridge US has no paper sandbox)
    for region in ("US", "LBUS", "CN", ""):
        with pytest.raises(BrokerAuthorizationError):
            _valid_proof(region=region).validate()

    # Reject unmasked / empty account IDs
    for bad_acct in ("", "123456789012", "RAW_ACCOUNT_ID"):
        with pytest.raises(BrokerAuthorizationError):
            PaperAccountProof(
                provider="LONGBRIDGE",
                masked_account_id=bad_acct,
                region="HK",
                paper_header_enforced=True,
                server_verified_paper_token=True,
                verified_at_utc=NOW,
                proof_source="broker_paper_account_api",
            ).validate()

    # Reject env-only, nickname-only, ui-label-only
    for weak_source in ("env_only", "nickname_only", "ui_label_only", ""):
        with pytest.raises(BrokerAuthorizationError):
            PaperAccountProof(
                provider="LONGBRIDGE",
                masked_account_id="LB****8888",
                region="HK",
                paper_header_enforced=True,
                server_verified_paper_token=True,
                verified_at_utc=NOW,
                proof_source=weak_source,
            ).validate()

    # Reject missing header or unverified live token
    with pytest.raises(BrokerAuthorizationError):
        PaperAccountProof(
            provider="LONGBRIDGE",
            masked_account_id="LB****8888",
            region="HK",
            paper_header_enforced=False,
            server_verified_paper_token=True,
            verified_at_utc=NOW,
            proof_source="broker_paper_account_api",
        ).validate()

    with pytest.raises(BrokerAuthorizationError):
        PaperAccountProof(
            provider="LONGBRIDGE",
            masked_account_id="LB****8888",
            region="HK",
            paper_header_enforced=True,
            server_verified_paper_token=False,
            verified_at_utc=NOW,
            proof_source="broker_paper_account_api",
        ).validate()


# ---------------------------------------------------------------------------
# SinglePaperExecutionGateway & MockLongbridgePaperTransport Tests
# ---------------------------------------------------------------------------


def test_gateway_rejects_default_disabled_and_transport_error_modes() -> None:
    transport = MockLongbridgePaperTransport(account_proof=_valid_proof("HK"))

    # 1. Default disabled authorization rejected with 0 transport writes
    gw_disabled = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=PaperRunAuthorization(),
        transport=transport,
        account_proof=_valid_proof("HK"),
    )
    with pytest.raises(BrokerAuthorizationError):
        gw_disabled.submit_order(_valid_request(), NOW)
    assert transport.submitted_calls == 0

    # 2. Simulated live token error rejected
    transport_live_err = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"), simulate_live_token_error=True
    )
    gw_live_err = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport_live_err,
        account_proof=_valid_proof("HK"),
    )
    with pytest.raises(BrokerAuthorizationError, match="paper token"):
        gw_live_err.submit_order(_valid_request(), NOW)
    assert transport_live_err.submitted_calls == 0

    # 3. Simulated unknown account rejected
    transport_unk = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"), simulate_unknown_account=True
    )
    gw_unk = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport_unk,
    )
    with pytest.raises(BrokerAuthorizationError):
        gw_unk.submit_order(_valid_request(), NOW)
    assert transport_unk.submitted_calls == 0

    # 4. Simulated mode mismatch (missing x-papertrading: true) rejected
    transport_mm = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"), simulate_mode_mismatch=True
    )
    gw_mm = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport_mm,
    )
    with pytest.raises(BrokerAuthorizationError, match="x-papertrading"):
        gw_mm.submit_order(_valid_request(), NOW)
    assert transport_mm.submitted_calls == 0


def test_gateway_enforces_scope_window_offline_origin_and_risk_caps() -> None:
    transport = MockLongbridgePaperTransport(account_proof=_valid_proof("SG"))
    gw = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport,
        account_proof=_valid_proof("SG"),
    )

    # Offline-origin intent blocked
    with pytest.raises(ModeIsolationError):
        gw.submit_order(_valid_request(origin_mode=RuntimeMode.OFFLINE_REPLAY), NOW)

    # Expired window blocked
    with pytest.raises(BrokerAuthorizationError, match="window"):
        gw.submit_order(_valid_request(), NOW + timedelta(hours=2))

    # Non-LIMIT order blocked
    with pytest.raises(BrokerAuthorizationError, match="Order type"):
        gw.submit_order(_valid_request(order_type="MARKET"), NOW)

    # Extended hours, margin, short, derivative blocked
    for bad_kw in (
        {"is_regular_hours": False},
        {"is_margin": True},
        {"is_short": True},
        {"is_derivative": True},
        {"symbol": "TSLA.US"},
        {"side": Side.HOLD},
        {"quote_timestamp_utc": NOW - timedelta(seconds=61)},
        {"quantity": 6},
        {"limit_price": Decimal("600.00")},
    ):
        with pytest.raises(BrokerAuthorizationError):
            gw.submit_order(_valid_request(**bad_kw), NOW)

    # Daily loss / drawdown caps blocked
    with pytest.raises(BrokerAuthorizationError, match="Daily loss"):
        gw.submit_order(_valid_request(), NOW, current_daily_loss_pct=Decimal("0.02"))
    with pytest.raises(BrokerAuthorizationError, match="Drawdown"):
        gw.submit_order(_valid_request(), NOW, current_drawdown_pct=Decimal("0.05"))

    assert transport.submitted_calls == 0


def test_gateway_idempotency_dedup_and_attempt_notional_caps() -> None:
    transport = MockLongbridgePaperTransport(account_proof=_valid_proof("HK"))
    gw = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(
            max_order_notional=Decimal("400.00"),
            max_cumulative_notional=Decimal("500.00"),
            max_attempts=2,
        ),
        transport=transport,
        account_proof=_valid_proof("HK"),
    )

    req1 = _valid_request(intent_id="DEDUP-1", quantity=1, limit_price=Decimal("200.00"))
    res1 = gw.submit_order(req1, NOW)
    assert res1.status == "FILLED"
    assert transport.submitted_calls == 1
    assert gw.attempts_used == 1
    assert gw.cumulative_notional == Decimal("200.00")

    # Identical retry returns cached order without double-submitting
    res1_retry = gw.submit_order(req1, NOW + timedelta(seconds=1))
    assert res1_retry.broker_order_id == res1.broker_order_id
    assert transport.submitted_calls == 1
    assert gw.attempts_used == 1

    # Conflicting payload on same intent_id fails closed
    with pytest.raises(BrokerAuthorizationError, match="Idempotency conflict"):
        gw.submit_order(
            _valid_request(intent_id="DEDUP-1", quantity=2, limit_price=Decimal("200.00")),
            NOW + timedelta(seconds=2),
        )

    # Second distinct intent exceeding max_cumulative_notional (200 + 350 > 500) blocked
    with pytest.raises(BrokerAuthorizationError, match="cumulative notional"):
        gw.submit_order(
            _valid_request(intent_id="OVER-CAP", quantity=1, limit_price=Decimal("350.00")),
            NOW + timedelta(seconds=3),
        )
    assert transport.submitted_calls == 1

    # Second distinct intent within notional succeeds (attempts_used=2), third hits max_attempts
    res2 = gw.submit_order(
        _valid_request(intent_id="OK-2", quantity=1, limit_price=Decimal("200.00")),
        NOW + timedelta(seconds=4),
    )
    assert res2.status == "FILLED"
    assert gw.attempts_used == 2
    with pytest.raises(BrokerAuthorizationError, match="max_attempts"):
        gw.submit_order(
            _valid_request(intent_id="OVER-ATTEMPTS", quantity=1, limit_price=Decimal("50.00")),
            NOW + timedelta(seconds=5),
        )

    # Rate limit cap (max_requests_per_minute=1)
    transport_rl = MockLongbridgePaperTransport(account_proof=_valid_proof("HK"))
    gw_rl = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(max_attempts=5, max_requests_per_minute=1),
        transport=transport_rl,
        account_proof=_valid_proof("HK"),
    )
    gw_rl.submit_order(_valid_request(intent_id="RL-1", limit_price=Decimal("100.00")), NOW)
    with pytest.raises(BrokerAuthorizationError, match="Rate limit exceeded"):
        gw_rl.submit_order(
            _valid_request(intent_id="RL-2", limit_price=Decimal("100.00")),
            NOW + timedelta(seconds=10),
        )


def test_gateway_timeout_queries_order_and_freezes_without_blind_retry() -> None:
    transport = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"),
        simulate_timeout=True,
        simulate_timeout_order_landed=False,
    )
    gw = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport,
        account_proof=_valid_proof("HK"),
    )

    with pytest.raises(BrokerAuthorizationError, match="unknown_frozen"):
        gw.submit_order(_valid_request(intent_id="TIMEOUT-1"), NOW)

    assert gw.unknown_frozen is True
    assert transport.submitted_calls == 1

    # Subsequent order refused immediately with 0 blind retries
    with pytest.raises(BrokerAuthorizationError, match="frozen"):
        gw.submit_order(_valid_request(intent_id="AFTER-TIMEOUT"), NOW + timedelta(seconds=5))
    assert transport.submitted_calls == 1

    # When timeout occurs AFTER order landed on broker, query_order recovers it without blind retry
    transport_landed = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"),
        simulate_timeout=True,
        simulate_timeout_order_landed=True,
    )
    gw_landed = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport_landed,
        account_proof=_valid_proof("HK"),
    )
    recovered = gw_landed.submit_order(_valid_request(intent_id="TIMEOUT-LANDED"), NOW)
    assert recovered.status == "SUBMITTED"
    assert gw_landed.unknown_frozen is False
    assert recovered.broker_order_id in gw_landed.experiment_order_ids
    assert transport_landed.submitted_calls == 1


def test_gateway_partial_fill_preexisting_user_order_and_kill_switch() -> None:
    user_order = PaperOrderStatus(
        broker_order_id="USER-EXIST-999",
        client_order_id="USER-CID-999",
        symbol="0700.HK",
        side="BUY",
        order_type="LIMIT",
        requested_qty=100,
        filled_qty=0,
        limit_price=Decimal("350.00"),
        status="SUBMITTED",
        is_paper=True,
    )
    transport = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"),
        simulate_partial_fill=True,
        pre_existing_user_orders={"USER-EXIST-999": user_order},
    )
    gw = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(max_order_notional=Decimal("1000.00")),
        transport=transport,
        account_proof=_valid_proof("HK"),
    )

    # Pre-existing user order CANNOT be cancelled by experiment gateway
    with pytest.raises(BrokerAuthorizationError, match="not owned by this paper experiment"):
        gw.cancel_experiment_order("USER-EXIST-999", NOW)
    assert transport.cancelled_calls == []

    # Partial fill leaves order open and blocks 2nd open order when max_open_orders=1
    partial = gw.submit_order(_valid_request(intent_id="PART-1", quantity=4), NOW)
    assert partial.status == "PARTIALLY_FILLED"
    assert partial.filled_qty == 2
    assert partial.broker_order_id in gw.experiment_order_ids
    assert partial.broker_order_id in gw.open_order_ids

    with pytest.raises(BrokerAuthorizationError, match="max_open_orders"):
        gw.submit_order(_valid_request(intent_id="PART-2", quantity=1), NOW + timedelta(seconds=2))

    # Cancel own experiment order succeeds
    cancelled = gw.cancel_experiment_order(partial.broker_order_id, NOW + timedelta(seconds=3))
    assert cancelled.status == "CANCELLED"
    assert partial.broker_order_id not in gw.open_order_ids
    assert transport.cancelled_calls == [partial.broker_order_id]

    # KillSwitch blocks further submissions
    gw.trigger_kill_switch("OPERATOR_EMERGENCY", NOW + timedelta(seconds=4))
    with pytest.raises(BrokerAuthorizationError, match="KillSwitch is active"):
        gw.submit_order(_valid_request(intent_id="AFTER-KS"), NOW + timedelta(seconds=5))


def test_gateway_audit_log_redacts_secrets() -> None:
    transport = MockLongbridgePaperTransport(account_proof=_valid_proof("HK"))
    gw = SinglePaperExecutionGateway(
        active_mode=RuntimeMode.BROKER_PAPER,
        authorization=_valid_auth(),
        transport=transport,
    )
    gw._record_audit(
        "TEST_SECRET_CHECK",
        NOW,
        {
            "access_token": "raw_token_should_not_appear",
            "app_secret": "raw_secret_should_not_appear",
            "note": "Bearer raw_bearer_value_12345",
            "masked_account_id": "LB****8888",
        },
    )
    entry = gw.audit_log[-1]
    detail = entry["detail"]
    assert isinstance(detail, dict)
    expected_marker = "[REDACTED]"
    assert detail.get("access_token") == expected_marker
    assert detail.get("app_secret") == expected_marker
    assert detail.get("note") == expected_marker
    assert detail.get("masked_account_id") == "LB****8888"


def test_shadow_readonly_probe_reads_without_write_methods() -> None:
    transport = MockLongbridgePaperTransport(
        account_proof=_valid_proof("HK"),
        quotes={"AAPL.US": (Decimal("201.50"), NOW - timedelta(seconds=5))},
        balances={"USD": Decimal("50000.00")},
    )
    probe = ShadowReadonlyProbe(
        active_mode=RuntimeMode.SHADOW_ONLINE,
        transport=transport,
        account_proof=_valid_proof("HK"),
    )

    # Probe exposes zero write methods
    for write_attr in (
        "submit_order",
        "submit_limit_order",
        "cancel_order",
        "cancel_experiment_order",
    ):
        assert not hasattr(probe, write_attr)

    snap = probe.read_snapshot("AAPL.US", NOW)
    assert snap["region"] == "HK"
    assert snap["masked_account_id"] == "LB****8888"
    assert snap["balances"] == {"USD": "50000.00"}

    intent = probe.propose_order_intent(
        intent_id="SHD-001",
        symbol="AAPL.US",
        market=Market.US,
        side=Side.BUY,
        quantity=1,
        limit_price=Decimal("201.50"),
        data_version="shadow_quote_v1",
        now_utc=NOW,
    )
    assert intent.origin_mode is RuntimeMode.SHADOW_ONLINE
    assert intent.order_type == "LIMIT"
    assert transport.submitted_calls == 0
    assert transport.cancelled_calls == []

    # Rejects wrong mode
    bad_probe = ShadowReadonlyProbe(
        active_mode=RuntimeMode.OFFLINE_REPLAY,
        transport=transport,
    )
    with pytest.raises(ModeIsolationError):
        bad_probe.read_snapshot("AAPL.US", NOW)
