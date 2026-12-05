"""Structured research experiment config, search budget guard, and anti-overfitting ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum


class ExperimentVerdict(StrEnum):
    APPROVED_CANDIDATE = "APPROVED_CANDIDATE"
    REJECTED_NO_EDGE = "REJECTED_NO_EDGE"
    INCONCLUSIVE_INSUFFICIENT_EVIDENCE = "INCONCLUSIVE_INSUFFICIENT_EVIDENCE"


@dataclass(frozen=True)
class ResearchExperimentConfig:
    experiment_id: str
    strategy_id: str
    strategy_version: str
    universe: tuple[str, ...]
    data_snapshot_id: str
    start_date: date
    end_date: date
    in_sample_end: date
    out_of_sample_start: date
    initial_cash: Decimal
    strategy_params: dict[str, object]
    cost_model_mode: str
    random_seed: int
    benchmark_symbol: str

    def __post_init__(self) -> None:
        if self.out_of_sample_start <= self.in_sample_end:
            raise ValueError("Out-of-sample window must strictly follow in-sample window")
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be after start_date")


@dataclass(frozen=True)
class ExperimentRecord:
    config: ResearchExperimentConfig
    recorded_at_utc: datetime
    is_return_pct: Decimal
    oos_return_pct: Decimal | None
    verdict: ExperimentVerdict
    notes: str


@dataclass
class ExperimentLedger:
    """Tracks every trial (including failures) and enforces a strict parameter search budget."""

    max_trials_budget: int = 20
    records: list[ExperimentRecord] = field(default_factory=list)

    def record_trial(
        self,
        config: ResearchExperimentConfig,
        is_return_pct: Decimal,
        oos_return_pct: Decimal | None,
        verdict: ExperimentVerdict,
        notes: str = "",
    ) -> ExperimentRecord:
        if len(self.records) >= self.max_trials_budget:
            raise RuntimeError(
                f"Parameter search budget exhausted ({self.max_trials_budget} trials); "
                "unconstrained optimization is prohibited."
            )
        rec = ExperimentRecord(
            config=config,
            recorded_at_utc=datetime.now(UTC),
            is_return_pct=is_return_pct,
            oos_return_pct=oos_return_pct,
            verdict=verdict,
            notes=notes,
        )
        self.records.append(rec)
        return rec
