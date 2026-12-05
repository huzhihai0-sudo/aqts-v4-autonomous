"""21-metric performance & risk analyzer with explicit formulas and N/A guards."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from aqts_portfolio.multi_currency_ledger import DailyPortfolioSnapshot

Q4 = Decimal("0.0001")
Q2 = Decimal("0.01")


@dataclass(frozen=True)
class ClosedTradeSummary:
    symbol: str
    entry_date: str
    exit_date: str
    quantity: int
    realized_pnl: Decimal
    total_cost: Decimal


@dataclass(frozen=True)
class PerformanceMetrics:
    initial_capital: Decimal
    final_nav: Decimal
    cumulative_return_pct: Decimal | None
    annualized_return_pct: Decimal | None
    annualized_volatility_pct: Decimal | None
    sharpe_ratio: Decimal | None
    sortino_ratio: Decimal | None
    calmar_ratio: Decimal | None
    max_drawdown_pct: Decimal | None
    max_drawdown_duration_days: int
    closed_trades_count: int
    win_rate_pct: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    payoff_ratio: Decimal | None
    profit_factor: Decimal | None
    turnover_ratio: Decimal
    total_trading_cost: Decimal
    avg_cash_ratio_pct: Decimal
    max_position_concentration_pct: Decimal
    benchmark_return_pct: Decimal | None
    excess_return_pct: Decimal | None
    annualization_factor: int
    warnings: tuple[str, ...]
    calendar_basis: str = "TRADING_DAYS_252"
    open_positions_count: int = 0
    open_positions_mtm_pnl: Decimal = Decimal("0.00")
    filled_orders_count: int = 0
    rejected_lot_count: int = 0


def _quantize_clean(val: Decimal, quantum: Decimal) -> Decimal:
    q = val.quantize(quantum, rounding=ROUND_HALF_UP)
    return Decimal("0").quantize(quantum) if q == Decimal("0") else q


def compute_performance_metrics(
    initial_capital: Decimal,
    daily_snapshots: tuple[DailyPortfolioSnapshot, ...],
    closed_trades: tuple[ClosedTradeSummary, ...],
    total_traded_notional: Decimal,
    total_trading_cost: Decimal,
    benchmark_nav_series: tuple[Decimal, ...] | None = None,
    annualization_factor: int = 252,
    risk_free_rate_annual: Decimal = Decimal("0.00"),
    benchmark_aligned_portfolio_navs: tuple[Decimal, ...] | None = None,
    calendar_basis: str = "TRADING_DAYS_252",
    open_positions_count: int = 0,
    open_positions_mtm_pnl: Decimal = Decimal("0.00"),
    filled_orders_count: int | None = None,
    rejected_lot_count: int = 0,
) -> PerformanceMetrics:
    """Compute 21 performance metrics; return None (N/A) + warning when statistically invalid."""
    warnings: list[str] = []
    if not daily_snapshots:
        raise ValueError("daily_snapshots must not be empty")
    if annualization_factor <= 0:
        raise ValueError("annualization_factor must be positive")

    navs = [s.nav_base for s in daily_snapshots]
    final_nav = navs[-1]
    cum_ret = (
        _quantize_clean((final_nav - initial_capital) / initial_capital * Decimal("100"), Q4)
        if initial_capital > Decimal("0")
        else Decimal("0.0000")
    )

    # Daily returns
    daily_rets: list[float] = []
    for i in range(1, len(navs)):
        if navs[i - 1] > Decimal("0"):
            daily_rets.append(float((navs[i] - navs[i - 1]) / navs[i - 1]))

    # Max drawdown & duration
    peak = navs[0]
    max_dd = Decimal("0.0000")
    cur_dd_days = 0
    max_dd_days = 0
    for nav in navs:
        if nav >= peak:
            peak = nav
            cur_dd_days = 0
        else:
            cur_dd_days += 1
            if cur_dd_days > max_dd_days:
                max_dd_days = cur_dd_days
            if peak > Decimal("0"):
                dd = (nav - peak) / peak * Decimal("100")
                if dd < max_dd:
                    max_dd = _quantize_clean(dd, Q4)

    ann_ret: Decimal | None = None
    ann_vol: Decimal | None = None
    sharpe: Decimal | None = None
    sortino: Decimal | None = None
    calmar: Decimal | None = None

    if len(daily_rets) < 2:
        warnings.append("INSUFFICIENT_OBSERVATIONS: <2 return periods; annualized ratios N/A.")
    else:
        if len(daily_rets) < 20:
            warnings.append(
                f"SMALL_SAMPLE_WINDOW: only {len(daily_rets)} daily returns; use caution."
            )
        if initial_capital > Decimal("0"):
            total_growth = float(final_nav / initial_capital)
            if total_growth > 0:
                try:
                    cagr = (total_growth ** (annualization_factor / len(daily_rets)) - 1.0) * 100.0
                    if math.isfinite(cagr):
                        ann_ret = _quantize_clean(Decimal(str(cagr)), Q4)
                except OverflowError:
                    warnings.append("CAGR_OVERFLOW: annualized return exceeded float range; N/A.")
            elif final_nav == Decimal("0"):
                ann_ret = Decimal("-100.0000")

        mean_r = sum(daily_rets) / len(daily_rets)
        var = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
        std_r = math.sqrt(var)
        rf_daily = float(risk_free_rate_annual) / annualization_factor

        ann_vol = _quantize_clean(Decimal(str(std_r * math.sqrt(annualization_factor) * 100.0)), Q4)
        if std_r > 0.0:
            sh = ((mean_r - rf_daily) / std_r) * math.sqrt(annualization_factor)
            sharpe = _quantize_clean(Decimal(str(sh)), Q4)
        else:
            warnings.append("ZERO_VOLATILITY: return std is 0; Sharpe/Sortino reported as N/A.")

        downside = [min(0.0, r - rf_daily) ** 2 for r in daily_rets]
        # Align denominator convention (N-1) with Sharpe sample standard deviation (BUG-BT-09).
        down_std = math.sqrt(sum(downside) / (len(daily_rets) - 1))
        if down_std > 0.0:
            so = ((mean_r - rf_daily) / down_std) * math.sqrt(annualization_factor)
            sortino = _quantize_clean(Decimal(str(so)), Q4)
        elif std_r > 0.0:
            warnings.append(
                "ZERO_DOWNSIDE_VOLATILITY: downside deviation is 0; Sortino reported as N/A."
            )

        if ann_ret is not None and max_dd < Decimal("0"):
            calmar = _quantize_clean(ann_ret / abs(max_dd), Q4)

    # Trade stats
    n_closed = len(closed_trades)
    wins = [t.realized_pnl for t in closed_trades if t.realized_pnl > Decimal("0")]
    losses = [t.realized_pnl for t in closed_trades if t.realized_pnl < Decimal("0")]
    win_rate: Decimal | None = None
    avg_win: Decimal | None = None
    avg_loss: Decimal | None = None
    payoff: Decimal | None = None
    pf: Decimal | None = None

    if n_closed == 0:
        if open_positions_count > 0:
            warnings.append(
                f"NO_CLOSED_TRADES: {open_positions_count} open position(s) active "
                f"(MTM unrealized PnL={open_positions_mtm_pnl}); closed-trade ratios N/A."
            )
        else:
            warnings.append("NO_CLOSED_TRADES: win rate, payoff ratio, and profit factor are N/A.")
    else:
        if n_closed < 30:
            warnings.append(f"LOW_TRADE_COUNT: {n_closed} closed trades (<30).")
        win_rate = _quantize_clean(Decimal(len(wins)) / Decimal(n_closed) * Decimal("100"), Q4)
        if wins:
            avg_win = _quantize_clean(sum(wins, Decimal("0")) / Decimal(len(wins)), Q2)
        if losses:
            avg_loss = _quantize_clean(sum(losses, Decimal("0")) / Decimal(len(losses)), Q2)
        else:
            warnings.append("NO_LOSING_TRADES: payoff ratio and profit factor reported as N/A.")
        if avg_win is not None and avg_loss is not None and avg_loss != Decimal("0"):
            payoff = _quantize_clean(avg_win / abs(avg_loss), Q4)
        gross_profit = sum(wins, Decimal("0"))
        gross_loss = abs(sum(losses, Decimal("0")))
        if gross_loss > Decimal("0"):
            pf = _quantize_clean(gross_profit / gross_loss, Q4)

    avg_nav = sum(navs, Decimal("0")) / Decimal(len(navs))
    turnover = (
        (total_traded_notional / avg_nav).quantize(Q4, rounding=ROUND_HALF_UP)
        if avg_nav > Decimal("0")
        else Decimal("0.0000")
    )
    avg_cash_pct = (
        sum((s.cash_ratio for s in daily_snapshots), Decimal("0"))
        / Decimal(len(daily_snapshots))
        * Decimal("100")
    ).quantize(Q4, rounding=ROUND_HALF_UP)
    max_conc = Decimal("0.0000")
    for s in daily_snapshots:
        for w in s.weights_by_symbol.values():
            wp = (w * Decimal("100")).quantize(Q4, rounding=ROUND_HALF_UP)
            if wp > max_conc:
                max_conc = wp

    bench_ret: Decimal | None = None
    excess_ret: Decimal | None = None
    if benchmark_nav_series and len(benchmark_nav_series) >= 2 and benchmark_nav_series[0] > 0:
        bench_ret = (
            (benchmark_nav_series[-1] - benchmark_nav_series[0])
            / benchmark_nav_series[0]
            * Decimal("100")
        ).quantize(Q4, rounding=ROUND_HALF_UP)
        if (
            benchmark_aligned_portfolio_navs is not None
            and len(benchmark_aligned_portfolio_navs) == len(benchmark_nav_series)
            and benchmark_aligned_portfolio_navs[0] > Decimal("0")
        ):
            aligned_port_ret = (
                (benchmark_aligned_portfolio_navs[-1] - benchmark_aligned_portfolio_navs[0])
                / benchmark_aligned_portfolio_navs[0]
                * Decimal("100")
            ).quantize(Q4, rounding=ROUND_HALF_UP)
            excess_ret = (aligned_port_ret - bench_ret).quantize(Q4, rounding=ROUND_HALF_UP)
        else:
            excess_ret = (cum_ret - bench_ret).quantize(Q4, rounding=ROUND_HALF_UP)

    zero_filled = filled_orders_count is not None and filled_orders_count == 0
    effective_filled_count = (
        filled_orders_count if filled_orders_count is not None else len(closed_trades)
    )
    if rejected_lot_count > 0:
        warnings.append(
            f"INSUFFICIENT_FUNDS_FOR_LOT: 有 {rejected_lot_count} 笔买入因资金不足 1 手（港股整手向下取整后为 0 股）被明确标记拦截。"
        )
    if zero_filled:
        warnings.insert(
            0,
            "ZERO_FILLED_TRADES: 本次回测 0 笔成交，累计收益、超额收益与最大回撤均无效（显示为 —）。",
        )
        cum_ret_out: Decimal | None = None
        ann_ret = None
        ann_vol = None
        sharpe = None
        sortino = None
        calmar = None
        max_dd_out: Decimal | None = None
        excess_ret = None
    else:
        cum_ret_out = cum_ret
        max_dd_out = max_dd

    return PerformanceMetrics(
        initial_capital=initial_capital,
        final_nav=final_nav,
        cumulative_return_pct=cum_ret_out,
        annualized_return_pct=ann_ret,
        annualized_volatility_pct=ann_vol,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        max_drawdown_pct=max_dd_out,
        max_drawdown_duration_days=max_dd_days,
        closed_trades_count=n_closed,
        win_rate_pct=win_rate,
        avg_win=avg_win,
        avg_loss=avg_loss,
        payoff_ratio=payoff,
        profit_factor=pf,
        turnover_ratio=turnover,
        total_trading_cost=total_trading_cost.quantize(Q2, rounding=ROUND_HALF_UP),
        avg_cash_ratio_pct=avg_cash_pct,
        max_position_concentration_pct=max_conc,
        benchmark_return_pct=bench_ret,
        excess_return_pct=excess_ret,
        annualization_factor=annualization_factor,
        warnings=tuple(warnings),
        calendar_basis=calendar_basis,
        open_positions_count=open_positions_count,
        open_positions_mtm_pnl=open_positions_mtm_pnl.quantize(Q2, rounding=ROUND_HALF_UP),
        filled_orders_count=effective_filled_count,
        rejected_lot_count=rejected_lot_count,
    )
