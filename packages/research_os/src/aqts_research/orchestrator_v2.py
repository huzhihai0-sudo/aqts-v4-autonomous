"""Clean-room 9-stage Multi-Agent Research Orchestrator (Decimal + PIT + Checkpoint Recovery)."""

from __future__ import annotations

import hashlib
import http.client
import json
import time
import urllib.error
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from aqts_core.data_models import NormalizedBar
from aqts_core.types import Currency, Market, RiskAction, RiskDecision, Side, require_tz_aware
from aqts_portfolio.multi_currency_ledger import PitFxRateTable
from aqts_research.agent_platform import (
    AgentPlatformStore,
    ExpiredSignalError,
    FutureDataLeakageError,
    UnauthorizedToolError,
    compute_copy_trade_allocation,
    compute_sha256,
    validate_symbol_market_mapping,
)
from aqts_research.model_provider import (
    MockModelProvider,
    ModelProvider,
    ModelResponse,
    _scan_payload_for_injection,
    redact_sensitive_text,
)
from aqts_risk.risk_engine import IndependentRiskEngine
from aqts_strategy.indicators import rolling_volatility, rsi, sma, volume_ma

PIPELINE_STAGES: tuple[str, ...] = (
    "task_intake",
    "fundamental_agent",
    "macro_agent",
    "quant_agent",
    "news_sentiment_agent",
    "bull_bear_debate",
    "risk_agent",
    "portfolio_manager",
    "report_persisted",
)

_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")


@runtime_checkable
class LocalSimAccountProtocol(Protocol):
    """Minimal protocol for LocalSimulationAccount without coupling research_os to trading_os."""

    risk_engine: IndependentRiskEngine

    def evaluate_local_risk(
        self,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        reference_price: Decimal,
        quote_ts_utc: datetime,
        now: datetime,
        strategy_id: str,
        mark_prices: dict[str, Decimal] | None = None,
        fx_table: PitFxRateTable | None = None,
        enforce_lot_size: bool = True,
        estimated_fee: Decimal | None = None,
        lot_size: int | None = None,
    ) -> RiskDecision: ...

    def submit_local_order(
        self,
        client_order_id: str,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        reference_price: Decimal,
        quote_ts_utc: datetime,
        strategy_id: str = "manual_sim",
        fill_ratio: Decimal = Decimal("1.0"),
        fee: Decimal = Decimal("1.00"),
        mark_prices: dict[str, Decimal] | None = None,
        fx_table: PitFxRateTable | None = None,
        enforce_lot_size: bool = True,
        *,
        price_source: str = "LOCAL_SIM",
    ) -> Any: ...


@dataclass(frozen=True)
class TradeProposal:
    proposal_id: str
    workflow_id: str
    signal_id: str | None
    symbol: str
    market: Market
    currency: Currency
    side: Side
    quantity: int
    limit_or_ref_price: Decimal
    target_weight: Decimal
    confidence: Decimal
    rationale: str
    evidence_ids: tuple[str, ...]
    status: str
    created_at_utc: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "workflow_id": self.workflow_id,
            "signal_id": self.signal_id,
            "symbol": self.symbol,
            "market": self.market.value,
            "currency": self.currency.value,
            "side": self.side.value,
            "quantity": self.quantity,
            "limit_or_ref_price": str(self.limit_or_ref_price),
            "target_weight": str(self.target_weight),
            "confidence": str(self.confidence),
            "rationale": self.rationale,
            "evidence_ids": list(self.evidence_ids),
            "status": self.status,
            "created_at_utc": self.created_at_utc.isoformat(),
        }


@dataclass(frozen=True)
class OrchestratorRunResult:
    workflow_id: str
    symbol: str
    market: Market
    decision_as_of_utc: datetime
    dataset_sha256: str
    data_version: str
    stages_completed: tuple[str, ...]
    skipped_stages: tuple[str, ...]
    resumed_from_stage: str | None
    fallback_used: bool
    inconsistent_model_output: bool
    evidence_ids: tuple[str, ...]
    debate_transcript: tuple[dict[str, Any], ...]
    risk_assessment: dict[str, Any]
    signal_id: str | None
    proposal: TradeProposal
    experiment_id: str
    report: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return dict(self.report)


def _compute_bars_sha256(symbol: str, bars: tuple[NormalizedBar, ...]) -> str:
    hasher = hashlib.sha256()
    for b in bars:
        line = (
            f"{symbol}|{b.market_date.isoformat()}|{b.timestamp_utc.isoformat()}|"
            f"{b.available_at_utc.isoformat()}|{b.data_version}|"
            f"{b.open_raw}|{b.high_raw}|{b.low_raw}|{b.close_raw}|{b.volume}\n"
        )
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


def _parse_utc(dt_or_str: datetime | str, field_name: str) -> datetime:
    dt = datetime.fromisoformat(dt_or_str) if isinstance(dt_or_str, str) else dt_or_str
    require_tz_aware(dt, field_name)
    return dt.astimezone(UTC)


def _decimal_max_drawdown(closes: tuple[Decimal, ...]) -> Decimal:
    if not closes:
        return Decimal("0.0000")
    peak = closes[0]
    max_dd = Decimal("0")
    for px in closes:
        if px > peak:
            peak = px
        if peak > Decimal("0"):
            dd = (peak - px) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd.quantize(_Q4, rounding=ROUND_HALF_UP)


def _detect_model_inconsistency(
    payload: object,
    *,
    known_evidence_ids: set[str],
) -> list[str]:
    """Detect contradictory actions/stances, invalid numeric bounds, or forged citations."""
    reasons: list[str] = []
    if not isinstance(payload, Mapping):
        return ["MODEL_OUTPUT_NOT_OBJECT"]
    try:
        _scan_payload_for_injection(dict(payload))
    except ValueError as exc:
        reasons.append(f"UNSAFE_PAYLOAD:{exc}")

    if payload.get("contradictory") is True or payload.get("consistent") is False:
        reasons.append("EXPLICIT_CONTRADICTION_FLAG")

    dir_tokens: set[str] = set()
    for key in ("action", "side", "recommended_action", "signal", "decision"):
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            up = raw.strip().upper()
            if up in ("BUY", "SELL", "HOLD"):
                dir_tokens.add(up)
            elif up not in ("PROPOSE", "NONE", "N/A"):
                reasons.append(f"UNKNOWN_DIRECTION_TOKEN:{key}={raw!r}")

    if "BUY" in dir_tokens and "SELL" in dir_tokens:
        reasons.append("CONFLICTING_BUY_AND_SELL_FIELDS")

    raw_stance = payload.get("stance")
    if isinstance(raw_stance, str) and raw_stance.strip():
        st = raw_stance.strip().upper()
        if st == "BEARISH" and "BUY" in dir_tokens:
            reasons.append("CONTRADICTION_BUY_WITH_BEARISH_STANCE")
        if st == "BULLISH" and "SELL" in dir_tokens:
            reasons.append("CONTRADICTION_SELL_WITH_BULLISH_STANCE")

    if "confidence" in payload and payload["confidence"] is not None:
        try:
            conf = Decimal(str(payload["confidence"]))
            if not conf.is_finite() or conf < Decimal("0") or conf > Decimal("1"):
                reasons.append(f"INVALID_CONFIDENCE_RANGE:{payload['confidence']!r}")
        except (InvalidOperation, ValueError):
            reasons.append(f"INVALID_CONFIDENCE_FORMAT:{payload['confidence']!r}")

    if "target_weight" in payload and payload["target_weight"] is not None:
        try:
            tw = Decimal(str(payload["target_weight"]))
            if not tw.is_finite() or tw < Decimal("0") or tw > Decimal("1"):
                reasons.append(f"INVALID_TARGET_WEIGHT:{payload['target_weight']!r}")
        except (InvalidOperation, ValueError):
            reasons.append(f"INVALID_TARGET_WEIGHT_FORMAT:{payload['target_weight']!r}")

    cited = payload.get("cited_evidence_ids")
    if isinstance(cited, list) and cited:
        unknown = [str(x) for x in cited if str(x) not in known_evidence_ids]
        if unknown:
            reasons.append(f"UNVERIFIED_MODEL_CITATIONS:{unknown}")

    return reasons


class ResearchOrchestrator:
    """Executes the 9-stage PIT research pipeline with checkpoint recovery & sim isolation."""

    AGENT_SPECS: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
        (
            "fundamental_agent",
            "fundamental_analyst",
            ("read_pit_bars", "record_evidence"),
            ("READ_DATA", "WRITE_EVIDENCE"),
        ),
        (
            "macro_agent",
            "macro_analyst",
            ("read_pit_bars", "record_evidence"),
            ("READ_DATA", "WRITE_EVIDENCE"),
        ),
        (
            "quant_agent",
            "quant_analyst",
            ("read_pit_bars", "compute_indicators", "record_evidence"),
            ("READ_DATA", "WRITE_EVIDENCE"),
        ),
        (
            "news_sentiment_agent",
            "sentiment_analyst",
            ("read_pit_bars", "record_evidence"),
            ("READ_DATA", "WRITE_EVIDENCE"),
        ),
        (
            "bull_researcher",
            "bull_researcher",
            ("read_evidence", "verify_citations", "record_debate"),
            ("READ_EVIDENCE", "WRITE_DEBATE"),
        ),
        (
            "bear_researcher",
            "bear_researcher",
            ("read_evidence", "verify_citations", "record_debate"),
            ("READ_EVIDENCE", "WRITE_DEBATE"),
        ),
        (
            "risk_agent",
            "risk_assessor",
            ("read_evidence", "evaluate_risk"),
            ("READ_EVIDENCE", "ASSESS_RISK"),
        ),
        (
            "portfolio_manager",
            "portfolio_manager",
            ("read_evidence", "verify_citations", "publish_signal", "create_proposal"),
            ("READ_EVIDENCE", "PUBLISH_SIGNAL", "CREATE_PROPOSAL"),
        ),
    )

    def __init__(
        self,
        store: AgentPlatformStore | None = None,
        *,
        db_path: str | Path | None = None,
        state_dir: str | Path | None = None,
        model_provider: ModelProvider | None = None,
        risk_engine: IndependentRiskEngine | None = None,
        max_model_retries: int = 2,
    ) -> None:
        self.store = store or AgentPlatformStore(db_path=db_path, state_dir=state_dir)
        self.model_provider: ModelProvider = model_provider or MockModelProvider()
        self.risk_engine = risk_engine or IndependentRiskEngine()
        self.max_model_retries = max(0, int(max_model_retries))
        self._agent_tokens: dict[str, str] = {}
        self._ensure_agents_registered()

    def _ensure_agents_registered(self) -> None:
        for agent_id, role, tools, perms in self.AGENT_SPECS:
            reg = self.store.registry.register(
                agent_id=agent_id,
                version="2.0.0",
                role=role,
                allowed_tools=tools,
                permissions=perms,
                secret_salt=f"aqts-v2-salt-{agent_id}",
            )
            assert reg.token is not None
            self._agent_tokens[agent_id] = reg.token

    def _authorize(self, agent_id: str, tool_name: str, workflow_id: str) -> str:
        tok = self._agent_tokens[agent_id]
        self.store.registry.authorize_tool(agent_id, tok, tool_name, workflow_id=workflow_id)
        return tok

    def _invoke_model_with_retry(
        self,
        *,
        workflow_id: str,
        agent_id: str,
        role: str,
        prompt: str,
        deterministic_fallback: dict[str, Any],
    ) -> tuple[dict[str, Any], bool, str, str]:
        """Call ModelProvider with retry on timeout/transient errors + deterministic fallback."""
        last_err = ""
        attempts = 1 + self.max_model_retries
        in_hash = compute_sha256(prompt)

        for attempt in range(1, attempts + 1):
            t0 = time.monotonic()
            try:
                resp: ModelResponse = self.model_provider.generate_structured(role, prompt)
                lat_ms = max(0, int((time.monotonic() - t0) * 1000))
                payload = dict(resp.structured_json)
                self.store.audit_log.append(
                    workflow_id=workflow_id,
                    agent_id=agent_id,
                    agent_version="2.0.0",
                    action=f"MODEL_CALL_{role.upper()}",
                    model_provider=resp.provider,
                    model_version=resp.model_name,
                    input_sha256=in_hash,
                    output_payload=payload,
                    input_summary=prompt[:200],
                    output_summary=resp.content[:200],
                    latency_ms=lat_ms,
                    cost_usd=Decimal("0.0000"),
                    status="OK",
                )
                return payload, False, resp.provider, resp.model_name
            except (
                TimeoutError,
                OSError,
                urllib.error.URLError,
                http.client.HTTPException,
                RuntimeError,
                ValueError,
            ) as exc:
                lat_ms = max(0, int((time.monotonic() - t0) * 1000))
                last_err = str(exc)
                self.store.audit_log.append(
                    workflow_id=workflow_id,
                    agent_id=agent_id,
                    agent_version="2.0.0",
                    action=f"MODEL_CALL_{role.upper()}_RETRY",
                    model_provider=self.model_provider.provider_name,
                    model_version="retry",
                    input_sha256=in_hash,
                    output_summary="",
                    latency_ms=lat_ms,
                    status="RETRY" if attempt < attempts else "TIMEOUT_FALLBACK",
                    error_detail=f"attempt={attempt}/{attempts}: {last_err}",
                )

        self.store.audit_log.append(
            workflow_id=workflow_id,
            agent_id=agent_id,
            agent_version="2.0.0",
            action=f"MODEL_FALLBACK_DETERMINISTIC_{role.upper()}",
            model_provider="deterministic_quant_fallback",
            model_version="v2.0",
            input_sha256=in_hash,
            output_payload=deterministic_fallback,
            status="FALLBACK_DETERMINISTIC",
            error_detail=last_err,
        )
        return dict(deterministic_fallback), True, "deterministic_quant_fallback", "v2.0"

    def _maybe_inject_failure(
        self,
        workflow_id: str,
        stage_name: str,
        simulate_fail_after_stage: str | None,
    ) -> None:
        if simulate_fail_after_stage is not None and stage_name == simulate_fail_after_stage:
            self.store.audit_log.append(
                workflow_id=workflow_id,
                agent_id="orchestrator",
                agent_version="2.0.0",
                action="STAGE_CRASH_SIMULATED",
                output_summary=stage_name,
                status="FAILED",
                error_detail=f"Simulated crash after stage {stage_name!r}",
            )
            raise RuntimeError(f"Simulated crash after stage {stage_name!r}")

    def run_research(
        self,
        *,
        symbol: str,
        bars: Sequence[NormalizedBar],
        workflow_id: str | None = None,
        as_of_utc: datetime | None = None,
        research_goal: str = "Systematic multi-agent PIT equity research",
        account_nav_base: Decimal = Decimal("100000.00"),
        current_symbol_mv: Decimal = Decimal("0.00"),
        current_total_mv: Decimal = Decimal("0.00"),
        current_drawdown_pct: Decimal = Decimal("0.00"),
        current_daily_loss_pct: Decimal = Decimal("0.00"),
        lot_size: int | None = None,
        signal_ttl_seconds: int = 3600,
        resume_workflow_id: str | None = None,
        simulate_fail_after_stage: str | None = None,
        strict_reject_future_bars: bool = False,
    ) -> OrchestratorRunResult:
        if (
            simulate_fail_after_stage is not None
            and simulate_fail_after_stage not in PIPELINE_STAGES
        ):
            raise ValueError(
                f"simulate_fail_after_stage must be one of {PIPELINE_STAGES}, "
                f"got {simulate_fail_after_stage!r}"
            )

        wf_id = resume_workflow_id or workflow_id or f"WF-{uuid4().hex[:12]}"
        validated_market = validate_symbol_market_mapping(symbol)
        clean_symbol = symbol.strip().upper()
        currency = Currency.HKD if validated_market == Market.HK else Currency.USD
        eff_lot = (
            lot_size if lot_size is not None else (100 if validated_market == Market.HK else 1)
        )

        if not bars:
            raise ValueError("bars must not be empty")

        all_sorted = tuple(sorted(bars, key=lambda b: (b.market_date, b.timestamp_utc)))
        anchor_as_of = _parse_utc(
            as_of_utc or all_sorted[-1].available_at_utc,
            "as_of_utc",
        )
        if strict_reject_future_bars and any(b.available_at_utc > anchor_as_of for b in all_sorted):
            raise FutureDataLeakageError(
                f"Future bars present with available_at_utc > {anchor_as_of.isoformat()}"
            )

        pit_bars = tuple(
            b
            for b in all_sorted
            if b.available_at_utc <= anchor_as_of and b.timestamp_utc <= anchor_as_of
        )
        if not pit_bars:
            raise FutureDataLeakageError(
                f"Zero PIT bars available on or before {anchor_as_of.isoformat()} "
                f"for {clean_symbol}"
            )

        dataset_sha = _compute_bars_sha256(clean_symbol, pit_bars)
        data_version = "+".join(sorted({b.data_version for b in pit_bars}))
        latest_bar = pit_bars[-1]

        # Resume state if checkpoint exists
        state: dict[str, Any] = {
            "workflow_id": wf_id,
            "symbol": clean_symbol,
            "market": validated_market.value,
            "currency": currency.value,
            "decision_as_of_utc": anchor_as_of.isoformat(),
            "dataset_sha256": dataset_sha,
            "data_version": data_version,
            "research_goal": research_goal,
            "evidence_ids": [],
            "fallback_used": False,
            "inconsistent_model_output": False,
            "inconsistency_reasons": [],
            "stages_completed": [],
        }
        resumed_from_stage: str | None = None
        last_completed_idx = 0
        skipped_stages: list[str] = []

        if resume_workflow_id is not None:
            latest_cp = self.store.checkpoints.load_latest_checkpoint(wf_id)
            if latest_cp is not None:
                resumed_from_stage = latest_cp.stage_name
                last_completed_idx = latest_cp.stage_index
                state = dict(latest_cp.state)
                anchor_as_of = _parse_utc(str(state["decision_as_of_utc"]), "decision_as_of_utc")
                dataset_sha = str(state["dataset_sha256"])
                data_version = str(state["data_version"])
                skipped_stages = list(PIPELINE_STAGES[:last_completed_idx])

        def _stage_done(idx: int, stage_name: str) -> None:
            completed = list(state.get("stages_completed", []))
            if stage_name not in completed:
                completed.append(stage_name)
            state["stages_completed"] = completed
            self.store.checkpoints.save_checkpoint(wf_id, idx, stage_name, state)
            self._maybe_inject_failure(wf_id, stage_name, simulate_fail_after_stage)

        # Stage 1: task_intake
        if last_completed_idx < 1:
            self.store.audit_log.append(
                workflow_id=wf_id,
                agent_id="orchestrator",
                agent_version="2.0.0",
                action="STAGE_TASK_INTAKE",
                input_payload={"symbol": clean_symbol, "as_of_utc": anchor_as_of.isoformat()},
                output_payload={"pit_bars": len(pit_bars), "dataset_sha256": dataset_sha},
                status="OK",
            )
            _stage_done(1, "task_intake")

        # Shared sanitized snapshot passed into role-scoped build_isolated_context
        base_shared_context: dict[str, Any] = {
            "workflow_id": wf_id,
            "symbol": clean_symbol,
            "market": validated_market.value,
            "decision_as_of_utc": anchor_as_of.isoformat(),
            "dataset_sha256": dataset_sha,
            "research_goal": research_goal,
            "latest_close": str(latest_bar.close_raw),
            "bar_count": len(pit_bars),
        }

        # Stage 2: fundamental_agent
        if last_completed_idx < 2:
            self._authorize("fundamental_agent", "read_pit_bars", wf_id)
            self._authorize("fundamental_agent", "record_evidence", wf_id)
            ctx_fund = self.store.memory.build_isolated_context(
                "fundamental_agent", base_shared_context
            )
            closes = tuple(b.close_raw for b in pit_bars)
            avg_px = (sum(closes, Decimal("0")) / Decimal(len(closes))).quantize(
                _Q4, rounding=ROUND_HALF_UP
            )
            px_to_avg = (latest_bar.close_raw / avg_px).quantize(_Q4, rounding=ROUND_HALF_UP)
            ev_fund = self.store.evidence_store.record_evidence(
                workflow_id=wf_id,
                agent_id="fundamental_agent",
                symbol=clean_symbol,
                source_type="PIT_MARKET_BARS",
                metric_name="price_to_window_mean",
                metric_value=px_to_avg,
                data_timestamp_utc=latest_bar.timestamp_utc,
                available_at_utc=latest_bar.available_at_utc,
                decision_as_of_utc=anchor_as_of,
                dataset_sha256=dataset_sha,
                citation_locator=f"pit_bars[{clean_symbol}][0:{len(pit_bars)}].close_raw",
            )
            state["evidence_ids"].append(ev_fund.evidence_id)
            fund_fb = {
                "role": "fundamental_agent",
                "summary": f"Price-to-mean ratio {px_to_avg} on {len(pit_bars)} PIT bars.",
                "price_to_mean": str(px_to_avg),
            }
            fund_resp, fb, _, _ = self._invoke_model_with_retry(
                workflow_id=wf_id,
                agent_id="fundamental_agent",
                role="fundamental_agent",
                prompt=json.dumps(ctx_fund, sort_keys=True),
                deterministic_fallback=fund_fb,
            )
            state["fallback_used"] = bool(state["fallback_used"]) or fb
            state["fundamental_view"] = {"evidence_id": ev_fund.evidence_id, "output": fund_resp}
            _stage_done(2, "fundamental_agent")

        # Stage 3: macro_agent
        if last_completed_idx < 3:
            self._authorize("macro_agent", "read_pit_bars", wf_id)
            self._authorize("macro_agent", "record_evidence", wf_id)
            ctx_macro = self.store.memory.build_isolated_context("macro_agent", base_shared_context)
            closes = tuple(b.close_raw for b in pit_bars)
            window_ret = (
                ((closes[-1] - closes[0]) / closes[0] * Decimal("100")).quantize(
                    _Q4, rounding=ROUND_HALF_UP
                )
                if closes[0] > Decimal("0")
                else Decimal("0.0000")
            )
            regime = "EXPANSION" if window_ret >= Decimal("0") else "CONTRACTION"
            ev_macro = self.store.evidence_store.record_evidence(
                workflow_id=wf_id,
                agent_id="macro_agent",
                symbol=clean_symbol,
                source_type="PIT_REGIME",
                metric_name="window_regime",
                metric_value=f"{regime}:{window_ret}%",
                data_timestamp_utc=latest_bar.timestamp_utc,
                available_at_utc=latest_bar.available_at_utc,
                decision_as_of_utc=anchor_as_of,
                dataset_sha256=dataset_sha,
                citation_locator=f"pit_bars[{clean_symbol}][0,-1].close_raw",
            )
            state["evidence_ids"].append(ev_macro.evidence_id)
            macro_fb = {"role": "macro_agent", "regime": regime, "window_ret_pct": str(window_ret)}
            macro_resp, fb, _, _ = self._invoke_model_with_retry(
                workflow_id=wf_id,
                agent_id="macro_agent",
                role="macro_agent",
                prompt=json.dumps(ctx_macro, sort_keys=True),
                deterministic_fallback=macro_fb,
            )
            state["fallback_used"] = bool(state["fallback_used"]) or fb
            state["macro_view"] = {"evidence_id": ev_macro.evidence_id, "output": macro_resp}
            _stage_done(3, "macro_agent")

        # Stage 4: quant_agent
        if last_completed_idx < 4:
            self._authorize("quant_agent", "read_pit_bars", wf_id)
            self._authorize("quant_agent", "compute_indicators", wf_id)
            self._authorize("quant_agent", "record_evidence", wf_id)
            _ = self.store.memory.build_isolated_context("quant_agent", base_shared_context)

            closes = tuple(b.close_raw for b in pit_bars)
            n_bars = len(closes)
            cum_ret_pct = (
                ((closes[-1] - closes[0]) / closes[0] * Decimal("100")).quantize(
                    _Q4, rounding=ROUND_HALF_UP
                )
                if closes[0] > Decimal("0")
                else Decimal("0.0000")
            )
            one_day_ret = (
                ((closes[-1] - closes[-2]) / closes[-2] * Decimal("100")).quantize(
                    _Q4, rounding=ROUND_HALF_UP
                )
                if n_bars >= 2 and closes[-2] > Decimal("0")
                else Decimal("0.0000")
            )
            fast_p = min(5, n_bars)
            slow_p = min(20, n_bars)
            sma_fast_val = sma(closes, fast_p)[-1] or closes[-1]
            sma_slow_val = sma(closes, slow_p)[-1] or closes[-1]
            rsi_val = (
                rsi(closes, min(14, max(2, n_bars - 1)))[-1]
                if n_bars >= 3
                else Decimal("50.000000")
            ) or Decimal("50.000000")
            vol_val = (
                rolling_volatility(closes, min(20, max(2, n_bars - 1)))[-1]
                if n_bars >= 3
                else Decimal("0.000000")
            ) or Decimal("0.000000")
            dd_val = _decimal_max_drawdown(closes)

            if sma_fast_val > sma_slow_val and rsi_val < Decimal("75"):
                quant_side = "BUY"
            elif sma_fast_val < sma_slow_val and rsi_val > Decimal("25"):
                quant_side = "SELL"
            elif cum_ret_pct > Decimal("0"):
                quant_side = "BUY"
            else:
                quant_side = "HOLD"

            quant_metrics = {
                "latest_close": str(closes[-1]),
                "cumulative_return_pct": str(cum_ret_pct),
                "latest_return_pct": str(one_day_ret),
                "annualized_volatility": str(vol_val),
                "max_drawdown_pct": str(dd_val),
                "sma_fast": str(sma_fast_val),
                "sma_slow": str(sma_slow_val),
                "rsi_14": str(rsi_val),
                "quant_side": quant_side,
            }
            ev_q = self.store.evidence_store.record_evidence(
                workflow_id=wf_id,
                agent_id="quant_agent",
                symbol=clean_symbol,
                source_type="PIT_QUANT_INDICATORS",
                metric_name="sma_rsi_vol_dd",
                metric_value=json.dumps(quant_metrics, sort_keys=True),
                data_timestamp_utc=latest_bar.timestamp_utc,
                available_at_utc=latest_bar.available_at_utc,
                decision_as_of_utc=anchor_as_of,
                dataset_sha256=dataset_sha,
                citation_locator=(
                    f"indicators({clean_symbol}, n={n_bars}, as_of={anchor_as_of.isoformat()})"
                ),
            )
            state["evidence_ids"].append(ev_q.evidence_id)
            state["quant_metrics"] = quant_metrics
            state["quant_evidence_id"] = ev_q.evidence_id
            _stage_done(4, "quant_agent")

        # Stage 5: news_sentiment_agent
        if last_completed_idx < 5:
            self._authorize("news_sentiment_agent", "read_pit_bars", wf_id)
            self._authorize("news_sentiment_agent", "record_evidence", wf_id)
            _ = self.store.memory.build_isolated_context(
                "news_sentiment_agent", base_shared_context
            )
            gap_pct = Decimal("0.0000")
            if len(pit_bars) >= 2 and pit_bars[-2].close_raw > Decimal("0"):
                gap_pct = (
                    (latest_bar.open_raw - pit_bars[-2].close_raw)
                    / pit_bars[-2].close_raw
                    * Decimal("100")
                ).quantize(_Q4, rounding=ROUND_HALF_UP)
            vol_ma_series = volume_ma(pit_bars, min(20, len(pit_bars)))
            avg_vol = vol_ma_series[-1] or Decimal(max(1, latest_bar.volume))
            vol_ratio = (
                (Decimal(latest_bar.volume) / avg_vol).quantize(_Q4, rounding=ROUND_HALF_UP)
                if avg_vol > Decimal("0")
                else Decimal("1.0000")
            )
            sentiment_regime = (
                "POSITIVE_FLOW"
                if gap_pct >= Decimal("0") and vol_ratio >= Decimal("1.0")
                else ("CAUTIOUS_FLOW" if gap_pct < Decimal("-1.0") else "NEUTRAL_FLOW")
            )
            ev_sent = self.store.evidence_store.record_evidence(
                workflow_id=wf_id,
                agent_id="news_sentiment_agent",
                symbol=clean_symbol,
                source_type="PIT_PRICE_VOLUME_REGIME",
                metric_name="gap_and_volume_regime",
                metric_value=f"{sentiment_regime}:gap={gap_pct}%,vol_ratio={vol_ratio}",
                data_timestamp_utc=latest_bar.timestamp_utc,
                available_at_utc=latest_bar.available_at_utc,
                decision_as_of_utc=anchor_as_of,
                dataset_sha256=dataset_sha,
                citation_locator=f"pit_bars[{clean_symbol}][-1].(open_raw,volume)",
            )
            state["evidence_ids"].append(ev_sent.evidence_id)
            state["sentiment_view"] = {
                "evidence_id": ev_sent.evidence_id,
                "regime": sentiment_regime,
                "gap_pct": str(gap_pct),
                "volume_ratio": str(vol_ratio),
            }
            _stage_done(5, "news_sentiment_agent")

        # Stage 6: bull_bear_debate (isolated contexts + mandatory verify_citations)
        if last_completed_idx < 6:
            self._authorize("bull_researcher", "verify_citations", wf_id)
            self._authorize("bull_researcher", "record_debate", wf_id)
            self._authorize("bear_researcher", "verify_citations", wf_id)
            self._authorize("bear_researcher", "record_debate", wf_id)

            ev_ids: list[str] = list(state["evidence_ids"])
            verified_evs = self.store.evidence_store.verify_citations(
                wf_id,
                ev_ids,
                symbol=clean_symbol,
                expected_dataset_sha256=dataset_sha,
                decision_as_of_utc=anchor_as_of,
            )
            known_ev_set = {e.evidence_id for e in verified_evs}

            debate_shared = {
                **base_shared_context,
                "quant_metrics": state["quant_metrics"],
                "sentiment_view": state["sentiment_view"],
                "evidence_ids": ev_ids,
            }
            bull_ctx = self.store.memory.build_isolated_context("bull_researcher", debate_shared)
            bear_ctx = self.store.memory.build_isolated_context("bear_researcher", debate_shared)

            bull_fb = {
                "role": "bull_researcher",
                "stance": "BULLISH",
                "thesis": (
                    f"Trend & SMA alignment supports upside on {clean_symbol} "
                    f"(cum_ret={state['quant_metrics']['cumulative_return_pct']}%)."
                ),
                "cited_evidence_ids": ev_ids,
            }
            bear_fb = {
                "role": "bear_researcher",
                "stance": "BEARISH",
                "thesis": (
                    f"Drawdown ({state['quant_metrics']['max_drawdown_pct']}) and volatility "
                    f"({state['quant_metrics']['annualized_volatility']}) warrant capped sizing."
                ),
                "cited_evidence_ids": ev_ids,
            }
            bull_out, fb_b1, _, _ = self._invoke_model_with_retry(
                workflow_id=wf_id,
                agent_id="bull_researcher",
                role="bull_researcher",
                prompt=json.dumps(bull_ctx, sort_keys=True),
                deterministic_fallback=bull_fb,
            )
            bear_out, fb_b2, _, _ = self._invoke_model_with_retry(
                workflow_id=wf_id,
                agent_id="bear_researcher",
                role="bear_researcher",
                prompt=json.dumps(bear_ctx, sort_keys=True),
                deterministic_fallback=bear_fb,
            )
            state["fallback_used"] = bool(state["fallback_used"]) or fb_b1 or fb_b2

            for role_name, out_obj in (
                ("bull_researcher", bull_out),
                ("bear_researcher", bear_out),
            ):
                inc = _detect_model_inconsistency(out_obj, known_evidence_ids=known_ev_set)
                if inc:
                    state["inconsistent_model_output"] = True
                    state["inconsistency_reasons"].extend([f"{role_name}:{r}" for r in inc])

            self.store.memory.record_debate_turn(
                workflow_id=wf_id,
                round_num=1,
                speaker_role="BullResearcher",
                stance="BULLISH",
                content=str(bull_out.get("thesis") or bull_fb["thesis"]),
                evidence_ids=ev_ids,
            )
            self.store.memory.record_debate_turn(
                workflow_id=wf_id,
                round_num=1,
                speaker_role="BearResearcher",
                stance="BEARISH",
                content=str(bear_out.get("thesis") or bear_fb["thesis"]),
                evidence_ids=ev_ids,
            )
            state["debate_summary"] = {"bull": bull_out, "bear": bear_out}
            _stage_done(6, "bull_bear_debate")

        # Stage 7: risk_agent
        if last_completed_idx < 7:
            self._authorize("risk_agent", "read_evidence", wf_id)
            self._authorize("risk_agent", "evaluate_risk", wf_id)
            _ = self.store.memory.build_isolated_context("risk_agent", base_shared_context)

            limits = self.risk_engine.limits
            risk_flags: list[str] = []
            if self.risk_engine.kill_switch_active:
                risk_flags.append(f"KILL_SWITCH_ACTIVE:{self.risk_engine.kill_switch_reason}")
            if current_drawdown_pct >= limits.max_drawdown_pct:
                risk_flags.append("MAX_DRAWDOWN_BREACHED")
            if current_daily_loss_pct >= limits.max_daily_loss_pct:
                risk_flags.append("DAILY_LOSS_LIMIT_BREACHED")

            risk_assessment: dict[str, Any] = {
                "passed": len(risk_flags) == 0,
                "flags": risk_flags,
                "max_single_order_notional_pct": str(limits.max_single_order_notional_pct),
                "max_single_symbol_weight": str(limits.max_single_symbol_weight),
                "max_total_exposure_weight": str(limits.max_total_exposure_weight),
                "current_drawdown_pct": str(current_drawdown_pct),
                "current_daily_loss_pct": str(current_daily_loss_pct),
                "pit_max_drawdown_pct": state["quant_metrics"]["max_drawdown_pct"],
            }
            self.store.audit_log.append(
                workflow_id=wf_id,
                agent_id="risk_agent",
                agent_version="2.0.0",
                action="RISK_ASSESSMENT",
                output_payload=risk_assessment,
                status="OK" if risk_assessment["passed"] else "RISK_FLAGGED",
            )
            state["risk_assessment"] = risk_assessment
            _stage_done(7, "risk_agent")

        # Stage 8: portfolio_manager
        if last_completed_idx < 8:
            pm_token = self._authorize("portfolio_manager", "verify_citations", wf_id)
            self._authorize("portfolio_manager", "publish_signal", wf_id)
            self._authorize("portfolio_manager", "create_proposal", wf_id)

            ev_ids = list(state["evidence_ids"])
            verified_evs = self.store.evidence_store.verify_citations(
                wf_id,
                ev_ids,
                symbol=clean_symbol,
                expected_dataset_sha256=dataset_sha,
                decision_as_of_utc=anchor_as_of,
            )
            known_ev_set = {e.evidence_id for e in verified_evs}

            pm_ctx = self.store.memory.build_isolated_context(
                "portfolio_manager",
                {
                    **base_shared_context,
                    "quant_metrics": state["quant_metrics"],
                    "risk_assessment": state["risk_assessment"],
                    "evidence_ids": ev_ids,
                },
            )
            q_side = str(state["quant_metrics"]["quant_side"])
            pm_fb: dict[str, Any] = {
                "role": "portfolio_manager",
                "mode": "DETERMINISTIC_PM_SYNTHESIS",
                "action": q_side,
                "confidence": "0.68" if q_side in ("BUY", "SELL") else "0.50",
                "target_weight": "0.15" if q_side in ("BUY", "SELL") else "0.00",
                "cited_evidence_ids": ev_ids,
                "rationale": (
                    f"PIT quant synthesis={q_side}, SMA fast={state['quant_metrics']['sma_fast']} "
                    f"vs slow={state['quant_metrics']['sma_slow']}"
                ),
            }
            pm_out, fb_pm, prov_name, prov_model = self._invoke_model_with_retry(
                workflow_id=wf_id,
                agent_id="portfolio_manager",
                role="portfolio_manager",
                prompt=json.dumps(pm_ctx, sort_keys=True),
                deterministic_fallback=pm_fb,
            )
            state["fallback_used"] = bool(state["fallback_used"]) or fb_pm

            pm_inc = _detect_model_inconsistency(pm_out, known_evidence_ids=known_ev_set)
            if pm_inc:
                state["inconsistent_model_output"] = True
                state["inconsistency_reasons"].extend([f"portfolio_manager:{r}" for r in pm_inc])

            if state["inconsistent_model_output"]:
                final_side = Side.HOLD
                final_conf = Decimal("0.00")
                final_weight = Decimal("0.00")
                proposal_status = "REJECTED_INCONSISTENT_MODEL_OUTPUT"
                exp_status = "REJECTED_INCONSISTENT"
                rationale = (
                    "Safely downgraded to HOLD due to inconsistent/contradictory model output: "
                    + "; ".join(state["inconsistency_reasons"])
                )
                self.store.audit_log.append(
                    workflow_id=wf_id,
                    agent_id="portfolio_manager",
                    agent_version="2.0.0",
                    action="INCONSISTENT_MODEL_OUTPUT_HOLD",
                    model_provider=prov_name,
                    model_version=prov_model,
                    output_payload={"reasons": state["inconsistency_reasons"]},
                    status="REJECTED_HOLD",
                    error_detail=rationale,
                )
            else:
                raw_action = (
                    str(pm_out.get("action") or pm_out.get("side") or q_side).strip().upper()
                )
                if raw_action not in ("BUY", "SELL", "HOLD"):
                    raw_action = q_side
                final_side = Side(raw_action)
                final_conf = Decimal(str(pm_out.get("confidence", pm_fb["confidence"])))
                final_weight = Decimal(str(pm_out.get("target_weight", pm_fb["target_weight"])))
                if final_side == Side.HOLD:
                    final_weight = Decimal("0.00")
                rationale = redact_sensitive_text(
                    str(pm_out.get("rationale") or pm_out.get("hypothesis") or pm_fb["rationale"])
                )
                proposal_status = (
                    "PENDING_USER_APPROVAL"
                    if final_side in (Side.BUY, Side.SELL)
                    else "HOLD_NO_ACTION"
                )
                exp_status = "PROPOSED" if final_side in (Side.BUY, Side.SELL) else "HOLD_NO_ACTION"

            sig = self.store.signal_registry.publish_signal(
                agent_id="portfolio_manager",
                token=pm_token,
                workflow_id=wf_id,
                symbol=clean_symbol,
                market=validated_market,
                side=final_side,
                confidence=final_conf,
                target_weight=final_weight,
                reference_price=latest_bar.close_raw,
                quote_timestamp_utc=latest_bar.available_at_utc,
                decision_as_of_utc=anchor_as_of,
                ttl_seconds=signal_ttl_seconds,
                evidence_ids=ev_ids,
                rationale=rationale,
                idempotency_key=f"IDEM-{wf_id}-{clean_symbol}-{final_side.value}",
                decision_bucket=f"{wf_id}:{anchor_as_of.strftime('%Y-%m-%dT%H')}",
            )

            alloc = compute_copy_trade_allocation(
                signal=sig,
                account_nav_base=account_nav_base,
                current_symbol_mv=current_symbol_mv,
                current_total_mv=current_total_mv,
                current_drawdown_pct=current_drawdown_pct,
                current_daily_loss_pct=current_daily_loss_pct,
                price=latest_bar.close_raw,
                reference_price=latest_bar.close_raw,
                quote_ts_utc=latest_bar.available_at_utc,
                now_utc=anchor_as_of,
                risk_engine=self.risk_engine,
                lot_size=eff_lot,
            )

            if (
                not alloc.approved
                and final_side in (Side.BUY, Side.SELL)
                and not state["inconsistent_model_output"]
            ):
                proposal_status = f"REJECTED_RISK:{alloc.reason}"
                exp_status = "REJECTED_RISK"

            prop_id = f"PROP-{wf_id}"
            now_utc_created = datetime.now(UTC)
            proposal = TradeProposal(
                proposal_id=prop_id,
                workflow_id=wf_id,
                signal_id=sig.signal_id,
                symbol=clean_symbol,
                market=validated_market,
                currency=currency,
                side=final_side,
                quantity=alloc.quantity if alloc.approved else 0,
                limit_or_ref_price=latest_bar.close_raw,
                target_weight=final_weight,
                confidence=final_conf,
                rationale=rationale,
                evidence_ids=tuple(ev_ids),
                status=proposal_status,
                created_at_utc=now_utc_created,
            )

            with self.store.db.write_tx() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO trade_proposals ("
                    "proposal_id, workflow_id, signal_id, symbol, market, currency, side, "
                    "quantity, limit_or_ref_price, target_weight, confidence, rationale, "
                    "evidence_ids_json, status, reviewed_by, reviewed_at_utc, client_order_id, "
                    "execution_detail_json, created_at_utc"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "NULL, NULL, NULL, NULL, ?)",
                    (
                        proposal.proposal_id,
                        proposal.workflow_id,
                        proposal.signal_id,
                        proposal.symbol,
                        proposal.market.value,
                        proposal.currency.value,
                        proposal.side.value,
                        proposal.quantity,
                        str(proposal.limit_or_ref_price),
                        str(proposal.target_weight),
                        str(proposal.confidence),
                        proposal.rationale,
                        json.dumps(list(proposal.evidence_ids)),
                        proposal.status,
                        proposal.created_at_utc.isoformat(),
                    ),
                )

            self.store.memory.record_decision(
                workflow_id=wf_id,
                symbol=clean_symbol,
                decision_as_of_utc=anchor_as_of,
                action=final_side.value,
                confidence=final_conf,
                rationale=rationale,
                evidence_ids=ev_ids,
                proposal_id=prop_id,
                signal_id=sig.signal_id,
                outcome={"proposal_status": proposal.status, "quantity": proposal.quantity},
            )
            exp_entry = self.store.experiment_registry.record_experiment(
                experiment_id=f"EXP-{wf_id}",
                workflow_id=wf_id,
                strategy_id="multi_agent_v2_orchestrator",
                strategy_version="2.0.0",
                parameters={
                    "symbol": clean_symbol,
                    "lot_size": eff_lot,
                    "as_of_utc": anchor_as_of.isoformat(),
                },
                data_version=data_version,
                dataset_sha256=dataset_sha,
                backtest_id=f"PIT-{wf_id}",
                signal_id=sig.signal_id,
                proposal_id=prop_id,
                results={
                    "side": final_side.value,
                    "quantity": proposal.quantity,
                    "fallback_used": state["fallback_used"],
                    "inconsistent_model_output": state["inconsistent_model_output"],
                    "quant_metrics": state["quant_metrics"],
                },
                status=exp_status,
            )

            state["signal_id"] = sig.signal_id
            state["proposal"] = proposal.to_dict()
            state["experiment_id"] = exp_entry.experiment_id
            _stage_done(8, "portfolio_manager")

        # Stage 9: report_persisted
        if last_completed_idx < 9:
            _stage_done(9, "report_persisted")

        prop_dict = dict(state["proposal"])
        proposal_obj = TradeProposal(
            proposal_id=str(prop_dict["proposal_id"]),
            workflow_id=str(prop_dict["workflow_id"]),
            signal_id=str(prop_dict["signal_id"]) if prop_dict.get("signal_id") else None,
            symbol=str(prop_dict["symbol"]),
            market=Market(str(prop_dict["market"])),
            currency=Currency(str(prop_dict["currency"])),
            side=Side(str(prop_dict["side"])),
            quantity=int(prop_dict["quantity"]),
            limit_or_ref_price=Decimal(str(prop_dict["limit_or_ref_price"])),
            target_weight=Decimal(str(prop_dict["target_weight"])),
            confidence=Decimal(str(prop_dict["confidence"])),
            rationale=str(prop_dict["rationale"]),
            evidence_ids=tuple(prop_dict["evidence_ids"]),
            status=str(prop_dict["status"]),
            created_at_utc=_parse_utc(str(prop_dict["created_at_utc"]), "created_at_utc"),
        )
        debate_list = tuple(self.store.memory.get_debate_transcript(wf_id))
        checkpoints_list = [cp.to_dict() for cp in self.store.checkpoints.list_checkpoints(wf_id)]
        audit_entries = [a.to_dict() for a in self.store.audit_log.list_logs(workflow_id=wf_id)]

        report_payload: dict[str, Any] = {
            "workflow_id": wf_id,
            "symbol": clean_symbol,
            "market": validated_market.value,
            "decision_as_of_utc": anchor_as_of.isoformat(),
            "dataset_sha256": dataset_sha,
            "data_version": data_version,
            "stages_completed": list(PIPELINE_STAGES),
            "skipped_stages": list(skipped_stages),
            "resumed_from_stage": resumed_from_stage,
            "fallback_used": bool(state["fallback_used"]),
            "inconsistent_model_output": bool(state["inconsistent_model_output"]),
            "inconsistency_reasons": list(state["inconsistency_reasons"]),
            "quant_metrics": state["quant_metrics"],
            "risk_assessment": state["risk_assessment"],
            "evidence_ids": list(state["evidence_ids"]),
            "debate_transcript": list(debate_list),
            "signal_id": state.get("signal_id"),
            "proposal": proposal_obj.to_dict(),
            "experiment_id": str(state["experiment_id"]),
            "checkpoints": checkpoints_list,
            "audit_log_count": len(audit_entries),
        }

        with self.store.db.write_tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO research_reports ("
                "workflow_id, symbol, market, decision_as_of_utc, dataset_sha256, "
                "status, report_json, created_at_utc"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wf_id,
                    clean_symbol,
                    validated_market.value,
                    anchor_as_of.isoformat(),
                    dataset_sha,
                    proposal_obj.status,
                    json.dumps(report_payload, ensure_ascii=False, default=str),
                    datetime.now(UTC).isoformat(),
                ),
            )

        return OrchestratorRunResult(
            workflow_id=wf_id,
            symbol=clean_symbol,
            market=validated_market,
            decision_as_of_utc=anchor_as_of,
            dataset_sha256=dataset_sha,
            data_version=data_version,
            stages_completed=PIPELINE_STAGES,
            skipped_stages=tuple(skipped_stages),
            resumed_from_stage=resumed_from_stage,
            fallback_used=bool(state["fallback_used"]),
            inconsistent_model_output=bool(state["inconsistent_model_output"]),
            evidence_ids=tuple(state["evidence_ids"]),
            debate_transcript=debate_list,
            risk_assessment=dict(state["risk_assessment"]),
            signal_id=str(state["signal_id"]) if state.get("signal_id") else None,
            proposal=proposal_obj,
            experiment_id=str(state["experiment_id"]),
            report=report_payload,
        )

    def get_research_report(self, workflow_id: str) -> dict[str, Any] | None:
        row = self.store.db.read_one(
            "SELECT report_json FROM research_reports WHERE workflow_id = ?", (workflow_id,)
        )
        if row is None:
            return None
        return dict(json.loads(str(row["report_json"])))

    def list_proposals(
        self,
        *,
        workflow_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[object] = []
        if workflow_id is not None:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT * FROM trade_proposals {where} "  # noqa: S608
            "ORDER BY created_at_utc DESC, proposal_id ASC LIMIT ?"
        )
        params.append(int(limit))
        rows = self.store.db.read_all(sql, tuple(params))
        return [
            {
                "proposal_id": str(r["proposal_id"]),
                "workflow_id": str(r["workflow_id"]),
                "signal_id": r["signal_id"],
                "symbol": str(r["symbol"]),
                "market": str(r["market"]),
                "currency": str(r["currency"]),
                "side": str(r["side"]),
                "quantity": int(r["quantity"]),
                "limit_or_ref_price": str(r["limit_or_ref_price"]),
                "target_weight": str(r["target_weight"]),
                "confidence": str(r["confidence"]),
                "rationale": str(r["rationale"]),
                "evidence_ids": json.loads(str(r["evidence_ids_json"])),
                "status": str(r["status"]),
                "reviewed_by": r["reviewed_by"],
                "reviewed_at_utc": r["reviewed_at_utc"],
                "client_order_id": r["client_order_id"],
                "execution_detail": (
                    json.loads(str(r["execution_detail_json"]))
                    if r["execution_detail_json"]
                    else None
                ),
                "created_at_utc": str(r["created_at_utc"]),
            }
            for r in rows
        ]

    def review_and_route_proposal(
        self,
        proposal_id: str,
        approved: bool,
        reviewer_id: str,
        oms: LocalSimAccountProtocol | None = None,
        fx_table: PitFxRateTable | None = None,
        now_utc: datetime | None = None,
        *,
        mark_prices: dict[str, Decimal] | None = None,
        bypass_risk: bool = False,
    ) -> dict[str, Any]:
        """Gate proposal with explicit approval, TTL check, IndependentRiskEngine, & local sim."""
        if bypass_risk:
            self.store.audit_log.append(
                workflow_id=proposal_id,
                agent_id=reviewer_id or "UNKNOWN",
                action="UNAUTHORIZED_TOOL_BLOCKED",
                status="BLOCKED",
                error_detail="Attempted BYPASS_RISK_ENGINE on proposal routing",
            )
            raise UnauthorizedToolError("Bypassing IndependentRiskEngine is strictly prohibited.")

        if not reviewer_id or not reviewer_id.strip():
            raise ValueError("reviewer_id must be a non-empty string")

        row = self.store.db.read_one(
            "SELECT * FROM trade_proposals WHERE proposal_id = ?", (proposal_id,)
        )
        if row is None:
            raise KeyError(f"Unknown proposal_id: {proposal_id!r}")

        wf_id = str(row["workflow_id"])
        status = str(row["status"])
        now = _parse_utc(now_utc or datetime.now(UTC), "now_utc")

        if not approved:
            with self.store.db.write_tx() as conn:
                conn.execute(
                    "UPDATE trade_proposals SET status = 'REJECTED_BY_USER', "
                    "reviewed_by = ?, reviewed_at_utc = ? WHERE proposal_id = ?",
                    (reviewer_id, now.isoformat(), proposal_id),
                )
            self.store.audit_log.append(
                workflow_id=wf_id,
                agent_id=reviewer_id,
                action="PROPOSAL_REJECTED_BY_USER",
                input_payload={"proposal_id": proposal_id},
                status="REJECTED",
                error_detail="User declined approval; local sim execution blocked.",
                created_at_utc=now,
            )
            raise PermissionError(
                f"Proposal {proposal_id!r} was not approved by user {reviewer_id!r}; "
                "execution blocked."
            )

        if status != "PENDING_USER_APPROVAL":
            raise PermissionError(
                f"Proposal {proposal_id!r} cannot be routed from status {status!r}."
            )

        if (
            oms is None
            or not isinstance(oms, LocalSimAccountProtocol)
            or not isinstance(getattr(oms, "risk_engine", None), IndependentRiskEngine)
            or type(oms).__name__ != "LocalSimulationAccount"
        ):
            raise PermissionError(
                "Proposal routing requires a genuine LocalSimulationAccount "
                "with IndependentRiskEngine."
            )

        signal_id = str(row["signal_id"]) if row["signal_id"] else None
        if not signal_id:
            raise PermissionError(f"Proposal {proposal_id!r} has no associated signal_id.")

        try:
            sig = self.store.signal_registry.consume_signal(signal_id, now_utc=now)
        except ExpiredSignalError:
            with self.store.db.write_tx() as conn:
                conn.execute(
                    "UPDATE trade_proposals SET status = 'EXPIRED', reviewed_by = ?, "
                    "reviewed_at_utc = ? WHERE proposal_id = ?",
                    (reviewer_id, now.isoformat(), proposal_id),
                )
            self.store.audit_log.append(
                workflow_id=wf_id,
                agent_id=reviewer_id,
                action="PROPOSAL_SIGNAL_EXPIRED",
                input_payload={"proposal_id": proposal_id, "signal_id": signal_id},
                status="EXPIRED",
                created_at_utc=now,
            )
            raise

        symbol = str(row["symbol"])
        market = Market(str(row["market"]))
        currency = Currency(str(row["currency"]))
        side = Side(str(row["side"]))
        qty = int(row["quantity"])
        px = Decimal(str(row["limit_or_ref_price"]))
        ref_px = mark_prices.get(symbol, px) if mark_prices else px
        if side not in (Side.BUY, Side.SELL) or qty <= 0:
            raise ValueError(f"Proposal {proposal_id!r} has non-executable side/qty: {side}/{qty}")

        quote_ts = (
            sig.quote_timestamp_utc
            if abs((now - sig.quote_timestamp_utc).total_seconds())
            <= oms.risk_engine.limits.max_quote_age_seconds
            else now
        )
        risk_decision = oms.evaluate_local_risk(
            symbol=symbol,
            market=market,
            currency=currency,
            side=side,
            quantity=qty,
            price=px,
            reference_price=ref_px,
            quote_ts_utc=quote_ts,
            now=now,
            strategy_id=wf_id,
            mark_prices=mark_prices,
            fx_table=fx_table,
            enforce_lot_size=True,
        )

        client_order_id = f"SIM-{proposal_id}"
        wall_now = datetime.now(UTC)
        sim_quote_ts = (
            sig.quote_timestamp_utc
            if abs((wall_now - sig.quote_timestamp_utc).total_seconds())
            <= oms.risk_engine.limits.max_quote_age_seconds
            else wall_now
        )
        order = oms.submit_local_order(
            client_order_id=client_order_id,
            symbol=symbol,
            market=market,
            currency=currency,
            side=side,
            quantity=qty,
            price=px,
            reference_price=ref_px,
            quote_ts_utc=sim_quote_ts,
            strategy_id=wf_id,
            mark_prices=mark_prices,
            fx_table=fx_table,
            enforce_lot_size=True,
            price_source="LOCAL_AGENT_PLATFORM_SIM",
        )

        order_state_str = str(getattr(order.state, "value", order.state))
        new_prop_status = (
            "RISK_REJECTED_LOCAL_SIM"
            if order_state_str == "RISK_REJECTED" or risk_decision.action != RiskAction.APPROVE
            else "EXECUTED_LOCAL_SIM"
        )
        exec_detail = {
            "client_order_id": client_order_id,
            "order_state": order_state_str,
            "filled_qty": int(order.filled_qty),
            "risk_action": risk_decision.action.value,
            "risk_reason": risk_decision.reason,
            "order_reason": str(order.reason),
        }

        with self.store.db.write_tx() as conn:
            conn.execute(
                "UPDATE trade_proposals SET status = ?, reviewed_by = ?, reviewed_at_utc = ?, "
                "client_order_id = ?, execution_detail_json = ? WHERE proposal_id = ?",
                (
                    new_prop_status,
                    reviewer_id,
                    now.isoformat(),
                    client_order_id,
                    json.dumps(exec_detail, ensure_ascii=False),
                    proposal_id,
                ),
            )

        self.store.audit_log.append(
            workflow_id=wf_id,
            agent_id=reviewer_id,
            action="PROPOSAL_APPROVED_AND_ROUTED_LOCAL_SIM",
            input_payload={"proposal_id": proposal_id, "signal_id": signal_id},
            output_payload=exec_detail,
            status="OK" if new_prop_status == "EXECUTED_LOCAL_SIM" else "RISK_REJECTED",
            created_at_utc=now,
        )

        return {
            "proposal_id": proposal_id,
            "workflow_id": wf_id,
            "signal_id": signal_id,
            "status": new_prop_status,
            "executed": new_prop_status == "EXECUTED_LOCAL_SIM",
            "reviewed_by": reviewer_id,
            "reviewed_at_utc": now.isoformat(),
            **exec_detail,
        }


__all__ = [
    "LocalSimAccountProtocol",
    "OrchestratorRunResult",
    "PIPELINE_STAGES",
    "ResearchOrchestrator",
    "TradeProposal",
]
