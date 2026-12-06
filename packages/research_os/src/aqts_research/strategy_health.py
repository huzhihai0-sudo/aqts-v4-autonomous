"""Stage 3: Multi-symbol OOS Strategy Health Check, Multiple-Testing Hurdle, and Portfolio Combiner."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, NormalizedBar
from aqts_core.types import Currency, Market, Side, Signal
from aqts_data.hk_board_lots import resolve_hk_board_lot
from aqts_data.parquet_lake import ParquetDataLake
from aqts_strategy.builtins import BuyAndHoldStrategy, build_default_registry
from aqts_strategy.catalog_zh import get_strategy_catalog_entry
from aqts_strategy.registry import StrategyLifecycle, StrategyMetadata

# Leveraged / inverse / ultra-short-vol ETFs excluded from default 30+ stock health check universe
LEVERAGED_OR_INVERSE_ETFS: frozenset[str] = frozenset(
    {
        "TQQQ.US", "SQQQ.US", "SOXL.US", "SOXS.US", "SPXL.US", "SPYU.US",
        "NVDL.US", "NVDX.US", "TSLL.US", "TSLG.US", "GGLL.US", "BABX.US",
        "MAGX.US", "MUU.US", "TNA.US", "UDOW.US", "UGL.US", "UVIX.US",
        "YINN.US", "YANG.US", "GDXU.US",
    }
)


@dataclass(frozen=True)
class HealthCheckRules:
    min_universe_size: int = 30
    oos_ratio: float = 0.40
    min_oos_trades_per_symbol: int = 4
    min_valid_symbol_ratio: float = 0.50
    min_beat_bh_ratio: float = 0.50
    max_mdd_worse_tolerance_pct: float = 5.0
    base_sharpe_hurdle: float = 0.0
    multiple_testing_penalty_k: float = 0.05  # hurdle += k * ln(1 + total_trials)
    high_corr_threshold: float = 0.75

    def sharpe_hurdle_for_trials(self, total_trials: int) -> float:
        return round(
            self.base_sharpe_hurdle + self.multiple_testing_penalty_k * math.log(1 + max(0, total_trials)),
            4,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_universe_size": self.min_universe_size,
            "oos_ratio": self.oos_ratio,
            "min_oos_trades_per_symbol": self.min_oos_trades_per_symbol,
            "min_valid_symbol_ratio": self.min_valid_symbol_ratio,
            "min_beat_bh_ratio": self.min_beat_bh_ratio,
            "max_mdd_worse_tolerance_pct": self.max_mdd_worse_tolerance_pct,
            "base_sharpe_hurdle": self.base_sharpe_hurdle,
            "multiple_testing_penalty_k": self.multiple_testing_penalty_k,
            "high_corr_threshold": self.high_corr_threshold,
            "multiple_testing_formula": "adjusted_sharpe_hurdle = base_sharpe_hurdle + 0.05 * ln(1 + total_trials)",
        }


def select_default_health_universe(lake_dir: Path, target_count: int = 35) -> list[str]:
    """Select >= 30 non-leveraged stocks/ETFs with >= 5 years (>=1200 bars) of ForwardAdjust history."""
    lake = ParquetDataLake(lake_dir)
    import pyarrow.parquet as pq

    counts: dict[str, int] = {}
    for f in (lake_dir / "normalized").rglob("*.parquet"):
        t = pq.read_table(f, columns=["symbol"])
        for s in t.column("symbol").to_pylist():
            if s:
                counts[str(s)] = counts.get(str(s), 0) + 1

    eligible = [
        sym
        for sym, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if cnt >= 1200 and sym not in LEVERAGED_OR_INVERSE_ETFS and not sym.startswith("IN00")
    ]
    # Ensure HK major equities are included if eligible
    hk_priority = [s for s in ("700.HK", "1810.HK", "9988.HK", "3033.HK") if s in eligible]
    us_rest = [s for s in eligible if s not in hk_priority]
    ordered = hk_priority + us_rest
    return ordered[: max(30, min(target_count, len(ordered)))]


def _to_float(val: Decimal | None) -> float | None:
    return float(val) if val is not None else None


def _pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 5:
        return None
    x = xs[:n]
    y = ys[:n]
    mx = sum(x) / n
    my = sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    if dx <= 1e-12 or dy <= 1e-12:
        return None
    return round(num / (dx * dy), 4)


class StrategyHealthStore:
    """Persists strategy health check runs and cumulative trial counts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS health_runs (
                    run_id TEXT PRIMARY KEY,
                    created_at_utc TEXT NOT NULL,
                    trials_in_run INTEGER NOT NULL,
                    cumulative_trials INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def get_cumulative_trials(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT COALESCE(SUM(trials_in_run), 0) AS total FROM health_runs").fetchone()
            return int(row["total"]) if row else 0

    def save_run(self, run_id: str, trials_in_run: int, cumulative_trials: int, payload: dict[str, Any]) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO health_runs
                (run_id, created_at_utc, trials_in_run, cumulative_trials, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    datetime.now(UTC).isoformat(),
                    trials_in_run,
                    cumulative_trials,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            conn.commit()

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT run_id, created_at_utc, trials_in_run, cumulative_trials, payload_json "
                "FROM health_runs ORDER BY created_at_utc DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            p = json.loads(r["payload_json"])
            out.append(p)
        return out


class _EnsembleVotingStrategy:
    """Combines PASS-only strategies via equal-weight or majority-vote signals."""

    def __init__(self, members: list[Any], mode: str = "majority_vote") -> None:
        self._members = members
        self._mode = mode
        ids = "+".join(m.metadata.strategy_id for m in members)
        self._meta = StrategyMetadata(
            strategy_id=f"ensemble_{mode}:{ids}",
            version="1.0.0",
            name=f"Ensemble ({mode})",
            warmup_bars=max(m.metadata.warmup_bars for m in members),
            required_fields=("close_raw",),
            markets=(Market.US, Market.HK),
            intervals=(BarInterval.D1,),
            lifecycle=StrategyLifecycle.CANDIDATE,
            params={"mode": mode, "members": [m.metadata.strategy_id for m in members]},
        )

    @property
    def metadata(self) -> StrategyMetadata:
        return self._meta

    def generate_signals(
        self, visible_bars_by_symbol: dict[str, tuple[NormalizedBar, ...]], as_of_utc: datetime
    ) -> tuple[Signal, ...]:
        votes: dict[str, list[Side]] = {}
        mkts: dict[str, Market] = {}
        for m in self._members:
            for sig in m.generate_signals(visible_bars_by_symbol, as_of_utc):
                votes.setdefault(sig.symbol, []).append(sig.side)
                mkts[sig.symbol] = sig.market
        out: list[Signal] = []
        for sym in sorted(votes):
            sides = votes[sym]
            buys = sum(1 for s in sides if s == Side.BUY)
            sells = sum(1 for s in sides if s == Side.SELL)
            n = len(sides)
            if self._mode == "majority_vote":
                if buys > n / 2:
                    side, reason = Side.BUY, f"vote_buy:{buys}/{n}"
                elif sells > n / 2:
                    side, reason = Side.SELL, f"vote_sell:{sells}/{n}"
                else:
                    side, reason = Side.HOLD, f"vote_hold:{buys}B/{sells}S"
            else:
                # Equal-weight net score: buy if net > 0, sell if net < 0
                score = buys - sells
                if score > 0:
                    side, reason = Side.BUY, f"eq_net_buy:{score}"
                elif score < 0:
                    side, reason = Side.SELL, f"eq_net_sell:{score}"
                else:
                    side, reason = Side.HOLD, "eq_neutral"
            out.append(Signal(sym, mkts[sym], side, as_of_utc, as_of_utc, "1.0.0", reason))
        return tuple(out)


def _format_plain_chinese_report(results: list[dict[str, Any]], total_trials: int, hurdle: float) -> str:
    """Fact-only plain Chinese summary strictly bound to computed numbers (never softens FAIL)."""
    passed = [r for r in results if r["verdict"] == "PASS"]
    failed = [r for r in results if r["verdict"] == "FAIL"]
    insuff = [r for r in results if r["verdict"] == "INSUFFICIENT_SAMPLE"]
    lines = [
        f"本次体检共累计试验 {total_trials} 组，当前多重检验夏普超额门槛为 +{hurdle:.4f}。",
        f"结论汇总：通过 {len(passed)} 个、未通过 {len(failed)} 个、样本不足 {len(insuff)} 个。",
    ]
    for r in results:
        label = {"PASS": "通过", "FAIL": "未通过", "INSUFFICIENT_SAMPLE": "样本不足"}.get(r["verdict"], r["verdict"])
        lines.append(
            f"- {r['name_zh']}（{r['strategy_id']}）：【{label}】"
            f"有效标的 {r['valid_symbols']}/{r['total_symbols']}，"
            f"样本外胜过买入持有比例 {r['beat_bh_ratio']*100:.1f}%，"
            f"中位夏普 {r['median_sharpe'] if r['median_sharpe'] is not None else '—'} "
            f"（基准 {r['median_bh_sharpe'] if r['median_bh_sharpe'] is not None else '—'}），"
            f"中位最大回撤 {r['median_mdd_pct'] if r['median_mdd_pct'] is not None else '—'}% "
            f"（基准 {r['median_bh_mdd_pct'] if r['median_bh_mdd_pct'] is not None else '—'}%）。"
            f"判定依据：{r['reason']}"
        )
    if not passed:
        lines.append("风险提示：当前没有任何策略在扣除真实手续费与滑点后稳定跑赢买入持有，按纪律一律不启用自动交易。")
    return "\n".join(lines)


def run_strategy_health_check(
    *,
    lake_dir: Path,
    store: StrategyHealthStore,
    strategy_ids: list[str] | None = None,
    symbols: list[str] | None = None,
    rules: HealthCheckRules | None = None,
) -> dict[str, Any]:
    """Run strict OOS multi-symbol health check against buy_and_hold with fees & slippage."""
    rules = rules or HealthCheckRules()
    reg = build_default_registry()
    lake = ParquetDataLake(lake_dir)

    if strategy_ids is None:
        strategy_ids = [
            sid
            for sid in reg.list_ids()
            if sid != "buy_and_hold"
            and (get_strategy_catalog_entry(sid) is None or get_strategy_catalog_entry(sid).available_for_single_symbol)  # type: ignore[union-attr]
        ]

    # Filter out unavailable strategies explicitly
    skipped_unavailable: list[dict[str, str]] = []
    runnable_sids: list[str] = []
    for sid in strategy_ids:
        if sid == "buy_and_hold":
            continue
        cat = get_strategy_catalog_entry(sid)
        if cat is not None and not cat.available_for_single_symbol:
            skipped_unavailable.append({"strategy_id": sid, "name_zh": cat.name_zh, "reason": cat.unavailable_reason})
        elif sid in reg.list_ids():
            runnable_sids.append(sid)

    universe = symbols if symbols is not None else select_default_health_universe(lake_dir, target_count=32)
    universe_warning = ""
    if len(universe) < rules.min_universe_size:
        universe_warning = (
            f"标的池仅 {len(universe)} 只，少于设定的最小体检标的数 {rules.min_universe_size} 只，结论代表性有限。"
        )

    # Pre-load OOS bars & buy_and_hold baseline per symbol
    oos_bars_map: dict[str, tuple[NormalizedBar, ...]] = {}
    bh_metrics_map: dict[str, dict[str, Any]] = {}
    cm = VersionedCostModel(mode=CostMode.BASE)
    bh_strat = BuyAndHoldStrategy()

    for sym in universe:
        all_bars = lake.read_normalized(sym)
        if len(all_bars) < 120:
            continue
        split_idx = int(len(all_bars) * (1.0 - rules.oos_ratio))
        oos_bars = all_bars[split_idx:]
        if len(oos_bars) < 60:
            continue
        oos_bars_map[sym] = oos_bars
        mkt = oos_bars[0].market
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD
        lot = resolve_hk_board_lot(sym).lot_size if mkt == Market.HK else 1
        eng = EventDrivenBacktestEngine(cost_model=cm, lot_sizes={sym: lot})
        bh_out = eng.run(
            bars_by_symbol={sym: oos_bars},
            strategy=bh_strat,
            initial_cash_by_currency={ccy: Decimal("200000.00")},
            base_currency=ccy,
            benchmark_symbol=sym,
            run_id=f"HC-BH-{sym}",
        )
        bh_navs = [float(s.nav_base) for s in bh_out.daily_snapshots]
        bh_rets = [
            (bh_navs[i] / bh_navs[i - 1] - 1.0)
            for i in range(1, len(bh_navs))
            if bh_navs[i - 1] > 0
        ]
        bh_metrics_map[sym] = {
            "sharpe": _to_float(bh_out.metrics.sharpe_ratio),
            "calmar": _to_float(bh_out.metrics.calmar_ratio),
            "mdd_pct": _to_float(bh_out.metrics.max_drawdown_pct),
            "ret_pct": _to_float(bh_out.metrics.cumulative_return_pct),
            "daily_rets": bh_rets,
        }

    prev_trials = store.get_cumulative_trials()
    trials_in_run = len(runnable_sids)
    cumulative_trials = prev_trials + trials_in_run
    sharpe_hurdle = rules.sharpe_hurdle_for_trials(cumulative_trials)

    strategy_results: list[dict[str, Any]] = []
    strategy_daily_ret_vectors: dict[str, list[float]] = {}

    for sid in runnable_sids:
        strat = reg.get_class(sid)()
        cat = get_strategy_catalog_entry(sid)
        per_sym: list[dict[str, Any]] = []
        valid_sharpes: list[float] = []
        valid_bh_sharpes: list[float] = []
        valid_mdds: list[float] = []
        valid_bh_mdds: list[float] = []
        beat_risk_adj = 0
        mdd_ok = 0
        oos_ret_diffs: list[float] = []
        concat_rets: list[float] = []

        for sym, oos_bars in oos_bars_map.items():
            mkt = oos_bars[0].market
            ccy = Currency.HKD if mkt == Market.HK else Currency.USD
            lot = resolve_hk_board_lot(sym).lot_size if mkt == Market.HK else 1
            eng = EventDrivenBacktestEngine(cost_model=cm, lot_sizes={sym: lot})
            out = eng.run(
                bars_by_symbol={sym: oos_bars},
                strategy=strat,
                initial_cash_by_currency={ccy: Decimal("200000.00")},
                base_currency=ccy,
                benchmark_symbol=sym,
                run_id=f"HC-{sid}-{sym}",
            )
            m = out.metrics
            bh = bh_metrics_map[sym]
            s_sharpe = _to_float(m.sharpe_ratio)
            s_calmar = _to_float(m.calmar_ratio)
            s_mdd = _to_float(m.max_drawdown_pct)
            s_ret = _to_float(m.cumulative_return_pct)

            navs = [float(s.nav_base) for s in out.daily_snapshots]
            d_rets = [(navs[i] / navs[i - 1] - 1.0) for i in range(1, len(navs)) if navs[i - 1] > 0]
            concat_rets.extend(d_rets)

            sufficient = m.filled_orders_count >= rules.min_oos_trades_per_symbol and s_sharpe is not None
            beats_bh = False
            mdd_acceptable = False
            if sufficient and bh["sharpe"] is not None:
                # Risk-adjusted beat: Sharpe beats BH + multiple-testing hurdle (or Calmar beats BH)
                sharpe_beat = s_sharpe > (bh["sharpe"] + sharpe_hurdle)
                calmar_beat = (
                    s_calmar is not None
                    and bh["calmar"] is not None
                    and s_calmar > (bh["calmar"] + sharpe_hurdle)
                )
                beats_bh = sharpe_beat or calmar_beat
                if s_mdd is not None and bh["mdd_pct"] is not None:
                    # mdd is negative (e.g. -20%), so s_mdd >= bh_mdd - tolerance means not significantly worse
                    mdd_acceptable = s_mdd >= (bh["mdd_pct"] - rules.max_mdd_worse_tolerance_pct)
                if beats_bh:
                    beat_risk_adj += 1
                if mdd_acceptable:
                    mdd_ok += 1
                valid_sharpes.append(s_sharpe)
                valid_bh_sharpes.append(bh["sharpe"])
                if s_mdd is not None:
                    valid_mdds.append(s_mdd)
                if bh["mdd_pct"] is not None:
                    valid_bh_mdds.append(bh["mdd_pct"])
                oos_ret_diffs.append(s_sharpe - bh["sharpe"])

            per_sym.append(
                {
                    "symbol": sym,
                    "filled_orders": m.filled_orders_count,
                    "closed_trades": m.closed_trades_count,
                    "sufficient": sufficient,
                    "oos_return_pct": s_ret,
                    "bh_return_pct": bh["ret_pct"],
                    "oos_sharpe": s_sharpe,
                    "bh_sharpe": bh["sharpe"],
                    "oos_mdd_pct": s_mdd,
                    "bh_mdd_pct": bh["mdd_pct"],
                    "beats_bh": beats_bh,
                    "mdd_acceptable": mdd_acceptable,
                }
            )

        strategy_daily_ret_vectors[sid] = concat_rets
        n_total = len(oos_bars_map)
        n_valid = len(valid_sharpes)
        valid_ratio = (n_valid / n_total) if n_total > 0 else 0.0
        beat_ratio = (beat_risk_adj / n_valid) if n_valid > 0 else 0.0
        mdd_ok_ratio = (mdd_ok / n_valid) if n_valid > 0 else 0.0

        def _median(vals: list[float]) -> float | None:
            if not vals:
                return None
            sv = sorted(vals)
            mid = len(sv) // 2
            return round(sv[mid] if len(sv) % 2 == 1 else (sv[mid - 1] + sv[mid]) / 2.0, 4)

        # Concentration check: drop top 20% symbols, check median Sharpe diff isn't deeply negative
        trimmed_diffs = sorted(oos_ret_diffs)[: max(1, int(len(oos_ret_diffs) * 0.8))] if oos_ret_diffs else []
        trimmed_median_diff = _median(trimmed_diffs)
        concentrated_only = trimmed_median_diff is not None and trimmed_median_diff < -0.15

        reasons: list[str] = []
        if n_total < 10 or valid_ratio < rules.min_valid_symbol_ratio:
            verdict = "INSUFFICIENT_SAMPLE"
            reasons.append(
                f"有效标的仅 {n_valid}/{n_total}（单标的样本外成交需 ≥{rules.min_oos_trades_per_symbol} 笔），样本不足不给结论。"
            )
        else:
            if beat_ratio < rules.min_beat_bh_ratio:
                reasons.append(
                    f"样本外风险调整收益胜过买入持有比例仅 {beat_ratio*100:.1f}%（需 ≥{rules.min_beat_bh_ratio*100:.0f}%，含多重检验门槛 +{sharpe_hurdle:.3f}）"
                )
            if mdd_ok_ratio < rules.min_beat_bh_ratio:
                reasons.append(
                    f"最大回撤未显著差于买入持有的比例仅 {mdd_ok_ratio*100:.1f}%（需 ≥{rules.min_beat_bh_ratio*100:.0f}%）"
                )
            if concentrated_only:
                reasons.append(
                    f"剔除表现最好的 20% 标的后，剩余标的夏普中位差值为 {trimmed_median_diff:+.3f}，存在只在个别标的有效的风险"
                )
            verdict = "PASS" if not reasons else "FAIL"
            if verdict == "PASS":
                reasons.append(
                    f"在 {n_valid} 只有效标的中 {beat_ratio*100:.1f}% 风险调整收益胜过买入持有，且 {mdd_ok_ratio*100:.1f}% 回撤达标、无单票集中依赖。"
                )

        strategy_results.append(
            {
                "strategy_id": sid,
                "name_zh": cat.name_zh if cat else sid,
                "name_en": cat.name_en if cat else sid,
                "verdict": verdict,
                "total_symbols": n_total,
                "valid_symbols": n_valid,
                "beat_bh_count": beat_risk_adj,
                "beat_bh_ratio": round(beat_ratio, 4),
                "mdd_ok_ratio": round(mdd_ok_ratio, 4),
                "median_sharpe": _median(valid_sharpes),
                "median_bh_sharpe": _median(valid_bh_sharpes),
                "median_mdd_pct": _median(valid_mdds),
                "median_bh_mdd_pct": _median(valid_bh_mdds),
                "trimmed_sharpe_diff": trimmed_median_diff,
                "reason": "；".join(reasons),
                "per_symbol_sample": per_sym[:10],
            }
        )

    # Portfolio combination (ONLY PASS strategies!)
    passed_sids = [r["strategy_id"] for r in strategy_results if r["verdict"] == "PASS"]
    portfolio_section: dict[str, Any] = {
        "eligible_strategies": passed_sids,
        "correlations": [],
        "high_correlation_warnings": [],
        "methods": {},
        "conclusion": "",
    }
    if len(passed_sids) < 2:
        portfolio_section["conclusion"] = (
            f"当前体检通过的策略仅 {len(passed_sids)} 个，不足 2 个，不构建多策略组合（仅允许体检通过的策略进入组合）。"
        )
    else:
        for i in range(len(passed_sids)):
            for j in range(i + 1, len(passed_sids)):
                s1, s2 = passed_sids[i], passed_sids[j]
                c = _pearson_corr(strategy_daily_ret_vectors[s1], strategy_daily_ret_vectors[s2])
                portfolio_section["correlations"].append({"a": s1, "b": s2, "corr": c})
                if c is not None and c >= rules.high_corr_threshold:
                    portfolio_section["high_correlation_warnings"].append(
                        f"{s1} 与 {s2} 相关性高达 {c:.2f}：逻辑相似，分散效果有限。"
                    )
        # Evaluate equal_weight and majority_vote on OOS symbols vs best single strategy & buy_and_hold
        best_single = max(
            [r for r in strategy_results if r["verdict"] == "PASS"],
            key=lambda r: r["median_sharpe"] if r["median_sharpe"] is not None else -999.0,
        )
        members = [reg.get_class(s)() for s in passed_sids]
        any_improved = False
        for mode in ("equal_weight", "majority_vote"):
            ens = _EnsembleVotingStrategy(members, mode=mode)
            e_sharpes: list[float] = []
            e_mdds: list[float] = []
            for sym, oos_bars in oos_bars_map.items():
                mkt = oos_bars[0].market
                ccy = Currency.HKD if mkt == Market.HK else Currency.USD
                lot = resolve_hk_board_lot(sym).lot_size if mkt == Market.HK else 1
                eng = EventDrivenBacktestEngine(cost_model=cm, lot_sizes={sym: lot})
                out = eng.run(
                    {sym: oos_bars}, ens, {ccy: Decimal("200000.00")}, base_currency=ccy, benchmark_symbol=sym
                )
                if out.metrics.sharpe_ratio is not None:
                    e_sharpes.append(float(out.metrics.sharpe_ratio))
                if out.metrics.max_drawdown_pct is not None:
                    e_mdds.append(float(out.metrics.max_drawdown_pct))
            med_sh = round(sorted(e_sharpes)[len(e_sharpes) // 2], 4) if e_sharpes else None
            med_dd = round(sorted(e_mdds)[len(e_mdds) // 2], 4) if e_mdds else None
            improved = (
                med_sh is not None
                and best_single["median_sharpe"] is not None
                and med_sh > best_single["median_sharpe"]
            )
            any_improved = any_improved or improved
            portfolio_section["methods"][mode] = {
                "median_sharpe": med_sh,
                "median_mdd_pct": med_dd,
                "best_single_strategy": best_single["strategy_id"],
                "best_single_sharpe": best_single["median_sharpe"],
                "bh_median_sharpe": best_single["median_bh_sharpe"],
                "improved_over_best_single": improved,
                "verdict_text": "组合优于最佳单一策略" if improved else "组合没有带来改进",
            }
        portfolio_section["conclusion"] = (
            "至少一种组合方式在样本外优于最佳单一策略。" if any_improved else "组合没有带来改进。"
        )

    run_id = f"HEALTH-{uuid4().hex[:10]}"
    report_zh = _format_plain_chinese_report(strategy_results, cumulative_trials, sharpe_hurdle)
    payload = {
        "run_id": run_id,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "universe_count": len(oos_bars_map),
        "universe_symbols": sorted(oos_bars_map.keys()),
        "universe_warning": universe_warning,
        "trials_in_run": trials_in_run,
        "cumulative_trials": cumulative_trials,
        "trials_banner": f"本次共试了 {trials_in_run} 组（历史累计 {cumulative_trials} 组），多重检验夏普超额门槛自动收紧至 +{sharpe_hurdle:.4f}",
        "rules": rules.to_dict(),
        "skipped_unavailable": skipped_unavailable,
        "results": strategy_results,
        "portfolio_combination": portfolio_section,
        "report_zh": report_zh,
    }
    store.save_run(run_id, trials_in_run, cumulative_trials, payload)
    return payload
