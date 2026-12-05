"""Model-driven 10-role autonomous research workflow using registered safe strategy DSL."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.quality import DataQualityValidator
from aqts_research.model_provider import ModelProvider
from aqts_strategy.builtins import build_default_registry
from aqts_strategy.registry import StrategyPlugin

AGENT_ROLES: tuple[str, ...] = (
    "market_research_agent",
    "financial_data_analysis_agent",
    "factor_research_agent",
    "strategy_design_agent",
    "strategy_codegen_agent",
    "backtest_experiment_agent",
    "risk_audit_agent",
    "independent_strategy_review_agent",
    "experiment_manager_agent",
    "report_generation_agent",
)

FORBIDDEN_GENERATED_IMPORTS: frozenset[str] = frozenset(
    {"os", "sys", "subprocess", "socket", "urllib", "httpx", "requests", "longbridge", "longport"}
)


class AutonomousStrategyState(StrEnum):
    DRAFT = "DRAFT"
    RESEARCHING = "RESEARCHING"
    BACKTESTED = "BACKTESTED"
    VALIDATED = "VALIDATED"
    REJECTED = "REJECTED"
    LOCAL_PAPER_TESTING = "LOCAL_PAPER_TESTING"
    SUSPENDED = "SUSPENDED"
    ARCHIVED = "ARCHIVED"


def validate_generated_strategy_code(source_code: str) -> list[str]:
    """Static AST check (NOT sufficient alone for arbitrary execution; DSL preferred)."""
    violations: list[str] = []
    tree = ast.parse(source_code)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FORBIDDEN_GENERATED_IMPORTS:
                    violations.append(f"Forbidden import in generated code: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in FORBIDDEN_GENERATED_IMPORTS:
                violations.append(f"Forbidden from-import in generated code: {node.module}")
        elif isinstance(node, ast.Name) and node.id in {"eval", "exec", "open", "TradeContext"}:
            violations.append(f"Forbidden builtin/symbol in generated code: {node.id}")
    return violations


def instantiate_safe_proposal(strategy_id: str, params: dict[str, object]) -> StrategyPlugin:
    """Safely instantiate ONLY registered strategy DSL components with validated parameters."""
    reg = build_default_registry()
    cls = reg.get_class(strategy_id)
    if strategy_id == "sma_crossover":
        fast = int(str(params.get("fast", 5)))
        slow = int(str(params.get("slow", 15)))
        return cls(fast=fast, slow=slow)  # type: ignore[call-arg]
    if strategy_id == "ema_crossover":
        fast = int(str(params.get("fast", 8)))
        slow = int(str(params.get("slow", 21)))
        return cls(fast=fast, slow=slow)  # type: ignore[call-arg]
    if strategy_id == "ma_macd":
        return cls(  # type: ignore[call-arg]
            fast_ma=int(str(params.get("fast_ma", 10))),
            slow_ma=int(str(params.get("slow_ma", 25))),
            macd_fast=int(str(params.get("macd_fast", 12))),
            macd_slow=int(str(params.get("macd_slow", 26))),
        )
    if strategy_id == "rsi_mean_reversion":
        return cls(  # type: ignore[call-arg]
            period=int(str(params.get("period", 14))),
            oversold=Decimal(str(params.get("oversold", "30"))),
            overbought=Decimal(str(params.get("overbought", "70"))),
        )
    if strategy_id == "donchian_breakout":
        return cls(  # type: ignore[call-arg]
            entry_period=int(str(params.get("entry_period", 20))),
            exit_period=int(str(params.get("exit_period", 10))),
        )
    if strategy_id == "bollinger_reversion":
        return cls(  # type: ignore[call-arg]
            period=int(str(params.get("period", 20))),
            num_std=Decimal(str(params.get("num_std", "2"))),
        )
    if strategy_id in ("momentum_rotation", "etf_rotation", "risk_adjusted_momentum"):
        return cls(lookback=int(str(params.get("lookback", 15))))  # type: ignore[call-arg]
    if strategy_id == "volatility_targeting":
        return cls(  # type: ignore[call-arg]
            period=int(str(params.get("period", 20))),
            max_annual_vol=Decimal(str(params.get("max_annual_vol", "0.35"))),
        )
    if strategy_id == "multi_timeframe_trend":
        return cls(  # type: ignore[call-arg]
            daily_ma=int(str(params.get("daily_ma", 5))),
            weekly_step=int(str(params.get("weekly_step", 5))),
            weekly_ma=int(str(params.get("weekly_ma", 4))),
        )
    if strategy_id == "market_regime_filter":
        return cls(  # type: ignore[call-arg]
            ma_period=int(str(params.get("ma_period", 20))),
            vol_period=int(str(params.get("vol_period", 20))),
        )
    if strategy_id == "pairs_trading_zscore":
        return cls(  # type: ignore[call-arg]
            window=int(str(params.get("window", 15))),
            entry_z=float(str(params.get("entry_z", 1.5))),
        )
    if strategy_id == "linear_alpha_model":
        return cls(  # type: ignore[call-arg]
            mom_period=int(str(params.get("mom_period", 5))),
            rev_period=int(str(params.get("rev_period", 10))),
            train_window=int(str(params.get("train_window", 15))),
            ridge_lambda=Decimal(str(params.get("ridge_lambda", "1.0"))),
            entry_threshold=Decimal(str(params.get("entry_threshold", "0.001"))),
        )
    return cls()


@dataclass(frozen=True)
class CandidateEvaluation:
    strategy_id: str
    params: dict[str, object]
    is_return_pct: Decimal
    oos_return_pct: Decimal
    stress_2x_return_pct: Decimal
    oos_max_drawdown_pct: Decimal
    passed_risk_gate: bool
    rejection_reason: str
    trades_executed: int = 0


@dataclass
class StrategyLifecycleRecord:
    strategy_id: str
    version: str
    state: AutonomousStrategyState = AutonomousStrategyState.DRAFT
    history: list[dict[str, str]] = field(default_factory=list)

    def transition(self, next_state: AutonomousStrategyState, reason: str) -> None:
        self.history.append(
            {
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "from": self.state.value,
                "to": next_state.value,
                "reason": reason,
            }
        )
        self.state = next_state


@dataclass(frozen=True)
class AutonomousResearchOutcome:
    workflow_id: str
    research_goal: str
    roles_executed: tuple[str, ...]
    lifecycle_state: AutonomousStrategyState
    verdict: str
    selected_strategy_id: str | None
    selected_params: dict[str, object]
    candidates_evaluated: tuple[CandidateEvaluation, ...]
    data_quality_score: Decimal
    is_return_pct: Decimal
    oos_return_pct: Decimal
    stress_2x_return_pct: Decimal
    model_is_mock: bool
    summary: str


class AutonomousResearchWorkflow:
    """Executes model-driven structured strategy proposals (no arbitrary code exec)."""

    def __init__(self, model_provider: ModelProvider) -> None:
        self._model = model_provider

    def run_cycle(
        self,
        workflow_id: str,
        symbol: str,
        bars: tuple[NormalizedBar, ...],
        split_date: date,
        research_goal: str = "Evaluate momentum and trend strategies under drawdown cap",
        min_oos_return_pct: Decimal = Decimal("0.00"),
        max_oos_drawdown_pct: Decimal = Decimal("-15.00"),
        lot_size: int | None = None,
    ) -> AutonomousResearchOutcome:
        lifecycle = StrategyLifecycleRecord(strategy_id=f"AI-{workflow_id}", version="2.1.0")
        lifecycle.transition(AutonomousStrategyState.RESEARCHING, "workflow_started")

        executed: list[str] = []
        is_mock = False
        proposals_raw: list[dict[str, object]] = []
        for role in AGENT_ROLES[:5]:
            resp = self._model.generate_structured(
                role, f"Goal: {research_goal} | Symbol: {symbol}"
            )
            is_mock = is_mock or resp.is_mock
            executed.append(role)
            if role == "strategy_design_agent" and isinstance(
                resp.structured_json.get("proposals"), list
            ):
                proposals_raw = resp.structured_json["proposals"]  # type: ignore[assignment]

        _, _, qa = DataQualityValidator().validate(bars)
        if qa.quality_score < Decimal("90.00"):
            lifecycle.transition(AutonomousStrategyState.REJECTED, "insufficient_data_quality")
            return AutonomousResearchOutcome(
                workflow_id=workflow_id,
                research_goal=research_goal,
                roles_executed=tuple(executed),
                lifecycle_state=lifecycle.state,
                verdict="REJECTED_DATA_QUALITY_INSUFFICIENT",
                selected_strategy_id=None,
                selected_params={},
                candidates_evaluated=(),
                data_quality_score=qa.quality_score,
                is_return_pct=Decimal("0.00"),
                oos_return_pct=Decimal("0.00"),
                stress_2x_return_pct=Decimal("0.00"),
                model_is_mock=is_mock,
                summary="Rejected: dataset quality score below 90.00.",
            )

        is_bars = tuple(b for b in bars if b.market_date <= split_date)
        oos_bars = tuple(b for b in bars if b.market_date > split_date)
        if len(is_bars) < 20 or len(oos_bars) < 10:
            lifecycle.transition(AutonomousStrategyState.REJECTED, "insufficient_is_oos_bars")
            return AutonomousResearchOutcome(
                workflow_id=workflow_id,
                research_goal=research_goal,
                roles_executed=tuple(executed),
                lifecycle_state=lifecycle.state,
                verdict="INCONCLUSIVE_INSUFFICIENT_SAMPLE",
                selected_strategy_id=None,
                selected_params={},
                candidates_evaluated=(),
                data_quality_score=qa.quality_score,
                is_return_pct=Decimal("0.00"),
                oos_return_pct=Decimal("0.00"),
                stress_2x_return_pct=Decimal("0.00"),
                model_is_mock=is_mock,
                summary="Rejected: insufficient IS/OOS sample length.",
            )

        inferred_ccy = (
            bars[0].currency
            if bars
            else (Currency.HKD if symbol.upper().endswith(".HK") else Currency.USD)
        )
        inferred_market = (
            bars[0].market if bars else (Market.HK if inferred_ccy == Currency.HKD else Market.US)
        )
        effective_lot_size = (
            lot_size if lot_size is not None else (100 if inferred_market == Market.HK else 1)
        )
        init_cash = Decimal("500000.00") if inferred_ccy == Currency.HKD else Decimal("100000.00")
        eng_base = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.BASE),
            lot_sizes={symbol: effective_lot_size},
        )
        eng_2x = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.STRESS_2X),
            lot_sizes={symbol: effective_lot_size},
        )

        evals: list[CandidateEvaluation] = []
        for prop in proposals_raw:
            sid = str(prop.get("strategy_id", ""))
            params_obj = prop.get("params", {})
            params = params_obj if isinstance(params_obj, dict) else {}
            try:
                strat = instantiate_safe_proposal(sid, params)
            except Exception as exc:
                evals.append(
                    CandidateEvaluation(
                        sid,
                        params,
                        Decimal("0"),
                        Decimal("0"),
                        Decimal("0"),
                        Decimal("0"),
                        False,
                        str(exc),
                        trades_executed=0,
                    )
                )
                continue
            is_r = eng_base.run(
                {symbol: is_bars},
                strat,
                {inferred_ccy: init_cash},
                base_currency=inferred_ccy,
            )
            oos_r = eng_base.run(
                {symbol: oos_bars},
                strat,
                {inferred_ccy: init_cash},
                base_currency=inferred_ccy,
            )
            st_r = eng_2x.run(
                {symbol: oos_bars},
                strat,
                {inferred_ccy: init_cash},
                base_currency=inferred_ccy,
            )

            oos_trades = sum(1 for o in oos_r.orders if o.status in ("FILLED", "PARTIALLY_FILLED"))
            is_trades = sum(1 for o in is_r.orders if o.status in ("FILLED", "PARTIALLY_FILLED"))
            total_trades = is_trades + oos_trades
            reasons: list[str] = []
            is_ret = is_r.metrics.cumulative_return_pct if is_r.metrics.cumulative_return_pct is not None else Decimal("0.0000")
            oos_ret = oos_r.metrics.cumulative_return_pct if oos_r.metrics.cumulative_return_pct is not None else Decimal("0.0000")
            st_ret = st_r.metrics.cumulative_return_pct if st_r.metrics.cumulative_return_pct is not None else Decimal("0.0000")
            oos_mdd = oos_r.metrics.max_drawdown_pct if oos_r.metrics.max_drawdown_pct is not None else Decimal("0.0000")
            if oos_trades <= 0:
                reasons.append("NO_TRADES_EXECUTED")
            if oos_r.metrics.cumulative_return_pct is not None and oos_ret < min_oos_return_pct:
                reasons.append("OOS_BELOW_THRESHOLD")
            if st_r.metrics.cumulative_return_pct is not None and st_ret < Decimal("-2.00"):
                reasons.append("STRESS_2X_FAILED")
            if oos_r.metrics.max_drawdown_pct is not None and oos_mdd < max_oos_drawdown_pct:
                reasons.append("MAX_DRAWDOWN_BREACHED")
            evals.append(
                CandidateEvaluation(
                    strategy_id=sid,
                    params=params,
                    is_return_pct=is_ret,
                    oos_return_pct=oos_ret,
                    stress_2x_return_pct=st_ret,
                    oos_max_drawdown_pct=oos_mdd,
                    passed_risk_gate=len(reasons) == 0,
                    rejection_reason=";".join(reasons),
                    trades_executed=total_trades,
                )
            )

        executed.append("backtest_experiment_agent")
        lifecycle.transition(
            AutonomousStrategyState.BACKTESTED, f"evaluated_{len(evals)}_proposals"
        )

        for role in AGENT_ROLES[6:]:
            self._model.generate_structured(role, f"Audit {len(evals)} candidates for {symbol}")
            executed.append(role)

        passing = [e for e in evals if e.passed_risk_gate]
        if passing:
            winner = max(passing, key=lambda e: e.oos_return_pct)
            lifecycle.transition(
                AutonomousStrategyState.VALIDATED, f"selected:{winner.strategy_id}"
            )
            return AutonomousResearchOutcome(
                workflow_id=workflow_id,
                research_goal=research_goal,
                roles_executed=tuple(executed),
                lifecycle_state=lifecycle.state,
                verdict="VALIDATED_FOR_LOCAL_PAPER_ONLY",
                selected_strategy_id=winner.strategy_id,
                selected_params=winner.params,
                candidates_evaluated=tuple(evals),
                data_quality_score=qa.quality_score,
                is_return_pct=winner.is_return_pct,
                oos_return_pct=winner.oos_return_pct,
                stress_2x_return_pct=winner.stress_2x_return_pct,
                model_is_mock=is_mock,
                summary=(
                    f"Selected {winner.strategy_id} from {len(evals)} proposals (MOCK={is_mock})."
                ),
            )

        best_failed = max(evals, key=lambda e: e.oos_return_pct) if evals else None
        lifecycle.transition(AutonomousStrategyState.REJECTED, "all_candidates_rejected")
        return AutonomousResearchOutcome(
            workflow_id=workflow_id,
            research_goal=research_goal,
            roles_executed=tuple(executed),
            lifecycle_state=lifecycle.state,
            verdict="REJECTED_ALL_CANDIDATES_FAILED_GATES",
            selected_strategy_id=None,
            selected_params={},
            candidates_evaluated=tuple(evals),
            data_quality_score=qa.quality_score,
            is_return_pct=best_failed.is_return_pct if best_failed else Decimal("0.00"),
            oos_return_pct=best_failed.oos_return_pct if best_failed else Decimal("0.00"),
            stress_2x_return_pct=best_failed.stress_2x_return_pct
            if best_failed
            else Decimal("0.00"),
            model_is_mock=is_mock,
            summary=f"All {len(evals)} proposals rejected by OOS/risk gates (MOCK={is_mock}).",
        )
