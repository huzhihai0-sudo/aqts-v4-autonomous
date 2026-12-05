"""Independent cross-validation comparing AQTS EventEngine vs clean-room Decimal verifier."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_backtest.independent_verifier import (
    IndependentVerificationReport,
    run_independent_sma_backtest,
    verify_backtest_output_independently,
)
from aqts_core.data_models import NormalizedBar
from aqts_data.corporate_actions import CorporateActionEvent
from aqts_strategy.builtins import (
    DonchianBreakoutStrategy,
    RsiMeanReversionStrategy,
    SmaCrossoverStrategy,
)
from aqts_strategy.registry import StrategyPlugin


@dataclass(frozen=True)
class CrossValidationReport:
    symbol: str
    fast_ma: int
    slow_ma: int
    initial_cash: Decimal
    aqts_final_nav: Decimal
    bt_final_nav: Decimal
    aqts_return_pct: Decimal
    bt_return_pct: Decimal
    aqts_max_dd_pct: Decimal
    bt_max_dd_pct: Decimal
    aqts_trade_count: int
    bt_trade_count: int
    nav_diff_pct: Decimal
    non_equivalent_notes: tuple[str, ...]
    independent_ledger_passed: bool = True
    independent_max_nav_diff: Decimal = Decimal("0.00")


def run_sma_cross_validation(
    bars: tuple[NormalizedBar, ...],
    fast: int = 5,
    slow: int = 12,
    initial_cash: Decimal = Decimal("100000.00"),
) -> CrossValidationReport:
    """Compare AQTS EventEngine vs clean-room independent Decimal engine on SMA crossover."""
    sym = bars[0].symbol
    ccy = bars[0].currency
    lot_size = 100 if bars[0].market.value == "HK" else 1

    # 1. Run AQTS EventDrivenBacktestEngine in ZERO cost mode
    cost_zero = VersionedCostModel(mode=CostMode.ZERO)
    aqts_engine = EventDrivenBacktestEngine(
        cost_model=cost_zero,
        max_position_weight=Decimal("0.95"),
        lot_sizes={sym: lot_size},
    )
    aqts_out = aqts_engine.run(
        bars_by_symbol={sym: bars},
        strategy=SmaCrossoverStrategy(fast=fast, slow=slow),
        initial_cash_by_currency={ccy: initial_cash},
        base_currency=ccy,
        run_id="XVAL-AQTS",
    )

    # 2. Run independent clean-room Decimal SMA engine (zero shared engine/strategy code)
    indep_sma = run_independent_sma_backtest(
        bars=bars,
        fast=fast,
        slow=slow,
        initial_cash=initial_cash,
        max_position_weight=Decimal("0.95"),
    )

    # 3. Also verify every fill/cash/NAV step via independent step-by-step ledger verifier
    ledger_check: IndependentVerificationReport = verify_backtest_output_independently(
        output=aqts_out,
        bars_by_symbol={sym: bars},
        initial_cash_by_currency={ccy: initial_cash},
        base_currency=ccy,
        cost_model=cost_zero,
    )

    aqts_fills = sum(1 for o in aqts_out.orders if o.status in ("FILLED", "PARTIALLY_FILLED"))
    nav_diff = (
        abs(aqts_out.metrics.final_nav - indep_sma.final_nav) / initial_cash * Decimal("100")
    ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    notes = (
        "Verified against clean-room standalone Decimal second engine (zero AGPL dependencies).",
        "Both engines enforce strict T-close crossover signal -> T+1 open fill and lot rounding.",
        f"Independent step-by-step ledger max_nav_diff={ledger_check.max_nav_diff}.",
    )
    return CrossValidationReport(
        symbol=sym,
        fast_ma=fast,
        slow_ma=slow,
        initial_cash=initial_cash,
        aqts_final_nav=aqts_out.metrics.final_nav,
        bt_final_nav=indep_sma.final_nav,
        aqts_return_pct=aqts_out.metrics.cumulative_return_pct,
        bt_return_pct=indep_sma.cumulative_return_pct,
        aqts_max_dd_pct=aqts_out.metrics.max_drawdown_pct,
        bt_max_dd_pct=indep_sma.max_drawdown_pct,
        aqts_trade_count=aqts_fills,
        bt_trade_count=indep_sma.filled_orders_count,
        nav_diff_pct=nav_diff,
        non_equivalent_notes=notes,
        independent_ledger_passed=ledger_check.passed,
        independent_max_nav_diff=ledger_check.max_nav_diff,
    )


@dataclass(frozen=True)
class MultiScenarioValidationItem:
    scenario: str
    strategy_id: str
    cost_mode: str
    passed: bool
    max_nav_diff: Decimal
    orders_count: int


def run_multi_scenario_cross_validation(
    *,
    us_bars: tuple[NormalizedBar, ...],
    hk_bars: tuple[NormalizedBar, ...] = (),
    split_actions: tuple[CorporateActionEvent, ...] = (),
    initial_cash_usd: Decimal = Decimal("100000.00"),
    initial_cash_hkd: Decimal = Decimal("500000.00"),
) -> tuple[MultiScenarioValidationItem, ...]:
    """Verify EventEngine step-by-step across BASE costs, HKD 100-lot, splits & multi-strategy."""
    scenarios: list[
        tuple[
            str,
            tuple[NormalizedBar, ...],
            StrategyPlugin,
            CostMode,
            tuple[CorporateActionEvent, ...],
        ]
    ] = [
        (
            "US_BASE_SMA",
            us_bars,
            SmaCrossoverStrategy(fast=4, slow=10),
            CostMode.BASE,
            (),
        ),
        (
            "US_BASE_RSI",
            us_bars,
            RsiMeanReversionStrategy(period=10, oversold=Decimal("35"), overbought=Decimal("65")),
            CostMode.BASE,
            (),
        ),
        (
            "US_BASE_DONCHIAN",
            us_bars,
            DonchianBreakoutStrategy(entry_period=10, exit_period=5),
            CostMode.BASE,
            (),
        ),
    ]
    if split_actions:
        scenarios.append(
            (
                "US_BASE_SPLIT_CA",
                us_bars,
                SmaCrossoverStrategy(fast=4, slow=10),
                CostMode.BASE,
                split_actions,
            )
        )
    if hk_bars:
        scenarios.append(
            (
                "HK_HKD_BASE_SMA",
                hk_bars,
                SmaCrossoverStrategy(fast=4, slow=10),
                CostMode.BASE,
                (),
            )
        )

    results: list[MultiScenarioValidationItem] = []
    for name, bars, strat, cmode, acts in scenarios:
        sym = bars[0].symbol
        ccy = bars[0].currency
        lot_size = 100 if bars[0].market.value == "HK" else 1
        init_cash = initial_cash_hkd if ccy.value == "HKD" else initial_cash_usd
        cmodel = VersionedCostModel(mode=cmode)
        eng = EventDrivenBacktestEngine(
            cost_model=cmodel,
            max_position_weight=Decimal("0.95"),
            lot_sizes={sym: lot_size},
        )
        out = eng.run(
            bars_by_symbol={sym: bars},
            strategy=strat,
            initial_cash_by_currency={ccy: init_cash},
            base_currency=ccy,
            corporate_actions=acts,
            run_id=f"XVAL-{name}",
        )
        rep = verify_backtest_output_independently(
            output=out,
            bars_by_symbol={sym: bars},
            initial_cash_by_currency={ccy: init_cash},
            base_currency=ccy,
            cost_model=cmodel,
            corporate_actions=acts,
        )
        results.append(
            MultiScenarioValidationItem(
                scenario=name,
                strategy_id=strat.metadata.strategy_id,
                cost_mode=cmode.value,
                passed=rep.passed,
                max_nav_diff=rep.max_nav_diff,
                orders_count=len(out.orders),
            )
        )
    return tuple(results)
