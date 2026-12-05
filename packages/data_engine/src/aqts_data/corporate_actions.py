"""PIT-safe corporate actions with local exchange dates, ex/pay date split, and blocker guard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from aqts_core.data_models import NormalizedBar
from aqts_core.types import require_decimal, require_tz_aware

UNSUPPORTED_COMPLEX_ACTIONS: tuple[str, ...] = (
    "RIGHTS_ISSUE",
    "SPIN_OFF",
    "TENDER_OFFER",
    "STOCK_DIVIDEND_IN_SPECIE",
    "CROSS_CURRENCY_MERGER",
)


class UnsupportedCorporateActionError(NotImplementedError):
    """Raised when a backtest encounters an unsupported complex corporate action."""


class ActionKind(StrEnum):
    SPLIT = "SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    CASH_DIVIDEND = "CASH_DIVIDEND"


@dataclass(frozen=True)
class CorporateActionEvent:
    instrument_uid: str
    symbol: str
    kind: ActionKind
    ex_date: date
    available_at_utc: datetime
    value: Decimal
    exchange_tz: str = "America/New_York"
    pay_date: date | None = None

    def __post_init__(self) -> None:
        require_tz_aware(self.available_at_utc, "available_at_utc")
        require_decimal(self.value, "value")
        if self.value <= Decimal("0"):
            raise ValueError("Corporate action value must be > 0")
        if self.pay_date is not None and self.pay_date < self.ex_date:
            raise ValueError("pay_date cannot precede ex_date")


@dataclass(frozen=True)
class SymbolChangeMapping:
    instrument_uid: str
    old_symbol: str
    new_symbol: str
    effective_date: date


@dataclass(frozen=True)
class PositionActionImpact:
    """Separates raw fill price, share count change, receivable dividend, and paid cash."""

    shares_before: int
    shares_after: int
    cash_dividend_credited: Decimal
    dividend_receivable: Decimal = Decimal("0.00")
    uses_raw_price_for_execution: bool = True


def assert_supported_corporate_action(action_type: str) -> None:
    """Block backtests from silently ignoring unsupported complex corporate actions."""
    if action_type.upper() in UNSUPPORTED_COMPLEX_ACTIONS:
        raise UnsupportedCorporateActionError(
            f"Complex corporate action {action_type!r} is not supported in V0.1; "
            "backtest execution blocked to prevent silent accounting distortion."
        )


class CorporateActionProcessor:
    """Applies PIT-safe backward adjustment using local exchange effective dates."""

    def resolve_symbol(
        self,
        symbol: str,
        on_date: date,
        mappings: tuple[SymbolChangeMapping, ...],
    ) -> str:
        cur = symbol
        for m in sorted(mappings, key=lambda x: x.effective_date):
            if m.old_symbol == cur and on_date >= m.effective_date:
                cur = m.new_symbol
        return cur

    @staticmethod
    def is_action_effective_at(action: CorporateActionEvent, as_of_utc: datetime) -> bool:
        """Check both UTC disclosure availability and exchange-local ex_date."""
        require_tz_aware(as_of_utc, "as_of_utc")
        if action.available_at_utc > as_of_utc:
            return False
        local_date = as_of_utc.astimezone(ZoneInfo(action.exchange_tz)).date()
        return action.ex_date <= local_date

    def apply_pit_research_adjustment(
        self,
        bars: tuple[NormalizedBar, ...],
        actions: tuple[CorporateActionEvent, ...],
        as_of_utc: datetime,
    ) -> tuple[NormalizedBar, ...]:
        """Compute research adj_factor using ONLY actions visible & effective in local tz."""
        require_tz_aware(as_of_utc, "as_of_utc")
        visible_actions = [
            a for a in dict.fromkeys(actions) if self.is_action_effective_at(a, as_of_utc)
        ]
        ordered = sorted(bars, key=lambda b: b.market_date)
        close_by_date = {b.market_date: b.close_raw for b in ordered}
        result: list[NormalizedBar] = []

        for bar in ordered:
            factor = Decimal("1")
            for act in visible_actions:
                if act.instrument_uid != bar.instrument_uid:
                    continue
                if bar.market_date < act.ex_date:
                    if act.kind in (ActionKind.SPLIT, ActionKind.REVERSE_SPLIT):
                        factor = factor / act.value
                    elif act.kind == ActionKind.CASH_DIVIDEND:
                        prev_dates = [d for d in close_by_date if d < act.ex_date]
                        if prev_dates:
                            ref_close = close_by_date[max(prev_dates)]
                            if ref_close > act.value:
                                factor = factor * (ref_close - act.value) / ref_close
            q_factor = factor.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            adj_close = (bar.close_raw * q_factor).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            result.append(
                NormalizedBar(
                    instrument_uid=bar.instrument_uid,
                    symbol=bar.symbol,
                    market=bar.market,
                    currency=bar.currency,
                    interval=bar.interval,
                    provider=bar.provider,
                    origin_tag=bar.origin_tag,
                    timestamp_utc=bar.timestamp_utc,
                    market_date=bar.market_date,
                    exchange_tz=bar.exchange_tz,
                    ingested_at_utc=bar.ingested_at_utc,
                    available_at_utc=bar.available_at_utc,
                    data_version=bar.data_version,
                    open_raw=bar.open_raw,
                    high_raw=bar.high_raw,
                    low_raw=bar.low_raw,
                    close_raw=bar.close_raw,
                    volume=bar.volume,
                    adj_factor=q_factor,
                    close_adj=adj_close,
                    tick_size=bar.tick_size,
                    is_closed=bar.is_closed,
                    quality_status=bar.quality_status,
                )
            )
        return tuple(result)

    def compute_position_impact(
        self,
        shares_held: int,
        action: CorporateActionEvent,
        already_using_total_return_adj_price: bool = False,
        on_local_date: date | None = None,
    ) -> PositionActionImpact:
        """Distinguish ex_date receivable vs pay_date cash settlement; block double-count."""
        if action.kind == ActionKind.CASH_DIVIDEND:
            if already_using_total_return_adj_price:
                raise ValueError(
                    "Dividend double-counting prohibited: cannot credit cash dividend "
                    "when portfolio valuation already uses dividend-adjusted prices."
                )
            total_div = (Decimal(shares_held) * action.value).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if action.pay_date is not None and on_local_date is not None:
                if on_local_date < action.pay_date:
                    return PositionActionImpact(
                        shares_before=shares_held,
                        shares_after=shares_held,
                        cash_dividend_credited=Decimal("0.00"),
                        dividend_receivable=total_div,
                    )
            return PositionActionImpact(
                shares_before=shares_held,
                shares_after=shares_held,
                cash_dividend_credited=total_div,
                dividend_receivable=Decimal("0.00"),
            )
        new_shares = int((Decimal(shares_held) * action.value).to_integral_value(ROUND_HALF_UP))
        return PositionActionImpact(
            shares_before=shares_held,
            shares_after=new_shares,
            cash_dividend_credited=Decimal("0.00"),
        )
