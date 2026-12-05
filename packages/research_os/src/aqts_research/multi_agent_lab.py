"""PART 9 & 10 6-Agent Quantitative Research Lab with SQLite experiment registry."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventBacktestOutput, EventDrivenBacktestEngine
from aqts_backtest.independent_verifier import verify_backtest_output_independently
from aqts_core.data_models import NormalizedBar
from aqts_core.local_store import _assert_safe_sqlite_path
from aqts_core.types import Currency, Market, Side
from aqts_data.quality import DataQualityValidator
from aqts_research.autonomous_workflow import instantiate_safe_proposal
from aqts_research.intent_protocol import ResearchIntent
from aqts_research.model_provider import (
    MockModelProvider,
    ModelProvider,
    validate_structured_proposals,
)
from aqts_research.optimizer import run_walk_forward
from aqts_strategy.registry import StrategyPlugin

PART9_AGENT_ROLES: tuple[str, ...] = (
    "AGENT-01:quant_researcher",
    "AGENT-02:data_engineer",
    "AGENT-03:strategy_engineer",
    "AGENT-04:risk_manager",
    "AGENT-05:execution_engineer",
    "AGENT-06:independent_qa",
)

Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")


def _compute_dataset_sha256(symbol: str, bars: tuple[NormalizedBar, ...]) -> str:
    hasher = hashlib.sha256()
    for b in sorted(bars, key=lambda x: x.market_date):
        line = (
            f"{symbol}|{b.market_date.isoformat()}|{b.timestamp_utc.isoformat()}|"
            f"{b.available_at_utc.isoformat()}|{b.data_version}|"
            f"{b.open_raw}|{b.high_raw}|{b.low_raw}|{b.close_raw}|{b.volume}\n"
        )
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


@dataclass(frozen=True)
class IndependentQAReport:
    passed: bool
    independent_verifier_passed: bool
    max_nav_diff: Decimal
    cash_diff: Decimal
    pos_diff: int
    lookahead_clean: bool
    walk_forward_folds: int
    walk_forward_mean_oos_pct: Decimal
    parameter_stability_passed: bool
    parameter_stability_score: Decimal
    overfit_detected: bool
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "independent_verifier_passed": self.independent_verifier_passed,
            "max_nav_diff": str(self.max_nav_diff),
            "cash_diff": str(self.cash_diff),
            "pos_diff": self.pos_diff,
            "lookahead_clean": self.lookahead_clean,
            "walk_forward_folds": self.walk_forward_folds,
            "walk_forward_mean_oos_pct": str(self.walk_forward_mean_oos_pct),
            "parameter_stability_passed": self.parameter_stability_passed,
            "parameter_stability_score": str(self.parameter_stability_score),
            "overfit_detected": self.overfit_detected,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class LabExperimentRecord:
    experiment_id: str
    workflow_id: str
    backtest_id: str
    strategy_id: str
    version: str
    data_version: str
    dataset_sha256: str
    parameters: dict[str, object]
    risk_profile: dict[str, object]
    results: dict[str, object]
    outcome_status: str
    logs: tuple[str, ...]
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "workflow_id": self.workflow_id,
            "backtest_id": self.backtest_id,
            "strategy_id": self.strategy_id,
            "version": self.version,
            "data_version": self.data_version,
            "dataset_sha256": self.dataset_sha256,
            "parameters": dict(self.parameters),
            "risk_profile": dict(self.risk_profile),
            "results": dict(self.results),
            "outcome_status": self.outcome_status,
            "logs": list(self.logs),
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class MultiAgentLabOutcome:
    workflow_id: str
    symbol: str
    roles_executed: tuple[str, ...]
    verdict: str
    selected_strategy_id: str | None
    selected_experiment_id: str | None
    research_intent: ResearchIntent | None
    qa_report: IndependentQAReport | None
    experiments: tuple[LabExperimentRecord, ...]
    dataset_sha256: str
    data_version: str
    logs: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        intent_dict: dict[str, Any] | None = None
        if self.research_intent is not None:
            ri = self.research_intent
            intent_dict = {
                "intent_id": ri.intent_id,
                "research_id": ri.research_id,
                "strategy_id": ri.strategy_id,
                "strategy_version": ri.strategy_version,
                "symbol": ri.symbol,
                "market": ri.market.value,
                "side": ri.side,
                "quantity": ri.quantity,
                "limit_price": str(ri.limit_price) if ri.limit_price is not None else None,
                "timestamp_utc": ri.timestamp_utc.isoformat(),
                "data_version": ri.data_version,
                "rationale": ri.rationale,
                "runtime_mode": ri.runtime_mode,
            }
        return {
            "workflow_id": self.workflow_id,
            "symbol": self.symbol,
            "roles_executed": list(self.roles_executed),
            "verdict": self.verdict,
            "selected_strategy_id": self.selected_strategy_id,
            "selected_experiment_id": self.selected_experiment_id,
            "research_intent": intent_dict,
            "qa_report": self.qa_report.to_dict() if self.qa_report is not None else None,
            "experiments": [e.to_dict() for e in self.experiments],
            "dataset_sha256": self.dataset_sha256,
            "data_version": self.data_version,
            "logs": list(self.logs),
        }


class LabExperimentStore:
    """WAL-mode SQLite persistence recording ALL research lab experiments (win/lose/overfit)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = _assert_safe_sqlite_path(Path(db_path))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lab_experiments (
                    experiment_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    backtest_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    data_version TEXT NOT NULL,
                    dataset_sha256 TEXT NOT NULL,
                    outcome_status TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    risk_profile_json TEXT NOT NULL,
                    results_json TEXT NOT NULL,
                    logs_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                """
            )

    def save_record(self, rec: LabExperimentRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO lab_experiments (
                    experiment_id, workflow_id, backtest_id, strategy_id, version,
                    data_version, dataset_sha256, outcome_status, parameters_json,
                    risk_profile_json, results_json, logs_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.experiment_id,
                    rec.workflow_id,
                    rec.backtest_id,
                    rec.strategy_id,
                    rec.version,
                    rec.data_version,
                    rec.dataset_sha256,
                    rec.outcome_status,
                    json.dumps(rec.parameters, default=str, ensure_ascii=False),
                    json.dumps(rec.risk_profile, default=str, ensure_ascii=False),
                    json.dumps(rec.results, default=str, ensure_ascii=False),
                    json.dumps(list(rec.logs), ensure_ascii=False),
                    rec.created_at_utc,
                ),
            )

    def get_record(self, experiment_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM lab_experiments WHERE experiment_id = ?", (experiment_id,)
            ).fetchone()
            if row is None:
                return None
            return {
                "experiment_id": str(row["experiment_id"]),
                "workflow_id": str(row["workflow_id"]),
                "backtest_id": str(row["backtest_id"]),
                "strategy_id": str(row["strategy_id"]),
                "version": str(row["version"]),
                "data_version": str(row["data_version"]),
                "dataset_sha256": str(row["dataset_sha256"]),
                "outcome_status": str(row["outcome_status"]),
                "parameters": json.loads(str(row["parameters_json"])),
                "risk_profile": json.loads(str(row["risk_profile_json"])),
                "results": json.loads(str(row["results_json"])),
                "logs": json.loads(str(row["logs_json"])),
                "created_at_utc": str(row["created_at_utc"]),
            }

    def list_records(
        self, workflow_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if workflow_id is not None:
                rows = conn.execute(
                    "SELECT * FROM lab_experiments WHERE workflow_id = ? "
                    "ORDER BY created_at_utc DESC, experiment_id ASC LIMIT ?",
                    (workflow_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM lab_experiments "
                    "ORDER BY created_at_utc DESC, experiment_id ASC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "experiment_id": str(r["experiment_id"]),
                    "workflow_id": str(r["workflow_id"]),
                    "backtest_id": str(r["backtest_id"]),
                    "strategy_id": str(r["strategy_id"]),
                    "version": str(r["version"]),
                    "data_version": str(r["data_version"]),
                    "dataset_sha256": str(r["dataset_sha256"]),
                    "outcome_status": str(r["outcome_status"]),
                    "parameters": json.loads(str(r["parameters_json"])),
                    "risk_profile": json.loads(str(r["risk_profile_json"])),
                    "results": json.loads(str(r["results_json"])),
                    "logs": json.loads(str(r["logs_json"])),
                    "created_at_utc": str(r["created_at_utc"]),
                }
                for r in rows
            ]


class MultiAgentResearchLab:
    """Orchestrates the 6 PART 9 roles and persists every experiment (PART 10)."""

    def __init__(
        self,
        store: LabExperimentStore,
        model_provider: ModelProvider | None = None,
    ) -> None:
        self._store = store
        self._model = model_provider or MockModelProvider()

    @staticmethod
    def _check_lookahead(
        strategy: StrategyPlugin, symbol: str, bars: tuple[NormalizedBar, ...]
    ) -> bool:
        if len(bars) < 3:
            return True
        k = max(2, len(bars) // 2)
        as_of_k = bars[k - 1].available_at_utc
        prefix = bars[:k]
        s1 = strategy.generate_signals({symbol: prefix}, as_of_k)
        s2 = strategy.generate_signals({symbol: prefix}, as_of_k)
        if s1 != s2:
            return False
        if any(sig.decision_time > as_of_k or sig.effective_after > as_of_k for sig in s1):
            return False
        # Inject a future bar with available_at_utc > as_of_k; PIT-compliant strategies must raise
        if strategy.metadata.strategy_id != "multifactor_fundamental":
            try:
                strategy.generate_signals({symbol: bars[: k + 1]}, as_of_k)
            except ValueError:
                return True
            return False
        return True

    @staticmethod
    def _build_neighbor_params(params: dict[str, object]) -> list[dict[str, object]]:
        neighbors: list[dict[str, object]] = []
        for k, v in sorted(params.items()):
            if isinstance(v, int) and not isinstance(v, bool):
                for delta in (-1, 1):
                    cand = dict(params)
                    cand[k] = max(1, v + delta)
                    neighbors.append(cand)
        return neighbors[:4]

    def _run_independent_qa(
        self,
        strategy_id: str,
        params: dict[str, object],
        strategy: StrategyPlugin,
        symbol: str,
        full_bars: tuple[NormalizedBar, ...],
        oos_bars: tuple[NormalizedBar, ...],
        oos_out: EventBacktestOutput,
        is_return_pct: Decimal,
        ccy: Currency,
        init_cash: Decimal,
        lot_size: int,
        max_overfit_gap_pct: Decimal,
    ) -> IndependentQAReport:
        notes: list[str] = []
        cm = VersionedCostModel(CostMode.BASE)

        # 1. Second-engine step-by-step independent ledger verification
        iv_rep = verify_backtest_output_independently(
            output=oos_out,
            bars_by_symbol={symbol: oos_bars},
            initial_cash_by_currency={ccy: init_cash},
            base_currency=ccy,
            cost_model=cm,
        )
        if not iv_rep.passed:
            notes.extend(iv_rep.discrepancies[:3])

        # 2. Look-ahead check
        lookahead_ok = self._check_lookahead(strategy, symbol, oos_bars)
        if not lookahead_ok:
            notes.append("LOOKAHEAD_CHECK_FAILED")

        # 3. Walk-Forward OOS check
        eng = EventDrivenBacktestEngine(cost_model=cm, lot_sizes={symbol: lot_size})
        n_total = len(full_bars)
        train_win = max(15, n_total // 3)
        test_win = max(8, n_total // 6)
        wf_folds_out: tuple[Any, ...] = ()
        wf_mean = (
            oos_out.metrics.cumulative_return_pct
            if oos_out.metrics.cumulative_return_pct is not None
            else Decimal("0.0000")
        )
        if n_total >= train_win + test_win:
            int_params = {
                k: v for k, v in params.items() if isinstance(v, int) and not isinstance(v, bool)
            }

            def _slice_eval(start_i: int, end_i: int, p_dict: dict[str, int]) -> Decimal:
                merged: dict[str, object] = dict(params)
                merged.update(p_dict)
                try:
                    st = instantiate_safe_proposal(strategy_id, merged)
                    res = eng.run(
                        {symbol: full_bars[start_i:end_i]},
                        st,
                        {ccy: init_cash},
                        base_currency=ccy,
                        run_id="WF-SLICE",
                    )
                    return (
                        res.metrics.cumulative_return_pct
                        if res.metrics.cumulative_return_pct is not None
                        else Decimal("-999.0000")
                    )
                except Exception:
                    return Decimal("-999.0000")

            wf_folds_out = run_walk_forward(
                total_len=n_total,
                train_window=train_win,
                test_window=test_win,
                candidates=[int_params],
                slice_evaluator=_slice_eval,
            )
            if wf_folds_out:
                wf_mean = (
                    sum((f.oos_score for f in wf_folds_out), Decimal("0"))
                    / Decimal(len(wf_folds_out))
                ).quantize(Q4, rounding=ROUND_HALF_UP)

        # 4. Parameter stability check
        neighbors = self._build_neighbor_params(params)
        oos_ret = (
            oos_out.metrics.cumulative_return_pct
            if oos_out.metrics.cumulative_return_pct is not None
            else Decimal("0.0000")
        )
        neighbor_rets: list[Decimal] = [oos_ret]
        for nb in neighbors:
            try:
                st_nb = instantiate_safe_proposal(strategy_id, nb)
                nb_out = eng.run(
                    {symbol: oos_bars},
                    st_nb,
                    {ccy: init_cash},
                    base_currency=ccy,
                    run_id="QA-NB",
                )
                if nb_out.metrics.cumulative_return_pct is not None:
                    neighbor_rets.append(nb_out.metrics.cumulative_return_pct)
            except (ValueError, KeyError) as exc:
                notes.append(f"NEIGHBOR_PARAM_SKIPPED:{nb}:{exc}")
                continue

        if len(neighbor_rets) >= 2:
            spread = max(neighbor_rets) - min(neighbor_rets)
            stability_score = max(
                Decimal("0.0000"),
                (Decimal("1.0000") - spread / Decimal("100")).quantize(Q4, rounding=ROUND_HALF_UP),
            )
            param_stable = spread <= Decimal("25.0000")
        else:
            stability_score = Decimal("1.0000")
            param_stable = True
        if not param_stable:
            notes.append(
                f"PARAMETER_INSTABILITY: neighbor spread={max(neighbor_rets) - min(neighbor_rets)}"
            )

        overfit = (
            (is_return_pct - oos_ret > max_overfit_gap_pct and oos_ret < Decimal("0.00"))
            or (
                len(wf_folds_out) >= 2
                and wf_mean < Decimal("-5.00")
                and is_return_pct > Decimal("5.00")
            )
            or (not param_stable)
        )
        if overfit:
            notes.append(f"OVERFIT_FLAG: is={is_return_pct}% oos={oos_ret}% wf_mean={wf_mean}%")

        passed = iv_rep.passed and lookahead_ok and param_stable and not overfit
        if not notes:
            notes.append("ALL_QA_GATES_PASSED")
        return IndependentQAReport(
            passed=passed,
            independent_verifier_passed=iv_rep.passed,
            max_nav_diff=iv_rep.max_nav_diff,
            cash_diff=iv_rep.cash_diff,
            pos_diff=iv_rep.pos_diff,
            lookahead_clean=lookahead_ok,
            walk_forward_folds=len(wf_folds_out),
            walk_forward_mean_oos_pct=wf_mean,
            parameter_stability_passed=param_stable,
            parameter_stability_score=stability_score,
            overfit_detected=overfit,
            notes=tuple(notes),
        )

    def run_experiment(
        self,
        workflow_id: str,
        symbol: str,
        bars: tuple[NormalizedBar, ...],
        split_date: date,
        research_goal: str = "Systematic alpha & risk-adjusted strategy evaluation",
        candidates: list[dict[str, object]] | None = None,
        min_oos_return_pct: Decimal = Decimal("0.00"),
        max_oos_drawdown_pct: Decimal = Decimal("-15.00"),
        lot_size: int | None = None,
        max_overfit_gap_pct: Decimal = Decimal("15.00"),
    ) -> MultiAgentLabOutcome:
        """Execute all 6 PART 9 roles and persist every experiment record to SQLite."""
        logs: list[str] = []
        ordered_bars = tuple(sorted(bars, key=lambda b: b.market_date))
        dataset_sha = _compute_dataset_sha256(symbol, ordered_bars) if ordered_bars else ""
        data_version = (
            "+".join(sorted({b.data_version for b in ordered_bars})) if ordered_bars else "EMPTY"
        )

        # AGENT-01: Quant Researcher generates/validates candidate hypotheses
        if candidates is not None:
            proposals_raw = validate_structured_proposals({"proposals": candidates})
            logs.append(f"AGENT-01: accepted {len(proposals_raw)} explicit candidates")
        else:
            resp = self._model.generate_structured(
                "strategy_design_agent", f"Goal: {research_goal} | Symbol: {symbol}"
            )
            proposals_raw = validate_structured_proposals(resp.structured_json)
            logs.append(f"AGENT-01: generated {len(proposals_raw)} proposals (mock={resp.is_mock})")

        # AGENT-02: Data Engineer validates PIT & data quality
        if not ordered_bars:
            logs.append("AGENT-02: rejected empty dataset")
            return MultiAgentLabOutcome(
                workflow_id=workflow_id,
                symbol=symbol,
                roles_executed=PART9_AGENT_ROLES[:2],
                verdict="REJECTED_DATA_QUALITY",
                selected_strategy_id=None,
                selected_experiment_id=None,
                research_intent=None,
                qa_report=None,
                experiments=(),
                dataset_sha256="",
                data_version="EMPTY",
                logs=tuple(logs),
            )

        _, _, qa_data = DataQualityValidator().validate(ordered_bars)
        is_bars = tuple(b for b in ordered_bars if b.market_date <= split_date)
        oos_bars = tuple(b for b in ordered_bars if b.market_date > split_date)
        inferred_ccy = ordered_bars[0].currency
        inferred_mkt = ordered_bars[0].market
        eff_lot = lot_size if lot_size is not None else (100 if inferred_mkt == Market.HK else 1)
        init_cash = Decimal("500000.00") if inferred_ccy == Currency.HKD else Decimal("100000.00")

        if qa_data.quality_score < Decimal("90.00") or len(is_bars) < 20 or len(oos_bars) < 10:
            logs.append(
                f"AGENT-02: rejected data (quality={qa_data.quality_score}, "
                f"is={len(is_bars)}, oos={len(oos_bars)})"
            )
            return MultiAgentLabOutcome(
                workflow_id=workflow_id,
                symbol=symbol,
                roles_executed=PART9_AGENT_ROLES[:2],
                verdict="REJECTED_DATA_QUALITY",
                selected_strategy_id=None,
                selected_experiment_id=None,
                research_intent=None,
                qa_report=None,
                experiments=(),
                dataset_sha256=dataset_sha,
                data_version=data_version,
                logs=tuple(logs),
            )

        logs.append(
            f"AGENT-02: validated {len(ordered_bars)} bars (ccy={inferred_ccy.value}, "
            f"lot={eff_lot}, sha={dataset_sha[:12]})"
        )

        # AGENT-03 (Strategy Engineer) + AGENT-04 (Risk Manager) + AGENT-06 (Independent QA)
        eng_base = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.BASE),
            lot_sizes={symbol: eff_lot},
        )
        eng_2x = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.STRESS_2X),
            lot_sizes={symbol: eff_lot},
        )

        records: list[LabExperimentRecord] = []
        approved_candidates: list[
            tuple[LabExperimentRecord, StrategyPlugin, EventBacktestOutput, IndependentQAReport]
        ] = []

        for idx, prop in enumerate(proposals_raw, start=1):
            sid = str(prop["strategy_id"])
            raw_params = prop.get("params")
            params: dict[str, object] = dict(raw_params) if isinstance(raw_params, dict) else {}
            exp_id = f"{workflow_id}-EXP-{idx:03d}"
            bt_id = f"{workflow_id}-BT-{idx:03d}"
            cand_logs: list[str] = []
            now_iso = datetime.now(UTC).isoformat()

            try:
                strat = instantiate_safe_proposal(sid, params)
            except Exception as exc:
                cand_logs.append(f"AGENT-03: instantiation failed: {exc}")
                rec = LabExperimentRecord(
                    experiment_id=exp_id,
                    workflow_id=workflow_id,
                    backtest_id=bt_id,
                    strategy_id=sid,
                    version="0.0.0",
                    data_version=data_version,
                    dataset_sha256=dataset_sha,
                    parameters=params,
                    risk_profile={"passed": False, "reasons": [f"INSTANTIATION_ERROR: {exc}"]},
                    results={"error": str(exc)},
                    outcome_status="FAILED_ERROR",
                    logs=tuple(cand_logs),
                    created_at_utc=now_iso,
                )
                self._store.save_record(rec)
                records.append(rec)
                continue

            is_r = eng_base.run(
                {symbol: is_bars},
                strat,
                {inferred_ccy: init_cash},
                base_currency=inferred_ccy,
                run_id=f"{bt_id}-IS",
            )
            oos_r = eng_base.run(
                {symbol: oos_bars},
                strat,
                {inferred_ccy: init_cash},
                base_currency=inferred_ccy,
                run_id=bt_id,
            )
            st_r = eng_2x.run(
                {symbol: oos_bars},
                strat,
                {inferred_ccy: init_cash},
                base_currency=inferred_ccy,
                run_id=f"{bt_id}-2X",
            )

            is_trades = sum(1 for o in is_r.orders if o.status in ("FILLED", "PARTIALLY_FILLED"))
            oos_trades = sum(1 for o in oos_r.orders if o.status in ("FILLED", "PARTIALLY_FILLED"))
            cand_logs.append(
                f"AGENT-03: IS={is_r.metrics.cumulative_return_pct}% "
                f"OOS={oos_r.metrics.cumulative_return_pct}% trades={oos_trades}"
            )

            # AGENT-04: Risk Manager
            is_ret_val = (
                is_r.metrics.cumulative_return_pct
                if is_r.metrics.cumulative_return_pct is not None
                else Decimal("0.0000")
            )
            oos_ret_val = oos_r.metrics.cumulative_return_pct
            st_ret_val = st_r.metrics.cumulative_return_pct
            oos_mdd_val = oos_r.metrics.max_drawdown_pct
            risk_reasons: list[str] = []
            if oos_trades <= 0:
                risk_reasons.append("NO_TRADES_EXECUTED")
            if oos_ret_val is not None and oos_ret_val < min_oos_return_pct:
                risk_reasons.append("OOS_BELOW_THRESHOLD")
            if st_ret_val is not None and st_ret_val < Decimal("-2.00"):
                risk_reasons.append("STRESS_2X_FAILED")
            if oos_mdd_val is not None and oos_mdd_val < max_oos_drawdown_pct:
                risk_reasons.append("MAX_DRAWDOWN_BREACHED")
            risk_passed = len(risk_reasons) == 0
            cand_logs.append(f"AGENT-04: risk_passed={risk_passed} reasons={risk_reasons}")

            # AGENT-06: Independent QA
            qa_rep = self._run_independent_qa(
                strategy_id=sid,
                params=params,
                strategy=strat,
                symbol=symbol,
                full_bars=ordered_bars,
                oos_bars=oos_bars,
                oos_out=oos_r,
                is_return_pct=is_ret_val,
                ccy=inferred_ccy,
                init_cash=init_cash,
                lot_size=eff_lot,
                max_overfit_gap_pct=max_overfit_gap_pct,
            )
            cand_logs.append(
                f"AGENT-06: qa_passed={qa_rep.passed} nav_diff={qa_rep.max_nav_diff} "
                f"overfit={qa_rep.overfit_detected}"
            )

            if risk_passed and qa_rep.passed:
                outcome_status = "APPROVED"
            elif oos_trades <= 0:
                outcome_status = "REJECTED_NO_TRADES"
            elif qa_rep.overfit_detected:
                outcome_status = "REJECTED_OVERFIT"
            elif not qa_rep.passed:
                outcome_status = "REJECTED_QA_FAILED"
            else:
                outcome_status = "REJECTED_LOSING"

            risk_profile: dict[str, object] = {
                "passed": risk_passed,
                "reasons": risk_reasons,
                "oos_max_drawdown_pct": str(oos_r.metrics.max_drawdown_pct),
                "stress_2x_return_pct": str(st_r.metrics.cumulative_return_pct),
                "max_concentration_pct": str(oos_r.metrics.max_position_concentration_pct),
            }
            results_payload: dict[str, object] = {
                "is_return_pct": str(is_r.metrics.cumulative_return_pct),
                "oos_return_pct": str(oos_r.metrics.cumulative_return_pct),
                "stress_2x_return_pct": str(st_r.metrics.cumulative_return_pct),
                "sharpe_ratio": (
                    str(oos_r.metrics.sharpe_ratio)
                    if oos_r.metrics.sharpe_ratio is not None
                    else "N/A"
                ),
                "is_trades": is_trades,
                "oos_trades": oos_trades,
                "final_nav": str(oos_r.metrics.final_nav),
                "base_currency": inferred_ccy.value,
                "qa": qa_rep.to_dict(),
            }
            rec = LabExperimentRecord(
                experiment_id=exp_id,
                workflow_id=workflow_id,
                backtest_id=bt_id,
                strategy_id=sid,
                version=strat.metadata.version,
                data_version=data_version,
                dataset_sha256=dataset_sha,
                parameters=params,
                risk_profile=risk_profile,
                results=results_payload,
                outcome_status=outcome_status,
                logs=tuple(cand_logs),
                created_at_utc=now_iso,
            )
            self._store.save_record(rec)
            records.append(rec)
            if outcome_status == "APPROVED":
                approved_candidates.append((rec, strat, oos_r, qa_rep))

        # AGENT-05: Execution Engineer issues frozen ResearchIntent ONLY (zero broker access)
        if approved_candidates:
            win_rec, win_strat, _, win_qa = max(
                approved_candidates,
                key=lambda item: Decimal(str(item[0].results["oos_return_pct"])),
            )
            latest_sigs = win_strat.generate_signals(
                {symbol: ordered_bars}, ordered_bars[-1].available_at_utc
            )
            latest_side = latest_sigs[0].side if latest_sigs else Side.HOLD
            intent_side = latest_side.value if latest_side in (Side.BUY, Side.SELL) else "HOLD"
            intent_qty = eff_lot if intent_side in ("BUY", "SELL") else 0
            intent = ResearchIntent(
                intent_id=f"INT-{win_rec.experiment_id}",
                research_id=workflow_id,
                strategy_id=win_rec.strategy_id,
                strategy_version=win_rec.version,
                symbol=symbol,
                market=inferred_mkt,
                side=intent_side,
                quantity=intent_qty,
                limit_price=ordered_bars[-1].close_raw,
                timestamp_utc=ordered_bars[-1].available_at_utc,
                data_version=data_version,
                rationale=(
                    f"Approved {win_rec.strategy_id} (OOS={win_rec.results['oos_return_pct']}%)"
                ),
                runtime_mode="OFFLINE_REPLAY",
            )
            logs.append(
                f"AGENT-05: emitted frozen ResearchIntent {intent.intent_id} "
                f"({intent.side} {intent.quantity} {intent.symbol})"
            )
            return MultiAgentLabOutcome(
                workflow_id=workflow_id,
                symbol=symbol,
                roles_executed=PART9_AGENT_ROLES,
                verdict="APPROVED_FOR_SIM_INTENT",
                selected_strategy_id=win_rec.strategy_id,
                selected_experiment_id=win_rec.experiment_id,
                research_intent=intent,
                qa_report=win_qa,
                experiments=tuple(records),
                dataset_sha256=dataset_sha,
                data_version=data_version,
                logs=tuple(logs),
            )

        logs.append("AGENT-05: zero approved candidates; no ResearchIntent emitted")
        return MultiAgentLabOutcome(
            workflow_id=workflow_id,
            symbol=symbol,
            roles_executed=PART9_AGENT_ROLES,
            verdict="REJECTED_NO_VALID_CANDIDATE",
            selected_strategy_id=None,
            selected_experiment_id=None,
            research_intent=None,
            qa_report=None,
            experiments=tuple(records),
            dataset_sha256=dataset_sha,
            data_version=data_version,
            logs=tuple(logs),
        )
