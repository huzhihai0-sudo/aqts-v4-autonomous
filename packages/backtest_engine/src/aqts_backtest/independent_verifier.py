"""Clean-room independent Decimal step-by-step ledger & strategy verifier (zero AGPL)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_core.data_models import NormalizedBar
from aqts_core.types import Currency, Market, Side
from aqts_data.corporate_actions import ActionKind, CorporateActionEvent
from aqts_portfolio.multi_currency_ledger import PitFxRateTable

if TYPE_CHECKING:
    from aqts_backtest.event_engine import EventBacktestOutput, SimulatedOrderRecord

Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")
Q6 = Decimal("0.000001")


@dataclass(frozen=True)
class IndependentVerificationReport:
    """Result of independent second-engine reconciliation against EventBacktestOutput."""

    passed: bool
    max_nav_diff: Decimal
    cash_diff: Decimal
    pos_diff: int
    orders_verified: int
    snapshots_verified: int
    discrepancies: tuple[str, ...]
    daily_nav_series: tuple[Decimal, ...]


@dataclass(frozen=True)
class IndependentSmaResult:
    """Clean-room independent Decimal SMA crossover output for cross-validation."""

    final_nav: Decimal
    cumulative_return_pct: Decimal
    max_drawdown_pct: Decimal
    filled_orders_count: int
    round_trip_trades_count: int
    daily_nav_series: tuple[Decimal, ...]


def verify_backtest_output_independently(
    output: EventBacktestOutput,
    bars_by_symbol: dict[str, tuple[NormalizedBar, ...]],
    initial_cash_by_currency: dict[Currency, Decimal],
    base_currency: Currency = Currency.USD,
    fx_table: PitFxRateTable | None = None,
    cost_model: VersionedCostModel | None = None,
    corporate_actions: tuple[CorporateActionEvent, ...] = (),
    stamp_exempt_symbols: frozenset[str] = frozenset(),
) -> IndependentVerificationReport:
    """Recompute every fill, fee, cash balance, position basis, realized PnL, and daily NAV."""
    fx = fx_table or PitFxRateTable()
    cm = cost_model or VersionedCostModel(CostMode.BASE)

    cash: dict[Currency, Decimal] = {Currency.USD: Decimal("0.00"), Currency.HKD: Decimal("0.00")}
    cash.setdefault(base_currency, Decimal("0.00"))
    for ccy, amt in initial_cash_by_currency.items():
        cash[ccy] = (
            cash.get(ccy, Decimal("0.00")) + amt.quantize(Q2, rounding=ROUND_HALF_UP)
        ).quantize(Q2, rounding=ROUND_HALF_UP)

    positions: dict[str, int] = {}
    pos_ccy: dict[str, Currency] = {}
    basis: dict[str, Decimal] = {}
    open_buy_fees: dict[str, Decimal] = {}
    receivables: list[tuple[Currency, Decimal, date]] = []
    last_close: dict[str, Decimal] = {}

    by_sym_date: dict[str, dict[date, NormalizedBar]] = {}
    for sym, blist in bars_by_symbol.items():
        by_sym_date[sym] = {b.market_date: b for b in blist}

    actions_by_date: dict[date, list[CorporateActionEvent]] = {}
    for act in dict.fromkeys(corporate_actions):
        if act.symbol in by_sym_date:
            actions_by_date.setdefault(act.ex_date, []).append(act)

    orders_by_fill_date: dict[date, list[SimulatedOrderRecord]] = {}
    for o in output.orders:
        if o.status in ("FILLED", "PARTIALLY_FILLED") and o.fill_date is not None:
            orders_by_fill_date.setdefault(o.fill_date, []).append(o)

    discrepancies: list[str] = []
    max_nav_diff = Decimal("0.00")
    orders_verified = 0
    daily_nav_series: list[Decimal] = []

    for snap in output.daily_snapshots:
        cur_date = snap.market_date

        # 1. Settle due dividends & apply corporate actions on ex_date
        remaining_rec: list[tuple[Currency, Decimal, date]] = []
        for r_ccy, r_amt, r_pay in receivables:
            if r_pay <= cur_date:
                cash[r_ccy] = (cash[r_ccy] + r_amt).quantize(Q2, rounding=ROUND_HALF_UP)
            else:
                remaining_rec.append((r_ccy, r_amt, r_pay))
        receivables = remaining_rec

        for act in actions_by_date.get(cur_date, []):
            qty_held = positions.get(act.symbol, 0)
            if qty_held <= 0:
                continue
            if act.kind in (ActionKind.SPLIT, ActionKind.REVERSE_SPLIT):
                exact = Decimal(qty_held) * act.value
                if exact != exact.to_integral_value():
                    discrepancies.append(f"{cur_date} {act.symbol}: fractional split {exact}")
                    continue
                positions[act.symbol] = int(exact)
            elif act.kind == ActionKind.CASH_DIVIDEND:
                div_amt = (Decimal(qty_held) * act.value).quantize(Q2, rounding=ROUND_HALF_UP)
                ccy = pos_ccy[act.symbol]
                pay_dt = act.pay_date or act.ex_date
                if pay_dt <= act.ex_date:
                    cash[ccy] = (cash[ccy] + div_amt).quantize(Q2, rounding=ROUND_HALF_UP)
                else:
                    receivables.append((ccy, div_amt, pay_dt))

        # 2. Independently recompute and apply every fill on cur_date
        for ord_rec in orders_by_fill_date.get(cur_date, []):
            orders_verified += 1
            bar = by_sym_date.get(ord_rec.symbol, {}).get(cur_date)
            if bar is None:
                discrepancies.append(f"{ord_rec.order_id}: missing bar on fill_date {cur_date}")
                continue
            if bar.volume <= 0:
                discrepancies.append(f"{ord_rec.order_id}: filled on zero volume bar {cur_date}")
            if ord_rec.raw_open_price != bar.open_raw:
                discrepancies.append(
                    f"{ord_rec.order_id}: raw_open_price {ord_rec.raw_open_price} != {bar.open_raw}"
                )
            cb = cm.calculate(
                market=bar.market,
                side=ord_rec.side,
                raw_price=bar.open_raw,
                quantity=ord_rec.quantity,
                trade_date=cur_date,
                stamp_exempt=ord_rec.symbol in stamp_exempt_symbols,
            )
            if cb.effective_fill_price != ord_rec.fill_price:
                discrepancies.append(
                    f"{ord_rec.order_id}: fill_price {ord_rec.fill_price} "
                    f"!= {cb.effective_fill_price}"
                )
            if (
                ord_rec.cost_breakdown is None
                or cb.total_explicit_fees != ord_rec.cost_breakdown.total_explicit_fees
            ):
                discrepancies.append(f"{ord_rec.order_id}: fee mismatch vs CostModel")

            gross = (Decimal(ord_rec.quantity) * cb.effective_fill_price).quantize(
                Q2, rounding=ROUND_HALF_UP
            )
            fees = cb.total_explicit_fees
            sym = ord_rec.symbol
            ccy = bar.currency
            pos_ccy[sym] = ccy

            if ord_rec.side == Side.BUY:
                outflow = (gross + fees).quantize(Q2, rounding=ROUND_HALF_UP)
                if outflow > cash.get(ccy, Decimal("0.00")):
                    discrepancies.append(
                        f"{ord_rec.order_id}: insufficient {ccy.value} cash "
                        f"{cash.get(ccy)} < {outflow}"
                    )
                cash[ccy] = (cash.get(ccy, Decimal("0.00")) - outflow).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
                positions[sym] = positions.get(sym, 0) + ord_rec.quantity
                basis[sym] = basis.get(sym, Decimal("0.00")) + gross
                open_buy_fees[sym] = open_buy_fees.get(sym, Decimal("0.00")) + fees
            elif ord_rec.side == Side.SELL:
                held = positions.get(sym, 0)
                if ord_rec.quantity > held:
                    discrepancies.append(
                        f"{ord_rec.order_id}: oversell {ord_rec.quantity} > held {held}"
                    )
                    continue
                proceeds = (gross - fees).quantize(Q2, rounding=ROUND_HALF_UP)
                cur_basis = basis.get(sym, Decimal("0.00"))
                cost_sold = (cur_basis * ord_rec.quantity / held).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )
                basis[sym] = cur_basis - cost_sold
                raw_rpnl = (proceeds - cost_sold).quantize(Q2, rounding=ROUND_HALF_UP)
                if ord_rec.quantity == held:
                    entry_fee_share = open_buy_fees.pop(sym, Decimal("0.00"))
                else:
                    open_fees = open_buy_fees.get(sym, Decimal("0.00"))
                    entry_fee_share = (
                        open_fees * Decimal(ord_rec.quantity) / Decimal(held)
                    ).quantize(Q2, rounding=ROUND_HALF_UP)
                    open_buy_fees[sym] = (open_fees - entry_fee_share).quantize(
                        Q2, rounding=ROUND_HALF_UP
                    )
                expected_rpnl = (raw_rpnl - entry_fee_share).quantize(Q2, rounding=ROUND_HALF_UP)
                if expected_rpnl != ord_rec.realized_pnl:
                    discrepancies.append(
                        f"{ord_rec.order_id}: rpnl {ord_rec.realized_pnl} "
                        f"!= expected {expected_rpnl}"
                    )
                positions[sym] = held - ord_rec.quantity
                cash[ccy] = (cash.get(ccy, Decimal("0.00")) + proceeds).quantize(
                    Q2, rounding=ROUND_HALF_UP
                )

        # 3. Independently compute close-of-day mark-to-market NAV
        for sym, dmap in by_sym_date.items():
            vis = [
                b for d, b in dmap.items() if d <= cur_date and b.available_at_utc <= snap.as_of_utc
            ]
            if vis:
                last_close[sym] = max(vis, key=lambda b: b.market_date).close_raw

        total_cash_base = Decimal("0.00")
        for ccy, amt in cash.items():
            if amt != Decimal("0.00"):
                rate = fx.get_quote(ccy, base_currency, snap.as_of_utc).rate
                total_cash_base += (amt * rate).quantize(Q2, rounding=ROUND_HALF_UP)

        rec_base = Decimal("0.00")
        for r_ccy, r_amt, _ in receivables:
            if r_amt != Decimal("0.00"):
                rate = fx.get_quote(r_ccy, base_currency, snap.as_of_utc).rate
                rec_base += (r_amt * rate).quantize(Q2, rounding=ROUND_HALF_UP)

        mv_base = Decimal("0.00")
        for sym, qty in positions.items():
            if qty > 0:
                px = last_close[sym]
                rate = fx.get_quote(pos_ccy[sym], base_currency, snap.as_of_utc).rate
                mv_base += (Decimal(qty) * px * rate).quantize(Q2, rounding=ROUND_HALF_UP)

        indep_nav = (total_cash_base + rec_base + mv_base).quantize(Q2, rounding=ROUND_HALF_UP)
        daily_nav_series.append(indep_nav)
        nav_diff = abs(indep_nav - snap.nav_base)
        if nav_diff > max_nav_diff:
            max_nav_diff = nav_diff
        if nav_diff > Decimal("0.00"):
            discrepancies.append(
                f"{cur_date}: independent NAV {indep_nav} != engine NAV {snap.nav_base}"
            )

    all_ccys = set(cash.keys()) | {Currency(k) for k in output.ledger_cash_final}
    cash_diff = Decimal("0.00")
    for ccy in all_ccys:
        c_indep = cash.get(ccy, Decimal("0.00"))
        c_out = Decimal(output.ledger_cash_final.get(ccy.value, "0.00"))
        cash_diff = max(cash_diff, abs(c_indep - c_out))

    all_syms = set(positions.keys()) | set(output.ledger_positions_final.keys())
    pos_diff = sum(
        abs(positions.get(s, 0) - output.ledger_positions_final.get(s, 0)) for s in all_syms
    )

    passed = (
        max_nav_diff == Decimal("0.00")
        and cash_diff == Decimal("0.00")
        and pos_diff == 0
        and len(discrepancies) == 0
    )
    return IndependentVerificationReport(
        passed=passed,
        max_nav_diff=max_nav_diff,
        cash_diff=cash_diff,
        pos_diff=pos_diff,
        orders_verified=orders_verified,
        snapshots_verified=len(output.daily_snapshots),
        discrepancies=tuple(discrepancies),
        daily_nav_series=tuple(daily_nav_series),
    )


def run_independent_sma_backtest(
    bars: tuple[NormalizedBar, ...],
    fast: int = 5,
    slow: int = 12,
    initial_cash: Decimal = Decimal("100000.00"),
    max_position_weight: Decimal = Decimal("0.95"),
) -> IndependentSmaResult:
    """Standalone clean-room Decimal SMA crossover backtest (T-close signal -> T+1 open fill)."""
    if fast <= 0 or slow <= fast:
        raise ValueError("Require 0 < fast < slow")
    ordered = sorted(bars, key=lambda b: b.market_date)
    if not ordered:
        raise ValueError("bars must not be empty")

    lot_size = 100 if ordered[0].market == Market.HK else 1
    cash = initial_cash.quantize(Q2, rounding=ROUND_HALF_UP)
    shares = 0
    pending_side: Side | None = None
    filled_orders = 0
    round_trips = 0
    daily_navs: list[Decimal] = []
    closes_history: list[Decimal] = []
    prev_f: Decimal | None = None
    prev_s: Decimal | None = None

    for bar in ordered:
        # 1. Execute pending signal at today's open (zero cost mode for direct parity)
        if pending_side == Side.BUY and shares == 0 and bar.volume > 0:
            budget = (cash * max_position_weight).quantize(Q2, rounding=ROUND_HALF_UP)
            raw_qty = int(budget // bar.open_raw)
            qty = (raw_qty // lot_size) * lot_size
            if qty > 0:
                cost = (Decimal(qty) * bar.open_raw).quantize(Q2, rounding=ROUND_HALF_UP)
                if cost <= cash:
                    cash = (cash - cost).quantize(Q2, rounding=ROUND_HALF_UP)
                    shares += qty
                    filled_orders += 1
        elif pending_side == Side.SELL and shares > 0 and bar.volume > 0:
            proceeds = (Decimal(shares) * bar.open_raw).quantize(Q2, rounding=ROUND_HALF_UP)
            cash = (cash + proceeds).quantize(Q2, rounding=ROUND_HALF_UP)
            shares = 0
            filled_orders += 1
            round_trips += 1
        pending_side = None

        # 2. Mark-to-market at close
        nav = (cash + Decimal(shares) * bar.close_raw).quantize(Q2, rounding=ROUND_HALF_UP)
        daily_navs.append(nav)

        # 3. Evaluate SMA crossover strictly on visible closes[:t+1]
        closes_history.append(bar.close_raw)
        if len(closes_history) >= slow:
            cur_f = (sum(closes_history[-fast:], Decimal("0")) / Decimal(fast)).quantize(
                Q6, rounding=ROUND_HALF_UP
            )
            cur_s = (sum(closes_history[-slow:], Decimal("0")) / Decimal(slow)).quantize(
                Q6, rounding=ROUND_HALF_UP
            )
            if len(closes_history) >= slow + 1 and prev_f is not None and prev_s is not None:
                if prev_f <= prev_s and cur_f > cur_s:
                    pending_side = Side.BUY
                elif prev_f >= prev_s and cur_f < cur_s:
                    pending_side = Side.SELL
            prev_f = cur_f
            prev_s = cur_s

    final_nav = daily_navs[-1]
    ret_pct = ((final_nav - initial_cash) / initial_cash * Decimal("100")).quantize(
        Q4, rounding=ROUND_HALF_UP
    )
    peak = daily_navs[0]
    max_dd = Decimal("0.0000")
    for nav in daily_navs:
        if nav >= peak:
            peak = nav
        elif peak > Decimal("0"):
            dd = ((nav - peak) / peak * Decimal("100")).quantize(Q4, rounding=ROUND_HALF_UP)
            if dd < max_dd:
                max_dd = dd

    return IndependentSmaResult(
        final_nav=final_nav,
        cumulative_return_pct=ret_pct,
        max_drawdown_pct=max_dd,
        filled_orders_count=filled_orders,
        round_trip_trades_count=round_trips,
        daily_nav_series=tuple(daily_navs),
    )
