"""Task 7 tests: risk-based position sizing (1% NAV default, per-strategy override) & gap/halt stop-loss."""

from __future__ import annotations

from decimal import Decimal

from aqts_risk.position_sizing import (
    RiskSizingConfig,
    StrategyRiskOverride,
    compute_risk_sized_quantity,
    evaluate_stop_loss_trigger,
)


def test_risk_based_sizing_default_1pct_and_strategy_override() -> None:
    cfg = RiskSizingConfig(
        default_risk_per_trade_pct=Decimal("0.01"),
        default_stop_loss_pct=Decimal("0.05"),
        max_single_symbol_weight=Decimal("0.25"),
        strategy_overrides={
            "tight_strat": StrategyRiskOverride(
                risk_per_trade_pct=Decimal("0.005"), stop_loss_pct=Decimal("0.04")
            )
        },
    )
    # NAV=100,000, risk=1% ($1,000), entry=$100, stop=$95 ($5 risk/sh) -> 200 shares ($20k <= $25k cap)
    r1 = compute_risk_sized_quantity(
        account_nav=Decimal("100000"),
        entry_price=Decimal("100"),
        strategy_id="sma_crossover",
        config=cfg,
        lot_size=1,
    )
    assert r1.quantity == 200
    assert r1.stop_price == Decimal("95.0000")
    assert r1.actual_worst_case_loss == Decimal("1000.00")
    assert r1.actual_risk_pct == Decimal("0.0100")

    # Per-strategy override: 0.5% NAV ($500), 4% stop ($4/sh) -> 125 shares
    r2 = compute_risk_sized_quantity(
        account_nav=Decimal("100000"),
        entry_price=Decimal("100"),
        strategy_id="tight_strat",
        config=cfg,
        lot_size=1,
    )
    assert r2.quantity == 125
    assert r2.actual_worst_case_loss == Decimal("500.00")

    # HK board lot rounding: 100-share lot rounds 125 -> 100 shares
    r_hk = compute_risk_sized_quantity(
        account_nav=Decimal("100000"),
        entry_price=Decimal("100"),
        strategy_id="tight_strat",
        config=cfg,
        lot_size=100,
    )
    assert r_hk.quantity == 100


def test_stop_loss_gap_down_and_halt_limitations() -> None:
    # Gap down below stop: stop=95, open=82 -> fills at 82 with explicit gap_slippage flag & note
    ev_gap = evaluate_stop_loss_trigger(
        stop_price=Decimal("95"), bar_open=Decimal("82"), bar_low=Decimal("80")
    )
    assert ev_gap.triggered is True
    assert ev_gap.executable is True
    assert ev_gap.status == "GAP_SLIPPAGE_BELOW_STOP"
    assert ev_gap.expected_exit_price == Decimal("82")
    assert ev_gap.gap_slippage_occurred is True
    assert "跳空" in ev_gap.limitation_note

    # Halted stock: cannot execute stop-loss
    ev_halt = evaluate_stop_loss_trigger(
        stop_price=Decimal("95"), bar_open=Decimal("90"), bar_low=Decimal("90"), is_halted=True, volume=0
    )
    assert ev_halt.executable is False
    assert ev_halt.status == "DEFERRED_HALTED"
    assert "停牌" in ev_halt.limitation_note
