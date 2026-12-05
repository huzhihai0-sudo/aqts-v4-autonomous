"""CLI & interactive Plotly HTML backtest report driven by a single Decimal ledger."""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, Side
from aqts_data.market_rules import MarketCalendarService
from aqts_data.quality import DataQualityValidator
from aqts_strategy.builtins import build_default_registry
from aqts_strategy.indicators import macd, rolling_support_resistance, rsi, sma
from aqts_strategy.registry import StrategyPlugin


def generate_oscillating_synthetic_bars(
    symbol: str, market: Market, start_date: date, num_days: int, base_price: Decimal
) -> tuple[NormalizedBar, ...]:
    """Generate realistic oscillating SYNTHETIC bars (explicitly tagged) for demo."""
    cal = MarketCalendarService()
    ccy = Currency.USD if market == Market.US else Currency.HKD
    tz = "America/New_York" if market == Market.US else "Asia/Hong_Kong"
    days: list[date] = []
    cur = start_date
    while len(days) < num_days:
        if cal.is_trading_day(market, cur):
            days.append(cur)
        cur += timedelta(days=1)

    bars: list[NormalizedBar] = []
    ingested = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    prev_c = base_price
    for i, d in enumerate(days):
        sess = cal.get_session(market, d)
        wave = Decimal(str(round(math.sin(i / 6.0) * 14.0 + i * 0.25, 2)))
        c_px = max(Decimal("10.00"), (base_price + wave)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        o_px = ((prev_c + c_px) / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        h_px = (max(o_px, c_px) + Decimal("2.50")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        l_px = max(Decimal("1.00"), (min(o_px, c_px) - Decimal("2.50"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        bars.append(
            NormalizedBar(
                instrument_uid=f"SYN:{market.value}:{symbol}",
                symbol=symbol,
                market=market,
                currency=ccy,
                interval=BarInterval.D1,
                provider="LOCAL_SYNTHETIC_DEMO",
                origin_tag=DataOriginTag.SYNTHETIC,
                timestamp_utc=sess.open_utc,
                market_date=d,
                exchange_tz=tz,
                ingested_at_utc=ingested,
                available_at_utc=sess.close_utc,
                data_version="syn-demo-v1",
                open_raw=o_px,
                high_raw=h_px,
                low_raw=l_px,
                close_raw=c_px,
                volume=150_000 + (i % 10) * 12_000,
            )
        )
        prev_c = c_px
    return tuple(bars)


def build_report(
    symbol: str,
    strategy_id: str,
    initial_cash: Decimal,
    fast: int,
    slow: int,
    cost_mode: CostMode,
    output_html: Path,
) -> dict[str, object]:
    output_html.parent.mkdir(parents=True, exist_ok=True)
    bars = generate_oscillating_synthetic_bars(
        symbol=symbol,
        market=Market.US,
        start_date=date(2026, 1, 2),
        num_days=90,
        base_price=Decimal("200.00"),
    )
    _, _, qa_report = DataQualityValidator().validate(bars, expected_version="syn-demo-v1")

    reg = build_default_registry()
    cls = reg.get_class(strategy_id)
    if strategy_id == "sma_crossover":
        strat: StrategyPlugin = cls(fast=fast, slow=slow)  # type: ignore[call-arg]
    else:
        strat = cls()

    engine = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(mode=cost_mode),
        max_position_weight=Decimal("0.95"),
        lot_sizes={symbol: 1},
    )
    out = engine.run(
        bars_by_symbol={symbol: bars},
        strategy=strat,
        initial_cash_by_currency={Currency.USD: initial_cash},
        base_currency=Currency.USD,
        benchmark_symbol=symbol,
        run_id=f"DEMO-{strategy_id.upper()}",
    )

    dates = [b.market_date.isoformat() for b in bars]
    closes = tuple(b.close_raw for b in bars)
    ma_fast = sma(closes, fast)
    ma_slow = sma(closes, slow)
    macd_pts = macd(closes)
    rsi_vals = rsi(closes, 14)
    sr_pts = rolling_support_resistance(bars, 20)

    # Single-ledger derived series
    navs = [float(s.nav_base) for s in out.daily_snapshots]
    bench_base = float(bars[0].close_raw)
    bench_navs = [float(initial_cash) * float(b.close_raw) / bench_base for b in bars]
    peak = navs[0]
    dd_pcts: list[float] = []
    for n in navs:
        peak = max(peak, n)
        dd_pcts.append((n - peak) / peak * 100.0 if peak > 0 else 0.0)
    weights = [
        float(s.weights_by_symbol.get(symbol, Decimal("0"))) * 100.0 for s in out.daily_snapshots
    ]

    filled = [o for o in out.orders if o.status == "FILLED"]
    buys = [o for o in filled if o.side == Side.BUY]
    sells = [o for o in filled if o.side == Side.SELL]

    fig = make_subplots(
        rows=5,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.03,
        row_heights=[0.42, 0.14, 0.14, 0.16, 0.14],
        subplot_titles=(
            f"{symbol} [SYNTHETIC] K-Line, Rolling 20D S/R & Order Fills",
            "MACD (12, 26, 9)",
            "RSI (14)",
            "Strategy NAV vs Benchmark ($)",
            "Drawdown (%) & Position Weight (%)",
        ),
    )
    fig.add_trace(
        go.Candlestick(
            x=dates,
            open=[float(b.open_raw) for b in bars],
            high=[float(b.high_raw) for b in bars],
            low=[float(b.low_raw) for b in bars],
            close=[float(b.close_raw) for b in bars],
            name="OHLC (SYNTHETIC)",
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[float(v) if v is not None else None for v in ma_fast],
            name=f"SMA({fast})",
            line={"width": 1.4},
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[float(v) if v is not None else None for v in ma_slow],
            name=f"SMA({slow})",
            line={"width": 1.4},
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[float(p.high) if p is not None else None for p in sr_pts],
            name="Rolling 20D Resistance (Causal)",
            line={"dash": "dot", "width": 1},
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[float(p.low) if p is not None else None for p in sr_pts],
            name="Rolling 20D Support (Causal)",
            line={"dash": "dot", "width": 1},
        ),
        row=1,
        col=1,
    )
    if buys:
        fig.add_trace(
            go.Scatter(
                x=[o.fill_date.isoformat() for o in buys if o.fill_date],
                y=[float(o.fill_price) for o in buys if o.fill_price],
                mode="markers",
                marker={"symbol": "triangle-up", "size": 11, "color": "#06b6d4"},
                text=[f"BUY qty={o.quantity} sig={o.signal_date}" for o in buys],
                name="BUY Fill (T+1 Open)",
            ),
            row=1,
            col=1,
        )
    if sells:
        fig.add_trace(
            go.Scatter(
                x=[o.fill_date.isoformat() for o in sells if o.fill_date],
                y=[float(o.fill_price) for o in sells if o.fill_price],
                mode="markers",
                marker={"symbol": "triangle-down", "size": 11, "color": "#f43f5e"},
                text=[f"SELL qty={o.quantity} sig={o.signal_date}" for o in sells],
                name="SELL Fill (T+1 Open)",
            ),
            row=1,
            col=1,
        )
    fig.add_trace(
        go.Bar(
            x=dates,
            y=[float(p.histogram) if p is not None else None for p in macd_pts],
            name="MACD Hist",
        ),
        row=2,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=[float(v) if v is not None else None for v in rsi_vals],
            name="RSI(14)",
        ),
        row=3,
        col=1,
    )
    fig.add_trace(go.Scatter(x=dates, y=navs, name="Strategy NAV ($)"), row=4, col=1)
    fig.add_trace(
        go.Scatter(x=dates, y=bench_navs, name="Benchmark ($)", line={"dash": "dash"}),
        row=4,
        col=1,
    )
    fig.add_trace(go.Scatter(x=dates, y=dd_pcts, fill="tozeroy", name="Drawdown (%)"), row=5, col=1)
    fig.add_trace(
        go.Scatter(x=dates, y=weights, name="Position Weight (%)", line={"dash": "dot"}),
        row=5,
        col=1,
    )
    fig.update_layout(
        height=1150,
        xaxis_rangeslider_visible=False,
        template="plotly_white",
        title=f"AQTS V0.1 Backtest Report | {symbol} | {strategy_id} | [SYNTHETIC DATA]",
    )
    chart_html = fig.to_html(full_html=False, include_plotlyjs="cdn")

    m = out.metrics
    trade_rows = "".join(
        f"<tr><td>{o.order_id}</td><td>{o.side.value}</td><td>{o.signal_date}</td>"
        f"<td>{o.fill_date}</td><td>{o.quantity}</td><td>{o.fill_price}</td>"
        f"<td>{o.cost_breakdown.total_all_in_cost if o.cost_breakdown else '0.00'}</td>"
        f"<td>{o.realized_pnl}</td><td>{o.status}</td></tr>"
        for o in out.orders
    )
    warn_html = "".join(f"<li>{w}</li>" for w in m.warnings) or "<li>None</li>"

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8" />
<title>AQTS V0.1 Backtest Report — {symbol} ({strategy_id})</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 24px; color: #111827; }}
.banner {{ background: #fef3c7; border-left: 4px solid #d97706;
  padding: 10px 14px; margin: 12px 0; }}
table {{ border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 13px; }}
th, td {{ border: 1px solid #d1d5db; padding: 6px 8px; text-align: left; }}
th {{ background: #f3f4f6; }}
</style></head><body>
<h1>AQTS V0.1 专业策略与回测交互式报告</h1>
<div class="banner"><strong>SYNTHETIC DATA WARNING：</strong>
本报告全部行情由本地合成生成器生成（origin_tag=SYNTHETIC），仅用于工程验证，非真实市场业绩。</div>
<h2>1. 回测参数、数据质量与绩效汇总（单一账本权威输出）</h2>
<table>
<tr><th>指标</th><th>数值</th><th>指标</th><th>数值</th></tr>
<tr><td>策略 / 版本</td><td>{out.strategy_id} ({out.strategy_version})</td>
<td>成本模式</td><td>{cost_mode.value}</td></tr>
<tr><td>初始资金</td><td>${m.initial_capital}</td><td>期末净值</td><td>${m.final_nav}</td></tr>
<tr><td>累计收益率</td><td>{m.cumulative_return_pct}%</td><td>基准收益率</td><td>{m.benchmark_return_pct}%</td></tr>
<tr><td>超额收益</td><td>{m.excess_return_pct}%</td>
<td>最大回撤 / 持续</td><td>{m.max_drawdown_pct}% / {m.max_drawdown_duration_days}d</td></tr>
<tr><td>Sharpe / Sortino</td><td>{m.sharpe_ratio or "N/A"} / {m.sortino_ratio or "N/A"}</td>
<td>Calmar</td><td>{m.calmar_ratio or "N/A"}</td></tr>
<tr><td>已平仓笔数 / 胜率</td><td>{m.closed_trades_count} / {m.win_rate_pct or "N/A"}%</td>
<td>盈亏比 / Profit Factor</td><td>{m.payoff_ratio or "N/A"} / {m.profit_factor or "N/A"}</td></tr>
<tr><td>换手率 / 总成本</td><td>{m.turnover_ratio} / ${m.total_trading_cost}</td>
<td>数据质量评分</td>
<td>{qa_report.quality_score} ({qa_report.clean_records}/{qa_report.total_records})</td></tr>
</table>
<h3>统计警告与口径说明</h3><ul>{warn_html}</ul>
<p><small>{out.intraday_uncertainty_policy}</small></p>
<h2>2. K线主图、因果滚动支撑阻力、指标副图、净值与回撤</h2>
{chart_html}
<h2>3. 逐笔交易与模拟订单账本</h2>
<table>
<tr><th>Order ID</th><th>Side</th><th>Signal Date</th><th>Fill Date</th><th>Qty</th>
<th>Fill Price</th><th>All-in Cost</th><th>Realized PnL</th><th>Status</th></tr>
{trade_rows}
</table>
</body></html>"""
    output_html.write_text(html, encoding="utf-8")

    # Export standardized JSON payload for future quantitative website API
    web_json = output_html.with_suffix(".json")
    payload: dict[str, object] = {
        "schema_version": "2.0.0",
        "origin_tag": "SYNTHETIC",
        "run_id": out.run_id,
        "symbol": symbol,
        "strategy_id": out.strategy_id,
        "cost_mode": cost_mode.value,
        "initial_capital": str(m.initial_capital),
        "final_nav": str(m.final_nav),
        "cumulative_return_pct": str(m.cumulative_return_pct),
        "max_drawdown_pct": str(m.max_drawdown_pct),
        "filled_orders": len(filled),
        "closed_trades": m.closed_trades_count,
        "total_trading_cost": str(m.total_trading_cost),
        "html_report": str(output_html),
    }
    web_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AQTS V0.1 synthetic backtest demo report.")
    parser.add_argument("--symbol", default="SYN_DEMO.US")
    parser.add_argument("--strategy", default="sma_crossover")
    parser.add_argument("--cash", default="100000.00")
    parser.add_argument("--fast", type=int, default=5)
    parser.add_argument("--slow", type=int, default=15)
    parser.add_argument("--cost-mode", default="BASE", choices=["ZERO", "BASE", "STRESS_2X"])
    parser.add_argument(
        "--output",
        default=str(
            Path(__file__).resolve().parent.parent
            / "artifacts"
            / "backtest_demo"
            / "backtest_demo_report.html"
        ),
    )
    args = parser.parse_args()
    res = build_report(
        symbol=args.symbol,
        strategy_id=args.strategy,
        initial_cash=Decimal(args.cash),
        fast=args.fast,
        slow=args.slow,
        cost_mode=CostMode(args.cost_mode),
        output_html=Path(args.output),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
