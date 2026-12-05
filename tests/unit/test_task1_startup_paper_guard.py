"""Task 1 tests: fail-closed startup guard requiring explicit TRADING_MODE=paper."""

from __future__ import annotations

from pathlib import Path

import pytest

from aqts_api.app import create_app
from aqts_risk.safety_foundation import (
    PaperModeViolationError,
    SafetyGatekeeper,
    enforce_paper_trading_mode_at_startup,
)


def test_startup_refuses_when_trading_mode_unset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("TRADING_MODE", raising=False)
    with pytest.raises(PaperModeViolationError, match="not set"):
        enforce_paper_trading_mode_at_startup()
    with pytest.raises(PaperModeViolationError, match="not set"):
        create_app(state_dir=tmp_path)
    with pytest.raises(PaperModeViolationError, match="not set"):
        SafetyGatekeeper(tmp_path / "safety.db")


@pytest.mark.parametrize("bad_mode", ["", "   ", "live", "LIVE", "prod", "real"])
def test_startup_refuses_non_paper_trading_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_mode: str
) -> None:
    monkeypatch.setenv("TRADING_MODE", bad_mode)
    with pytest.raises(PaperModeViolationError):
        enforce_paper_trading_mode_at_startup()
    with pytest.raises(PaperModeViolationError):
        create_app(state_dir=tmp_path)


@pytest.mark.parametrize("ok_mode", ["paper", "PAPER", " paper "])
def test_startup_allows_explicit_paper_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ok_mode: str
) -> None:
    monkeypatch.setenv("TRADING_MODE", ok_mode)
    assert enforce_paper_trading_mode_at_startup() == "paper"
    app = create_app(state_dir=tmp_path)
    assert app is not None
