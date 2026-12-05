"""Fail-closed paper account verification tests for paper_trade_sidecar.py."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

import pytest


def _load_sidecar_module() -> Any:
    """Load infra/production_hardening/paper_trade_sidecar.py with stubbed longbridge SDK for unit testing."""
    fake_lb = types.ModuleType("longbridge")
    fake_openapi = types.ModuleType("longbridge.openapi")

    class _DummyEnum:
        Buy = "Buy"
        Sell = "Sell"
        LO = "LO"
        Day = "Day"
        Allow = "Allow"

    fake_openapi.Config = types.SimpleNamespace(from_apikey_env=lambda: object())  # type: ignore[attr-defined]
    fake_openapi.OrderSide = _DummyEnum  # type: ignore[attr-defined]
    fake_openapi.OrderType = _DummyEnum  # type: ignore[attr-defined]
    fake_openapi.OutsideRTH = _DummyEnum  # type: ignore[attr-defined]
    fake_openapi.TimeInForceType = _DummyEnum  # type: ignore[attr-defined]
    fake_openapi.TradeContext = lambda cfg: None  # type: ignore[attr-defined]

    prev_lb = sys.modules.get("longbridge")
    prev_oa = sys.modules.get("longbridge.openapi")
    sys.modules["longbridge"] = fake_lb
    sys.modules["longbridge.openapi"] = fake_openapi
    try:
        sidecar_path = (
            Path(__file__).resolve().parents[2]
            / "infra"
            / "production_hardening"
            / "paper_trade_sidecar.py"
        )
        spec = importlib.util.spec_from_file_location("test_paper_trade_sidecar_mod", sidecar_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if prev_lb is None:
            sys.modules.pop("longbridge", None)
        else:
            sys.modules["longbridge"] = prev_lb
        if prev_oa is None:
            sys.modules.pop("longbridge.openapi", None)
        else:
            sys.modules["longbridge.openapi"] = prev_oa


def test_validate_paper_account_channels_fail_closed() -> None:
    mod = _load_sidecar_module()
    validate = mod.validate_paper_account_channels

    # Empty or missing channels -> REJECT
    for empty in (None, [], [""], ["   "]):
        with pytest.raises(PermissionError, match="empty or missing"):
            validate(empty)

    # Real-money cash / margin channels (alone or mixed with paper) -> REJECT
    for bad in (
        ["lb_cash"],
        ["lb_margin"],
        ["lb_papertrading", "lb_cash"],
        ["lb_papertrading", "lb_margin"],
        ["unknown_channel"],
    ):
        with pytest.raises(PermissionError, match="non-paper account channel"):
            validate(bad)

    # Strictly lb_papertrading -> PASS
    assert validate(["lb_papertrading"]) == ["lb_papertrading"]


@pytest.mark.parametrize(
    "channels_or_exc",
    [
        [],  # empty channels
        ["lb_cash"],  # real cash account
        ["lb_margin"],  # real margin account
        RuntimeError("broker API timeout"),  # API error
    ],
)
def test_sidecar_startup_raises_and_exits_on_verification_failure(
    monkeypatch: pytest.MonkeyPatch, channels_or_exc: Any
) -> None:
    mod = _load_sidecar_module()
    monkeypatch.setenv("LONGBRIDGE_PAPERTRADING", "true")

    class _FakeCtx:
        def stock_positions(self) -> Any:
            if isinstance(channels_or_exc, Exception):
                raise channels_or_exc
            return types.SimpleNamespace(
                channels=[types.SimpleNamespace(account_channel=c) for c in channels_or_exc]
            )

        def account_balance(self) -> list[Any]:
            return [types.SimpleNamespace(currency="USD")]

    monkeypatch.setattr(mod, "TradeContext", lambda cfg: _FakeCtx())
    mgr = mod.PaperTradeManager()
    with pytest.raises(PermissionError, match="Paper sidecar startup aborted"):
        mgr.startup()
    assert mgr.health()["paper_sandbox_verified"] is False
    assert mgr.health()["connection_state"] == "DISCONNECTED"


@pytest.mark.parametrize(
    "bad_acct_id",
    [
        "lb_papertrading_1234567890",  # full digits, no mask
        "lb_papertrading_987654321012",  # 12 digits, no mask
        "lb_papertrading_12345678**",  # 8 consecutive digits even with **
        "lb_papertrading_**123456",  # 6 consecutive digits even with **
        "lb_papertrading_ABCDEFGHIJ**",  # 10 consecutive alnum even with **
        "1234567890",  # raw numeric account
        "lb_papertrading_6299",  # missing mask chars
    ],
)
def test_paper_account_proof_rejects_unmasked_account_ids(bad_acct_id: str) -> None:
    from datetime import UTC, datetime

    from aqts_broker.contracts import BrokerAuthorizationError, PaperAccountProof

    proof = PaperAccountProof(
        provider="LONGBRIDGE",
        masked_account_id=bad_acct_id,
        region="HK",
        paper_header_enforced=True,
        server_verified_paper_token=True,
        verified_at_utc=datetime.now(UTC),
        proof_source="sidecar",
    )
    with pytest.raises(BrokerAuthorizationError, match="masked_account_id must be masked"):
        proof.validate()


def test_paper_account_proof_accepts_properly_masked_lb_papertrading_id() -> None:
    from datetime import UTC, datetime

    from aqts_broker.contracts import PaperAccountProof

    proof = PaperAccountProof(
        provider="LONGBRIDGE",
        masked_account_id="lb_papertrading_****6299",
        region="HK",
        paper_header_enforced=True,
        server_verified_paper_token=True,
        verified_at_utc=datetime.now(UTC),
        proof_source="sidecar",
    )
    proof.validate()
