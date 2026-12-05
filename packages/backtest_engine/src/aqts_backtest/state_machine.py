"""Transparent Decimal state-machine backtester enforcing T-close -> T+1 open."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from aqts_core.protocols import Strategy
from aqts_core.types import (
    BacktestResult,
    MarketBar,
    PortfolioState,
    Side,
    Signal,
    TradeRecord,
)
from aqts_portfolio.ledger import verify_portfolio_identity


class DecimalStateMachineBacktestEngine:
    """Minimal deterministic backtest engine for TASK-001 contract verification."""

    def __init__(
        self,
        slippage_bps: Decimal = Decimal("5"),
        commission_per_share: Decimal = Decimal("0.005"),
        min_commission: Decimal = Decimal("1.00"),
        allocation_ratio: Decimal = Decimal("0.95"),
    ) -> None:
        self._slippage_bps = slippage_bps
        self._commission_per_share = commission_per_share
        self._min_commission = min_commission
        self._allocation_ratio = allocation_ratio

    def run(
        self,
        bars: tuple[MarketBar, ...],
        strategy: Strategy,
        initial_cash: Decimal,
        run_id: str = "BT-POC-001",
    ) -> BacktestResult:
        if not bars:
            raise ValueError("bars must not be empty")
        ordered = tuple(sorted(bars, key=lambda b: b.timestamp))
        cash = initial_cash.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        shares = 0
        pending_signal: Signal | None = None
        trades: list[TradeRecord] = []
        daily_states: list[PortfolioState] = []
        max_err = Decimal("0.00")
        base_ccy = ordered[0].instrument.currency
        symbol = ordered[0].instrument.symbol
        market = ordered[0].instrument.market

        for idx, bar in enumerate(ordered):
            # Step 1: Execute previous T-close signal at current T+1 open
            if pending_signal is not None:
                if pending_signal.side == Side.BUY and shares == 0:
                    fill_px = (
                        bar.open * (Decimal("1") + self._slippage_bps / Decimal("10000"))
                    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    qty = int((cash * self._allocation_ratio) // fill_px)
                    lot = bar.instrument.lot_size
                    qty = (qty // lot) * lot
                    if qty > 0:
                        fee = max(
                            self._min_commission,
                            (Decimal(qty) * self._commission_per_share).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            ),
                        )
                        gross = (Decimal(qty) * fill_px).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        cost = gross + fee
                        if cost <= cash:
                            cash = (cash - cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                            shares += qty
                            slip_cost = (Decimal(qty) * (fill_px - bar.open)).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            )
                            trades.append(
                                TradeRecord(
                                    trade_id=f"{run_id}-T{len(trades) + 1:03d}",
                                    symbol=symbol,
                                    market=market,
                                    currency=base_ccy,
                                    side=Side.BUY,
                                    signal_time=pending_signal.decision_time,
                                    fill_time=bar.timestamp,
                                    quantity=qty,
                                    fill_price_raw=fill_px,
                                    commission=fee,
                                    slippage_cost=slip_cost,
                                    cash_after=cash,
                                )
                            )
                elif pending_signal.side == Side.SELL and shares > 0:
                    fill_px = (
                        bar.open * (Decimal("1") - self._slippage_bps / Decimal("10000"))
                    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    qty = shares
                    fee = max(
                        self._min_commission,
                        (Decimal(qty) * self._commission_per_share).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        ),
                    )
                    gross = (Decimal(qty) * fill_px).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    proceeds = gross - fee
                    cash = (cash + proceeds).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    shares = 0
                    slip_cost = (Decimal(qty) * (bar.open - fill_px)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    trades.append(
                        TradeRecord(
                            trade_id=f"{run_id}-T{len(trades) + 1:03d}",
                            symbol=symbol,
                            market=market,
                            currency=base_ccy,
                            side=Side.SELL,
                            signal_time=pending_signal.decision_time,
                            fill_time=bar.timestamp,
                            quantity=qty,
                            fill_price_raw=fill_px,
                            commission=fee,
                            slippage_cost=slip_cost,
                            cash_after=cash,
                        )
                    )

            # Step 2: Mark-to-market at T close and verify accounting identity
            mv = (Decimal(shares) * bar.close).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            nav = (cash + mv).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            state = PortfolioState(
                as_of=bar.available_at,
                base_currency=base_ccy,
                cash=cash,
                positions={symbol: shares} if shares > 0 else {},
                market_value=mv,
                nav=nav,
            )
            err = verify_portfolio_identity(state)
            if err > max_err:
                max_err = err
            daily_states.append(state)

            # Step 3: Evaluate strategy strictly on prefix bars[:idx+1] (no future data)
            visible = ordered[: idx + 1]
            pending_signal = strategy.evaluate(visible_bars=visible, as_of=bar.available_at)

        return BacktestResult(
            run_id=run_id,
            strategy_version=strategy.version,
            execution_policy="T_CLOSE_TO_NEXT_OPEN",
            initial_cash=initial_cash,
            final_cash=cash,
            final_nav=daily_states[-1].nav,
            final_positions={symbol: shares} if shares > 0 else {},
            trades=tuple(trades),
            daily_states=tuple(daily_states),
            max_accounting_error=max_err,
        )
