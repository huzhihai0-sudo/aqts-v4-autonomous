"""Deterministic event-driven backtest engine (V0.1 offline, local simulated fills only)."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from aqts_backtest.cost_model import CostBreakdown, VersionedCostModel
from aqts_backtest.performance import (
    ClosedTradeSummary,
    PerformanceMetrics,
    compute_performance_metrics,
)
from aqts_core.data_models import NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.corporate_actions import (
    ActionKind,
    CorporateActionEvent,
    CorporateActionProcessor,
    assert_supported_corporate_action,
)
from aqts_data.hk_board_lots import resolve_hk_board_lot
from aqts_data.market_rules import MarketCalendarService
from aqts_portfolio.multi_currency_ledger import (
    DailyPortfolioSnapshot,
    MissingFxRateError,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
    PitFxUnverifiedError,
    StaleFxRateError,
    detect_signal_conflicts,
)
from aqts_risk.guard import enforce_readonly_mode
from aqts_strategy.registry import StrategyPlugin

# A daily bar is "on time" only if published before the next local midnight in its own
# exchange timezone (AUDIT2-002: avoids falsely rejecting US evening EST/EDT bars past 00:00 UTC).
BAR_PUBLICATION_DEADLINE = timedelta(days=1)


def _session_deadline_utc(market_date: date, exchange_tz: str) -> datetime:
    tz = ZoneInfo(exchange_tz)
    next_local_midnight = datetime.combine(
        market_date + BAR_PUBLICATION_DEADLINE, time.min, tzinfo=tz
    )
    return next_local_midnight.astimezone(UTC)


@lru_cache(maxsize=1)
def _resolve_code_commit_sha() -> str:
    """Resolve short git HEAD SHA for experiment provenance (falls back safely)."""
    repo_root = Path(__file__).resolve().parents[4]
    git_bin = shutil.which("git")
    if not git_bin:
        return "UNKNOWN"
    try:
        out = subprocess.check_output(  # noqa: S603
            [git_bin, "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
        return out or "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def _is_on_time(bar: NormalizedBar) -> bool:
    return bar.available_at_utc < _session_deadline_utc(bar.market_date, bar.exchange_tz)


INTRADAY_STOP_LIMIT_POLICY = (
    "DAILY_BAR_CONSERVATIVE: daily OHLC cannot determine intra-bar stop-loss vs take-profit "
    "ordering; V0.1 executes close signals at next valid session open without fabricating ticks."
)


@dataclass(frozen=True)
class SimulatedOrderRecord:
    order_id: str
    symbol: str
    market: Market
    currency: Currency
    side: Side
    signal_date: date
    fill_date: date | None
    status: str  # FILLED | PARTIALLY_FILLED | REJECTED_CASH | REJECTED_LOT | SKIPPED_HALTED | ...
    quantity: int
    raw_open_price: Decimal | None
    fill_price: Decimal | None
    cost_breakdown: CostBreakdown | None
    realized_pnl: Decimal
    reason: str
    requested_quantity: int | None = None


@dataclass(frozen=True)
class EventBacktestOutput:
    run_id: str
    strategy_id: str
    strategy_version: str
    execution_policy: str
    intraday_uncertainty_policy: str
    orders: tuple[SimulatedOrderRecord, ...]
    daily_snapshots: tuple[DailyPortfolioSnapshot, ...]
    metrics: PerformanceMetrics
    ledger_cash_final: dict[str, str]
    ledger_positions_final: dict[str, int]
    base_currency: Currency = Currency.USD
    fx_source: str = "BASE_CURRENCY_ONLY"
    dataset_sha256: str = ""
    data_versions_by_symbol: dict[str, str] = field(default_factory=dict)
    price_basis: str = "RAW_OHLC_UNADJUSTED"
    commission_total: Decimal = Decimal("0.00")
    slippage_total: Decimal = Decimal("0.00")
    code_commit_sha: str = "UNKNOWN"


def _rate_to_target(
    fx: PitFxRateTable,
    from_ccy: Currency,
    to_ccy: Currency,
    base_currency: Currency,
    as_of_utc: datetime,
    used_fx_sources: set[str],
) -> Decimal:
    """Resolve PIT FX conversion rate from_ccy -> to_ccy, inverting via base_currency if needed."""
    if from_ccy == to_ccy:
        return Decimal("1")
    try:
        quote = fx.get_quote(from_ccy, to_ccy, as_of_utc)
        if from_ccy != base_currency or to_ccy != base_currency:
            used_fx_sources.add(quote.source)
        return quote.rate
    except (StaleFxRateError, PitFxUnverifiedError):
        raise
    except MissingFxRateError:
        if from_ccy == base_currency:
            inv = fx.get_quote(to_ccy, base_currency, as_of_utc)
            used_fx_sources.add(inv.source)
            return Decimal("1") / inv.rate
        if to_ccy == base_currency:
            fwd = fx.get_quote(from_ccy, base_currency, as_of_utc)
            used_fx_sources.add(fwd.source)
            return fwd.rate
        q_from = fx.get_quote(from_ccy, base_currency, as_of_utc)
        q_to = fx.get_quote(to_ccy, base_currency, as_of_utc)
        used_fx_sources.add(q_from.source)
        used_fx_sources.add(q_to.source)
        return q_from.rate / q_to.rate


def _portfolio_nav_in_currency(
    ledger: MultiCurrencyPortfolioLedger,
    target_ccy: Currency,
    cur_date: date,
    by_sym_date: dict[str, dict[date, NormalizedBar]],
    last_known_price: dict[str, Decimal],
    fx: PitFxRateTable,
    base_currency: Currency,
    as_of_utc: datetime,
    used_fx_sources: set[str],
) -> Decimal:
    """Compute pre-buy portfolio NAV in target_ccy without sequential cash-decay distortion."""
    total = Decimal("0")
    for ccy, amt in ledger.cash.items():
        if amt != Decimal("0"):
            rate = _rate_to_target(fx, ccy, target_ccy, base_currency, as_of_utc, used_fx_sources)
            total += amt * rate
    for rec in ledger.receivables:
        if rec.amount != Decimal("0"):
            rate = _rate_to_target(
                fx, rec.currency, target_ccy, base_currency, as_of_utc, used_fx_sources
            )
            total += rec.amount * rate
    for sym, lot in ledger.positions.items():
        if lot.quantity <= 0:
            continue
        px = last_known_price.get(sym)
        if px is None:
            bar_today = by_sym_date.get(sym, {}).get(cur_date)
            px = (
                bar_today.open_raw
                if bar_today is not None and bar_today.timestamp_utc <= as_of_utc
                else lot.avg_cost
            )
        rate = _rate_to_target(
            fx, lot.currency, target_ccy, base_currency, as_of_utc, used_fx_sources
        )
        total += Decimal(lot.quantity) * px * rate
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _resolve_pit_opening_volume_cap(
    dated_bars: dict[date, NormalizedBar],
    fill_bar: NormalizedBar,
    participation: Decimal,
    lot_size: int,
) -> int:
    """Compute opening volume participation cap using only prior sessions visible at open."""
    for day in sorted(dated_bars, reverse=True):
        if day >= fill_bar.market_date:
            continue
        prior_bar = dated_bars[day]
        if prior_bar.available_at_utc <= fill_bar.timestamp_utc:
            return MarketCalendarService.round_to_lot(
                int(Decimal(prior_bar.volume) * participation), lot_size
            )
    return 0


class EventDrivenBacktestEngine:
    """Full V0.1/V2 event chain: Data -> Strategy -> Risk -> SimMatch -> Ledger -> Performance."""

    def __init__(
        self,
        cost_model: VersionedCostModel | None = None,
        max_position_weight: Decimal = Decimal("0.95"),
        lot_sizes: dict[str, int] | None = None,
        stamp_exempt_symbols: frozenset[str] = frozenset(),
        max_volume_participation: Decimal | None = None,
    ) -> None:
        if max_volume_participation is not None and not (
            Decimal("0") < max_volume_participation <= Decimal("1")
        ):
            raise ValueError("max_volume_participation must be in (0, 1] when provided")
        self._cost_model = cost_model or VersionedCostModel()
        self._max_pos_weight = max_position_weight
        self._lot_sizes = lot_sizes or {}
        self._stamp_exempt = stamp_exempt_symbols
        self._max_volume_participation = max_volume_participation

    def run(
        self,
        bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
        strategy: StrategyPlugin,
        initial_cash_by_currency: dict[Currency, Decimal],
        base_currency: Currency = Currency.USD,
        fx_table: PitFxRateTable | None = None,
        corporate_actions: tuple[CorporateActionEvent, ...] = (),
        unsupported_action_tags: tuple[str, ...] = (),
        benchmark_symbol: str | None = None,
        run_id: str = "BT-EVENT-001",
    ) -> EventBacktestOutput:
        # Enforce read-only research mode & block unsupported corporate actions upfront
        enforce_readonly_mode("offline_backtest")
        for tag in unsupported_action_tags:
            assert_supported_corporate_action(tag)

        fx = fx_table or PitFxRateTable()
        ledger = MultiCurrencyPortfolioLedger(base_currency=base_currency)
        for ccy, amt in initial_cash_by_currency.items():
            ledger.deposit(ccy, amt)

        # Build unified date/open timeline across all symbols + deterministic dataset SHA-256
        by_sym_date: dict[str, dict[date, NormalizedBar]] = {}
        open_times_by_date: dict[date, set[datetime]] = {}
        data_versions_by_symbol: dict[str, str] = {}
        hasher = hashlib.sha256()
        for sym in sorted(bars_by_symbol):
            blist = bars_by_symbol[sym]
            ordered = sorted(blist, key=lambda b: b.market_date)
            by_sym_date[sym] = {b.market_date: b for b in ordered}
            if len(by_sym_date[sym]) != len(ordered):
                raise ValueError(f"VERSION_CONFLICT: select one daily PIT revision for {sym}")
            data_versions_by_symbol[sym] = "+".join(sorted({b.data_version for b in ordered}))
            for b in ordered:
                open_times_by_date.setdefault(b.market_date, set()).add(b.timestamp_utc)
                row_str = (
                    f"{sym}|{b.market_date.isoformat()}|{b.timestamp_utc.isoformat()}|"
                    f"{b.available_at_utc.isoformat()}|{b.data_version}|"
                    f"{b.open_raw}|{b.high_raw}|{b.low_raw}|{b.close_raw}|{b.volume}\n"
                )
                hasher.update(row_str.encode("utf-8"))
        dataset_sha256 = hasher.hexdigest()
        all_dates = sorted(open_times_by_date)
        if not all_dates:
            raise ValueError("No bars provided to backtest engine")

        initial_ts = datetime(
            all_dates[0].year, all_dates[0].month, all_dates[0].day, 0, 0, tzinfo=UTC
        )
        used_fx_sources: set[str] = set()
        initial_capital = Decimal("0.00")
        for ccy, amt in initial_cash_by_currency.items():
            if amt > Decimal("0"):
                quote = fx.get_quote(ccy, base_currency, initial_ts)
                if ccy != base_currency:
                    used_fx_sources.add(quote.source)
                initial_capital += (amt * quote.rate).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

        pending_signals: dict[str, Signal] = {}
        orders: list[SimulatedOrderRecord] = []
        closed_trades: list[ClosedTradeSummary] = []
        daily_snaps: list[DailyPortfolioSnapshot] = []
        last_known_price: dict[str, Decimal] = {}
        prev_as_of_close: datetime | None = None
        entry_date_by_sym: dict[str, date] = {}
        entry_fees_by_sym: dict[str, Decimal] = {}  # buy-side explicit fees of the open lot
        entry_all_in_cost_base_by_sym: dict[str, Decimal] = {}  # buy-side all-in cost (base)
        total_traded_notional = Decimal("0.00")
        total_cost_base = Decimal("0.00")
        commission_total_base = Decimal("0.00")
        slippage_total_base = Decimal("0.00")
        ca_processor = CorporateActionProcessor()
        dedup_actions = tuple(dict.fromkeys(corporate_actions))
        has_forward_adj = all(
            b.close_adj is not None for blist in bars_by_symbol.values() for b in blist
        )
        price_basis = (
            "PIT_CA_ADJUSTED_RESEARCH_RAW_FILL"
            if dedup_actions
            else ("FORWARD_ADJUSTED_OHLC" if has_forward_adj else "RAW_OHLC_UNADJUSTED")
        )

        actions_by_date: dict[date, list[CorporateActionEvent]] = {}
        actions_by_symbol: dict[str, list[CorporateActionEvent]] = {}
        for act in dedup_actions:
            if act.symbol not in by_sym_date:
                continue
            actions_by_date.setdefault(act.ex_date, []).append(act)
            actions_by_symbol.setdefault(act.symbol, []).append(act)

        timeline: list[tuple[date, datetime | None, bool]] = []
        for cur_date in all_dates:
            for idx, session_open in enumerate(sorted(open_times_by_date[cur_date])):
                timeline.append((cur_date, session_open, idx == 0))
            timeline.append((cur_date, None, False))

        for cur_date, open_time, is_first_open in timeline:
            # 1. Settle due dividends once at day start & apply corporate actions at symbol open
            if is_first_open:
                ledger.settle_dividends_on(cur_date)
            for act in actions_by_date.get(cur_date, ()) if open_time is not None else ():
                action_bar = by_sym_date.get(act.symbol, {}).get(cur_date)
                if action_bar is None or act.instrument_uid != action_bar.instrument_uid:
                    raise ValueError(f"Cannot validate corporate action at open for {act.symbol}")
                if action_bar.timestamp_utc != open_time:
                    continue
                if act.available_at_utc > action_bar.timestamp_utc:
                    raise ValueError(
                        f"Corporate action unavailable at ex-date open for {act.symbol}"
                    )
                if act.kind in (ActionKind.SPLIT, ActionKind.REVERSE_SPLIT):
                    ledger.apply_split(act.symbol, act.value)
                elif act.kind == ActionKind.CASH_DIVIDEND:
                    ledger.record_dividend_ex_date(
                        act.symbol, act.value, act.ex_date, act.pay_date or act.ex_date
                    )

            # 2. Execute pending T-close signals per UTC market open batch (SELL first, then BUY)
            ordered_pending = (
                sorted(
                    pending_signals.items(),
                    key=lambda kv: (0 if kv[1].side == Side.SELL else 1, kv[0]),
                )
                if open_time is not None
                else []
            )
            still_pending: dict[str, Signal] = {}
            ready_buys: list[tuple[str, Signal, NormalizedBar, int]] = []
            for sym, sig in ordered_pending:
                bar = by_sym_date.get(sym, {}).get(cur_date)
                if (bar is not None and bar.timestamp_utc != open_time) or (
                    bar is None and not is_first_open
                ):
                    still_pending[sym] = sig
                    continue
                if bar is not None and bar.timestamp_utc < max(
                    sig.decision_time, sig.effective_after
                ):
                    still_pending[sym] = sig
                    continue
                if bar is None or bar.volume == 0 or not _is_on_time(bar):
                    # Missing bar or halted/zero-volume -> carry over to next valid session
                    orders.append(
                        SimulatedOrderRecord(
                            order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                            symbol=sym,
                            market=sig.market,
                            currency=Currency.USD if sig.market == Market.US else Currency.HKD,
                            side=sig.side,
                            signal_date=sig.decision_time.date(),
                            fill_date=None,
                            status="SKIPPED_HALTED",
                            quantity=0,
                            raw_open_price=None,
                            fill_price=None,
                            cost_breakdown=None,
                            realized_pnl=Decimal("0.00"),
                            reason="missing_bar_or_zero_volume_deferred_to_next_session",
                        )
                    )
                    still_pending[sym] = sig
                    continue

                if bar.market == Market.HK:
                    lot_size = (
                        self._lot_sizes[sym]
                        if sym in self._lot_sizes
                        else resolve_hk_board_lot(sym).lot_size
                    )
                else:
                    lot_size = self._lot_sizes.get(sym, 1)
                held = ledger.positions.get(sym)
                held_qty = held.quantity if held is not None else 0

                if sig.side == Side.SELL and held_qty > 0:
                    sell_qty = held_qty
                    is_partial = False
                    if self._max_volume_participation is not None:
                        max_vol_qty = _resolve_pit_opening_volume_cap(
                            by_sym_date[sym], bar, self._max_volume_participation, lot_size
                        )
                        if max_vol_qty <= 0:
                            orders.append(
                                SimulatedOrderRecord(
                                    order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                                    symbol=sym,
                                    market=bar.market,
                                    currency=bar.currency,
                                    side=Side.SELL,
                                    signal_date=sig.decision_time.date(),
                                    fill_date=None,
                                    status="SKIPPED_HALTED",
                                    quantity=0,
                                    raw_open_price=bar.open_raw,
                                    fill_price=None,
                                    cost_breakdown=None,
                                    realized_pnl=Decimal("0.00"),
                                    reason="volume_participation_cap_below_1_lot",
                                )
                            )
                            still_pending[sym] = sig
                            continue
                        if max_vol_qty < held_qty:
                            sell_qty = max_vol_qty
                            is_partial = True

                    cb = self._cost_model.calculate(
                        market=bar.market,
                        side=Side.SELL,
                        raw_price=bar.open_raw,
                        quantity=sell_qty,
                        trade_date=cur_date,
                        stamp_exempt=sym in self._stamp_exempt,
                    )
                    rpnl = ledger.apply_fill(
                        symbol=sym,
                        market=bar.market,
                        currency=bar.currency,
                        side=Side.SELL,
                        quantity=sell_qty,
                        fill_price=cb.effective_fill_price,
                        explicit_fees=cb.total_explicit_fees,
                    )
                    # Ledger avg_cost excludes buy-side explicit fees; net them here so win/loss,
                    # profit factor and order PnL reconcile with the NAV change (CLAUDE-AUDIT-004).
                    if is_partial:
                        share_ratio = Decimal(sell_qty) / Decimal(held_qty)
                        open_fees = entry_fees_by_sym.get(sym, Decimal("0.00"))
                        entry_fee_share = (open_fees * share_ratio).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        entry_fees_by_sym[sym] = (open_fees - entry_fee_share).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        open_all_in = entry_all_in_cost_base_by_sym.get(sym, Decimal("0.00"))
                        entry_all_in_share = (open_all_in * share_ratio).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        entry_all_in_cost_base_by_sym[sym] = (
                            open_all_in - entry_all_in_share
                        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        still_pending[sym] = sig
                    else:
                        entry_fee_share = entry_fees_by_sym.pop(sym, Decimal("0.00"))
                        entry_all_in_share = entry_all_in_cost_base_by_sym.pop(sym, Decimal("0.00"))

                    rpnl = (rpnl - entry_fee_share).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    sell_quote = fx.get_quote(bar.currency, base_currency, bar.timestamp_utc)
                    rate = sell_quote.rate
                    if bar.currency != base_currency:
                        used_fx_sources.add(sell_quote.source)
                    notional_base = (Decimal(sell_qty) * cb.effective_fill_price * rate).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    total_traded_notional += notional_base
                    total_cost_base += (cb.total_all_in_cost * rate).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    commission_total_base += (cb.commission * rate).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    slippage_total_base += (cb.slippage_and_spread_cost * rate).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    closed_trades.append(
                        ClosedTradeSummary(
                            symbol=sym,
                            entry_date=entry_date_by_sym.get(sym, cur_date).isoformat(),
                            exit_date=cur_date.isoformat(),
                            quantity=sell_qty,
                            realized_pnl=(rpnl * rate).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            ),
                            total_cost=(
                                entry_all_in_share
                                + (cb.total_all_in_cost * rate).quantize(
                                    Decimal("0.01"), rounding=ROUND_HALF_UP
                                )
                            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                        )
                    )
                    orders.append(
                        SimulatedOrderRecord(
                            order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                            symbol=sym,
                            market=bar.market,
                            currency=bar.currency,
                            side=Side.SELL,
                            signal_date=sig.decision_time.date(),
                            fill_date=cur_date,
                            status="PARTIALLY_FILLED" if is_partial else "FILLED",
                            quantity=sell_qty,
                            raw_open_price=bar.open_raw,
                            fill_price=cb.effective_fill_price,
                            cost_breakdown=cb,
                            realized_pnl=rpnl,
                            reason=sig.reason,
                            requested_quantity=held_qty if is_partial else None,
                        )
                    )
                elif sig.side == Side.BUY and held_qty == 0:
                    ready_buys.append((sym, sig, bar, lot_size))
                elif sig.side == Side.SELL and held_qty == 0:
                    orders.append(
                        SimulatedOrderRecord(
                            order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                            symbol=sym,
                            market=bar.market,
                            currency=bar.currency,
                            side=Side.SELL,
                            signal_date=sig.decision_time.date(),
                            fill_date=None,
                            status="SKIPPED_NO_POSITION",
                            quantity=0,
                            raw_open_price=bar.open_raw,
                            fill_price=None,
                            cost_breakdown=None,
                            realized_pnl=Decimal("0.00"),
                            reason="sell_signal_with_zero_position",
                        )
                    )
                elif sig.side == Side.BUY and held_qty > 0:
                    orders.append(
                        SimulatedOrderRecord(
                            order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                            symbol=sym,
                            market=bar.market,
                            currency=bar.currency,
                            side=Side.BUY,
                            signal_date=sig.decision_time.date(),
                            fill_date=None,
                            status="SKIPPED_ALREADY_HOLDING",
                            quantity=0,
                            raw_open_price=bar.open_raw,
                            fill_price=None,
                            cost_breakdown=None,
                            realized_pnl=Decimal("0.00"),
                            reason="buy_signal_while_position_already_open",
                        )
                    )

            # 2b. Size BUY orders symmetrically from pre-buy portfolio NAV (BUG-BT-01)
            if ready_buys:
                n_syms = max(1, len(bars_by_symbol))
                per_sym_cap = min(
                    self._max_pos_weight,
                    (Decimal("0.95") / Decimal(n_syms)).quantize(
                        Decimal("0.0001"), rounding=ROUND_HALF_UP
                    ),
                )
                buys_by_ccy: dict[Currency, list[tuple[str, Signal, NormalizedBar, int]]] = {}
                for item in ready_buys:
                    buys_by_ccy.setdefault(item[2].currency, []).append(item)

                for ccy in sorted(buys_by_ccy, key=lambda c: c.value):
                    ccy_buys = buys_by_ccy[ccy]
                    ref_ts = min(b.timestamp_utc for _, _, b, _ in ccy_buys)
                    nav_in_ccy = _portfolio_nav_in_currency(
                        ledger=ledger,
                        target_ccy=ccy,
                        cur_date=cur_date,
                        by_sym_date=by_sym_date,
                        last_known_price=last_known_price,
                        fx=fx,
                        base_currency=base_currency,
                        as_of_utc=ref_ts,
                        used_fx_sources=used_fx_sources,
                    )
                    target_budget = (nav_in_ccy * per_sym_cap).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    pre_buy_cash = ledger.cash[ccy]
                    total_desired = target_budget * Decimal(len(ccy_buys))
                    if total_desired > pre_buy_cash and total_desired > Decimal("0"):
                        scale = pre_buy_cash / total_desired
                        per_buy_budget = (target_budget * scale).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                    else:
                        per_buy_budget = target_budget

                    for sym, sig, bar, lot_size in ccy_buys:
                        avail_cash = ledger.cash[bar.currency]
                        budget = min(per_buy_budget, avail_cash)
                        est_cb = self._cost_model.calculate(
                            market=bar.market,
                            side=Side.BUY,
                            raw_price=bar.open_raw,
                            quantity=lot_size,
                            trade_date=cur_date,
                            stamp_exempt=sym in self._stamp_exempt,
                        )
                        raw_qty = int(budget // est_cb.effective_fill_price)
                        qty = MarketCalendarService.round_to_lot(raw_qty, lot_size)
                        if qty <= 0:
                            orders.append(
                                SimulatedOrderRecord(
                                    order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                                    symbol=sym,
                                    market=bar.market,
                                    currency=bar.currency,
                                    side=Side.BUY,
                                    signal_date=sig.decision_time.date(),
                                    fill_date=None,
                                    status="REJECTED_LOT",
                                    quantity=0,
                                    raw_open_price=bar.open_raw,
                                    fill_price=None,
                                    cost_breakdown=None,
                                    realized_pnl=Decimal("0.00"),
                                    reason=f"budget_{budget}_below_1_lot_{lot_size}",
                                )
                            )
                            continue

                        requested_qty = qty
                        is_partial = False
                        if self._max_volume_participation is not None:
                            max_vol_qty = _resolve_pit_opening_volume_cap(
                                by_sym_date[sym], bar, self._max_volume_participation, lot_size
                            )
                            if max_vol_qty <= 0:
                                orders.append(
                                    SimulatedOrderRecord(
                                        order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                                        symbol=sym,
                                        market=bar.market,
                                        currency=bar.currency,
                                        side=Side.BUY,
                                        signal_date=sig.decision_time.date(),
                                        fill_date=None,
                                        status="SKIPPED_HALTED",
                                        quantity=0,
                                        raw_open_price=bar.open_raw,
                                        fill_price=None,
                                        cost_breakdown=None,
                                        realized_pnl=Decimal("0.00"),
                                        reason="volume_participation_cap_below_1_lot",
                                    )
                                )
                                still_pending[sym] = sig
                                continue
                            if max_vol_qty < qty:
                                qty = max_vol_qty
                                is_partial = True

                        cb = self._cost_model.calculate(
                            market=bar.market,
                            side=Side.BUY,
                            raw_price=bar.open_raw,
                            quantity=qty,
                            trade_date=cur_date,
                            stamp_exempt=sym in self._stamp_exempt,
                        )
                        needed = (Decimal(qty) * cb.effective_fill_price).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        ) + cb.total_explicit_fees
                        while qty >= lot_size and needed > avail_cash:
                            qty -= lot_size
                            if qty <= 0:
                                break
                            cb = self._cost_model.calculate(
                                market=bar.market,
                                side=Side.BUY,
                                raw_price=bar.open_raw,
                                quantity=qty,
                                trade_date=cur_date,
                                stamp_exempt=sym in self._stamp_exempt,
                            )
                            needed = (Decimal(qty) * cb.effective_fill_price).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            ) + cb.total_explicit_fees
                        if qty <= 0 or needed > avail_cash:
                            is_lot_shortfall = qty <= 0 and lot_size > 1
                            orders.append(
                                SimulatedOrderRecord(
                                    order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                                    symbol=sym,
                                    market=bar.market,
                                    currency=bar.currency,
                                    side=Side.BUY,
                                    signal_date=sig.decision_time.date(),
                                    fill_date=None,
                                    status="REJECTED_LOT" if is_lot_shortfall else "REJECTED_CASH",
                                    quantity=0,
                                    raw_open_price=bar.open_raw,
                                    fill_price=None,
                                    cost_breakdown=None,
                                    realized_pnl=Decimal("0.00"),
                                    reason=(
                                        f"insufficient_cash_{avail_cash}_for_1_lot_{lot_size}_with_fees"
                                        if is_lot_shortfall
                                        else "insufficient_cash_after_fees"
                                    ),
                                )
                            )
                            continue
                        ledger.apply_fill(
                            symbol=sym,
                            market=bar.market,
                            currency=bar.currency,
                            side=Side.BUY,
                            quantity=qty,
                            fill_price=cb.effective_fill_price,
                            explicit_fees=cb.total_explicit_fees,
                        )
                        entry_date_by_sym[sym] = cur_date
                        entry_fees_by_sym[sym] = (
                            entry_fees_by_sym.get(sym, Decimal("0.00")) + cb.total_explicit_fees
                        )
                        buy_quote = fx.get_quote(bar.currency, base_currency, bar.timestamp_utc)
                        buy_rate = buy_quote.rate
                        if bar.currency != base_currency:
                            used_fx_sources.add(buy_quote.source)
                        entry_all_in_cost_base_by_sym[sym] = entry_all_in_cost_base_by_sym.get(
                            sym, Decimal("0.00")
                        ) + (cb.total_all_in_cost * buy_rate).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        rate = buy_rate
                        total_traded_notional += (
                            Decimal(qty) * cb.effective_fill_price * rate
                        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        total_cost_base += (cb.total_all_in_cost * rate).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        commission_total_base += (cb.commission * rate).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        slippage_total_base += (cb.slippage_and_spread_cost * rate).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        orders.append(
                            SimulatedOrderRecord(
                                order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                                symbol=sym,
                                market=bar.market,
                                currency=bar.currency,
                                side=Side.BUY,
                                signal_date=sig.decision_time.date(),
                                fill_date=cur_date,
                                status="PARTIALLY_FILLED" if is_partial else "FILLED",
                                quantity=qty,
                                raw_open_price=bar.open_raw,
                                fill_price=cb.effective_fill_price,
                                cost_breakdown=cb,
                                realized_pnl=Decimal("0.00"),
                                reason=sig.reason,
                                requested_quantity=requested_qty if is_partial else None,
                            )
                        )

            if open_time is not None:
                pending_signals = still_pending
                continue

            # 3. Close-of-day mark-to-market & strict accounting identity check
            close_ts_candidates: list[datetime] = []
            for dmap in by_sym_date.values():
                day_bar = dmap.get(cur_date)
                if day_bar is not None and _is_on_time(day_bar):
                    close_ts_candidates.append(day_bar.available_at_utc)
            if close_ts_candidates:
                as_of_close = max(close_ts_candidates)
            else:  # only late-published bars today: clock stops at end of local session date
                today_bars = [dmap[cur_date] for dmap in by_sym_date.values() if cur_date in dmap]
                deadlines = [
                    _session_deadline_utc(cur_date, b.exchange_tz) for b in today_bars
                ] or [datetime.combine(cur_date, time.min, tzinfo=UTC) + BAR_PUBLICATION_DEADLINE]
                as_of_close = min(deadlines) - timedelta(microseconds=1)
            if prev_as_of_close is not None and as_of_close < prev_as_of_close:
                as_of_close = prev_as_of_close
            prev_as_of_close = as_of_close

            # Mark each symbol at its latest PIT-visible close <= cur_date (carries on holidays)
            for sym, dmap in by_sym_date.items():
                visible_today_or_prior = [
                    b
                    for d, b in dmap.items()
                    if d <= cur_date and b.available_at_utc <= as_of_close
                ]
                if visible_today_or_prior:
                    latest_bar = max(visible_today_or_prior, key=lambda b: b.market_date)
                    last_known_price[sym] = latest_bar.close_raw

            snap = ledger.snapshot(as_of_close, cur_date, last_known_price, fx)
            used_fx_sources.update(snap.fx_sources_by_pair.values())
            daily_snaps.append(snap)

            # 4. Generate T-close signals strictly on visible prefix bars <= as_of_close
            visible_map: dict[str, tuple[NormalizedBar, ...]] = {}
            for sym, dmap in by_sym_date.items():
                raw_prefix = tuple(
                    b
                    for b in sorted(dmap.values(), key=lambda x: x.market_date)
                    if b.available_at_utc <= as_of_close
                )
                sym_acts = tuple(actions_by_symbol.get(sym, ()))
                if sym_acts and raw_prefix:
                    visible_map[sym] = ca_processor.apply_pit_research_adjustment(
                        raw_prefix, sym_acts, as_of_close
                    )
                else:
                    visible_map[sym] = raw_prefix
            new_signals = strategy.generate_signals(visible_map, as_of_close)
            conflicts = detect_signal_conflicts(new_signals)
            conflict_syms = {c.symbol for c in conflicts}
            for conflict_sym in conflict_syms:
                pending_signals.pop(conflict_sym, None)
            for sig in new_signals:
                if sig.symbol in conflict_syms:
                    continue
                if sig.side in (Side.BUY, Side.SELL):
                    existing_sig = pending_signals.get(sig.symbol)
                    if existing_sig is None or sig.decision_time >= existing_sig.decision_time:
                        pending_signals[sig.symbol] = sig

        for sym, sig in sorted(pending_signals.items()):
            orders.append(
                SimulatedOrderRecord(
                    order_id=f"{run_id}-ORD{len(orders) + 1:04d}",
                    symbol=sym,
                    market=sig.market,
                    currency=Currency.USD if sig.market == Market.US else Currency.HKD,
                    side=sig.side,
                    signal_date=sig.decision_time.date(),
                    fill_date=None,
                    status="UNFILLED_END_OF_DATA",
                    quantity=0,
                    raw_open_price=None,
                    fill_price=None,
                    cost_breakdown=None,
                    realized_pnl=Decimal("0.00"),
                    reason="pending_signal_at_end_of_backtest_window",
                )
            )

        bench_series: tuple[Decimal, ...] | None = None
        bench_aligned_port_navs: tuple[Decimal, ...] | None = None
        if benchmark_symbol and benchmark_symbol in by_sym_date:
            bmap = by_sym_date[benchmark_symbol]
            bvals: list[Decimal] = []
            aligned_pvals: list[Decimal] = []
            for snap in daily_snaps:
                visible_bench = [
                    b
                    for d, b in bmap.items()
                    if d <= snap.market_date and b.available_at_utc <= snap.as_of_utc
                ]
                if visible_bench:
                    bbar = max(visible_bench, key=lambda b: b.market_date)
                    rate = _rate_to_target(
                        fx,
                        bbar.currency,
                        base_currency,
                        base_currency,
                        snap.as_of_utc,
                        used_fx_sources,
                    )
                    bvals.append(
                        (bbar.close_raw * rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    )
                    aligned_pvals.append(snap.nav_base)
            if bvals:
                bench_series = tuple(bvals)
                if len(aligned_pvals) != len(daily_snaps):
                    bench_aligned_port_navs = tuple(aligned_pvals)

        markets_present = {b.market for blist in bars_by_symbol.values() for b in blist}
        ann_factor = 260 if len(markets_present) > 1 else 252
        cal_basis = "UNION_US_HK_260" if len(markets_present) > 1 else "TRADING_DAYS_252"

        end_ts = daily_snaps[-1].as_of_utc
        open_positions_count = 0
        open_positions_mtm_pnl = Decimal("0.00")
        for sym, lot in ledger.positions.items():
            if lot.quantity <= 0:
                continue
            open_positions_count += 1
            mark = last_known_price.get(sym, lot.avg_cost)
            raw_unrealized = (mark - lot.avg_cost) * Decimal(lot.quantity)
            rate = _rate_to_target(
                fx,
                lot.currency,
                base_currency,
                base_currency,
                end_ts,
                used_fx_sources,
            )
            open_positions_mtm_pnl += (raw_unrealized * rate).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )

        filled_orders_count = sum(
            1 for o in orders if o.status in {"FILLED", "PARTIALLY_FILLED"}
        )
        rejected_lot_count = sum(1 for o in orders if o.status == "REJECTED_LOT")

        metrics = compute_performance_metrics(
            initial_capital=initial_capital,
            daily_snapshots=tuple(daily_snaps),
            closed_trades=tuple(closed_trades),
            total_traded_notional=total_traded_notional,
            total_trading_cost=total_cost_base,
            benchmark_nav_series=bench_series,
            annualization_factor=ann_factor,
            benchmark_aligned_portfolio_navs=bench_aligned_port_navs,
            calendar_basis=cal_basis,
            open_positions_count=open_positions_count,
            open_positions_mtm_pnl=open_positions_mtm_pnl,
            filled_orders_count=filled_orders_count,
            rejected_lot_count=rejected_lot_count,
        )
        fx_source_summary = (
            "+".join(sorted(used_fx_sources)) if used_fx_sources else "BASE_CURRENCY_ONLY"
        )
        return EventBacktestOutput(
            run_id=run_id,
            strategy_id=strategy.metadata.strategy_id,
            strategy_version=strategy.metadata.version,
            execution_policy="T_CLOSE_TO_NEXT_OPEN",
            intraday_uncertainty_policy=INTRADAY_STOP_LIMIT_POLICY,
            orders=tuple(orders),
            daily_snapshots=tuple(daily_snaps),
            metrics=metrics,
            ledger_cash_final={k.value: str(v) for k, v in ledger.cash.items()},
            ledger_positions_final={
                sym: lot.quantity for sym, lot in ledger.positions.items() if lot.quantity > 0
            },
            base_currency=base_currency,
            fx_source=fx_source_summary,
            dataset_sha256=dataset_sha256,
            data_versions_by_symbol=data_versions_by_symbol,
            price_basis=price_basis,
            commission_total=commission_total_base.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            ),
            slippage_total=slippage_total_base.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            code_commit_sha=_resolve_code_commit_sha(),
        )
