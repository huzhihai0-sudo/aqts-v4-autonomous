"""Safe declarative JSON DSL strategy compiler and PIT-strict runtime (zero Python exec/eval)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Market, Side, Signal
from aqts_strategy.builtins import _assert_pit, _closes
from aqts_strategy.indicators import bollinger_bands, ema, macd, roc, rsi, sma
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata

DSL_SCHEMA_VERSION: Literal["aqts-dsl-v1"] = "aqts-dsl-v1"

_FORBIDDEN_CODE_FRAGMENTS = (
    "__import__",
    "eval(",
    "exec(",
    "compile(",
    "globals(",
    "locals(",
    "open(",
    "subprocess",
    "os.system",
    "<script",
)


class IndicatorName(StrEnum):
    CLOSE = "CLOSE"
    VOLUME = "VOLUME"
    SMA = "SMA"
    EMA = "EMA"
    RSI = "RSI"
    MACD = "MACD"
    MACD_SIGNAL = "MACD_SIGNAL"
    MACD_HIST = "MACD_HIST"
    BOLLINGER_UPPER = "BOLLINGER_UPPER"
    BOLLINGER_MIDDLE = "BOLLINGER_MIDDLE"
    BOLLINGER_LOWER = "BOLLINGER_LOWER"
    ROC = "ROC"


class CompareOp(StrEnum):
    GT = ">"
    GTE = ">="
    LT = "<"
    LTE = "<="
    CROSS_ABOVE = "CROSS_ABOVE"
    CROSS_BELOW = "CROSS_BELOW"


_DEFAULT_PERIODS: dict[IndicatorName, int] = {
    IndicatorName.CLOSE: 1,
    IndicatorName.VOLUME: 1,
    IndicatorName.SMA: 10,
    IndicatorName.EMA: 12,
    IndicatorName.RSI: 14,
    IndicatorName.MACD: 26,
    IndicatorName.MACD_SIGNAL: 26,
    IndicatorName.MACD_HIST: 26,
    IndicatorName.BOLLINGER_UPPER: 20,
    IndicatorName.BOLLINGER_MIDDLE: 20,
    IndicatorName.BOLLINGER_LOWER: 20,
    IndicatorName.ROC: 10,
}


def _check_safe_text(val: str, field_name: str, max_len: int) -> str:
    clean = val.strip()
    if len(clean) > max_len:
        raise ValueError(f"{field_name} exceeds maximum length {max_len}")
    for ch in clean:
        if ord(ch) < 32 and ch not in ("\n", "\t"):
            raise ValueError(f"{field_name} contains forbidden control characters")
    lower = clean.lower()
    for frag in _FORBIDDEN_CODE_FRAGMENTS:
        if frag in lower:
            raise ValueError(f"{field_name} contains forbidden code fragment: {frag!r}")
    return clean


class OperandSpec(BaseModel):
    """Typed operand: either a registered deterministic indicator or a finite Decimal constant."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["INDICATOR", "CONSTANT"]
    indicator: IndicatorName | None = None
    period: int | None = None
    fast: int | None = None
    slow: int | None = None
    signal_period: int | None = None
    num_std: Decimal | None = None
    value: Decimal | None = None

    @field_validator("value", "num_std", mode="before")
    @classmethod
    def _coerce_decimal(cls, v: Any) -> Decimal | None:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            raise ValueError("Boolean is not a valid numeric value")
        try:
            dec = Decimal(str(v).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid numeric value: {v!r}") from exc
        if not dec.is_finite():
            raise ValueError("Numeric value must be finite")
        return dec

    @model_validator(mode="after")
    def _validate_operand(self) -> OperandSpec:
        if self.kind == "INDICATOR":
            if self.indicator is None:
                raise ValueError("INDICATOR operand requires 'indicator'")
            if self.value is not None:
                raise ValueError("INDICATOR operand cannot set 'value'")
            eff_period = (
                self.period if self.period is not None else _DEFAULT_PERIODS[self.indicator]
            )
            if self.indicator in (
                IndicatorName.BOLLINGER_UPPER,
                IndicatorName.BOLLINGER_MIDDLE,
                IndicatorName.BOLLINGER_LOWER,
            ):
                if eff_period < 2 or eff_period > 250:
                    raise ValueError("Bollinger period must be within 2..250")
                if self.num_std is not None and (
                    self.num_std <= Decimal("0") or self.num_std > Decimal("6")
                ):
                    raise ValueError("Bollinger num_std must be in (0, 6]")
            elif self.indicator in (
                IndicatorName.MACD,
                IndicatorName.MACD_SIGNAL,
                IndicatorName.MACD_HIST,
            ):
                fast = self.fast if self.fast is not None else 12
                slow = self.slow if self.slow is not None else 26
                sig = self.signal_period if self.signal_period is not None else 9
                if fast <= 0 or slow <= fast or slow > 250 or sig <= 0 or sig > 100:
                    raise ValueError("MACD requires 0 < fast < slow <= 250 and 0 < signal <= 100")
            elif self.indicator == IndicatorName.RSI:
                if eff_period < 2 or eff_period > 100:
                    raise ValueError("RSI period must be within 2..100")
            elif self.indicator in (IndicatorName.SMA, IndicatorName.EMA, IndicatorName.ROC):
                if eff_period < 1 or eff_period > 250:
                    raise ValueError(f"{self.indicator.value} period must be within 1..250")
        else:
            if self.value is None:
                raise ValueError("CONSTANT operand requires 'value'")
            if self.indicator is not None:
                raise ValueError("CONSTANT operand cannot set 'indicator'")
        return self

    def effective_period(self) -> int:
        if self.kind != "INDICATOR" or self.indicator is None:
            return 1
        if self.indicator in (
            IndicatorName.MACD,
            IndicatorName.MACD_SIGNAL,
            IndicatorName.MACD_HIST,
        ):
            slow = self.slow if self.slow is not None else 26
            sig = self.signal_period if self.signal_period is not None else 9
            return slow + sig
        return self.period if self.period is not None else _DEFAULT_PERIODS[self.indicator]

    def cache_key(self) -> tuple[Any, ...]:
        if self.kind == "CONSTANT":
            return ("CONSTANT", self.value)
        return (
            "INDICATOR",
            self.indicator,
            self.effective_period(),
            self.fast or 12,
            self.slow or 26,
            self.signal_period or 9,
            self.num_std or Decimal("2"),
        )


class ConditionSpec(BaseModel):
    """Atomic comparison between two operands."""

    model_config = ConfigDict(extra="forbid")

    left: OperandSpec
    op: CompareOp
    right: OperandSpec

    @model_validator(mode="after")
    def _validate_operands(self) -> ConditionSpec:
        if self.left.kind == "CONSTANT" and self.right.kind == "CONSTANT":
            raise ValueError("At least one operand in a condition must be an INDICATOR")
        return self


class RuleGroupSpec(BaseModel):
    """Logical AND/OR combination of 1..10 typed conditions."""

    model_config = ConfigDict(extra="forbid")

    logic: Literal["AND", "OR"] = "AND"
    conditions: tuple[ConditionSpec, ...] = Field(min_length=1, max_length=10)


class DeclarativeStrategySpec(BaseModel):
    """Complete declarative custom strategy definition (zero arbitrary code)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["aqts-dsl-v1"] = DSL_SCHEMA_VERSION
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    markets: tuple[Market, ...] = Field(default=(Market.US, Market.HK), min_length=1)
    position_weight: Decimal = Field(default=Decimal("0.95"))
    take_profit_pct: Decimal | None = Field(default=None)
    stop_loss_pct: Decimal | None = Field(default=None)
    buy_rules: RuleGroupSpec
    sell_rules: RuleGroupSpec

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        clean = _check_safe_text(v, "name", 80)
        if not clean:
            raise ValueError("Strategy name cannot be empty")
        return clean

    @field_validator("description")
    @classmethod
    def _validate_description(cls, v: str) -> str:
        return _check_safe_text(v, "description", 500)

    @field_validator("position_weight", "take_profit_pct", "stop_loss_pct", mode="before")
    @classmethod
    def _coerce_pct(cls, v: Any) -> Decimal | None:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            raise ValueError("Boolean is not allowed for percentage/weight")
        try:
            dec = Decimal(str(v).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid decimal number: {v!r}") from exc
        if not dec.is_finite():
            raise ValueError("Percentage/weight must be finite")
        return dec

    @model_validator(mode="after")
    def _validate_risk_bounds(self) -> DeclarativeStrategySpec:
        if self.position_weight <= Decimal("0") or self.position_weight > Decimal("1"):
            raise ValueError("position_weight must be within (0, 1]")
        if self.take_profit_pct is not None and (
            self.take_profit_pct <= Decimal("0") or self.take_profit_pct > Decimal("500")
        ):
            raise ValueError("take_profit_pct must be within (0, 500]")
        if self.stop_loss_pct is not None and (
            self.stop_loss_pct <= Decimal("0") or self.stop_loss_pct > Decimal("99")
        ):
            raise ValueError("stop_loss_pct must be within (0, 99]")
        return self

    def required_warmup_bars(self) -> int:
        periods = [1]
        for group in (self.buy_rules, self.sell_rules):
            for cond in group.conditions:
                periods.append(cond.left.effective_period())
                periods.append(cond.right.effective_period())
                if cond.op in (CompareOp.CROSS_ABOVE, CompareOp.CROSS_BELOW):
                    periods.append(cond.left.effective_period() + 1)
                    periods.append(cond.right.effective_period() + 1)
        return max(periods)

    def canonical_dict(self) -> dict[str, Any]:
        loaded = json.loads(self.model_dump_json())
        assert isinstance(loaded, dict)
        return loaded

    def canonical_sha256(self) -> str:
        canonical = json.dumps(
            self.canonical_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_dsl_spec(raw: dict[str, Any]) -> DeclarativeStrategySpec:
    """Validate and normalize an incoming custom strategy DSL dictionary."""
    return DeclarativeStrategySpec.model_validate(raw)


def _compute_operand_series(
    operand: OperandSpec,
    bars: tuple[NormalizedBar, ...],
    closes: tuple[Decimal, ...],
    cache: dict[tuple[Any, ...], tuple[Decimal | None, ...]],
) -> tuple[Decimal | None, ...]:
    key = operand.cache_key()
    cached = cache.get(key)
    if cached is not None:
        return cached

    n = len(bars)
    series: tuple[Decimal | None, ...]
    if operand.kind == "CONSTANT":
        assert operand.value is not None
        series = tuple(operand.value for _ in range(n))
        cache[key] = series
        return series

    ind = operand.indicator
    assert ind is not None
    period = operand.effective_period()
    if ind == IndicatorName.CLOSE:
        series = tuple(b.close_adj if b.close_adj is not None else b.close_raw for b in bars)
    elif ind == IndicatorName.VOLUME:
        series = tuple(Decimal(b.volume) for b in bars)
    elif ind == IndicatorName.SMA:
        series = sma(closes, period)
    elif ind == IndicatorName.EMA:
        series = ema(closes, period)
    elif ind == IndicatorName.RSI:
        series = rsi(closes, period)
    elif ind == IndicatorName.ROC:
        series = roc(closes, period)
    elif ind in (IndicatorName.MACD, IndicatorName.MACD_SIGNAL, IndicatorName.MACD_HIST):
        pts = macd(
            closes,
            fast=operand.fast if operand.fast is not None else 12,
            slow=operand.slow if operand.slow is not None else 26,
            signal_period=operand.signal_period if operand.signal_period is not None else 9,
        )
        if ind == IndicatorName.MACD:
            series = tuple(p.macd if p is not None else None for p in pts)
        elif ind == IndicatorName.MACD_SIGNAL:
            series = tuple(p.signal if p is not None else None for p in pts)
        else:
            series = tuple(p.histogram if p is not None else None for p in pts)
    elif ind in (
        IndicatorName.BOLLINGER_UPPER,
        IndicatorName.BOLLINGER_MIDDLE,
        IndicatorName.BOLLINGER_LOWER,
    ):
        bb = bollinger_bands(
            closes,
            period=period,
            num_std=operand.num_std if operand.num_std is not None else Decimal("2"),
        )
        if ind == IndicatorName.BOLLINGER_UPPER:
            series = tuple(p.upper if p is not None else None for p in bb)
        elif ind == IndicatorName.BOLLINGER_MIDDLE:
            series = tuple(p.middle if p is not None else None for p in bb)
        else:
            series = tuple(p.lower if p is not None else None for p in bb)
    else:  # pragma: no cover - exhaustive enum
        raise ValueError(f"Unsupported indicator: {ind!r}")

    cache[key] = series
    return series


def _evaluate_condition(
    cond: ConditionSpec,
    bars: tuple[NormalizedBar, ...],
    closes: tuple[Decimal, ...],
    cache: dict[tuple[Any, ...], tuple[Decimal | None, ...]],
) -> bool:
    if not bars:
        return False
    left_series = _compute_operand_series(cond.left, bars, closes, cache)
    right_series = _compute_operand_series(cond.right, bars, closes, cache)
    l_cur = left_series[-1]
    r_cur = right_series[-1]
    if l_cur is None or r_cur is None:
        return False

    if cond.op == CompareOp.GT:
        return l_cur > r_cur
    if cond.op == CompareOp.GTE:
        return l_cur >= r_cur
    if cond.op == CompareOp.LT:
        return l_cur < r_cur
    if cond.op == CompareOp.LTE:
        return l_cur <= r_cur

    if len(bars) < 2:
        return False
    l_prev = left_series[-2]
    r_prev = right_series[-2]
    if l_prev is None or r_prev is None:
        return False
    if cond.op == CompareOp.CROSS_ABOVE:
        return l_prev <= r_prev and l_cur > r_cur
    if cond.op == CompareOp.CROSS_BELOW:
        return l_prev >= r_prev and l_cur < r_cur
    return False  # pragma: no cover


def _evaluate_rule_group(
    group: RuleGroupSpec,
    bars: tuple[NormalizedBar, ...],
    closes: tuple[Decimal, ...],
    cache: dict[tuple[Any, ...], tuple[Decimal | None, ...]],
) -> bool:
    results = [_evaluate_condition(cond, bars, closes, cache) for cond in group.conditions]
    if group.logic == "AND":
        return all(results)
    return any(results)


class DeclarativeDslStrategy:
    """PIT-strict deterministic StrategyPlugin compiled from DeclarativeStrategySpec."""

    def __init__(
        self,
        spec: DeclarativeStrategySpec,
        *,
        strategy_id: str = "custom:draft",
        version: str = "v1",
    ) -> None:
        self._spec = spec
        self._entry_bar_idx: dict[str, int] = {}
        self._meta = StrategyMetadata(
            strategy_id=strategy_id,
            version=version,
            name=spec.name,
            warmup_bars=spec.required_warmup_bars(),
            required_fields=("close_raw", "volume"),
            markets=spec.markets,
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.DRAFT,
            params=spec.canonical_dict(),
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    @property
    def spec(self) -> DeclarativeStrategySpec:
        return self._spec

    def generate_signals(
        self,
        visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        as_of_utc: datetime,
    ) -> tuple[Signal, ...]:
        out: list[Signal] = []
        for sym, bars in sorted(visible_bars_by_symbol.items()):
            if not bars:
                continue
            _assert_pit(bars, as_of_utc)
            closes = _closes(bars)
            cache: dict[tuple[Any, ...], tuple[Decimal | None, ...]] = {}
            cur_idx = len(bars) - 1
            cur_close = bars[-1].close_adj if bars[-1].close_adj is not None else bars[-1].close_raw

            side = Side.HOLD
            reason = "dsl_no_signal"

            # Check TP/SL only after the T+1 open fill bar has occurred (cur_idx >= entry_idx + 1).
            entry_idx = self._entry_bar_idx.get(sym)
            if entry_idx is not None and cur_idx >= entry_idx + 1:
                entry_open = bars[entry_idx + 1].open_raw
                if entry_open > Decimal("0"):
                    tp = self._spec.take_profit_pct
                    sl = self._spec.stop_loss_pct
                    if tp is not None and cur_close >= entry_open * (
                        Decimal("1") + tp / Decimal("100")
                    ):
                        side = Side.SELL
                        reason = f"dsl_take_profit_{tp}pct"
                    elif sl is not None and cur_close <= entry_open * (
                        Decimal("1") - sl / Decimal("100")
                    ):
                        side = Side.SELL
                        reason = f"dsl_stop_loss_{sl}pct"

            if side == Side.HOLD:
                sell_hit = _evaluate_rule_group(self._spec.sell_rules, bars, closes, cache)
                buy_hit = _evaluate_rule_group(self._spec.buy_rules, bars, closes, cache)
                if sell_hit:
                    side = Side.SELL
                    reason = f"dsl_sell_rules({self._spec.sell_rules.logic})"
                elif buy_hit and sym not in self._entry_bar_idx:
                    side = Side.BUY
                    reason = f"dsl_buy_rules({self._spec.buy_rules.logic})"

            if side == Side.BUY and sym not in self._entry_bar_idx:
                self._entry_bar_idx[sym] = cur_idx
            elif side == Side.SELL:
                self._entry_bar_idx.pop(sym, None)

            out.append(
                Signal(
                    symbol=sym,
                    market=bars[-1].market,
                    side=side,
                    decision_time=as_of_utc,
                    effective_after=as_of_utc,
                    strategy_version=self._meta.version,
                    reason=reason,
                )
            )
        return tuple(out)
