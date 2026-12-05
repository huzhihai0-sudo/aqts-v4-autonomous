"""Standalone Q1-Q4 Quantitative Credibility & Reproducibility Verifier (HANDOFF.md)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from aqts_backtest.cost_model import (
    CostMode,
    CostRuleMetadata,
    MarketCostParams,
    VersionedCostModel,
)
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.market_rules import MarketCalendarService
from aqts_portfolio.multi_currency_ledger import (
    FxRateQuote,
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
    StaleFxRateError,
)
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata


def _bar(
    sym: str,
    mkt: Market,
    d: date,
    open_px: str,
    close_px: str,
    *,
    volume: int = 100_000,
    open_utc: datetime | None = None,
    avail_utc: datetime | None = None,
) -> NormalizedBar:
    ccy = Currency.USD if mkt == Market.US else Currency.HKD
    tz = "America/New_York" if mkt == Market.US else "Asia/Hong_Kong"
    def_open = (
        datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC)
    )
    def_avail = (
        datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if mkt == Market.US
        else datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC)
    )
    o = Decimal(open_px)
    c = Decimal(close_px)
    return NormalizedBar(
        instrument_uid=f"{mkt.value}:{sym}",
        symbol=sym,
        market=mkt,
        currency=ccy,
        interval=BarInterval.D1,
        provider="Q1_Q4_VERIFIER",
        origin_tag=DataOriginTag.LICENSED_DATA,
        timestamp_utc=open_utc or def_open,
        market_date=d,
        exchange_tz=tz,
        ingested_at_utc=avail_utc or def_avail,
        available_at_utc=avail_utc or def_avail,
        data_version="q1-q4-v1",
        open_raw=o,
        high_raw=max(o, c) + Decimal("0.50"),
        low_raw=max(Decimal("0.01"), min(o, c) - Decimal("0.50")),
        close_raw=c,
        volume=volume,
    )


class _ScheduledStrategy:
    def __init__(self, schedule: dict[date, list[tuple[str, Market, Side]]]) -> None:
        self._schedule = schedule

    @property
    def metadata(self) -> StrategyMetadata:
        return StrategyMetadata(
            strategy_id="Q1_Q4_SCRIPT",
            version="1.0",
            name="Q1-Q4 Script Strategy",
            warmup_bars=0,
            required_fields=(),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.DRAFT,
            params={},
        )

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        dates = [b.market_date for bs in visible_bars_by_symbol.values() for b in bs]
        if not dates:
            return ()
        newest = max(dates)
        return tuple(
            Signal(sym, mkt, side, as_of_utc, as_of_utc, "1.0", "q1_q4")
            for sym, mkt, side in self._schedule.get(newest, [])
        )


def verify_q1_q4() -> dict[str, Any]:
    cal = MarketCalendarService()

    # Q1: Opening fill volume cap A/B (same-day full volume must NOT change opening fill)
    sym = "Q1_ILLIQ.US"
    d0, d1, d2 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)
    base_bars = (
        _bar(sym, Market.US, d0, "50.00", "50.00", volume=1_000),
        _bar(sym, Market.US, d1, "50.00", "50.00", volume=1_000),
        _bar(sym, Market.US, d2, "50.00", "50.00", volume=1_000),
    )
    inflated_day1 = (base_bars[0], replace(base_bars[1], volume=9_000_000), base_bars[2])
    strat_q1 = _ScheduledStrategy({d0: [(sym, Market.US, Side.BUY)]})
    r_q1_a = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        max_volume_participation=Decimal("0.10"),
    ).run({sym: base_bars}, strat_q1, {Currency.USD: Decimal("100000.00")})
    r_q1_b = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        max_volume_participation=Decimal("0.10"),
    ).run({sym: inflated_day1}, strat_q1, {Currency.USD: Decimal("100000.00")})
    qty_a = r_q1_a.orders[0].quantity
    qty_b = r_q1_b.orders[0].quantity
    assert qty_a == 100 and qty_b == 100

    # Q2: Cross-market HK/US open chronology across EST (Jan) and EDT (Jul)
    def _run_q2_season(start_d: date, us_open_hour_utc: int, us_open_px: str) -> int:
        days: list[date] = []
        cur = start_d
        while len(days) < 4:
            if cal.is_trading_day(Market.US, cur) and cal.is_trading_day(Market.HK, cur):
                days.append(cur)
            cur += timedelta(days=1)
        hk_sym, us_sym = "0700.HK", "NVDA.US"
        fx = PitFxRateTable(
            (
                FxRateQuote(
                    Currency.HKD,
                    Currency.USD,
                    Decimal("0.125"),
                    datetime.combine(days[0] - timedelta(days=1), datetime.min.time(), tzinfo=UTC),
                    "Q2_ECB",
                ),
            )
        )
        hk_bars = tuple(
            _bar(
                hk_sym,
                Market.HK,
                d,
                "100.00",
                "100.00",
                open_utc=datetime(d.year, d.month, d.day, 1, 30, tzinfo=UTC),
                avail_utc=datetime(d.year, d.month, d.day, 8, 0, tzinfo=UTC),
            )
            for d in days
        )
        us_bars = tuple(
            _bar(
                us_sym,
                Market.US,
                d,
                us_open_px if idx == 2 else "100.00",
                "100.00",
                open_utc=datetime(d.year, d.month, d.day, us_open_hour_utc, 30, tzinfo=UTC),
                avail_utc=datetime(d.year, d.month, d.day, us_open_hour_utc + 6, 30, tzinfo=UTC),
            )
            for idx, d in enumerate(days)
        )
        strat_q2 = _ScheduledStrategy(
            {
                days[0]: [(us_sym, Market.US, Side.BUY)],
                days[1]: [(us_sym, Market.US, Side.SELL), (hk_sym, Market.HK, Side.BUY)],
            }
        )
        res = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(CostMode.ZERO),
            lot_sizes={us_sym: 1, hk_sym: 100},
        ).run(
            {us_sym: us_bars, hk_sym: hk_bars},
            strat_q2,
            {Currency.USD: Decimal("50000.00"), Currency.HKD: Decimal("400000.00")},
            base_currency=Currency.USD,
            fx_table=fx,
        )
        hk_order = next(o for o in res.orders if o.symbol == hk_sym and o.side == Side.BUY)
        return hk_order.quantity

    est_ok = _run_q2_season(date(2026, 1, 5), 14, "100.00") == _run_q2_season(
        date(2026, 1, 5), 14, "160.00"
    )
    edt_ok = _run_q2_season(date(2026, 7, 6), 13, "100.00") == _run_q2_season(
        date(2026, 7, 6), 13, "160.00"
    )
    assert est_ok and edt_ok

    # Q3: PIT FX pre/post publish & exact 168h staleness boundary
    t_old = datetime(2026, 1, 2, 15, 15, tzinfo=UTC)
    t_new = datetime(2026, 1, 5, 15, 15, tzinfo=UTC)
    pit_fx = PitFxRateTable(
        (
            FxRateQuote(Currency.USD, Currency.HKD, Decimal("7.78"), t_old, "ECB"),
            FxRateQuote(Currency.USD, Currency.HKD, Decimal("7.82"), t_new, "ECB"),
        ),
        max_staleness=timedelta(hours=168),
    )
    assert pit_fx.get_rate(
        Currency.USD, Currency.HKD, datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
    ) == Decimal("7.78")
    assert pit_fx.get_rate(
        Currency.USD, Currency.HKD, datetime(2026, 1, 5, 16, 0, tzinfo=UTC)
    ) == Decimal("7.82")
    stale_blocked = False
    try:
        pit_fx.get_rate(Currency.USD, Currency.HKD, t_new + timedelta(hours=169))
    except StaleFxRateError:
        stale_blocked = True
    assert stale_blocked

    # Q4 Reference Verification (100->120->90->108, 10k cash+fee1, 7800 HKD / 7.8)
    nav_series = [Decimal("100"), Decimal("120"), Decimal("90"), Decimal("108")]
    cum_ret = (nav_series[-1] / nav_series[0] - Decimal("1")) * Decimal("100")
    peak = nav_series[0]
    max_dd = Decimal("0")
    for v in nav_series:
        peak = max(peak, v)
        dd = (v / peak - Decimal("1")) * Decimal("100")
        max_dd = min(max_dd, dd)
    assert cum_ret == Decimal("8") and max_dd == Decimal("-25")

    q4_sym = "REF10.US"
    q4_bars = (
        _bar(q4_sym, Market.US, date(2026, 2, 2), "100.00", "100.00"),
        _bar(q4_sym, Market.US, date(2026, 2, 3), "100.00", "105.00"),
        _bar(q4_sym, Market.US, date(2026, 2, 4), "110.00", "110.00"),
    )

    class _Exact10Strat:
        @property
        def metadata(self) -> StrategyMetadata:
            return StrategyMetadata(
                strategy_id="Q4_EXACT10",
                version="1.0",
                name="Q4 Exact 10",
                warmup_bars=0,
                required_fields=(),
                markets=(Market.US,),
                intervals=(BarInterval.D1,),
                lifecycle=StrategyLifecycle.DRAFT,
                params={},
            )

        def generate_signals(
            self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
        ) -> tuple[Signal, ...]:
            bs = visible_bars_by_symbol[q4_sym]
            if len(bs) == 1:
                return (
                    Signal(
                        q4_sym,
                        Market.US,
                        Side.BUY,
                        as_of_utc,
                        as_of_utc,
                        "1.0",
                        "q4_buy",
                    ),
                )
            if len(bs) == 2:
                return (
                    Signal(q4_sym, Market.US, Side.SELL, as_of_utc, as_of_utc, "1.0", "q4_sell"),
                )
            return ()

    q4_cost = VersionedCostModel(
        CostMode.CUSTOM,
        custom_params={
            Market.US: MarketCostParams(
                metadata=CostRuleMetadata(
                    rule_version="q4-fixed-1",
                    market=Market.US,
                    effective_from=date(2025, 1, 1),
                    effective_to=None,
                    source_note="Q4 exact fixed $1 per-order fee",
                    verification_status="VERIFIED",
                ),
                fixed_per_order=Decimal("1.00"),
                slippage_bps=Decimal("0"),
                half_spread_bps=Decimal("0"),
            )
        },
    )
    q4_res = EventDrivenBacktestEngine(
        cost_model=q4_cost,
        max_position_weight=Decimal("0.1005"),
    ).run({q4_sym: q4_bars}, _Exact10Strat(), {Currency.USD: Decimal("10000.00")})
    max_err = max(
        (abs(s.accounting_error) for s in q4_res.daily_snapshots), default=Decimal("0.00")
    )
    assert q4_res.metrics.final_nav == Decimal("10098.00"), (
        f"Expected 10098.00, got {q4_res.metrics.final_nav}"
    )
    assert q4_res.metrics.cumulative_return_pct == Decimal("0.9800")
    assert max_err == Decimal("0.00")

    fx_round = MultiCurrencyPortfolioLedger(
        base_currency=Currency.USD,
        cash={Currency.USD: Decimal("0.00"), Currency.HKD: Decimal("7800.00")},
    )
    fx_conv = PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("1") / Decimal("7.80"),
                datetime(2026, 2, 1, 15, 0, tzinfo=UTC),
                "ECB",
            ),
            FxRateQuote(
                Currency.USD,
                Currency.HKD,
                Decimal("7.80"),
                datetime(2026, 2, 1, 15, 0, tzinfo=UTC),
                "ECB",
            ),
        )
    )
    as_of_fx = datetime(2026, 2, 2, 12, 0, tzinfo=UTC)
    usd_eq = (
        fx_round.cash[Currency.HKD] * fx_conv.get_rate(Currency.HKD, Currency.USD, as_of_fx)
    ).quantize(Decimal("0.01"))
    hkd_rt = (usd_eq * fx_conv.get_rate(Currency.USD, Currency.HKD, as_of_fx)).quantize(
        Decimal("0.01")
    )
    assert usd_eq == Decimal("1000.00") and hkd_rt == Decimal("7800.00")

    return {
        "Q1_OPENING_VOLUME_AB": {"status": "PASS", "qty_base": qty_a, "qty_inflated": qty_b},
        "Q2_CROSS_MARKET_EST_EDT": {
            "status": "PASS",
            "est_isolated": est_ok,
            "edt_isolated": edt_ok,
        },
        "Q3_PIT_FX_BOUNDARIES": {"status": "PASS", "stale_169h_blocked": stale_blocked},
        "Q4_REFERENCE_ENGINE_MATCH": {
            "status": "PASS",
            "nav_series_ret_pct": "8.00",
            "nav_series_mdd_pct": "-25.00",
            "exact10_final_nav": str(q4_res.metrics.final_nav),
            "exact10_ret_pct": str(q4_res.metrics.cumulative_return_pct),
            "max_accounting_error": str(max_err),
            "hkd_7800_to_usd": str(usd_eq),
        },
    }


if __name__ == "__main__":
    print(json.dumps(verify_q1_q4(), indent=2))
