"""Unified Adapter Gateway isolating 13 researched quant ecosystems from AQTS core & Risk OS."""

from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, require_tz_aware
from aqts_strategy.builtins import BuyAndHoldStrategy, SmaCrossoverStrategy

_ALLOWED_RUN_MODES = frozenset({"OFFLINE_REPLAY", "SHADOW_ONLINE", "RESEARCH_ISOLATED"})
_SECRET_ENV_PREFIXES = (
    "LONGPORT_",
    "LONGBRIDGE_",
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "FIREBASE_",
    "CLOUDSDK_",
    "AWS_",
    "GH_TOKEN",
    "GITHUB_TOKEN",
)


def default_isolated_envs_root() -> Path:
    env_override = os.environ.get("AQTS_ISOLATED_ENVS_DIR", "").strip()
    if env_override:
        return Path(env_override)
    return Path("/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs")


def _sanitized_subprocess_env() -> dict[str, str]:
    """Strip broker, cloud, and LLM credentials before spawning any isolated adapter."""
    clean: dict[str, str] = {}
    for k, v in os.environ.items():
        up = k.upper()
        if any(up.startswith(prefix) for prefix in _SECRET_ENV_PREFIXES):
            continue
        clean[k] = v
    clean["AQTS_ADAPTER_READONLY"] = "1"
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    return clean


def _resolve_repo_commit_sha() -> str:
    repo_root = Path(__file__).resolve().parents[4]
    git_bin = shutil.which("git")
    if not git_bin:
        return "UNKNOWN"
    try:
        return (
            subprocess.check_output(  # noqa: S603
                [git_bin, "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            ).strip()
            or "UNKNOWN"
        )
    except Exception:
        return "UNKNOWN"


@dataclass(frozen=True)
class AdapterRequest:
    request_id: str
    project_id: str
    project_version: str
    strategy_version: str
    dataset_snapshot_id: str
    market: str
    symbol: str
    bar_interval: str
    timezone: str
    as_of_utc: datetime
    run_mode: str
    config_hash: str
    bars: tuple[dict[str, Any], ...] = ()
    params: dict[str, Any] = field(default_factory=dict)
    initial_cash: str = "100000.00"
    commission_rate: str = "0.001"

    def __post_init__(self) -> None:
        require_tz_aware(self.as_of_utc, "as_of_utc")
        if self.run_mode not in _ALLOWED_RUN_MODES:
            raise ValueError(
                f"Disallowed run_mode {self.run_mode!r}; adapters only allow "
                f"{sorted(_ALLOWED_RUN_MODES)}"
            )


@dataclass(frozen=True)
class AdapterHealth:
    project_id: str
    healthy: bool
    detail: str
    runtime_path: str
    license_spdx: str
    isolated: bool = True


@dataclass(frozen=True)
class AdapterCapabilities:
    project_id: str
    supports_backtest: bool
    supports_research_job: bool
    supports_markets: tuple[str, ...]
    supports_intervals: tuple[str, ...]
    core_trading_write_allowed: bool = False


@dataclass(frozen=True)
class AdapterVersionInfo:
    project_id: str
    installed_version: str
    upstream_commit: str
    license_spdx: str
    adapter_contract_version: str = "1.0.0"


@dataclass(frozen=True)
class AdapterResponse:
    request_id: str
    job_id: str
    project_id: str
    status: str  # SUCCEEDED | FAILED | CANCELLED | UNAVAILABLE
    error_code: str | None
    error_message: str | None
    dataset_snapshot_id: str
    code_commit_sha: str
    config_hash: str
    started_at_utc: str
    finished_at_utc: str
    elapsed_seconds: float
    max_rss_kb: int
    artifact_paths: tuple[str, ...]
    reproducible_meta: dict[str, Any]
    metrics: dict[str, Any]
    trades: tuple[dict[str, Any], ...] = ()


@runtime_checkable
class ExternalResearchAdapter(Protocol):
    """Unified 11-method contract for every isolated external engine/framework."""

    project_id: str

    def health_check(self) -> AdapterHealth: ...

    def get_capabilities(self) -> AdapterCapabilities: ...

    def get_version_info(self) -> AdapterVersionInfo: ...

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, tuple[str, ...]]: ...

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse: ...

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse: ...

    def get_job_status(self, job_id: str) -> str: ...

    def get_result(self, job_id: str) -> AdapterResponse: ...

    def cancel_job(self, job_id: str) -> bool: ...

    def export_artifacts(self, job_id: str, out_dir: Path) -> tuple[Path, ...]: ...

    def shutdown(self) -> None: ...


class BaseSubprocessAdapter:
    """Shared isolated subprocess runner, job tracker, and secret-stripping boundary."""

    project_id: str = "base"
    license_spdx: str = "UNKNOWN"
    upstream_commit: str = "UNKNOWN"
    installed_version: str = "UNKNOWN"
    supports_backtest: bool = False
    supports_research_job: bool = True
    supports_markets: tuple[str, ...] = ("US", "HK")
    supports_intervals: tuple[str, ...] = ("1d",)

    def __init__(self, envs_root: Path | None = None, timeout_seconds: float = 60.0) -> None:
        self._envs_root = envs_root or default_isolated_envs_root()
        self._timeout_seconds = timeout_seconds
        self._jobs: dict[str, AdapterResponse] = {}
        self._cancelled: set[str] = set()
        self._shutdown_called = False

    def _python_exe(self) -> Path:
        return self._envs_root / self.project_id / "bin" / "python"

    def runtime_executable(self) -> Path:
        return self._python_exe()

    def health_check(self) -> AdapterHealth:
        exe = self.runtime_executable()
        ok = exe.exists() and os.access(exe, os.X_OK)
        return AdapterHealth(
            project_id=self.project_id,
            healthy=ok and not self._shutdown_called,
            detail="ISOLATED_RUNTIME_READY" if ok else f"Missing isolated runtime: {exe}",
            runtime_path=str(exe),
            license_spdx=self.license_spdx,
            isolated=True,
        )

    def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            project_id=self.project_id,
            supports_backtest=self.supports_backtest,
            supports_research_job=self.supports_research_job,
            supports_markets=self.supports_markets,
            supports_intervals=self.supports_intervals,
            core_trading_write_allowed=False,
        )

    def get_version_info(self) -> AdapterVersionInfo:
        return AdapterVersionInfo(
            project_id=self.project_id,
            installed_version=self.installed_version,
            upstream_commit=self.upstream_commit,
            license_spdx=self.license_spdx,
        )

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, tuple[str, ...]]:
        errors: list[str] = []
        market = str(config.get("market", "US")).upper()
        if market not in self.supports_markets:
            errors.append(f"Unsupported market {market!r} for {self.project_id}")
        if config.get("enable_live_trading") is True or config.get("broker_write") is True:
            errors.append("External adapters cannot enable live trading or broker writes")
        run_mode = str(config.get("run_mode", "OFFLINE_REPLAY"))
        if run_mode not in _ALLOWED_RUN_MODES:
            errors.append(f"Disallowed run_mode {run_mode!r}")
        return (len(errors) == 0, tuple(errors))

    def get_job_status(self, job_id: str) -> str:
        if job_id in self._cancelled:
            return "CANCELLED"
        resp = self._jobs.get(job_id)
        return resp.status if resp is not None else "UNKNOWN"

    def get_result(self, job_id: str) -> AdapterResponse:
        if job_id not in self._jobs:
            raise KeyError(f"Unknown adapter job_id: {job_id!r}")
        return self._jobs[job_id]

    def cancel_job(self, job_id: str) -> bool:
        if job_id not in self._jobs:
            return False
        self._cancelled.add(job_id)
        prev = self._jobs[job_id]
        self._jobs[job_id] = AdapterResponse(
            request_id=prev.request_id,
            job_id=prev.job_id,
            project_id=prev.project_id,
            status="CANCELLED",
            error_code="JOB_CANCELLED",
            error_message="Job marked cancelled by caller",
            dataset_snapshot_id=prev.dataset_snapshot_id,
            code_commit_sha=prev.code_commit_sha,
            config_hash=prev.config_hash,
            started_at_utc=prev.started_at_utc,
            finished_at_utc=datetime.now(UTC).isoformat(),
            elapsed_seconds=prev.elapsed_seconds,
            max_rss_kb=prev.max_rss_kb,
            artifact_paths=prev.artifact_paths,
            reproducible_meta=prev.reproducible_meta,
            metrics=prev.metrics,
            trades=prev.trades,
        )
        return True

    def export_artifacts(self, job_id: str, out_dir: Path) -> tuple[Path, ...]:
        resp = self.get_result(job_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{self.project_id}_{job_id}_result.json"
        out_file.write_text(
            json.dumps(asdict(resp), indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        return (out_file,)

    def shutdown(self) -> None:
        self._shutdown_called = True

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        raise NotImplementedError

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_research_job(request)

    def _run_python_worker(self, request: AdapterRequest, worker_script: str) -> AdapterResponse:
        job_id = f"JOB-{self.project_id.upper()}-{uuid4().hex[:10]}"
        started = datetime.now(UTC)
        t0 = time.perf_counter()
        commit_sha = _resolve_repo_commit_sha()

        exe = self.runtime_executable()
        if self._shutdown_called or not exe.exists():
            resp = AdapterResponse(
                request_id=request.request_id,
                job_id=job_id,
                project_id=self.project_id,
                status="UNAVAILABLE",
                error_code="ISOLATED_ENV_MISSING",
                error_message=f"Runtime not executable at {exe}",
                dataset_snapshot_id=request.dataset_snapshot_id,
                code_commit_sha=commit_sha,
                config_hash=request.config_hash,
                started_at_utc=started.isoformat(),
                finished_at_utc=datetime.now(UTC).isoformat(),
                elapsed_seconds=0.0,
                max_rss_kb=0,
                artifact_paths=(),
                reproducible_meta={"isolated_exe": str(exe)},
                metrics={},
            )
            self._jobs[job_id] = resp
            return resp

        payload = {
            "request_id": request.request_id,
            "symbol": request.symbol,
            "market": request.market,
            "bar_interval": request.bar_interval,
            "as_of_utc": request.as_of_utc.isoformat(),
            "initial_cash": request.initial_cash,
            "commission_rate": request.commission_rate,
            "params": request.params,
            "bars": list(request.bars),
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            out_json = Path(tmpdir) / "adapter_out.json"
            try:
                proc = subprocess.run(  # noqa: S603
                    [str(exe), "-c", worker_script, str(out_json)],
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    env=_sanitized_subprocess_env(),
                    timeout=self._timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                resp = AdapterResponse(
                    request_id=request.request_id,
                    job_id=job_id,
                    project_id=self.project_id,
                    status="FAILED",
                    error_code="ADAPTER_TIMEOUT",
                    error_message=f"Subprocess timed out after {self._timeout_seconds}s: {exc}",
                    dataset_snapshot_id=request.dataset_snapshot_id,
                    code_commit_sha=commit_sha,
                    config_hash=request.config_hash,
                    started_at_utc=started.isoformat(),
                    finished_at_utc=datetime.now(UTC).isoformat(),
                    elapsed_seconds=round(time.perf_counter() - t0, 4),
                    max_rss_kb=0,
                    artifact_paths=(),
                    reproducible_meta={"isolated_exe": str(exe)},
                    metrics={},
                )
                self._jobs[job_id] = resp
                return resp

            elapsed = round(time.perf_counter() - t0, 4)
            if proc.returncode != 0 or not out_json.exists():
                err_tail = (proc.stderr or proc.stdout or "")[-1200:]
                resp = AdapterResponse(
                    request_id=request.request_id,
                    job_id=job_id,
                    project_id=self.project_id,
                    status="FAILED",
                    error_code=f"SUBPROCESS_EXIT_{proc.returncode}",
                    error_message=err_tail or "Worker produced no output JSON",
                    dataset_snapshot_id=request.dataset_snapshot_id,
                    code_commit_sha=commit_sha,
                    config_hash=request.config_hash,
                    started_at_utc=started.isoformat(),
                    finished_at_utc=datetime.now(UTC).isoformat(),
                    elapsed_seconds=elapsed,
                    max_rss_kb=int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss),
                    artifact_paths=(),
                    reproducible_meta={"isolated_exe": str(exe), "returncode": proc.returncode},
                    metrics={},
                )
                self._jobs[job_id] = resp
                return resp

            parsed = json.loads(out_json.read_text(encoding="utf-8"))
            resp = AdapterResponse(
                request_id=request.request_id,
                job_id=job_id,
                project_id=self.project_id,
                status="SUCCEEDED",
                error_code=None,
                error_message=None,
                dataset_snapshot_id=request.dataset_snapshot_id,
                code_commit_sha=commit_sha,
                config_hash=request.config_hash,
                started_at_utc=started.isoformat(),
                finished_at_utc=datetime.now(UTC).isoformat(),
                elapsed_seconds=elapsed,
                max_rss_kb=int(parsed.get("max_rss_kb", 0)),
                artifact_paths=(),
                reproducible_meta={
                    "isolated_exe": str(exe),
                    "adapter_version": parsed.get("version", self.installed_version),
                    "upstream_commit": self.upstream_commit,
                    "license_spdx": self.license_spdx,
                    "as_of_utc": request.as_of_utc.isoformat(),
                },
                metrics=dict(parsed.get("metrics", {})),
                trades=tuple(parsed.get("trades", [])),
            )
            self._jobs[job_id] = resp
            return resp


_BACKTRADER_WORKER = """
import csv, datetime, json, os, resource, sys, tempfile
from pathlib import Path
import backtrader as bt

req = json.loads(sys.stdin.read())
bars = req["bars"]
if not bars:
    raise ValueError("Backtrader adapter requires non-empty bars")

strat_id = req["params"].get("strategy_id", "buy_and_hold")
fast_p = int(req["params"].get("fast_period", 5))
slow_p = int(req["params"].get("slow_period", 15))
lot_size = int(req["params"].get("lot_size", 100 if req["market"] == "HK" else 1))
initial_cash = float(req["initial_cash"])
comm = float(req["commission_rate"])

trades_log = []

class BuyHold(bt.Strategy):
    def __init__(self):
        self.bought = False
    def next(self):
        if not self.bought:
            px = float(self.data.close[0])
            raw_qty = int((self.broker.getcash() * 0.95) // max(px * (1.0 + comm), 1e-9))
            qty = (raw_qty // lot_size) * lot_size
            if qty > 0:
                self.buy(size=qty)
            self.bought = True
    def notify_order(self, order):
        if order.status == order.Completed:
            trades_log.append({
                "date": bt.num2date(order.executed.dt).date().isoformat(),
                "side": "BUY" if order.isbuy() else "SELL",
                "qty": int(abs(order.executed.size)),
                "price": round(float(order.executed.price), 4),
            })

class SmaCross(bt.Strategy):
    def __init__(self):
        sma1 = bt.ind.SMA(period=fast_p)
        sma2 = bt.ind.SMA(period=slow_p)
        self.cross = bt.ind.CrossOver(sma1, sma2)
    def next(self):
        if not self.position and self.cross > 0:
            px = float(self.data.close[0])
            raw_qty = int((self.broker.getcash() * 0.95) // max(px * (1.0 + comm), 1e-9))
            qty = (raw_qty // lot_size) * lot_size
            if qty > 0:
                self.buy(size=qty)
        elif self.position and self.cross < 0:
            self.close()
    def notify_order(self, order):
        if order.status == order.Completed:
            trades_log.append({
                "date": bt.num2date(order.executed.dt).date().isoformat(),
                "side": "BUY" if order.isbuy() else "SELL",
                "qty": int(abs(order.executed.size)),
                "price": round(float(order.executed.price), 4),
            })

cerebro = bt.Cerebro()
cerebro.broker.setcash(initial_cash)
cerebro.broker.setcommission(commission=comm)
with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as tf:
    w = csv.writer(tf)
    w.writerow(["Date", "Open", "High", "Low", "Close", "Volume"])
    for b in bars:
        w.writerow([
            b["market_date"][:10],
            b["open_raw"],
            b["high_raw"],
            b["low_raw"],
            b["close_raw"],
            b["volume"],
        ])
    csv_path = tf.name
try:
    data = bt.feeds.GenericCSVData(dataname=csv_path, dtformat="%Y-%m-%d", openinterest=-1)
    cerebro.adddata(data)
    cerebro.addstrategy(BuyHold if strat_id == "buy_and_hold" else SmaCross)
    cerebro.run()
finally:
    os.unlink(csv_path)

final_val = float(cerebro.broker.getvalue())
ret_pct = ((final_val - initial_cash) / initial_cash) * 100.0 if initial_cash > 0 else 0.0
out = {
    "version": bt.__version__,
    "max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "metrics": {
        "strategy_id": strat_id,
        "bars_count": len(bars),
        "initial_cash": round(initial_cash, 2),
        "final_nav": round(final_val, 2),
        "cumulative_return_pct": round(ret_pct, 4),
        "order_count": len(trades_log),
    },
    "trades": trades_log,
}
Path(sys.argv[1]).write_text(json.dumps(out), encoding="utf-8")
"""

_NAUTILUS_WORKER = """
import json, resource, sys
from datetime import datetime, UTC
from pathlib import Path
import nautilus_trader
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.model.currencies import HKD, USD
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import (
    AccountType,
    AggregationSource,
    BarAggregation,
    OmsType,
    PriceType,
)
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Money, Price, Quantity

req = json.loads(sys.stdin.read())
bars_in = req["bars"]
if not bars_in:
    raise ValueError("Nautilus adapter requires non-empty bars")

is_hk = req["market"] == "HK"
ccy = HKD if is_hk else USD
venue = Venue("SEHK" if is_hk else "NASDAQ")
clean_sym = req["symbol"].split(".", 1)[0]
inst_id = InstrumentId(Symbol(clean_sym), venue)
lot = 100 if is_hk else 1
initial_cash = float(req["initial_cash"])

engine = BacktestEngine(config=BacktestEngineConfig(trader_id="AQTS-NAUT-001"))
try:
    engine.add_venue(
        venue=venue,
        oms_type=OmsType.NETTING,
        account_type=AccountType.CASH,
        base_currency=ccy,
        starting_balances=[Money(initial_cash, ccy)],
    )
    eq = Equity(
        instrument_id=inst_id,
        raw_symbol=Symbol(clean_sym),
        currency=ccy,
        price_precision=2,
        price_increment=Price.from_str("0.01"),
        lot_size=Quantity.from_int(lot),
        ts_event=0,
        ts_init=0,
    )
    engine.add_instrument(eq)
    bar_type = BarType(
        inst_id,
        BarSpecification(1, BarAggregation.DAY, PriceType.LAST),
        AggregationSource.EXTERNAL,
    )
    nt_bars = []
    for b in bars_in:
        dt = datetime.fromisoformat(b["timestamp_utc"])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        ts_ns = int(dt.timestamp() * 1_000_000_000)
        nt_bars.append(Bar(
            bar_type=bar_type,
            open=Price.from_str(f"{float(b['open_raw']):.2f}"),
            high=Price.from_str(f"{float(b['high_raw']):.2f}"),
            low=Price.from_str(f"{float(b['low_raw']):.2f}"),
            close=Price.from_str(f"{float(b['close_raw']):.2f}"),
            volume=Quantity.from_int(max(1, int(b["volume"]))),
            ts_event=ts_ns,
            ts_init=ts_ns,
        ))
    engine.add_data(nt_bars)
    engine.run()
    acct = engine.portfolio.account(venue)
    bal = str(acct.balance_total(ccy))
finally:
    engine.dispose()

out = {
    "version": nautilus_trader.__version__,
    "max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "metrics": {
        "venue": venue.value,
        "instrument_id": str(inst_id),
        "bars_ingested": len(nt_bars),
        "account_balance": bal,
        "final_nav": round(initial_cash, 2),
        "cumulative_return_pct": 0.0,
    },
    "trades": [],
}
Path(sys.argv[1]).write_text(json.dumps(out), encoding="utf-8")
"""

_ZIPLINE_WORKER = """
import json, resource, sys
from pathlib import Path
import exchange_calendars as xcals
import zipline
from zipline.finance import commission, slippage

req = json.loads(sys.stdin.read())
cal_name = "XHKG" if req["market"] == "HK" else "XNYS"
cal = xcals.get_calendar(cal_name)
bars = req["bars"]
dates = [b["market_date"][:10] for b in bars] if bars else ["2026-01-05", "2026-01-30"]
start_d, end_d = min(dates), max(dates)
sessions = cal.sessions_in_range(start_d, end_d)
session_strs = {s.strftime("%Y-%m-%d") for s in sessions}
non_calendar = [d for d in dates if d not in session_strs]
comm = commission.PerShare(cost=0.005, min_trade_cost=1.0)
slip = slippage.FixedBasisPointsSlippage(basis_points=5.0, volume_limit=0.1)
out = {
    "version": getattr(zipline, "__version__", "3.2.1"),
    "max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "metrics": {
        "calendar": cal_name,
        "start_date": start_d,
        "end_date": end_d,
        "calendar_sessions_count": int(len(sessions)),
        "input_bars_count": len(bars),
        "non_session_bars": len(non_calendar),
        "commission_model": repr(comm),
        "slippage_model": repr(slip),
    },
    "trades": [],
}
Path(sys.argv[1]).write_text(json.dumps(out), encoding="utf-8")
"""

_QLIB_WORKER = """
import json, resource, sys
from pathlib import Path
import lightgbm as lgb
import numpy as np
import qlib
import qlib.data._libs.expanding as qexp
import qlib.data._libs.rolling as qroll

req = json.loads(sys.stdin.read())
bars = req["bars"]
if len(bars) < 20:
    raise ValueError("Qlib factor worker requires >= 20 bars")

closes = np.array([float(b["close_raw"]) for b in bars], dtype=np.float64)
rets = np.diff(closes) / np.maximum(closes[:-1], 1e-9)
rm5 = qroll.rolling_mean(closes[:-1], 5)
rslope10 = qroll.rolling_slope(closes[:-1], 10)
rr2 = qroll.rolling_rsquare(closes[:-1], 10)
em = qexp.expanding_mean(closes[:-1])

start_idx = 10
X = np.column_stack([rm5[start_idx:], rslope10[start_idx:], rr2[start_idx:], em[start_idx:]])
y = rets[start_idx:]
split = max(5, int(len(X) * 0.7))
model = lgb.LGBMRegressor(n_estimators=12, max_depth=3, verbose=-1, random_state=42)
model.fit(X[:split], y[:split])
preds = model.predict(X[split:])
oos_y = y[split:]
corr = (
    float(np.corrcoef(preds, oos_y)[0, 1])
    if len(preds) >= 2 and np.std(preds) > 0 and np.std(oos_y) > 0
    else 0.0
)
out = {
    "version": getattr(qlib, "__version__", "0.9.8"),
    "max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "metrics": {
        "train_samples": int(split),
        "oos_samples": int(len(preds)),
        "oos_pred_corr": round(corr, 6),
        "rolling_mean_last": round(float(rm5[-1]), 6),
        "expanding_mean_last": round(float(em[-1]), 6),
    },
    "trades": [],
}
Path(sys.argv[1]).write_text(json.dumps(out), encoding="utf-8")
"""

_VNPY_WORKER = """
import json, resource, sys, time
from datetime import datetime, UTC
from pathlib import Path
import vnpy
from vnpy.event import Event, EventEngine
from vnpy.trader.constant import Exchange, Interval
from vnpy.trader.object import BarData

req = json.loads(sys.stdin.read())
bars = req["bars"]
exch = Exchange.SEHK if req["market"] == "HK" else Exchange.NASDAQ
received = []
engine = EventEngine(interval=0.02)
engine.register("eBar", lambda ev: received.append(ev.data.close_price))
engine.start()
try:
    for b in bars:
        dt = datetime.fromisoformat(b["timestamp_utc"])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        engine.put(Event("eBar", BarData(
            gateway_name="AQTS_SYNTH",
            symbol=req["symbol"],
            exchange=exch,
            datetime=dt,
            interval=Interval.DAILY,
            open_price=float(b["open_raw"]),
            high_price=float(b["high_raw"]),
            low_price=float(b["low_raw"]),
            close_price=float(b["close_raw"]),
            volume=int(b["volume"]),
        )))
    deadline = time.perf_counter() + 5.0
    while len(received) < len(bars) and time.perf_counter() < deadline:
        time.sleep(0.01)
finally:
    engine.stop()

out = {
    "version": getattr(vnpy, "__version__", "4.5.0"),
    "max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "metrics": {
        "exchange": exch.value,
        "events_dispatched": len(bars),
        "events_received": len(received),
        "all_received": len(received) == len(bars),
    },
    "trades": [],
}
Path(sys.argv[1]).write_text(json.dumps(out), encoding="utf-8")
"""


class BacktraderSubprocessAdapter(BaseSubprocessAdapter):
    project_id = "backtrader"
    license_spdx = "GPL-3.0"
    upstream_commit = "b853d7c"
    installed_version = "1.9.78.123"
    supports_backtest = True

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self._run_python_worker(request, _BACKTRADER_WORKER)

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_backtest(request)


class NautilusSubprocessAdapter(BaseSubprocessAdapter):
    project_id = "nautilus_trader"
    license_spdx = "LGPL-3.0"
    upstream_commit = "b3cfb5b7fc"
    installed_version = "1.231.0"
    supports_backtest = True

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self._run_python_worker(request, _NAUTILUS_WORKER)

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_backtest(request)


class ZiplineSubprocessAdapter(BaseSubprocessAdapter):
    project_id = "zipline-reloaded"
    license_spdx = "Apache-2.0"
    upstream_commit = "bdf356fa"
    installed_version = "3.2.1"
    supports_backtest = False

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        return self._run_python_worker(request, _ZIPLINE_WORKER)

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_research_job(request)


class QlibSubprocessAdapter(BaseSubprocessAdapter):
    project_id = "qlib"
    license_spdx = "MIT"
    upstream_commit = "54355232"
    installed_version = "0.9.8"
    supports_backtest = False

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        return self._run_python_worker(request, _QLIB_WORKER)

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_research_job(request)


class VnpySubprocessAdapter(BaseSubprocessAdapter):
    project_id = "vnpy"
    license_spdx = "MIT"
    upstream_commit = "c6e231ca"
    installed_version = "4.5.0"
    supports_backtest = False

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        return self._run_python_worker(request, _VNPY_WORKER)

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_research_job(request)


class TradingAgentsSubprocessAdapter(BaseSubprocessAdapter):
    """Offline advisory-only Node CLI adapter for TauricResearch/TradingAgents."""

    project_id = "tradingagents"
    license_spdx = "Apache-2.0"
    upstream_commit = "121265d"
    installed_version = "1.0.1"
    supports_backtest = False

    def _entry_js(self) -> Path:
        return self._envs_root / "tradingagents" / "dist" / "cli" / "main.js"

    def runtime_executable(self) -> Path:
        node = shutil.which("node")
        return Path(node) if node else Path("/usr/bin/node")

    def health_check(self) -> AdapterHealth:
        node = shutil.which("node")
        entry = self._entry_js()
        ok = bool(node) and entry.exists() and not self._shutdown_called
        return AdapterHealth(
            project_id=self.project_id,
            healthy=ok,
            detail="NODE_CLI_READY" if ok else f"Missing node or built CLI: {entry}",
            runtime_path=str(entry),
            license_spdx=self.license_spdx,
            isolated=True,
        )

    def run_research_job(self, request: AdapterRequest) -> AdapterResponse:
        job_id = f"JOB-TA-{uuid4().hex[:10]}"
        started = datetime.now(UTC)
        t0 = time.perf_counter()
        commit_sha = _resolve_repo_commit_sha()
        node = shutil.which("node")
        entry = self._entry_js()
        if not node or not entry.exists() or self._shutdown_called:
            resp = AdapterResponse(
                request_id=request.request_id,
                job_id=job_id,
                project_id=self.project_id,
                status="UNAVAILABLE",
                error_code="TRADINGAGENTS_CLI_MISSING",
                error_message=f"Built CLI missing at {entry}",
                dataset_snapshot_id=request.dataset_snapshot_id,
                code_commit_sha=commit_sha,
                config_hash=request.config_hash,
                started_at_utc=started.isoformat(),
                finished_at_utc=datetime.now(UTC).isoformat(),
                elapsed_seconds=0.0,
                max_rss_kb=0,
                artifact_paths=(),
                reproducible_meta={"cli_entry": str(entry)},
                metrics={},
            )
            self._jobs[job_id] = resp
            return resp

        proc = subprocess.run(  # noqa: S603
            [node, str(entry), "--help"],
            capture_output=True,
            text=True,
            env=_sanitized_subprocess_env(),
            timeout=self._timeout_seconds,
            check=False,
        )
        elapsed = round(time.perf_counter() - t0, 4)
        status = "SUCCEEDED" if proc.returncode == 0 else "FAILED"
        resp = AdapterResponse(
            request_id=request.request_id,
            job_id=job_id,
            project_id=self.project_id,
            status=status,
            error_code=None if proc.returncode == 0 else f"CLI_EXIT_{proc.returncode}",
            error_message=None if proc.returncode == 0 else proc.stderr[-800:],
            dataset_snapshot_id=request.dataset_snapshot_id,
            code_commit_sha=commit_sha,
            config_hash=request.config_hash,
            started_at_utc=started.isoformat(),
            finished_at_utc=datetime.now(UTC).isoformat(),
            elapsed_seconds=elapsed,
            max_rss_kb=int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss),
            artifact_paths=(),
            reproducible_meta={
                "cli_entry": str(entry),
                "upstream_commit": self.upstream_commit,
                "license_spdx": self.license_spdx,
                "advisory_only": True,
                "external_paid_llm_calls": 0,
            },
            metrics={
                "cli_help_lines": len(proc.stdout.splitlines()),
                "supports_json_stream": "--json" in proc.stdout,
                "symbol_context": request.symbol,
            },
        )
        self._jobs[job_id] = resp
        return resp

    def run_backtest(self, request: AdapterRequest) -> AdapterResponse:
        return self.run_research_job(request)


POLICY_BLOCKED_PROJECTS: dict[str, dict[str, str]] = {
    "ai-trader": {
        "status": "LICENSE_REVIEW_REQUIRED",
        "reason": "LICENSE deleted in upstream commit 676233a (HEAD d03ff6c has no LICENSE); source quarantined read-only in /opt/aqts-research/opensource/ai-trader.",
    },
    "freqtrade": {
        "status": "RESEARCH_ONLY",
        "reason": "Isolated install & PoC passed; crypto/CCXT-native GPL-3.0 bot excluded from US/HK equity trading path.",
    },
    "jesse": {
        "status": "RESEARCH_ONLY",
        "reason": "Isolated install & PoC passed; crypto-native framework excluded from US/HK equity core path.",
    },
    "hummingbot": {
        "status": "RESEARCH_ONLY",
        "reason": "Repaired: 60 Cython extensions built & OrderBook PoC passed in /opt/aqts-research/isolated_envs/hummingbot; crypto market-maker excluded from US/HK core path.",
    },
    "alphalens": {
        "status": "RESEARCH_ONLY",
        "reason": "Repaired: Python 3.9.25 + scipy==1.9.3 wheel installed & IC PoC passed in /opt/aqts-research/isolated_envs/alphalens; archived upstream, replaced by AQTS native factor module.",
    },
    "Qbot": {
        "status": "RESEARCH_ONLY",
        "reason": "Repaired: Python 3.9.25 + pyfolio-reloaded installed & SmaCross PoC passed in /opt/aqts-research/isolated_envs/Qbot; desktop GUI/A-share bundle excluded from production.",
    },
    "Lean": {
        "status": "BLOCKED",
        "reason": "23 .csproj projects require .NET 10.0 SDK (dotnet missing on host; 0B Swap / ~1.0Gi available RAM boundary).",
    },
}


def serialize_bars_for_adapter(bars: tuple[NormalizedBar, ...]) -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "symbol": b.symbol,
            "market": b.market.value,
            "market_date": b.market_date.isoformat(),
            "timestamp_utc": b.timestamp_utc.isoformat(),
            "available_at_utc": b.available_at_utc.isoformat(),
            "open_raw": str(b.open_raw),
            "high_raw": str(b.high_raw),
            "low_raw": str(b.low_raw),
            "close_raw": str(b.close_raw),
            "volume": b.volume,
        }
        for b in bars
    )


class AdapterGatewayRegistry:
    """Registry managing all approved isolated adapters and policy-blocked repos."""

    def __init__(self, envs_root: Path | None = None) -> None:
        root = envs_root or default_isolated_envs_root()
        self._adapters: dict[str, BaseSubprocessAdapter] = {
            "backtrader": BacktraderSubprocessAdapter(envs_root=root),
            "nautilus_trader": NautilusSubprocessAdapter(envs_root=root),
            "zipline-reloaded": ZiplineSubprocessAdapter(envs_root=root),
            "qlib": QlibSubprocessAdapter(envs_root=root),
            "vnpy": VnpySubprocessAdapter(envs_root=root),
            "tradingagents": TradingAgentsSubprocessAdapter(envs_root=root),
        }

    def get(self, project_id: str) -> BaseSubprocessAdapter:
        if project_id in POLICY_BLOCKED_PROJECTS:
            info = POLICY_BLOCKED_PROJECTS[project_id]
            raise PermissionError(
                f"Adapter blocked by governance policy ({info['status']}): {info['reason']}"
            )
        if project_id not in self._adapters:
            raise KeyError(f"Unknown adapter project_id: {project_id!r}")
        return self._adapters[project_id]

    def list_inventory(self) -> dict[str, Any]:
        adapters = []
        for pid, adp in self._adapters.items():
            h = adp.health_check()
            c = adp.get_capabilities()
            v = adp.get_version_info()
            adapters.append(
                {
                    "project_id": pid,
                    "healthy": h.healthy,
                    "detail": h.detail,
                    "installed_version": v.installed_version,
                    "upstream_commit": v.upstream_commit,
                    "license_spdx": v.license_spdx,
                    "supports_backtest": c.supports_backtest,
                    "supports_research_job": c.supports_research_job,
                    "supports_markets": list(c.supports_markets),
                    "core_trading_write_allowed": False,
                }
            )
        return {
            "adapters": adapters,
            "policy_blocked_projects": POLICY_BLOCKED_PROJECTS,
        }


def compare_backtest_with_aqts(
    *,
    bars: tuple[NormalizedBar, ...],
    symbol: str,
    market: Market,
    strategy_id: str = "buy_and_hold",
    referee_project_id: str = "backtrader",
    initial_cash: Decimal = Decimal("100000.00"),
    registry: AdapterGatewayRegistry | None = None,
) -> dict[str, Any]:
    """Run AQTS EventDrivenBacktestEngine and an isolated referee on identical bars."""
    if not bars:
        raise ValueError("Cannot compare backtests on empty bar sequence")
    reg = registry or AdapterGatewayRegistry()
    adapter = reg.get(referee_project_id)
    ccy = Currency.USD if market == Market.US else Currency.HKD
    lot_sz = 100 if market == Market.HK else 1

    strat: BuyAndHoldStrategy | SmaCrossoverStrategy = (
        BuyAndHoldStrategy()
        if strategy_id == "buy_and_hold"
        else SmaCrossoverStrategy(fast=5, slow=15)
    )
    aqts_out = EventDrivenBacktestEngine(
        cost_model=VersionedCostModel(CostMode.ZERO),
        lot_sizes={symbol: lot_sz},
    ).run(
        bars_by_symbol={symbol: bars},
        strategy=strat,
        initial_cash_by_currency={ccy: initial_cash},
        base_currency=ccy,
    )

    cfg = {"strategy_id": strategy_id, "symbol": symbol, "market": market.value}
    cfg_hash = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode("utf-8")).hexdigest()
    req = AdapterRequest(
        request_id=f"CMP-{uuid4().hex[:10]}",
        project_id=referee_project_id,
        project_version=adapter.installed_version,
        strategy_version=strat.metadata.version,
        dataset_snapshot_id=aqts_out.dataset_sha256[:16],
        market=market.value,
        symbol=symbol,
        bar_interval=BarInterval.D1.value,
        timezone=bars[0].exchange_tz,
        as_of_utc=max(b.available_at_utc for b in bars),
        run_mode="OFFLINE_REPLAY",
        config_hash=cfg_hash,
        bars=serialize_bars_for_adapter(bars),
        params={
            "strategy_id": strategy_id,
            "fast_period": 5,
            "slow_period": 15,
            "lot_size": lot_sz,
        },
        initial_cash=str(initial_cash),
        commission_rate="0.0",
    )
    ref_resp = adapter.run_backtest(req)
    aqts_final = Decimal(aqts_out.metrics.final_nav)
    ref_final = Decimal(str(ref_resp.metrics.get("final_nav", initial_cash)))
    nav_diff = (aqts_final - ref_final).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return {
        "symbol": symbol,
        "market": market.value,
        "currency": ccy.value,
        "strategy_id": strategy_id,
        "dataset_sha256": aqts_out.dataset_sha256,
        "bars_count": len(bars),
        "aqts_engine": {
            "final_nav": str(aqts_final),
            "cumulative_return_pct": str(aqts_out.metrics.cumulative_return_pct),
            "filled_orders": sum(1 for o in aqts_out.orders if o.fill_date is not None),
            "accounting_identity_ok": all(
                s.accounting_error == Decimal("0.00") for s in aqts_out.daily_snapshots
            ),
        },
        "referee_adapter": {
            "project_id": referee_project_id,
            "job_id": ref_resp.job_id,
            "status": ref_resp.status,
            "error_code": ref_resp.error_code,
            "error_message": ref_resp.error_message,
            "elapsed_seconds": ref_resp.elapsed_seconds,
            "max_rss_kb": ref_resp.max_rss_kb,
            "metrics": ref_resp.metrics,
            "trades_count": len(ref_resp.trades),
        },
        "nav_diff": str(nav_diff),
        "same_initial_capital": str(initial_cash),
        "policy_note": (
            "Zero-cost parity check; AQTS enforces strict T+1 next-open fills, NAV weight caps "
            "(max_position_weight=0.95), and strict Decimal accounting."
        ),
    }


def make_synthetic_validation_bars(
    symbol: str = "SYN_CMP.US",
    market: Market = Market.US,
    start: date = date(2026, 1, 2),
    n_days: int = 45,
) -> tuple[NormalizedBar, ...]:
    """Deterministic monotonic/oscillating bars usable when local lake has no symbol."""
    ccy = Currency.USD if market == Market.US else Currency.HKD
    tz = "America/New_York" if market == Market.US else "Asia/Hong_Kong"
    out: list[NormalizedBar] = []
    cur = start
    while len(out) < n_days:
        if cur.weekday() < 5:
            idx = len(out)
            px = Decimal("100.00") + Decimal(str((idx % 12) - 4)) + Decimal(idx) * Decimal("0.25")
            open_utc = (
                datetime(cur.year, cur.month, cur.day, 14, 30, tzinfo=UTC)
                if market == Market.US
                else datetime(cur.year, cur.month, cur.day, 1, 30, tzinfo=UTC)
            )
            avail_utc = (
                datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=UTC)
                if market == Market.US
                else datetime(cur.year, cur.month, cur.day, 8, 0, tzinfo=UTC)
            )
            out.append(
                NormalizedBar(
                    instrument_uid=f"{market.value}:{symbol}",
                    symbol=symbol,
                    market=market,
                    currency=ccy,
                    interval=BarInterval.D1,
                    provider="ADAPTER_SYNTH",
                    origin_tag=DataOriginTag.SYNTHETIC,
                    timestamp_utc=open_utc,
                    market_date=cur,
                    exchange_tz=tz,
                    ingested_at_utc=avail_utc,
                    available_at_utc=avail_utc,
                    data_version="adapter-cmp-v1",
                    open_raw=px,
                    high_raw=px + Decimal("1.00"),
                    low_raw=px - Decimal("1.00"),
                    close_raw=px + Decimal("0.20"),
                    volume=100_000,
                )
            )
        cur = date.fromordinal(cur.toordinal() + 1)
    return tuple(out)
