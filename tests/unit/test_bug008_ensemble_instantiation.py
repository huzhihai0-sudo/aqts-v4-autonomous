"""BUG-008 regression test: _EnsembleVotingStrategy instantiation and signal generation."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from aqts_core.data_models import BarInterval
from aqts_core.types import Market
from aqts_data.importers import generate_synthetic_bars
from aqts_research.strategy_health import _EnsembleVotingStrategy
from aqts_strategy.builtins import BuyAndHoldStrategy, build_default_registry


def test_ensemble_voting_strategy_instantiation_and_signals() -> None:
    registry = build_default_registry()
    sma_cls = registry.get_class("sma_crossover")
    members = [BuyAndHoldStrategy(), sma_cls(fast=3, slow=8)]

    maj = _EnsembleVotingStrategy(members=members, mode="majority_vote")
    eq = _EnsembleVotingStrategy(members=members, mode="equal_weight")

    assert maj.metadata.intervals == (BarInterval.D1,)
    assert eq.metadata.intervals == (BarInterval.D1,)

    bars = generate_synthetic_bars("SYN_ENS.US", Market.US, date(2026, 1, 2), 20, Decimal("100.00"))
    as_of = datetime(2026, 2, 15, 21, 0, tzinfo=UTC)

    maj_sigs = maj.generate_signals({"SYN_ENS.US": bars}, as_of)
    eq_sigs = eq.generate_signals({"SYN_ENS.US": bars}, as_of)
    assert len(maj_sigs) == 1
    assert len(eq_sigs) == 1
