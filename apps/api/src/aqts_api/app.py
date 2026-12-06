"""Local-only FastAPI backend (binds 127.0.0.1, zero broker write routes)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import csv
import hmac
import io
import json
import math
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse
from uuid import uuid4

import pyarrow.parquet as pq
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, BeforeValidator, Field

from aqts_api.routes_adapters import create_adapters_router
from aqts_api.routes_agent_platform import create_agent_platform_router
from aqts_api.routes_custom_strategies import (
    create_custom_strategies_router,
    instantiate_custom_strategy,
)
from aqts_api.routes_intel import create_intel_router
from aqts_api.routes_oms_modes import create_oms_modes_router
from aqts_api.routes_paper_auto import create_paper_auto_router
from aqts_api.routes_quotes import create_quotes_router
from aqts_api.routes_research_v2 import create_research_v2_router
from aqts_api.routes_safety import create_safety_router
from aqts_api.routes_v4 import create_v4_router
from aqts_backtest.cost_model import CostMode, VersionedCostModel
from aqts_backtest.event_engine import EventDrivenBacktestEngine
from aqts_backtest.regime_and_impact import (
    compute_regime_performance,
    compute_square_root_market_impact_bps,
)
from aqts_broker.paper_autotrader import PaperAutoTrader
from aqts_broker.paper_sidecar_transport import HttpLongbridgePaperTransport
from aqts_core.alert_config_store import (
    EncryptedAlertConfigStore,
    enforce_required_security_env_at_startup,
)
from aqts_core.alerts import TelegramAlertDispatcher
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.local_store import LocalStateStore
from aqts_core.mode_manager import ModeIsolatedRuntimeManager
from aqts_core.platform_ops import backup_application_state, diagnose_system_health
from aqts_core.runtime_mode import RuntimeMode, parse_runtime_mode
from aqts_core.types import Currency, Market, RiskAction, Side
from aqts_data.bar_finality import assess_bar_finality
from aqts_data.duckdb_analytics import DuckDBAnalyticsEngine
from aqts_data.hk_board_lots import UnknownHkBoardLotError, resolve_hk_board_lot
from aqts_data.market_rules import MarketCalendarService
from aqts_data.parquet_lake import ParquetDataLake
from aqts_data.quality import DataQualityValidator
from aqts_data.realtime_quotes import RealtimeQuoteHub
from aqts_data.storage_guard import assert_safe_local_db_path
from aqts_portfolio.multi_currency_ledger import (
    FxRateQuote,
    MissingFxRateError,
    PitFxRateTable,
    PitFxUnverifiedError,
    StaleFxRateError,
)
from aqts_portfolio.optimizer import optimize_portfolio
from aqts_research.autonomous_workflow import AutonomousResearchWorkflow
from aqts_research.intel_platform import IntelBackgroundScheduler, IntelPlatformStore
from aqts_research.model_provider import MockModelProvider
from aqts_research.optimizer import run_grid_search
from aqts_risk.risk_engine import HardRiskLimits
from aqts_risk.safety_foundation import SafetyGatekeeper, enforce_paper_trading_mode_at_startup
from aqts_strategy.builtins import build_default_registry
from aqts_strategy.catalog_zh import get_strategy_catalog_entry
from aqts_strategy.indicators import (
    bollinger_bands,
    macd,
    rolling_support_resistance,
    rsi,
    sma,
)
from aqts_strategy.registry import StrategyPlugin
from aqts_trading.execution_sync import BrokerExecutionRecord, ExecutionSyncService
from aqts_trading.local_oms import LocalSimulationAccount
from aqts_trading.matching_engine import OrderType
from aqts_trading.pre_rollback_guard import write_phase2_schema_ready_marker
from aqts_trading.reconciler import BrokerReconciler, ReconciliationConfig
from aqts_trading.runtime_wiring import RuntimeSafetySupervisor

REPO_ROOT = Path(__file__).resolve().parents[4]
STATIC_DIR = REPO_ROOT / "apps" / "web" / "static"
DEFAULT_STATE_DIR = REPO_ROOT / "local_state"
APP_VERSION = "3.2.0-v2"
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")
_MAX_IMPORT_BYTES = 5 * 1024 * 1024  # 5 MB safety cap

DEFAULT_WATCHLIST: list[dict[str, str]] = [
    {
        "symbol": "SYN_AAPL.US",
        "market": "US",
        "name": "合成苹果示例 (SYNTHETIC)",
        "base_price": "200.00",
        "source": "SYNTHETIC",
    },
    {
        "symbol": "SYN_MSFT.US",
        "market": "US",
        "name": "合成微软示例 (SYNTHETIC)",
        "base_price": "320.00",
        "source": "SYNTHETIC",
    },
    {
        "symbol": "SYN_SPY.US",
        "market": "US",
        "name": "合成标普ETF (SYNTHETIC)",
        "base_price": "500.00",
        "source": "SYNTHETIC",
    },
    {
        "symbol": "SYN_0700.HK",
        "market": "HK",
        "name": "合成腾讯示例 (SYNTHETIC)",
        "base_price": "380.00",
        "source": "SYNTHETIC",
    },
    {
        "symbol": "SYN_2800.HK",
        "market": "HK",
        "name": "合成盈富ETF (SYNTHETIC)",
        "base_price": "22.00",
        "source": "SYNTHETIC",
    },
]


def _f(v: Decimal | None) -> float | None:
    return float(v) if v is not None else None


def _validate_symbol(symbol: str) -> str:
    clean = symbol.strip()
    if not _SYMBOL_RE.match(clean) or ".." in clean or "/" in clean or "\\" in clean:
        raise HTTPException(status_code=400, detail=f"Invalid symbol identifier: {symbol!r}")
    return clean


def _parse_decimal(raw: str | int | float, field_name: str) -> Decimal:
    try:
        val = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid decimal for {field_name}") from exc
    if not val.is_finite():
        raise HTTPException(status_code=400, detail=f"Non-finite number for {field_name}")
    return val


def _validate_strict_positive_int(value: Any) -> int:
    """Reject bools, floats, fractional/scientific strings, and non-positive integers."""
    if isinstance(value, bool):
        raise ValueError("quantity must be a positive integer, not boolean")
    if isinstance(value, float):
        raise ValueError("quantity must be a positive integer, not float")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError("quantity must be > 0")
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not re.fullmatch(r"[1-9]\d*", stripped):
            raise ValueError("quantity must be a positive integer string")
        return int(stripped)
    raise ValueError("quantity must be a positive integer")


StrictPositiveInt = Annotated[int, BeforeValidator(_validate_strict_positive_int)]


def _parse_market(raw: str) -> Market:
    try:
        return Market(raw.strip().upper())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Unsupported market: {raw!r}") from exc


def _parse_side(raw: str) -> Side:
    try:
        return Side(raw.strip().upper())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Unsupported side: {raw!r}") from exc


def _parse_iso_date(raw: str, field_name: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid ISO date for {field_name}: {raw!r}"
        ) from exc


def _normalize_backtest_record(rec: dict[str, Any]) -> dict[str, Any]:
    """Ensure top-level backtest metadata is populated even for legacy stored records."""
    raw_req = rec.get("request")
    req_data: dict[str, Any] = raw_req if isinstance(raw_req, dict) else {}
    symbols = rec.get("symbols") or req_data.get("symbols") or []
    if not rec.get("strategy_id"):
        rec["strategy_id"] = req_data.get("strategy_id") or "unknown"
    if not rec.get("symbols"):
        rec["symbols"] = list(symbols)
    series_dates = (rec.get("series") or {}).get("dates") or []
    if not rec.get("start_date"):
        rec["start_date"] = req_data.get("start_date") or (series_dates[0] if series_dates else "")
    if not rec.get("end_date"):
        rec["end_date"] = req_data.get("end_date") or (series_dates[-1] if series_dates else "")
    if not rec.get("base_currency"):
        req_ccy = req_data.get("base_currency")
        if req_ccy:
            rec["base_currency"] = str(req_ccy).upper()
        elif symbols and all(str(s).upper().endswith(".HK") for s in symbols):
            rec["base_currency"] = Currency.HKD.value
        else:
            rec["base_currency"] = Currency.USD.value
    if not rec.get("fx_source"):
        rec["fx_source"] = "SYNTHETIC_FX"
    metrics = rec.get("metrics")
    if isinstance(metrics, dict):
        orders_list = rec.get("orders")
        if isinstance(orders_list, list):
            filled_cnt = sum(
                1
                for o in orders_list
                if isinstance(o, dict) and o.get("status") in {"FILLED", "PARTIALLY_FILLED"}
            )
            rej_lot_cnt = sum(
                1 for o in orders_list if isinstance(o, dict) and o.get("status") == "REJECTED_LOT"
            )
        else:
            filled_cnt = int(metrics.get("filled_orders_count", 0) or 0)
            rej_lot_cnt = int(metrics.get("rejected_lot_count", 0) or 0)
        metrics["filled_orders_count"] = filled_cnt
        metrics["rejected_lot_count"] = rej_lot_cnt
        if filled_cnt == 0:
            for k in (
                "cumulative_return_pct",
                "annualized_return_pct",
                "annualized_volatility_pct",
                "max_drawdown_pct",
                "excess_return_pct",
                "sharpe_ratio",
                "sortino_ratio",
                "calmar_ratio",
                "win_rate_pct",
                "payoff_ratio",
                "profit_factor",
            ):
                metrics[k] = "—"
            warns = list(metrics.get("warnings") or [])
            if not any("ZERO_FILLED_TRADES" in str(w) for w in warns):
                warns.insert(
                    0,
                    "ZERO_FILLED_TRADES: 本次回测 0 笔成交，累计收益、超额收益与最大回撤均无效（显示为 —）。",
                )
            if rej_lot_cnt > 0 and not any("INSUFFICIENT_FUNDS_FOR_LOT" in str(w) for w in warns):
                warns.append(
                    f"INSUFFICIENT_FUNDS_FOR_LOT: 有 {rej_lot_cnt} 笔买入因资金不足 1 手被明确标记拦截。"
                )
            metrics["warnings"] = warns
        else:
            for k in (
                "annualized_return_pct",
                "annualized_volatility_pct",
                "sharpe_ratio",
                "sortino_ratio",
                "calmar_ratio",
                "win_rate_pct",
                "payoff_ratio",
                "profit_factor",
                "benchmark_return_pct",
                "excess_return_pct",
            ):
                if metrics.get(k) in (None, "N/A", ""):
                    metrics[k] = "—"
    return rec


def _synthetic_fx_table() -> PitFxRateTable:
    return PitFxRateTable(
        (
            FxRateQuote(
                Currency.HKD,
                Currency.USD,
                Decimal("0.128205"),
                datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
                "SYNTHETIC_FX",
                pit_status="PIT_UNVERIFIED",
            ),
            FxRateQuote(
                Currency.USD,
                Currency.HKD,
                Decimal("7.800000"),
                datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
                "SYNTHETIC_FX",
                pit_status="PIT_UNVERIFIED",
            ),
        ),
        data_version="SYNTHETIC_FIXED_7_80",
        pit_verification_level="PIT_UNVERIFIED",
    )


def _parse_fx_json_file(
    fx_path: Path,
    *,
    max_staleness_hours: int | None = None,
    strict_pit: bool = False,
) -> tuple[PitFxRateTable, str]:
    """Load and strictly validate PIT FX JSON (supports aqts-pit-fx-v2 & discloses legacy v1)."""
    import hashlib

    raw = json.loads(fx_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and raw.get("schema_version") == "aqts-pit-fx-v2":
        records = raw.get("records")
        if not isinstance(records, list) or not records:
            raise ValueError("aqts-pit-fx-v2 requires non-empty 'records' list")
        declared_sha = str(raw.get("records_sha256") or "").strip()
        if declared_sha:
            actual_sha = hashlib.sha256(
                json.dumps(records, separators=(",", ":"), sort_keys=True).encode("utf-8")
            ).hexdigest()
            if actual_sha != declared_sha:
                raise ValueError(f"PIT FX records_sha256 mismatch: {actual_sha} != {declared_sha}")

        source_name = str(raw.get("source_name") or "ECB_EUROFXREF_HIST")
        data_version = str(raw.get("data_version") or "")
        verif_level = str(raw.get("pit_verification_level") or "SCHEDULE_DERIVED_CONSERVATIVE")
        if verif_level not in ("VERIFIED", "SCHEDULE_DERIVED_CONSERVATIVE", "PIT_UNVERIFIED"):
            raise ValueError(f"Unsupported pit_verification_level: {verif_level!r}")
        eff_staleness = (
            max_staleness_hours
            if max_staleness_hours is not None
            else int(raw.get("max_staleness_hours") or 168)
        )
        quotes: list[FxRateQuote] = []
        for item in records:
            if not isinstance(item, dict):
                raise ValueError("Each PIT FX record must be a JSON object")
            base_ccy = Currency(str(item["base_currency"]).strip().upper())
            quote_ccy = Currency(str(item["quote_currency"]).strip().upper())
            rate = Decimal(str(item["rate"]).strip())
            if not rate.is_finite() or rate <= Decimal("0"):
                raise ValueError(f"Non-positive FX rate: {rate}")
            obs_date = date.fromisoformat(str(item["observation_date"]).strip())
            avail_dt = datetime.fromisoformat(str(item["available_at_utc"]).strip())
            if avail_dt.tzinfo is None:
                raise ValueError(f"Naive available_at_utc prohibited: {avail_dt}")
            obs_midnight_utc = datetime(
                obs_date.year, obs_date.month, obs_date.day, 0, 0, tzinfo=UTC
            )
            if avail_dt <= obs_midnight_utc and verif_level != "PIT_UNVERIFIED":
                raise ValueError(
                    f"available_at_utc {avail_dt.isoformat()} cannot be <= observation midnight UTC"
                )
            if base_ccy == Currency.USD and quote_ccy == Currency.HKD:
                if rate <= Decimal("1.0") or rate < Decimal("7.0") or rate > Decimal("8.5"):
                    raise ValueError(f"Invalid/inverted USD->HKD rate: {rate}")
                inv = (Decimal("1") / rate).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                fwd_ccy, rev_ccy, fwd_rate, rev_rate = (
                    Currency.USD,
                    Currency.HKD,
                    rate,
                    inv,
                )
            elif base_ccy == Currency.HKD and quote_ccy == Currency.USD:
                if rate >= Decimal("1.0") or rate < Decimal("0.11") or rate > Decimal("0.15"):
                    raise ValueError(f"Invalid/inverted HKD->USD rate: {rate}")
                inv = (Decimal("1") / rate).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                fwd_ccy, rev_ccy, fwd_rate, rev_rate = (
                    Currency.HKD,
                    Currency.USD,
                    rate,
                    inv,
                )
            else:
                raise ValueError(f"Unsupported FX pair {base_ccy.value}/{quote_ccy.value}")
            rec_src = str(item.get("source_name") or source_name)
            rec_url = str(item.get("source_url") or raw.get("source_url") or "")
            rec_ver = str(item.get("data_version") or data_version)
            ret_str = str(
                item.get("retrieval_time_utc") or raw.get("retrieval_time_utc") or ""
            ).strip()
            ret_dt = datetime.fromisoformat(ret_str) if ret_str else None
            quotes.append(
                FxRateQuote(
                    fwd_ccy,
                    rev_ccy,
                    fwd_rate,
                    avail_dt,
                    rec_src,
                    observation_date=obs_date,
                    source_url=rec_url,
                    retrieval_time_utc=ret_dt,
                    data_version=rec_ver,
                    pit_status=verif_level,
                )
            )
            quotes.append(
                FxRateQuote(
                    rev_ccy,
                    fwd_ccy,
                    rev_rate,
                    avail_dt,
                    rec_src,
                    observation_date=obs_date,
                    source_url=rec_url,
                    retrieval_time_utc=ret_dt,
                    data_version=rec_ver,
                    pit_status=verif_level,
                )
            )
        return (
            PitFxRateTable(
                tuple(quotes),
                max_staleness=timedelta(hours=eff_staleness),
                reject_unverified=strict_pit,
                data_version=data_version,
                pit_verification_level=verif_level,
            ),
            source_name,
        )

    # Legacy v1 schema (date + usdhkd only, missing release timestamps -> marked PIT_UNVERIFIED)
    rows = raw.get("rates") if isinstance(raw, dict) else raw
    source = (
        str(raw.get("source") or "PIT_UNVERIFIED_LEGACY_FX")
        if isinstance(raw, dict)
        else "PIT_UNVERIFIED_LEGACY_FX"
    )
    if strict_pit:
        raise PitFxUnverifiedError(
            f"Legacy FX file {fx_path} lacks aqts-pit-fx-v2 provenance/available_at_utc "
            "and cannot pass strict PIT."
        )
    staleness_td: timedelta | None = None
    if max_staleness_hours is not None:
        staleness_td = timedelta(hours=max_staleness_hours)
    elif isinstance(raw, dict) and raw.get("max_staleness_hours") is not None:
        staleness_td = timedelta(hours=int(raw["max_staleness_hours"]))
    quotes_v1: list[FxRateQuote] = []
    if isinstance(rows, list):
        for item in rows:
            if not isinstance(item, dict):
                continue
            d_str = str(item.get("date") or "").strip()
            r_str = str(item.get("usdhkd") or "").strip()
            if not d_str or not r_str:
                continue
            d_val = date.fromisoformat(d_str)
            rate = Decimal(r_str)
            if not rate.is_finite() or rate <= Decimal("1.0"):
                raise ValueError(f"Invalid/inverted legacy USD/HKD rate: {rate}")
            # Legacy v1 has no empirical release time; do not fabricate verified PIT status.
            ts = datetime(d_val.year, d_val.month, d_val.day, 0, 0, tzinfo=UTC)
            quotes_v1.append(
                FxRateQuote(
                    Currency.USD,
                    Currency.HKD,
                    rate,
                    ts,
                    source,
                    observation_date=d_val,
                    pit_status="PIT_UNVERIFIED",
                )
            )
            inv = (Decimal("1") / rate).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            quotes_v1.append(
                FxRateQuote(
                    Currency.HKD,
                    Currency.USD,
                    inv,
                    ts,
                    source,
                    observation_date=d_val,
                    pit_status="PIT_UNVERIFIED",
                )
            )
    if not quotes_v1:
        raise ValueError(f"No valid FX records in {fx_path}")
    return (
        PitFxRateTable(
            tuple(quotes_v1),
            max_staleness=staleness_td,
            reject_unverified=False,
            data_version="legacy-v1-unverified",
            pit_verification_level="PIT_UNVERIFIED",
        ),
        source,
    )


def _load_pit_fx_table(
    lake_dir: Path,
    *,
    max_staleness_hours: int | None = None,
    strict_pit: bool = False,
) -> tuple[PitFxRateTable, str]:
    """Load date-varying USD/HKD PIT FX table from lake when present (strict when requested)."""
    fx_path = lake_dir / "fx" / "usdhkd_pit.json"
    if not fx_path.exists():
        if strict_pit:
            raise MissingFxRateError(f"Required PIT FX file missing at {fx_path}")
        return _synthetic_fx_table(), "SYNTHETIC_FX"
    try:
        return _parse_fx_json_file(
            fx_path, max_staleness_hours=max_staleness_hours, strict_pit=strict_pit
        )
    except (PitFxUnverifiedError, StaleFxRateError, MissingFxRateError):
        if strict_pit:
            raise
        if max_staleness_hours is not None:
            raise
    except (OSError, json.JSONDecodeError, ValueError, InvalidOperation):
        if strict_pit or max_staleness_hours is not None:
            raise
    if strict_pit:
        raise MissingFxRateError(f"Failed to load valid PIT FX table from {fx_path}")
    return _synthetic_fx_table(), "SYNTHETIC_FX"


def _generate_bars(
    symbol: str,
    market: Market,
    start_date: date,
    end_date: date,
    base_price: Decimal,
) -> tuple[NormalizedBar, ...]:
    cal = MarketCalendarService()
    ccy = Currency.USD if market == Market.US else Currency.HKD
    tz = "America/New_York" if market == Market.US else "Asia/Hong_Kong"
    days: list[date] = []
    cur = start_date
    while cur <= end_date:
        if cal.is_trading_day(market, cur):
            days.append(cur)
        cur += timedelta(days=1)

    seed_shift = sum(ord(ch) for ch in symbol) % 11
    bars: list[NormalizedBar] = []
    ingested = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    prev_c = base_price
    for i, d in enumerate(days):
        sess = cal.get_session(market, d)
        wave = Decimal(
            str(round(math.sin((i + seed_shift) / 6.0) * float(base_price) * 0.07 + i * 0.18, 2))
        )
        c_px = max(Decimal("1.00"), base_price + wave).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        o_px = ((prev_c + c_px) / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        spread = max(Decimal("0.20"), (base_price * Decimal("0.012")).quantize(Decimal("0.01")))
        h_px = (max(o_px, c_px) + spread).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        l_px = max(Decimal("0.50"), min(o_px, c_px) - spread).quantize(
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
                data_version="syn-web-v1",
                open_raw=o_px,
                high_raw=h_px,
                low_raw=l_px,
                close_raw=c_px,
                volume=120_000 + ((i + seed_shift) % 12) * 15_000,
            )
        )
        prev_c = c_px
    return tuple(bars)


_PARAM_OPTIMIZE_GRIDS: dict[str, dict[str, list[int]]] = {
    "buy_and_hold": {},
    "sma_crossover": {"fast": [3, 5, 8], "slow": [12, 15, 20, 30]},
    "ema_crossover": {"fast": [5, 8, 12], "slow": [18, 21, 30]},
    "ma_macd": {"fast_ma": [5, 10, 15], "slow_ma": [20, 30, 40]},
    "rsi_mean_reversion": {"period": [10, 14], "oversold": [25, 30], "overbought": [65, 70]},
    "donchian_breakout": {"entry_period": [15, 20, 25], "exit_period": [5, 10]},
    "bollinger_reversion": {"period": [12, 15, 20, 25]},
    "momentum_rotation": {"lookback": [5, 10, 15, 20]},
    "etf_rotation": {"lookback": [5, 10, 15, 20]},
    "risk_adjusted_momentum": {"lookback": [5, 10, 15, 20]},
    "volatility_targeting": {"period": [10, 14, 20, 30]},
    "multi_timeframe_trend": {"daily_ma": [3, 5, 8], "weekly_ma": [3, 4, 6]},
    "market_regime_filter": {"ma_period": [15, 20, 30], "vol_period": [15, 20]},
    "pairs_trading_zscore": {"window": [10, 15, 20]},
    "linear_alpha_model": {"train_window": [25, 40], "mom_period": [3, 5, 10]},
    "multifactor_fundamental": {},
}


def _instantiate_strategy(strategy_id: str, params: dict[str, Any]) -> StrategyPlugin:
    reg = build_default_registry()
    if strategy_id not in reg.list_ids():
        raise HTTPException(status_code=400, detail=f"Unknown strategy_id: {strategy_id}")
    cls = reg.get_class(strategy_id)
    if strategy_id == "sma_crossover":
        return cls(fast=int(params.get("fast", 5)), slow=int(params.get("slow", 15)))  # type: ignore[call-arg]
    if strategy_id == "ema_crossover":
        return cls(fast=int(params.get("fast", 8)), slow=int(params.get("slow", 21)))  # type: ignore[call-arg]
    if strategy_id == "ma_macd":
        return cls(  # type: ignore[call-arg]
            fast_ma=int(params.get("fast_ma", 10)), slow_ma=int(params.get("slow_ma", 30))
        )
    if strategy_id == "rsi_mean_reversion":
        return cls(  # type: ignore[call-arg]
            period=int(params.get("period", 14)),
            oversold=Decimal(str(params.get("oversold", "30"))),
            overbought=Decimal(str(params.get("overbought", "70"))),
        )
    if strategy_id == "donchian_breakout":
        return cls(  # type: ignore[call-arg]
            entry_period=int(params.get("entry_period", 20)),
            exit_period=int(params.get("exit_period", 10)),
        )
    if strategy_id == "bollinger_reversion":
        return cls(  # type: ignore[call-arg]
            period=int(params.get("period", 20)),
            num_std=Decimal(str(params.get("num_std", "2.0"))),
        )
    if strategy_id in ("momentum_rotation", "etf_rotation", "risk_adjusted_momentum"):
        return cls(lookback=int(params.get("lookback", 10)))  # type: ignore[call-arg]
    if strategy_id in ("volatility_target", "volatility_targeting"):
        period_val = int(params.get("period", params.get("vol_window", 20)))
        vol_val = Decimal(str(params.get("max_annual_vol", params.get("target_vol", "0.35"))))
        return cls(period=period_val, max_annual_vol=vol_val)  # type: ignore[call-arg]
    if strategy_id == "multi_timeframe_trend":
        return cls(  # type: ignore[call-arg]
            daily_ma=int(params.get("daily_ma", 5)),
            weekly_step=int(params.get("weekly_step", 5)),
            weekly_ma=int(params.get("weekly_ma", 4)),
        )
    if strategy_id == "market_regime_filter":
        return cls(  # type: ignore[call-arg]
            ma_period=int(params.get("ma_period", 20)),
            vol_period=int(params.get("vol_period", 20)),
        )
    if strategy_id == "pairs_trading_zscore":
        return cls(  # type: ignore[call-arg]
            window=int(params.get("window", 15)),
            entry_z=float(params.get("entry_z", 1.5)),
        )
    if strategy_id == "linear_alpha_model":
        mom_val = int(params.get("mom_period", params.get("lookback", 5)))
        return cls(  # type: ignore[call-arg]
            mom_period=mom_val,
            rev_period=int(params.get("rev_period", 10)),
            vol_period=int(params.get("vol_period", 10)),
            train_window=int(params.get("train_window", 40)),
        )
    return cls()


# --- Pydantic Request Schemas ---
class WatchlistItemIn(BaseModel):
    symbol: str
    market: str = "US"
    name: str = ""
    base_price: str = "100.00"


class DataImportRequest(BaseModel):
    symbol: str
    market: str = "US"
    format: str = "csv"  # "csv" or "json"
    content: str
    data_version: str = "local-import-v1"
    provider: str = "LOCAL_USER_IMPORT"
    origin_tag: str = "HISTORICAL_SAMPLE"
    dry_run: bool = False
    field_map: dict[str, str] = Field(default_factory=dict)


class BacktestRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: ["SYN_AAPL.US"])
    market: str = "US"
    strategy_id: str = "sma_crossover"
    params: dict[str, Any] = Field(default_factory=lambda: {"fast": 5, "slow": 15})
    start_date: str = "2026-01-02"
    end_date: str = "2026-06-30"
    initial_cash: str = "100000.00"
    cost_mode: str = "BASE"
    benchmark_symbol: str | None = None
    max_position_weight: str = "0.95"
    base_currency: str | None = None
    strict_pit_fx: bool = False
    fx_max_staleness_hours: int | None = None


class CompareRequest(BaseModel):
    symbol: str = "SYN_AAPL.US"
    market: str = "US"
    strategy_ids: list[str] = Field(
        default_factory=lambda: ["buy_and_hold", "sma_crossover", "rsi_mean_reversion"]
    )
    start_date: str = "2026-01-02"
    end_date: str = "2026-06-30"
    initial_cash: str = "100000.00"
    cost_mode: str = "BASE"


class PortfolioOptimizeRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: ["SYN_AAPL.US", "SYN_MSFT.US", "SYN_SPY.US"])
    method: str = "RISK_PARITY"
    max_single_weight: float = 0.6
    allow_cash_remainder: bool = True
    start_date: str = "2026-01-02"
    end_date: str = "2026-06-30"


class ParamOptimizeRequest(BaseModel):
    symbol: str = "SYN_AAPL.US"
    market: str = "US"
    strategy_id: str = "sma_crossover"
    start_date: str = "2026-01-02"
    end_date: str = "2026-06-30"
    max_budget: int = 12


class SimOrderRequest(BaseModel):
    symbol: str
    market: str = "US"
    side: str = "BUY"
    quantity: StrictPositiveInt
    price: str
    idempotency_key: str
    signal_id: str = "MANUAL_SIM"
    order_type: str = "MARKET"
    use_cost_model: bool = True
    available_volume: int | None = None


class KillSwitchRequest(BaseModel):
    reason: str = "Manual operator trigger"
    operator_confirmation: str = ""


class RiskEvaluateRequest(BaseModel):
    symbol: str
    market: str | None = None
    side: str = "BUY"
    quantity: StrictPositiveInt
    price: str


class AiResearchRequest(BaseModel):
    symbol: str = "SYN_AAPL.US"
    market: str = "US"
    research_goal: str = "研究趋势跟踪与均值回归候选策略的稳健性对比"
    start_date: str = "2026-01-02"
    end_date: str = "2026-06-30"


class SchedulerJobRequest(BaseModel):
    name: str
    task_type: str = "BACKTEST"  # BACKTEST or AI_RESEARCH
    payload: dict[str, Any] = Field(default_factory=dict)


def create_app(
    state_dir: Path | None = None,
    runtime_mode: RuntimeMode | str | None = None,
) -> FastAPI:
    # Task 1 hard guard: refuse to boot unless TRADING_MODE is explicitly 'paper'
    enforce_paper_trading_mode_at_startup()
    enforce_required_security_env_at_startup()
    env_state = os.environ.get("AQTS_STATE_DIR", "").strip()
    resolved_state = assert_safe_local_db_path(
        state_dir or (Path(env_state) if env_state else DEFAULT_STATE_DIR)
    )
    resolved_state.mkdir(parents=True, exist_ok=True)
    lake_dir = resolved_state / "parquet_lake"
    lake = ParquetDataLake(lake_dir)
    store = LocalStateStore(resolved_state / "aqts_state.db")
    store.ensure_default_watchlist(DEFAULT_WATCHLIST)

    raw_mode = (
        runtime_mode
        if runtime_mode is not None
        else os.environ.get("AQTS_RUNTIME_MODE", RuntimeMode.OFFLINE_REPLAY.value)
    )
    parsed_init_mode = (
        raw_mode if isinstance(raw_mode, RuntimeMode) else parse_runtime_mode(str(raw_mode))
    )
    init_fx_table, _ = _load_pit_fx_table(lake_dir)
    mode_manager = ModeIsolatedRuntimeManager(
        resolved_state,
        initial_mode=parsed_init_mode,
        initial_usd=Decimal("100000.00"),
        initial_hkd=Decimal("500000.00"),
        initial_fx_table=init_fx_table,
    )
    _hub_cache: dict[RuntimeMode, RealtimeQuoteHub] = {}
    _lot_size_cache: dict[str, int] = {}
    intel_store = IntelPlatformStore(resolved_state)
    intel_scheduler = IntelBackgroundScheduler(intel_store)

    def _sim() -> LocalSimulationAccount:
        oms = mode_manager.get_oms()
        if oms.risk_engine.limits != HardRiskLimits():
            oms.risk_engine.limits = HardRiskLimits()
        return oms

    def _quote_hub() -> RealtimeQuoteHub:
        m = mode_manager.active_mode
        hub = _hub_cache.get(m)
        if hub is None:
            hub = RealtimeQuoteHub(mode=m)
            _hub_cache[m] = hub
        return hub

    _hk_master_path = REPO_ROOT / "data" / "master" / "hk_board_lots.json"

    def _resolve_lot_size(symbol: str, market: Market) -> int:
        if market == Market.US:
            return 1
        if symbol in _lot_size_cache:
            return _lot_size_cache[symbol]
        live_lot: int | None = None
        if mode_manager.active_mode in (RuntimeMode.SHADOW_ONLINE, RuntimeMode.BROKER_PAPER):
            with contextlib.suppress(Exception):
                info = _quote_hub().get_static_info([symbol]).get(symbol)
                if isinstance(info, dict):
                    raw_lot = info.get("lot_size")
                    if isinstance(raw_lot, int) and raw_lot > 0:
                        live_lot = raw_lot
        try:
            resolved = resolve_hk_board_lot(
                symbol,
                override_path=_hk_master_path if _hk_master_path.exists() else None,
                live_lot_size=live_lot,
            )
        except UnknownHkBoardLotError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _lot_size_cache[symbol] = resolved.lot_size
        return resolved.lot_size

    # Ensure initial active mode DB exists cleanly on startup
    _sim()

    paper_sidecar_url = os.environ.get("AQTS_PAPER_SIDECAR_URL", "http://127.0.0.1:8013").strip()
    paper_transport = HttpLongbridgePaperTransport(base_url=paper_sidecar_url)

    def _fetch_paper_quotes(symbols: list[str]) -> list[dict[str, Any]]:
        try:
            snaps = _quote_hub().get_live_quotes(symbols)
            out: list[dict[str, Any]] = []
            for snap in snaps:
                if hasattr(snap, "to_dict"):
                    out.append(snap.to_dict())
                elif isinstance(snap, dict):
                    out.append(snap)
            return out
        except Exception:
            return []

    def _evaluate_paper_signal(
        symbol: str, strategy_id: str, live_price: Decimal
    ) -> dict[str, Any]:
        reg = build_default_registry()
        try:
            strat = reg.get_class(strategy_id)()
        except KeyError:
            strat = reg.get_class("sma_crossover")()
        bars = list(lake.read_normalized(symbol))
        now_utc = datetime.now(UTC)
        mkt = Market.HK if symbol.upper().endswith(".HK") else Market.US
        ccy = Currency.HKD if mkt == Market.HK else Currency.USD
        exch_tz = "Asia/Hong_Kong" if mkt == Market.HK else "America/New_York"
        live_bar = NormalizedBar(
            instrument_uid=f"{mkt.value}:{symbol}",
            symbol=symbol,
            market=mkt,
            currency=ccy,
            interval=BarInterval.D1,
            provider="LONGBRIDGE_PAPER_LIVE_QUOTE",
            origin_tag=DataOriginTag.LICENSED_DATA,
            timestamp_utc=now_utc,
            market_date=now_utc.date(),
            exchange_tz=exch_tz,
            ingested_at_utc=now_utc,
            available_at_utc=now_utc,
            data_version=f"live:{now_utc.strftime('%Y%m%d%H%M')}",
            open_raw=live_price,
            high_raw=live_price,
            low_raw=live_price,
            close_raw=live_price,
            volume=1,
            is_closed=False,
        )
        bars.append(live_bar)
        signals = strat.generate_signals({symbol: tuple(bars)}, now_utc)
        if not signals:
            return {"signal": "HOLD", "reason": f"{strategy_id}: no signal (bars={len(bars)})"}
        last_sig = signals[-1]
        return {
            "signal": last_sig.side.value,
            "reason": last_sig.reason or f"{strategy_id}:{last_sig.side.value}",
        }

    def _resolve_paper_lot_size(symbol: str) -> int:
        mkt = Market.HK if symbol.upper().endswith(".HK") else Market.US
        return _resolve_lot_size(symbol, mkt)

    paper_auto_db = mode_manager.paths_for(RuntimeMode.BROKER_PAPER).root_dir / "paper_auto.db"
    paper_autotrader = PaperAutoTrader(
        db_path=paper_auto_db,
        transport=paper_transport,
        fetch_quotes=_fetch_paper_quotes,
        evaluate_signal=_evaluate_paper_signal,
        resolve_lot_size=_resolve_paper_lot_size,
        fetch_health=paper_transport.fetch_health,
        fetch_account=paper_transport.fetch_account_summary,
    )
    legacy_paper_auto_enabled = os.environ.get("AQTS_ENABLE_LEGACY_PAPER_AUTO", "").strip() == "1"
    if legacy_paper_auto_enabled:
        paper_autotrader.start_background_loop()

    _OPEN_ORDER_STATUSES = frozenset(
        {"NEW", "NOTREPORTED", "WAITTONEW", "PARTIALFILLED", "PENDINGREPLACE", "WAITTOREPLACE", "SUBMITTED"}
    )

    def _list_paper_open_orders() -> list[str]:
        summary = paper_transport.fetch_account_summary()
        out: list[str] = []
        for o in summary.get("today_orders") or []:
            st = str(o.get("status", "")).upper().replace("_", "")
            oid = str(o.get("broker_order_id") or o.get("order_id") or "").strip()
            if oid and st in _OPEN_ORDER_STATUSES:
                out.append(oid)
        return out

    safety_gatekeeper = SafetyGatekeeper(
        db_path=resolved_state / "safety_audit_v4.db",
        list_open_orders=_list_paper_open_orders,
        cancel_order=paper_transport.cancel_order,
    )
    alert_config_store = EncryptedAlertConfigStore(
        state_dir=resolved_state,
        audit_store=safety_gatekeeper.store,
    )
    safety_gatekeeper.set_alert_config_store(alert_config_store)
    telegram_dispatcher = alert_config_store.build_dispatcher()
    safety_gatekeeper.set_alert_dispatcher(telegram_dispatcher)

    if legacy_paper_auto_enabled:
        leg_audit_id = safety_gatekeeper.store.append_event(
            event_type="LEGACY_PAPER_AUTO_ENABLED",
            actor="system_startup",
            severity="ALERT",
            payload={
                "env_var": "AQTS_ENABLE_LEGACY_PAPER_AUTO",
                "warning": "Legacy /api/paper-auto write routes & loop explicitly enabled (bypasses SafetyGatekeeper).",
            },
        )
        safety_gatekeeper._emit_alert(
            event_type="LEGACY_PAPER_AUTO_ENABLED",
            summary="Legacy /api/paper-auto write endpoints were explicitly enabled at startup.",
            metadata={"audit_id": leg_audit_id},
        )

    def _supervisor_fetch_quote_heartbeat() -> float | None:
        hub = _quote_hub()
        health = hub.get_health()
        if health.get("connected") or health.get("connection_state") == "CONNECTED":
            return datetime.now(UTC).timestamp()
        return None

    def _supervisor_fetch_nav_snapshot() -> dict[str, Any] | None:
        acct = paper_transport.fetch_account_summary()
        balances = acct.get("balances") or []
        if not balances:
            return None
        total_nav = sum((Decimal(str(b.get("net_assets", "0"))) for b in balances), Decimal("0"))
        if total_nav <= Decimal("0"):
            return None
        return {"as_of_date": datetime.now(UTC).date(), "current_nav": total_nav}

    def _supervisor_fetch_broker_state() -> dict[str, Any] | None:
        acct = paper_transport.fetch_account_summary()
        pos = {
            str(p.get("symbol", "")).upper(): int(float(p.get("quantity", 0)))
            for p in (acct.get("positions") or [])
            if p.get("symbol")
        }
        cash = {
            str(b.get("currency", "USD")).upper(): Decimal(str(b.get("total_cash", "0")))
            for b in (acct.get("balances") or [])
            if b.get("currency")
        }
        return {"positions": pos, "cash": cash}

    def _supervisor_fetch_local_state() -> dict[str, Any] | None:
        oms = mode_manager.get_oms(RuntimeMode.BROKER_PAPER)
        pos = {
            sym.upper(): int(lot.quantity)
            for sym, lot in oms.ledger.positions.items()
            if int(lot.quantity) != 0
        }
        cash = {ccy.value.upper(): Decimal(str(amt)) for ccy, amt in oms.ledger.cash.items()}
        return {"positions": pos, "cash": cash}

    def _supervisor_fetch_executions() -> list[BrokerExecutionRecord]:
        raw = paper_transport.fetch_executions()
        out: list[BrokerExecutionRecord] = []
        for item in raw:
            out.append(
                BrokerExecutionRecord(
                    trade_id=str(item.get("trade_id", "")).strip(),
                    order_id=str(item.get("order_id", "")).strip(),
                    symbol=str(item.get("symbol", "")).strip().upper(),
                    side=str(item.get("side", "UNKNOWN")).strip().upper() or "UNKNOWN",
                    quantity=int(item.get("quantity", 0)),
                    price=Decimal(str(item.get("price", "0"))),
                    fee=Decimal(str(item.get("fee", "0.00"))),
                    fee_source=str(item.get("fee_source", "UNSPECIFIED")),
                    trade_done_at_utc=str(item.get("trade_done_at_utc") or datetime.now(UTC).isoformat()),
                    currency=str(item.get("currency") or "") or None,
                )
            )
        return out

    def _supervisor_apply_fill(rec: BrokerExecutionRecord) -> None:
        oms = mode_manager.get_oms(RuntimeMode.BROKER_PAPER)
        oms.ledger.apply_fill(
            symbol=rec.symbol,
            market=rec.resolved_market(),
            currency=rec.resolved_currency(),
            side=Side(rec.side),
            quantity=rec.quantity,
            fill_price=rec.price,
            explicit_fees=rec.fee,
        )
        oms._persist_account_and_positions()

    def _supervisor_get_local_qty(sym: str) -> int:
        oms = mode_manager.get_oms(RuntimeMode.BROKER_PAPER)
        lot = oms.ledger.positions.get(sym.strip().upper())
        return int(lot.quantity) if lot is not None else 0

    safety_gatekeeper.set_position_qty_provider(_supervisor_get_local_qty)
    # Ensure paper_oms.db schema exists deterministically in all runtime modes (fail-closed pre-rollback check)
    mode_manager.get_oms(RuntimeMode.BROKER_PAPER)

    execution_sync = ExecutionSyncService(
        db_path=mode_manager.paths_for(RuntimeMode.BROKER_PAPER).oms_db_path,
        gatekeeper=safety_gatekeeper,
        fetch_executions=_supervisor_fetch_executions,
        apply_fill_to_local_ledger=_supervisor_apply_fill,
        get_local_position_qty=_supervisor_get_local_qty,
    )
    # Atomically mark Phase 2 schema readiness ONLY after ALL core & broker_paper tables succeed
    write_phase2_schema_ready_marker(resolved_state)

    safety_supervisor = RuntimeSafetySupervisor(
        gatekeeper=safety_gatekeeper,
        reconciler=BrokerReconciler(
            safety_gatekeeper,
            config=ReconciliationConfig(
                qty_tolerance_shares=safety_gatekeeper.policy.reconcile_qty_tolerance_shares,
                cash_tolerance_abs=safety_gatekeeper.policy.reconcile_cash_tolerance_abs,
                consecutive_mismatches_to_halt=safety_gatekeeper.policy.reconcile_consecutive_mismatches_to_halt,
            ),
        ),
        execution_sync=execution_sync,
        alert_dispatcher=telegram_dispatcher,
        fetch_nav_snapshot=_supervisor_fetch_nav_snapshot,
        fetch_quote_heartbeat=_supervisor_fetch_quote_heartbeat,
        fetch_local_state=_supervisor_fetch_local_state,
        fetch_broker_state=_supervisor_fetch_broker_state,
        interval_seconds=60.0,
    )
    raw_sup_flag = os.environ.get("AQTS_ENABLE_SAFETY_SUPERVISOR_LOOP", "1").strip().lower()
    if raw_sup_flag in ("0", "false", "no", "off"):
        audit_id = safety_gatekeeper.store.append_event(
            event_type="SAFETY_SUPERVISOR_DISABLED",
            actor="system_startup",
            severity="ALERT",
            payload={
                "env_var": "AQTS_ENABLE_SAFETY_SUPERVISOR_LOOP",
                "value": raw_sup_flag,
                "warning": "RuntimeSafetySupervisor background loop explicitly disabled; MTM/stall/reconciliation automation paused.",
            },
        )
        safety_gatekeeper._emit_alert(
            event_type="SAFETY_SUPERVISOR_DISABLED",
            summary="RuntimeSafetySupervisor background loop was explicitly disabled at startup.",
            metadata={"audit_id": audit_id, "value": raw_sup_flag},
        )
    else:
        safety_supervisor.start_background_loop(initial_delay_seconds=5.0)

    app = FastAPI(
        title="AI Quantitative Trading System — V2 Research & Simulation Center",
        version=APP_VERSION,
        description=(
            "Three-mode isolated quantitative research, live read-only quote, & OMS backend."
        ),
    )

    # All state mutations in this single-worker local app pass through this gate.
    # Keep lake imports and both databases at the same point during a backup.
    mutation_lock = asyncio.Lock()

    @app.middleware("http")
    async def serialize_mutations(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            async with mutation_lock:
                return await call_next(request)
        return await call_next(request)

    _researcher_prefixes = (
        "/api/backtests",
        "/api/custom-strategies",
        "/api/agents",
        "/api/v2/",
        "/api/portfolio",
        "/api/ai/",
        "/api/intel/reports",
    )

    @app.middleware("http")
    async def enforce_optional_rbac_and_csrf(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)

        raw_tokens = os.environ.get("AQTS_API_ROLE_TOKENS", "").strip()
        if raw_tokens and path != "/api/health":
            try:
                token_map = json.loads(raw_tokens)
            except json.JSONDecodeError:
                return JSONResponse(
                    status_code=500, content={"detail": "Misconfigured AQTS_API_ROLE_TOKENS"}
                )
            if not isinstance(token_map, dict) or not token_map:
                return JSONResponse(
                    status_code=500, content={"detail": "Misconfigured AQTS_API_ROLE_TOKENS"}
                )
            auth_hdr = request.headers.get("authorization", "")
            bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
            tok = request.headers.get("x-aqts-token", "").strip() or bearer
            matched_role: str | None = None
            for cfg_tok, cfg_role in token_map.items():
                if isinstance(cfg_tok, str) and hmac.compare_digest(tok, cfg_tok):
                    matched_role = str(cfg_role).lower()
                    break
            if matched_role is None:
                return JSONResponse(status_code=401, content={"detail": "Invalid RBAC token"})
            is_mut = request.method in {"POST", "PUT", "PATCH", "DELETE"}
            if is_mut and matched_role == "viewer":
                return JSONResponse(status_code=403, content={"detail": "Viewer role is read-only"})
            if (
                is_mut
                and matched_role == "researcher"
                and not any(path.startswith(p) for p in _researcher_prefixes)
            ):
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Researcher role cannot mutate {path}"},
                )

        if os.environ.get("AQTS_CSRF_PROTECT", "").strip() == "1" and request.method in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        }:
            csrf_hdr = request.headers.get("x-aqts-csrf", "").strip()
            origin = (
                request.headers.get("origin", "").strip()
                or request.headers.get("referer", "").strip()
            )
            host = request.headers.get("host", "").strip()
            same_origin = bool(origin and host and urlparse(origin).netloc == host)
            if not csrf_hdr and not same_origin:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF protection rejected cross-origin mutation"},
                )

        return await call_next(request)

    def _load_bars_for_symbol(
        symbol: str,
        market: Market,
        start_date: date,
        end_date: date,
        *,
        allow_synthetic: bool = False,
    ) -> tuple[tuple[NormalizedBar, ...], str]:
        """Prefer real ParquetDataLake bars; refuse silent synthetic fallback for real symbols."""
        lake_bars = lake.read_normalized(symbol)
        if lake_bars:
            filtered = tuple(b for b in lake_bars if start_date <= b.market_date <= end_date)
            if not filtered:
                raise HTTPException(
                    status_code=404, detail=f"No lake bars in requested range: {symbol}"
                )
            return filtered, "+".join(sorted({b.origin_tag.value for b in filtered}))
        if symbol.startswith("SYN_") or allow_synthetic:
            wl = {x["symbol"]: x for x in store.list_watchlist()}
            base_px = Decimal(wl.get(symbol, {}).get("base_price", "200.00"))
            return _generate_bars(symbol, market, start_date, end_date, base_px), "SYNTHETIC"
        raise HTTPException(
            status_code=404,
            detail=(
                f"No Parquet lake data found for real symbol {symbol!r}; "
                "silent synthetic price generation is disabled."
            ),
        )

    def _resolve_mark_prices() -> tuple[dict[str, Decimal], str]:
        """Resolve real mark-to-market prices for open lots (never lot.avg_cost unless absent)."""
        oms = _sim()
        open_syms = sorted(s for s, lot in oms.ledger.positions.items() if lot.quantity > 0)
        marks: dict[str, Decimal] = {}
        sources: set[str] = set()
        if not open_syms:
            return marks, "LOCAL_POSITION_AVERAGE_COST"

        if mode_manager.active_mode in (RuntimeMode.SHADOW_ONLINE, RuntimeMode.BROKER_PAPER):
            with contextlib.suppress(Exception):
                live = _quote_hub().get_live_quotes(open_syms)
                for q in live:
                    if q.last_price is not None and q.last_price > Decimal("0") and not q.stale:
                        marks[q.symbol] = q.last_price
                        sources.add(q.source)

        wl = {x["symbol"]: x for x in store.list_watchlist()}
        for sym in open_syms:
            if sym in marks:
                continue
            lake_bars = lake.read_normalized(sym)
            if lake_bars:
                marks[sym] = lake_bars[-1].close_raw
                sources.add(f"PARQUET_{lake_bars[-1].origin_tag.value}")
            elif sym.startswith("SYN_") and sym in wl:
                marks[sym] = Decimal(wl[sym]["base_price"])
                sources.add("SYNTHETIC_WATCHLIST")

        basis = "+".join(sorted(sources)) if sources else "NO_MARKET_PRICE_AVAILABLE"
        return marks, basis

    def _resolve_order_reference(
        sym: str, fallback_px: Decimal
    ) -> tuple[Decimal, datetime, Decimal | None, Decimal | None, str]:
        """Resolve authoritative market reference price & quote timestamp for risk/matching."""
        now = datetime.now(UTC)
        if mode_manager.active_mode in (RuntimeMode.SHADOW_ONLINE, RuntimeMode.BROKER_PAPER):
            with contextlib.suppress(Exception):
                live = _quote_hub().get_live_quotes([sym])
                if live:
                    q = live[0]
                    if q.last_price is not None and q.last_price > Decimal("0") and not q.stale:
                        return (
                            q.last_price,
                            q.market_time_utc or q.received_at_utc,
                            q.bid,
                            q.ask,
                            q.source,
                        )

        lake_bars = lake.read_normalized(sym)
        if lake_bars:
            return (
                lake_bars[-1].close_raw,
                now,
                None,
                None,
                f"PARQUET_{lake_bars[-1].origin_tag.value}",
            )

        if sym.startswith("SYN_"):
            wl = {x["symbol"]: x for x in store.list_watchlist()}
            if sym in wl:
                return Decimal(wl[sym]["base_price"]), now, None, None, "SYNTHETIC_WATCHLIST"

        return fallback_px, now, None, None, "LOCAL_REFERENCE_FALLBACK"

    # --- Health & Status ---
    @app.get("/api/security/posture")
    def security_posture() -> dict[str, Any]:
        return {
            "rbac_enabled": bool(os.environ.get("AQTS_API_ROLE_TOKENS", "").strip()),
            "csrf_protect_enabled": os.environ.get("AQTS_CSRF_PROTECT", "").strip() == "1",
            "live_trading_allowed": False,
            "broker_paper_write_enabled": False,
            "ai_trader_quarantined": True,
            "isolated_adapters_count": 6,
            "runtime_mode": mode_manager.active_mode.value,
        }

    @app.get("/api/market-data/board-lots")
    def get_board_lot(symbol: str, market: str = "HK") -> dict[str, Any]:
        sym = _validate_symbol(symbol)
        mkt = _parse_market(market)
        if mkt == Market.US:
            return {
                "symbol": sym,
                "canonical_symbol": sym.upper(),
                "market": "US",
                "lot_size": 1,
                "source": "US_EQUITY_1_SHARE",
                "effective_date": "2026-12-01",
            }
        try:
            res = resolve_hk_board_lot(
                sym, override_path=_hk_master_path if _hk_master_path.exists() else None
            )
        except UnknownHkBoardLotError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "symbol": res.symbol,
            "canonical_symbol": res.canonical_symbol,
            "market": "HK",
            "lot_size": res.lot_size,
            "source": res.source,
            "effective_date": res.effective_date,
        }

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "OK",
            "version": APP_VERSION,
            "mode": "LOCAL_OFFLINE_RESEARCH_AND_SIMULATION",
            "runtime_mode": mode_manager.active_mode.value,
            "bind_policy": "127.0.0.1_ONLY",
            "broker_live_trading_enabled": False,
            "external_cdn_required": False,
            "sqlite_persistence_enabled": True,
            "timestamp_utc": datetime.now(UTC).isoformat(),
        }

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        reg = build_default_registry()
        lake_syms = _list_lake_symbols_internal()
        oms = _sim()
        return {
            "version": APP_VERSION,
            "mode": mode_manager.active_mode.value,
            "runtime_mode": mode_manager.active_mode.value,
            "origin_tag": "PARQUET_LAKE" if lake_syms else "SYNTHETIC",
            "registered_strategies": len(reg.list_ids()),
            "watchlist_count": len(store.list_watchlist()),
            "lake_symbols_count": len(lake_syms),
            "saved_experiments": store.count_experiments(),
            "ai_runs_count": len(store.list_ai_runs()),
            "sim_kill_switch_active": oms.risk_engine.kill_switch_active,
            "security_gates": {
                "trade_context_blocked": True,
                "live_order_routing_blocked": True,
                "cloud_sync_db_blocked": True,
                "paid_llm_api_blocked": True,
            },
        }

    # --- Watchlist & Read-Only Paper Snapshot ---
    @app.get("/api/watchlist")
    def list_watchlist() -> list[dict[str, str]]:
        rows = store.list_watchlist()
        return sorted(
            rows,
            key=lambda x: (
                0 if x.get("source") != "SYNTHETIC" else 1,
                0 if str(x.get("name", "")).startswith("[持仓]") else 1,
            ),
        )

    @app.get("/api/paper-snapshot")
    def get_paper_snapshot() -> dict[str, Any]:
        snap_path = resolved_state / "longbridge_paper_snapshot.json"
        if not snap_path.exists():
            return {
                "available": False,
                "mode": "OFFLINE_REPLAY",
                "balances": [],
                "holdings": [],
                "sync_summary": {},
            }
        try:
            payload = json.loads(snap_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
        except (OSError, json.JSONDecodeError):
            pass
        return {
            "available": False,
            "mode": "OFFLINE_REPLAY",
            "balances": [],
            "holdings": [],
            "sync_summary": {},
        }

    @app.post("/api/watchlist")
    def add_watchlist(item: WatchlistItemIn) -> list[dict[str, str]]:
        sym = _validate_symbol(item.symbol)
        _parse_decimal(item.base_price, "base_price")
        existing = {x["symbol"] for x in store.list_watchlist()}
        if sym in existing:
            raise HTTPException(status_code=400, detail=f"Symbol {sym} already exists")
        mkt = item.market.upper()
        if mkt not in ("US", "HK"):
            raise HTTPException(status_code=400, detail="Market must be US or HK")
        store.upsert_watchlist(
            sym, mkt, item.name or f"{sym} (SYNTHETIC)", item.base_price, "SYNTHETIC"
        )
        return store.list_watchlist()

    @app.delete("/api/watchlist/{symbol}")
    def delete_watchlist(symbol: str) -> list[dict[str, str]]:
        sym = _validate_symbol(symbol)
        store.delete_watchlist(sym)
        return store.list_watchlist()

    # --- Real Data Lake & Import (FIX-003) ---
    def _list_lake_symbols_internal() -> list[dict[str, Any]]:
        norm_dir = lake_dir / "normalized"
        if not norm_dir.exists():
            return []
        with DuckDBAnalyticsEngine(lake_dir) as eng:
            return eng.query_symbol_catalog()

    @app.get("/api/data/lake/symbols")
    def list_lake_symbols() -> dict[str, Any]:
        errors = lake.verify_integrity()
        norm_files = (
            list((lake_dir / "normalized").rglob("*.parquet"))
            if (lake_dir / "normalized").exists()
            else []
        )
        symbols = _list_lake_symbols_internal()
        return {
            "lake_root": str(lake_dir.name),
            "integrity_ok": len(errors) == 0,
            "verified_files": len(norm_files),
            "integrity_errors": errors,
            "total_symbols": len(symbols),
            "catalog_engine": "duckdb",
            "symbols": symbols,
        }

    @app.post("/api/data/import")
    def import_market_data(req: DataImportRequest) -> dict[str, Any]:
        sym = _validate_symbol(req.symbol)
        if len(req.content.encode("utf-8")) > _MAX_IMPORT_BYTES:
            raise HTTPException(status_code=413, detail="Import payload exceeds 5MB limit")
        mkt_str = req.market.upper()
        if mkt_str not in ("US", "HK"):
            raise HTTPException(status_code=400, detail="Market must be US or HK")
        mkt = Market(mkt_str)
        ccy = Currency.USD if mkt == Market.US else Currency.HKD
        tz = "America/New_York" if mkt == Market.US else "Asia/Hong_Kong"
        try:
            origin = DataOriginTag(req.origin_tag)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Unknown data origin tag") from exc

        raw_rows: list[dict[str, Any]] = []
        fmt = req.format.lower()
        try:
            if fmt == "csv":
                reader = csv.DictReader(io.StringIO(req.content.strip()))
                raw_rows = [dict(r) for r in reader if r]
            elif fmt == "json":
                parsed = json.loads(req.content)
                if not isinstance(parsed, list):
                    raise ValueError("JSON import must be a list of OHLCV row objects")
                raw_rows = [dict(r) for r in parsed]
            elif fmt == "parquet":
                raw = base64.b64decode(req.content, validate=True)
                parquet = pq.ParquetFile(io.BytesIO(raw))
                if parquet.metadata.num_rows > 100_000:
                    raise ValueError("单次 Parquet 导入最多 100000 行，请分批")
                size = sum(
                    parquet.metadata.row_group(i).total_byte_size
                    for i in range(parquet.metadata.num_row_groups)
                )
                if size > 32 * 1024 * 1024:
                    raise ValueError("Parquet 展开大小超过 32 MiB，请分批")
                fields = [
                    req.field_map.get(k, k)
                    for k in ("date", "open", "high", "low", "close", "volume")
                ]
                raw_rows = parquet.read(columns=fields).to_pylist()
            else:
                raise ValueError("请选择 CSV、JSON 或 Parquet")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Parse error: {exc}") from exc

        if not raw_rows:
            raise HTTPException(status_code=400, detail="No rows found in uploaded content")

        fmap = {
            "date": req.field_map.get("date", "date"),
            "open": req.field_map.get("open", "open"),
            "high": req.field_map.get("high", "high"),
            "low": req.field_map.get("low", "low"),
            "close": req.field_map.get("close", "close"),
            "volume": req.field_map.get("volume", "volume"),
        }
        cal = MarketCalendarService()
        now_utc = datetime.now(UTC)
        parsed_bars: list[NormalizedBar] = []
        parse_errors: list[str] = []
        for idx, row in enumerate(raw_rows):
            try:
                d_raw = str(row.get(fmap["date"]) or row.get("market_date") or "").strip()
                if not d_raw:
                    raise ValueError("missing date")
                d_val = date.fromisoformat(d_raw[:10])
                o_val = _parse_decimal(row[fmap["open"]], "open")
                h_val = _parse_decimal(row[fmap["high"]], "high")
                l_val = _parse_decimal(row[fmap["low"]], "low")
                c_val = _parse_decimal(row[fmap["close"]], "close")
                vol_val = int(float(str(row.get(fmap["volume"], 0))))
                sess = cal.get_session(mkt, d_val)
                parsed_bars.append(
                    NormalizedBar(
                        instrument_uid=f"LOCAL:{mkt.value}:{sym}",
                        symbol=sym,
                        market=mkt,
                        currency=ccy,
                        interval=BarInterval.D1,
                        provider=req.provider,
                        origin_tag=origin,
                        timestamp_utc=sess.open_utc,
                        market_date=d_val,
                        exchange_tz=tz,
                        ingested_at_utc=now_utc,
                        available_at_utc=sess.close_utc,
                        data_version=req.data_version,
                        open_raw=o_val,
                        high_raw=h_val,
                        low_raw=l_val,
                        close_raw=c_val,
                        volume=vol_val,
                    )
                )
            except Exception as exc:
                parse_errors.append(f"row {idx + 1}: {exc}")

        if not parsed_bars:
            raise HTTPException(
                status_code=400,
                detail={"message": "All rows failed parsing", "errors": parse_errors[:10]},
            )

        clean, quarantined, qa = DataQualityValidator().validate(
            tuple(parsed_bars), expected_version=req.data_version
        )
        preview = [
            {
                "date": b.market_date.isoformat(),
                "open": float(b.open_raw),
                "high": float(b.high_raw),
                "low": float(b.low_raw),
                "close": float(b.close_raw),
                "volume": b.volume,
            }
            for b in clean[:10]
        ]

        written_files = 0
        if not req.dry_run and clean:
            batch_id = f"IMP-{sym}-{uuid4().hex}"
            lake.write_raw_immutable(
                batch_id, {"symbol": sym, "format": fmt, "rows": len(raw_rows)}
            )
            written_paths = lake.write_normalized_incremental(clean)
            written_files = len(written_paths)
            if quarantined:
                lake.write_quarantine(batch_id, quarantined)
            store.upsert_watchlist(
                sym,
                mkt.value,
                f"{sym} ({origin.value})",
                str(clean[-1].close_raw),
                "PARQUET_LAKE",
            )

        return {
            "symbol": sym,
            "market": mkt.value,
            "dry_run": req.dry_run,
            "origin_tag": origin.value,
            "data_version": req.data_version,
            "total_input_rows": len(raw_rows),
            "parse_errors": parse_errors[:10],
            "clean_records": len(clean),
            "quarantined_records": len(quarantined),
            "quality_score": str(qa.quality_score),
            "issue_counts": qa.issue_counts,
            "written_parquet_files": written_files,
            "preview": preview,
        }

    # --- Strategies ---
    @app.get("/api/strategies")
    def list_strategies() -> list[dict[str, Any]]:
        reg = build_default_registry()
        items: list[dict[str, Any]] = []
        for sid in reg.list_ids():
            meta = reg.get_class(sid)().metadata
            cat = get_strategy_catalog_entry(sid)
            items.append(
                {
                    "strategy_id": meta.strategy_id,
                    "version": meta.version,
                    "name": meta.name,
                    "name_zh": cat.name_zh if cat else meta.name,
                    "what_it_does": cat.what_it_does if cat else "",
                    "best_regime": cat.best_regime if cat else "",
                    "risk_regime": cat.risk_regime if cat else "",
                    "code_note": cat.code_note if cat else "",
                    "warmup_bars": meta.warmup_bars,
                    "markets": [m.value for m in meta.markets],
                    "intervals": [iv.value for iv in meta.intervals],
                    "lifecycle": meta.lifecycle.value,
                    "params": (cat.to_dict()["params"] if cat else meta.params),
                    "default_params": (cat.to_dict()["default_params"] if cat else []),
                    "available": cat.available if cat else True,
                    "available_for_single_symbol": cat.available_for_single_symbol if cat else True,
                    "unavailable_reason": cat.unavailable_reason if cat else "",
                }
            )
        return items

    # --- Market Data & Quality (DuckDB/Lake-aware) ---
    @app.get("/api/market-data/bars")
    def get_market_bars(
        symbol: str = "SYN_AAPL.US",
        market: str = "US",
        start_date: str = "2026-01-02",
        end_date: str = "2026-06-30",
    ) -> dict[str, Any]:
        sym = _validate_symbol(symbol)
        mkt = _parse_market(market)
        s_date = _parse_iso_date(start_date, "start_date")
        e_date = _parse_iso_date(end_date, "end_date")
        if s_date > e_date:
            raise HTTPException(status_code=400, detail="start_date must be on or before end_date")
        bars, origin_tag = _load_bars_for_symbol(sym, mkt, s_date, e_date)
        closes = tuple(b.close_raw for b in bars)
        ma10 = sma(closes, 10)
        ma30 = sma(closes, 30)
        bb = bollinger_bands(closes, 20)
        macd_pts = macd(closes)
        rsi_vals = rsi(closes, 14)
        sr = rolling_support_resistance(bars, 20)
        _, _, qa = DataQualityValidator().validate(
            bars, expected_version=bars[0].data_version if bars else "syn-web-v1"
        )
        enriched_bars: list[dict[str, Any]] = []
        provisional_count = 0
        versions: list[str] = []
        for i, b in enumerate(bars):
            if b.data_version not in versions:
                versions.append(b.data_version)
            prev_close_dec = bars[i - 1].close_raw if i > 0 else None
            pct_prev: float | None = None
            if prev_close_dec is not None and prev_close_dec != Decimal("0"):
                pct_prev = float(((b.close_raw - prev_close_dec) / prev_close_dec) * Decimal("100"))
            pct_open: float | None = None
            if b.open_raw != Decimal("0"):
                pct_open = float(((b.close_raw - b.open_raw) / b.open_raw) * Decimal("100"))
            fin = assess_bar_finality(
                mkt,
                b.market_date,
                b.available_at_utc,
                getattr(b, "ingested_at_utc", None),
            )
            if not fin.is_complete_session:
                provisional_count += 1
            enriched_bars.append(
                {
                    "date": b.market_date.isoformat(),
                    "open": float(b.open_raw),
                    "high": float(b.high_raw),
                    "low": float(b.low_raw),
                    "close": float(b.close_raw),
                    "prev_close": float(prev_close_dec) if prev_close_dec is not None else None,
                    "pct_vs_prev_close": pct_prev,
                    "pct_vs_open": pct_open,
                    "volume": b.volume,
                    "finality": fin.finality,
                    "is_complete_session": fin.is_complete_session,
                    "expected_close_utc": fin.expected_close_utc.isoformat(),
                    "available_at_utc": b.available_at_utc.isoformat(),
                    "ingested_at_utc": (
                        b.ingested_at_utc.isoformat()
                        if getattr(b, "ingested_at_utc", None) is not None
                        else None
                    ),
                    "data_version": b.data_version,
                    "adjustment_basis": "RAW_UNADJUSTED",
                    "ma10": _f(ma10[i]),
                    "ma30": _f(ma30[i]),
                    "bb_upper": float(b_pt.upper) if (b_pt := bb[i]) is not None else None,
                    "bb_lower": float(b_pt.lower) if (b_pt := bb[i]) is not None else None,
                    "macd": float(m_pt.macd) if (m_pt := macd_pts[i]) is not None else None,
                    "macd_signal": float(m_pt.signal)
                    if (m_pt := macd_pts[i]) is not None
                    else None,
                    "macd_hist": float(m_pt.histogram)
                    if (m_pt := macd_pts[i]) is not None
                    else None,
                    "rsi14": _f(rsi_vals[i]),
                    "sr_high": float(s_pt.high) if (s_pt := sr[i]) is not None else None,
                    "sr_low": float(s_pt.low) if (s_pt := sr[i]) is not None else None,
                }
            )
        return {
            "symbol": sym,
            "market": mkt.value,
            "origin_tag": origin_tag,
            "quality_score": str(qa.quality_score),
            "adjustment_basis": "RAW_UNADJUSTED",
            "data_versions": versions,
            "provisional_bar_count": provisional_count,
            "finality_status": "PROVISIONAL_INTRADAY" if provisional_count > 0 else "FINAL_EOD",
            "bars": enriched_bars,
        }

    @app.get("/api/data-quality")
    def data_quality_inspection(symbol: str = "SYN_AAPL.US", market: str = "US") -> dict[str, Any]:
        sym = _validate_symbol(symbol)
        mkt = _parse_market(market)
        bars, origin_tag = _load_bars_for_symbol(sym, mkt, date(2026, 1, 2), date(2026, 6, 30))
        clean, quarantined, report = DataQualityValidator().validate(
            bars, expected_version=bars[0].data_version if bars else "syn-web-v1"
        )
        duck_summary: list[dict[str, Any]] = []
        if (lake_dir / "normalized").exists():
            eng = DuckDBAnalyticsEngine(lake_dir)
            try:
                duck_summary = eng.query_quality_summary()
            except Exception:
                duck_summary = []
            finally:
                eng.close()
        return {
            "symbol": sym,
            "market": mkt.value,
            "origin_tag": origin_tag,
            "total_records": report.total_records,
            "clean_records": len(clean),
            "quarantined_records": len(quarantined),
            "quality_score": str(report.quality_score),
            "issue_counts": report.issue_counts,
            "lake_duckdb_summary": duck_summary,
        }

    # --- Backtest & Comparison (FIX-006) ---
    @app.post("/api/backtests/run")
    def run_backtest(req: BacktestRequest) -> dict[str, Any]:
        if not req.symbols:
            raise HTTPException(status_code=400, detail="At least one symbol is required")
        wl = {x["symbol"]: x for x in store.list_watchlist()}
        s_date = _parse_iso_date(req.start_date, "start_date")
        e_date = _parse_iso_date(req.end_date, "end_date")
        if s_date >= e_date:
            raise HTTPException(status_code=400, detail="start_date must be before end_date")

        bars_by_sym: dict[str, tuple[NormalizedBar, ...]] = {}
        lot_sizes: dict[str, int] = {}
        origins: set[str] = set()
        has_hk = False
        has_us = False
        for raw_sym in req.symbols:
            sym = _validate_symbol(raw_sym)
            mkt_str = wl.get(sym, {}).get("market", req.market).upper()
            mkt = _parse_market(mkt_str)
            if mkt == Market.HK:
                has_hk = True
            else:
                has_us = True
            bars, origin = _load_bars_for_symbol(sym, mkt, s_date, e_date)
            if not bars:
                raise HTTPException(status_code=400, detail=f"No bars available for {sym}")
            bars_by_sym[sym] = bars
            origins.add(origin)
            lot_sizes[sym] = _resolve_lot_size(sym, mkt)

        init_cash = _parse_decimal(req.initial_cash, "initial_cash")
        if init_cash <= Decimal("0"):
            raise HTTPException(status_code=400, detail="initial_cash must be positive")
        max_pos_weight = _parse_decimal(req.max_position_weight, "max_position_weight")
        if max_pos_weight <= Decimal("0") or max_pos_weight > Decimal("1"):
            raise HTTPException(status_code=400, detail="max_position_weight must be in (0, 1]")
        strat: StrategyPlugin
        if req.strategy_id.strip().startswith("custom:"):
            dsl_strat = instantiate_custom_strategy(store, req.strategy_id, req.params)
            if "max_position_weight" not in req.model_fields_set:
                max_pos_weight = dsl_strat.spec.position_weight
            else:
                max_pos_weight = min(max_pos_weight, dsl_strat.spec.position_weight)
            strat = dsl_strat
        else:
            strat = _instantiate_strategy(req.strategy_id, req.params)
        try:
            cost_mode = CostMode(req.cost_mode.strip().upper())
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Unsupported cost_mode: {req.cost_mode!r}"
            ) from exc

        init_map: dict[Currency, Decimal] = {}
        if has_us and has_hk:
            half = (init_cash / Decimal("2")).quantize(Decimal("0.01"))
            init_map[Currency.USD] = half
            init_map[Currency.HKD] = (half * Decimal("7.80")).quantize(Decimal("0.01"))
        elif has_hk:
            init_map[Currency.HKD] = init_cash
        else:
            init_map[Currency.USD] = init_cash

        if req.base_currency is not None:
            raw_ccy = req.base_currency.strip().upper()
            try:
                base_ccy = Currency(raw_ccy)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unsupported base_currency: {req.base_currency!r}",
                ) from exc
        else:
            base_ccy = Currency.HKD if (has_hk and not has_us) else Currency.USD

        try:
            fx, fx_source = _load_pit_fx_table(
                lake_dir,
                max_staleness_hours=req.fx_max_staleness_hours,
                strict_pit=req.strict_pit_fx,
            )
        except (MissingFxRateError, StaleFxRateError, PitFxUnverifiedError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"PIT FX validation failed: {exc}") from exc
        run_id = (
            f"RUN-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}-{store.count_experiments() + 1:03d}"
        )
        engine = EventDrivenBacktestEngine(
            cost_model=VersionedCostModel(mode=cost_mode),
            max_position_weight=max_pos_weight,
            lot_sizes=lot_sizes,
        )
        clean_syms = list(bars_by_sym.keys())
        bench = req.benchmark_symbol or clean_syms[0]
        try:
            out = engine.run(
                bars_by_symbol=bars_by_sym,
                strategy=strat,
                initial_cash_by_currency=init_map,
                base_currency=base_ccy,
                fx_table=fx,
                benchmark_symbol=bench if bench in bars_by_sym else None,
                run_id=run_id,
            )
        except (StaleFxRateError, PitFxUnverifiedError, MissingFxRateError) as exc:
            raise HTTPException(
                status_code=422, detail=f"PIT FX runtime guard failed: {exc}"
            ) from exc

        primary_sym = clean_syms[0]
        primary_bars = bars_by_sym[primary_sym]
        closes = tuple(b.close_raw for b in primary_bars)
        ma10 = sma(closes, 10)
        ma30 = sma(closes, 30)
        sr = rolling_support_resistance(primary_bars, 20)

        navs = [float(s.nav_base) for s in out.daily_snapshots]
        peak = navs[0] if navs else 1.0
        dd_series: list[float] = []
        for n in navs:
            peak = max(peak, n)
            dd_series.append(round((n - peak) / peak * 100.0, 4) if peak > 0 else 0.0)

        bench_bars = bars_by_sym.get(bench, ())
        bench_by_date = {b.market_date: b.close_raw for b in bench_bars}
        bench_navs = [
            float(
                (out.metrics.initial_capital * price / bench_bars[0].close_raw).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            )
            if (price := bench_by_date.get(snap.market_date)) is not None
            else None
            for snap in out.daily_snapshots
        ]

        extra_fx_warnings = (
            ["PIT_FX_UNVERIFIED: FX rates lack verifiable available_at_utc release provenance."]
            if fx.pit_verification_level == "PIT_UNVERIFIED"
            and (has_hk or base_ccy != Currency.USD)
            else []
        )
        origin_summary = "+".join(sorted(origins))
        m = out.metrics
        # Task 8: Regime-segmented performance (strictly trailing 20d benchmark return, no look-ahead)
        bench_closes = tuple(
            (b.close_adj if b.close_adj is not None else b.close_raw) for b in primary_bars
        )
        raw_regimes = compute_regime_performance(out.daily_snapshots, bench_closes)
        regime_breakdown: dict[str, dict[str, Any]] = {}
        for reg_name, rstat in raw_regimes.items():
            if m.filled_orders_count == 0:
                regime_breakdown[reg_name] = {
                    "regime": reg_name,
                    "days": rstat.days,
                    "cumulative_return_pct": "—",
                    "annualized_sharpe": "—",
                    "max_drawdown_pct": "—",
                }
            else:
                regime_breakdown[reg_name] = {
                    "regime": reg_name,
                    "days": rstat.days,
                    "cumulative_return_pct": (
                        str(rstat.cumulative_return_pct)
                        if rstat.cumulative_return_pct is not None
                        else "—"
                    ),
                    "annualized_sharpe": (
                        str(rstat.annualized_sharpe)
                        if rstat.annualized_sharpe is not None
                        else "—"
                    ),
                    "max_drawdown_pct": (
                        str(rstat.max_drawdown_pct)
                        if rstat.max_drawdown_pct is not None
                        else "—"
                    ),
                }

        # Task 8: Square-root market impact cost (strictly requires positive volume; missing -> "—", never default)
        tail_bars = primary_bars[-20:]
        has_missing_vol = (not tail_bars) or any(
            b.volume is None or int(b.volume) <= 0 for b in tail_bars
        )
        filled_qtys = [int(o.quantity) for o in out.orders if o.status == "FILLED" and o.quantity > 0]
        if has_missing_vol:
            impact_cost_summary: dict[str, Any] = {
                "available": False,
                "estimated_impact_bps": "—",
                "adv_20d_shares": "—",
                "avg_order_qty": int(sum(filled_qtys) / len(filled_qtys)) if filled_qtys else "—",
                "reason": "成交量数据缺失或存在 0 成交量交易日，无法计算 ADV 市场冲击成本（不填默认值）",
            }
        elif not filled_qtys:
            adv_20d = int(sum(int(b.volume) for b in tail_bars) / len(tail_bars))
            impact_cost_summary = {
                "available": False,
                "estimated_impact_bps": "—",
                "adv_20d_shares": adv_20d,
                "avg_order_qty": "—",
                "reason": "回测期间 0 笔成交，不计算市场冲击成本",
            }
        else:
            adv_20d = int(sum(int(b.volume) for b in tail_bars) / len(tail_bars))
            avg_qty = max(1, int(round(sum(filled_qtys) / len(filled_qtys))))
            ann_vol_pct = float(m.annualized_volatility_pct) if m.annualized_volatility_pct is not None else 0.0
            daily_vol = (
                Decimal(str(round((ann_vol_pct / 100.0) / math.sqrt(252.0), 6)))
                if ann_vol_pct > 0
                else Decimal("0.015")
            )
            est_bps = compute_square_root_market_impact_bps(
                order_qty=avg_qty,
                adv_shares=adv_20d,
                daily_volatility=daily_vol,
            )
            impact_cost_summary = {
                "available": True,
                "estimated_impact_bps": str(est_bps),
                "adv_20d_shares": adv_20d,
                "avg_order_qty": avg_qty,
                "reason": "基于最近 20 日均量 (ADV) 与平方根冲击模型估算",
            }

        result_payload: dict[str, Any] = {
            "run_id": run_id,
            "regime_breakdown": regime_breakdown,
            "impact_cost_summary": impact_cost_summary,
            "status": "COMPLETED",
            "progress_pct": 100,
            "origin_tag": origin_summary,
            "mode": mode_manager.active_mode.value,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "strategy_id": req.strategy_id,
            "strategy_version": out.strategy_version,
            "symbols": clean_syms,
            "start_date": req.start_date,
            "end_date": req.end_date,
            "base_currency": base_ccy.value,
            "fx_source": fx_source,
            "fx_data_version": fx.data_version,
            "fx_pit_verification_level": fx.pit_verification_level,
            "fx_max_staleness_hours": (
                int(fx.max_staleness.total_seconds() // 3600)
                if fx.max_staleness is not None
                else None
            ),
            "dataset_sha256": out.dataset_sha256,
            "code_commit_sha": out.code_commit_sha,
            "data_versions_by_symbol": dict(out.data_versions_by_symbol),
            "price_basis": out.price_basis,
            "commission_total": str(out.commission_total),
            "slippage_total": str(out.slippage_total),
            "request": req.model_dump(),
            "metrics": {
                "initial_capital": str(m.initial_capital),
                "final_nav": str(m.final_nav),
                "cumulative_return_pct": str(m.cumulative_return_pct)
                if m.cumulative_return_pct is not None
                else "—",
                "annualized_return_pct": str(m.annualized_return_pct)
                if m.annualized_return_pct is not None
                else "—",
                "annualized_volatility_pct": str(m.annualized_volatility_pct)
                if m.annualized_volatility_pct is not None
                else "—",
                "sharpe_ratio": str(m.sharpe_ratio) if m.sharpe_ratio is not None else "—",
                "sortino_ratio": str(m.sortino_ratio) if m.sortino_ratio is not None else "—",
                "calmar_ratio": str(m.calmar_ratio) if m.calmar_ratio is not None else "—",
                "max_drawdown_pct": str(m.max_drawdown_pct)
                if m.max_drawdown_pct is not None
                else "—",
                "max_drawdown_duration_days": m.max_drawdown_duration_days,
                "closed_trades_count": m.closed_trades_count,
                "filled_orders_count": m.filled_orders_count,
                "rejected_lot_count": m.rejected_lot_count,
                "win_rate_pct": str(m.win_rate_pct) if m.win_rate_pct is not None else "—",
                "payoff_ratio": str(m.payoff_ratio) if m.payoff_ratio is not None else "—",
                "profit_factor": str(m.profit_factor) if m.profit_factor is not None else "—",
                "turnover_ratio": str(m.turnover_ratio),
                "total_trading_cost": str(m.total_trading_cost),
                "avg_cash_ratio_pct": str(m.avg_cash_ratio_pct),
                "max_position_concentration_pct": str(m.max_position_concentration_pct),
                "benchmark_return_pct": str(m.benchmark_return_pct)
                if m.benchmark_return_pct is not None
                else "—",
                "excess_return_pct": str(m.excess_return_pct)
                if m.excess_return_pct is not None
                else "—",
                "calendar_basis": m.calendar_basis,
                "open_positions_count": m.open_positions_count,
                "open_positions_mtm_pnl": str(m.open_positions_mtm_pnl),
                "warnings": [*list(m.warnings), *extra_fx_warnings],
            },
            "series": {
                "dates": [s.market_date.isoformat() for s in out.daily_snapshots],
                "nav": navs,
                "benchmark_nav": bench_navs,
                "drawdown_pct": dd_series,
                "weights": [
                    {k: float(v) for k, v in s.weights_by_symbol.items()}
                    for s in out.daily_snapshots
                ],
                "primary_bars": [
                    {
                        "date": b.market_date.isoformat(),
                        "open": float(b.open_raw),
                        "high": float(b.high_raw),
                        "low": float(b.low_raw),
                        "close": float(b.close_raw),
                        "volume": b.volume,
                        "ma10": _f(ma10[i]),
                        "ma30": _f(ma30[i]),
                        "sr_high": float(s_pt.high) if (s_pt := sr[i]) is not None else None,
                        "sr_low": float(s_pt.low) if (s_pt := sr[i]) is not None else None,
                    }
                    for i, b in enumerate(primary_bars)
                ],
            },
            "orders": [
                {
                    "order_id": o.order_id,
                    "symbol": o.symbol,
                    "market": o.market.value,
                    "currency": o.currency.value,
                    "side": o.side.value,
                    "signal_date": o.signal_date.isoformat(),
                    "fill_date": o.fill_date.isoformat() if o.fill_date else None,
                    "status": o.status,
                    "quantity": o.quantity,
                    "fill_price": str(o.fill_price) if o.fill_price is not None else None,
                    "all_in_cost": str(o.cost_breakdown.total_all_in_cost)
                    if o.cost_breakdown
                    else "0.00",
                    "realized_pnl": str(o.realized_pnl),
                    "reason": o.reason,
                }
                for o in out.orders
            ],
            "ledger_final": {
                "cash": out.ledger_cash_final,
                "positions": out.ledger_positions_final,
            },
        }
        store.save_experiment(run_id, result_payload)
        return result_payload

    @app.get("/api/backtests/{run_id}/progress")
    def get_backtest_progress(run_id: str) -> dict[str, Any]:
        if store.get_experiment(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"run_id": run_id, "status": "COMPLETED", "progress_pct": 100}

    @app.get("/api/backtests/{run_id}")
    def get_backtest_result(run_id: str) -> dict[str, Any]:
        rec = store.get_experiment(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return _normalize_backtest_record(rec)

    @app.get("/api/backtests/{run_id}/months")
    def get_backtest_months(run_id: str) -> list[dict[str, str | None]]:
        record = get_backtest_result(run_id)
        month_ends: dict[str, Decimal] = {}
        for day, nav in zip(record["series"]["dates"], record["series"]["nav"], strict=True):
            if nav is None:
                continue
            month_ends[str(day)[:7]] = Decimal(str(nav))
        previous = Decimal(record["metrics"]["initial_capital"])
        months: list[dict[str, str | None]] = []
        for month, ending in month_ends.items():
            change = ((ending / previous - 1) * 100).quantize(Decimal("0.01")) if previous else None
            months.append(
                {"month": month, "return_pct": str(change) if change is not None else None}
            )
            previous = ending
        return months

    @app.post("/api/backtests/compare")
    def compare_strategies(req: CompareRequest) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        origin_tag = "SYNTHETIC"
        base_currency = Currency.HKD.value if req.market.upper() == "HK" else Currency.USD.value
        fx_source = "SYNTHETIC_FX"
        for sid in req.strategy_ids:
            cat = get_strategy_catalog_entry(sid)
            if cat is not None and not cat.available_for_single_symbol:
                raise HTTPException(
                    status_code=400,
                    detail=f"策略 {cat.name_zh} ({sid}) 不可用于单标的对比：{cat.unavailable_reason}",
                )
            bt = run_backtest(
                BacktestRequest(
                    symbols=[req.symbol],
                    market=req.market,
                    strategy_id=sid,
                    start_date=req.start_date,
                    end_date=req.end_date,
                    initial_cash=req.initial_cash,
                    cost_mode=req.cost_mode,
                )
            )
            origin_tag = bt["origin_tag"]
            base_currency = bt["base_currency"]
            fx_source = bt["fx_source"]
            rows.append(
                {
                    "run_id": bt["run_id"],
                    "strategy_id": sid,
                    "base_currency": bt["base_currency"],
                    "fx_source": bt["fx_source"],
                    "final_nav": bt["metrics"]["final_nav"],
                    "cumulative_return_pct": bt["metrics"]["cumulative_return_pct"],
                    "max_drawdown_pct": bt["metrics"]["max_drawdown_pct"],
                    "sharpe_ratio": bt["metrics"]["sharpe_ratio"],
                    "total_trading_cost": bt["metrics"]["total_trading_cost"],
                }
            )
        return {
            "symbol": req.symbol,
            "origin_tag": origin_tag,
            "base_currency": base_currency,
            "fx_source": fx_source,
            "comparisons": rows,
        }

    # --- Parameter Optimizer ---
    @app.post("/api/optimize/params")
    def optimize_strategy_params(req: ParamOptimizeRequest) -> dict[str, Any]:
        sym = _validate_symbol(req.symbol)
        mkt = _parse_market(req.market)
        s_date = _parse_iso_date(req.start_date, "start_date")
        e_date = _parse_iso_date(req.end_date, "end_date")
        if s_date >= e_date:
            raise HTTPException(status_code=400, detail="start_date must be before end_date")
        bars, origin = _load_bars_for_symbol(sym, mkt, s_date, e_date)
        if len(bars) < 30:
            raise HTTPException(status_code=400, detail="Need at least 30 bars for optimization")
        split_idx = int(len(bars) * 0.65)
        is_bars = bars[:split_idx]
        oos_bars = bars[split_idx:]
        ccy = Currency.USD if mkt == Market.US else Currency.HKD

        if req.strategy_id not in _PARAM_OPTIMIZE_GRIDS:
            raise HTTPException(
                status_code=400, detail=f"Unsupported optimization strategy_id: {req.strategy_id}"
            )
        grid = _PARAM_OPTIMIZE_GRIDS[req.strategy_id]

        def _eval_slice(slc: tuple[NormalizedBar, ...], p: dict[str, int]) -> Decimal:
            strat = _instantiate_strategy(req.strategy_id, dict(p))
            eng = EventDrivenBacktestEngine(
                cost_model=VersionedCostModel(mode=CostMode.BASE),
                max_position_weight=Decimal("0.90"),
                lot_sizes={sym: _resolve_lot_size(sym, mkt)},
            )
            res = eng.run(
                bars_by_symbol={sym: slc},
                strategy=strat,
                initial_cash_by_currency={ccy: Decimal("100000.00")},
                base_currency=ccy,
                run_id="OPT-TRIAL",
            )
            return res.metrics.cumulative_return_pct

        try:
            summary = run_grid_search(
                param_grid=grid,
                is_evaluator=lambda p: _eval_slice(is_bars, p),
                oos_evaluator=lambda p: _eval_slice(oos_bars, p),
                max_budget=max(1, min(req.max_budget, 24)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "symbol": sym,
            "strategy_id": req.strategy_id,
            "origin_tag": origin,
            "method": summary.method,
            "trials_executed": summary.total_trials,
            "best_params": summary.best_in_sample.params,
            "best_is_score": str(summary.best_in_sample.in_sample_score),
            "best_oos_score": str(summary.oos_return_pct)
            if summary.oos_return_pct is not None
            else "N/A",
            "trials": [
                {
                    "params": t.params,
                    "is_score": str(t.in_sample_score),
                    "oos_score": str(t.out_of_sample_score)
                    if t.out_of_sample_score is not None
                    else "N/A",
                }
                for t in summary.all_trials
            ],
        }

    # --- Portfolio Optimizer (FIX-001 & FIX-007 & FIX-008) ---
    @app.post("/api/portfolio/optimize")
    def run_portfolio_optimize(req: PortfolioOptimizeRequest) -> dict[str, Any]:
        if not req.symbols:
            raise HTTPException(status_code=400, detail="At least one symbol is required")
        wl = {x["symbol"]: x for x in store.list_watchlist()}
        s_date = _parse_iso_date(req.start_date, "start_date")
        e_date = _parse_iso_date(req.end_date, "end_date")
        if s_date >= e_date:
            raise HTTPException(status_code=400, detail="start_date must be before end_date")
        intervals: dict[str, dict[tuple[date, date], float]] = {}
        origins: set[str] = set()
        for raw_sym in req.symbols:
            sym = _validate_symbol(raw_sym)
            mkt = _parse_market(wl.get(sym, {}).get("market", "US"))
            bars, origin = _load_bars_for_symbol(sym, mkt, s_date, e_date)
            origins.add(origin)
            intervals[sym] = {
                (prev.market_date, bar.market_date): float(bar.close_raw / prev.close_raw - 1)
                for prev, bar in zip(bars, bars[1:], strict=False)
                if prev.close_raw > 0
            }
        common = sorted(set.intersection(*(set(r) for r in intervals.values())))
        if len(common) < 2:
            raise HTTPException(status_code=400, detail="标的共同收益区间不足，请调整日期或标的")
        returns_by_sym = {sym: [ret[d] for d in common] for sym, ret in intervals.items()}
        try:
            res = optimize_portfolio(
                returns_by_symbol=returns_by_sym,
                method=req.method,
                max_single_weight=req.max_single_weight,
                allow_cash_remainder=req.allow_cash_remainder,
            )
        except (ValueError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        opt_id = f"PORT-{uuid4().hex}"
        payload: dict[str, Any] = {
            "opt_id": opt_id,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "origin_tag": "+".join(sorted(origins)),
            "symbols": list(returns_by_sym.keys()),
            "method": res.method,
            "aligned_intervals": len(common),
            "weights": {k: str(v) for k, v in res.weights.items()},
            "cash_weight": str(res.cash_weight),
            "expected_annual_vol_pct": str(
                (res.expected_annual_vol * Decimal("100")).quantize(Decimal("0.01"))
            ),
            "equal_weight_vol_pct": str(
                (res.equal_weight_benchmark_vol * Decimal("100")).quantize(Decimal("0.01"))
            ),
            "correlation_matrix": {
                r: {c: float(v) for c, v in row.items()}
                for r, row in res.correlation_matrix.items()
            },
            "warnings": list(res.warnings),
        }
        store.save_portfolio_run(opt_id, payload)
        return payload

    @app.get("/api/portfolio/history")
    def list_portfolio_history() -> list[dict[str, Any]]:
        return store.list_portfolio_runs()

    # --- Persistent Local Simulation Trading & Risk (V2 Double-Entry OMS + Mode Isolation) ---
    @app.get("/api/sim/account")
    def get_sim_account() -> dict[str, Any]:
        oms = _sim()
        cash_usd = oms.ledger.cash.get(Currency.USD, Decimal("0.00"))
        cash_hkd = oms.ledger.cash.get(Currency.HKD, Decimal("0.00"))
        avail_usd = oms.available_cash(Currency.USD)
        avail_hkd = oms.available_cash(Currency.HKD)
        positions = {
            sym: pos.quantity for sym, pos in oms.ledger.positions.items() if pos.quantity != 0
        }
        return {
            "mode": oms.runtime_mode,
            "runtime_mode": mode_manager.active_mode.value,
            "broker_connected": False,
            "cash_usd": str(cash_usd),
            "cash_hkd": str(cash_hkd),
            "available_cash": {"USD": str(avail_usd), "HKD": str(avail_hkd)},
            "frozen_cash": {k.value: str(v) for k, v in oms.frozen_cash.items()},
            "positions": positions,
            "frozen_positions": dict(oms.frozen_positions),
            "frozen": oms.frozen,
            "kill_switch_active": oms.risk_engine.kill_switch_active,
            "kill_switch_reason": oms.risk_engine.kill_switch_reason,
            "recent_orders": [
                {
                    "client_order_id": o.client_order_id,
                    "symbol": o.symbol,
                    "market": o.market.value,
                    "side": o.side.value,
                    "order_type": o.order_type.value,
                    "quantity": o.requested_qty,
                    "filled_qty": o.filled_qty,
                    "remaining_qty": o.remaining_qty,
                    "frozen_amount": str(o.frozen_amount),
                    "price": str(o.limit_or_ref_price),
                    "status": o.state.value,
                    "reason": o.reason,
                    "created_at_utc": o.created_at_utc.isoformat()
                    if isinstance(o.created_at_utc, datetime)
                    else str(o.created_at_utc),
                }
                for o in list(oms.orders.values())[-20:]
            ],
            "event_count": len(oms.event_log),
        }

    def _serialize_sim_order(rec: Any, *, idempotent_replay: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "client_order_id": rec.client_order_id,
            "symbol": rec.symbol,
            "market": rec.market.value,
            "side": rec.side.value,
            "order_type": rec.order_type.value,
            "quantity": rec.requested_qty,
            "filled_qty": rec.filled_qty,
            "remaining_qty": rec.remaining_qty,
            "frozen_amount": str(rec.frozen_amount),
            "price": str(rec.limit_or_ref_price),
            "status": rec.state.value,
            "reason": rec.reason,
            "created_at_utc": rec.created_at_utc.isoformat()
            if isinstance(rec.created_at_utc, datetime)
            else str(rec.created_at_utc),
            "account": get_sim_account(),
        }
        if idempotent_replay:
            payload["idempotent_replay"] = True
        return payload

    @app.get("/api/sim/orders/{client_order_id}")
    def get_sim_order(client_order_id: str) -> dict[str, Any]:
        rec = _sim().get_order(client_order_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"Sim order not found: {client_order_id}")
        return _serialize_sim_order(rec)

    @app.post("/api/sim/orders")
    def submit_sim_order(req: SimOrderRequest) -> dict[str, Any]:
        oms = _sim()
        sym = _validate_symbol(req.symbol)
        mkt = _parse_market(req.market)
        ccy = Currency.USD if mkt == Market.US else Currency.HKD
        side = _parse_side(req.side)
        px = _parse_decimal(req.price, "price")
        try:
            otype = OrderType(req.order_type.strip().upper())
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"Unsupported order_type: {req.order_type!r}"
            ) from exc
        if req.quantity <= 0 or px <= Decimal("0"):
            raise HTTPException(status_code=400, detail="quantity and price must be positive")
        lot_sz = _resolve_lot_size(sym, mkt)
        if mkt == Market.HK and req.quantity % lot_sz != 0:
            raise HTTPException(
                status_code=400,
                detail=f"HK market order quantity must be a multiple of {lot_sz}",
            )
        idempotency_key = req.idempotency_key.strip()
        if not idempotency_key:
            raise HTTPException(status_code=400, detail="idempotency_key must not be empty")

        existing = oms.get_order(idempotency_key)
        if existing is not None:
            if (
                existing.symbol == sym
                and existing.market == mkt
                and existing.side == side
                and existing.requested_qty == req.quantity
                and existing.limit_or_ref_price == px
                and existing.order_type == otype
            ):
                return _serialize_sim_order(existing, idempotent_replay=True)
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Idempotency key {idempotency_key!r} already exists with different "
                    "order parameters"
                ),
            )

        ref_px, quote_ts, q_bid, q_ask, px_source = _resolve_order_reference(sym, px)
        marks, basis = _resolve_mark_prices()
        marks.setdefault(sym, ref_px)
        fx, _ = _load_pit_fx_table(lake_dir)
        try:
            rec = oms.submit_local_order(
                client_order_id=idempotency_key,
                symbol=sym,
                market=mkt,
                currency=ccy,
                side=side,
                quantity=req.quantity,
                price=px,
                reference_price=ref_px,
                quote_ts_utc=quote_ts,
                strategy_id=req.signal_id,
                mark_prices=marks,
                fx_table=fx,
                order_type=otype,
                use_cost_model=req.use_cost_model,
                available_volume=req.available_volume,
                quote_bid=q_bid,
                quote_ask=q_ask,
                price_source=px_source,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if rec.state.value in ("FILLED", "PARTIALLY_FILLED"):
            post_marks, post_basis = _resolve_mark_prices()
            if not post_marks:
                post_marks = marks
            oms.record_nav_snapshot(
                post_marks,
                fx_table=fx,
                price_basis=post_basis if post_basis != "NO_OPEN_POSITIONS" else px_source,
            )
        elif rec.state.value == "RISK_REJECTED":
            store.record_risk_event(
                "SIM_ORDER_REJECTED",
                {"symbol": sym, "side": side.value, "qty": req.quantity, "reason": rec.reason},
            )
        return _serialize_sim_order(rec)

    @app.post("/api/sim/reconcile")
    def reconcile_sim_account() -> dict[str, Any]:
        oms = _sim()
        marks, basis = _resolve_mark_prices()
        prices: dict[str, Decimal] = {}
        stale_syms: list[str] = []
        for sym, pos in oms.ledger.positions.items():
            if pos.quantity <= 0:
                continue
            if sym in marks:
                prices[sym] = marks[sym]
            else:
                prices[sym] = pos.avg_cost if pos.avg_cost > Decimal("0") else Decimal("100.00")
                stale_syms.append(sym)
        try:
            fx, fx_source_rec = _load_pit_fx_table(lake_dir)
            res = oms.reconcile(prices, fx_table=fx)
        except (StaleFxRateError, PitFxUnverifiedError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        de_invariants = oms.verify_double_entry_invariants()
        discrepancies = []
        if not res["reconciled"] or not de_invariants.get("balanced", True):
            discrepancies.append("ACCOUNTING_MISMATCH")
        if oms.frozen:
            discrepancies.append("ACCOUNT_FROZEN")
        eff_basis = f"{basis}+STALE_MARK" if stale_syms and "STALE" not in basis else basis
        return {
            "ok": not discrepancies,
            "discrepancies": discrepancies,
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "fx_source": fx_source_rec,
            "price_basis": eff_basis,
            "stale_symbols": stale_syms,
            "frozen": oms.frozen,
            "double_entry_balanced": de_invariants.get("balanced", True),
            "detail": res,
        }

    @app.post("/api/sim/kill-switch")
    def trigger_sim_kill_switch(req: KillSwitchRequest) -> dict[str, Any]:
        oms = _sim()
        oms.trigger_kill_switch(req.reason)
        store.record_risk_event("KILL_SWITCH_TRIGGERED", {"reason": req.reason})
        return {
            "kill_switch_active": oms.risk_engine.kill_switch_active,
            "reason": oms.risk_engine.kill_switch_reason,
        }

    @app.post("/api/sim/reset-kill-switch")
    def reset_sim_kill_switch(req: KillSwitchRequest) -> dict[str, Any]:
        oms = _sim()
        try:
            oms.reset_kill_switch_manual(req.operator_confirmation)
        except (ValueError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.record_risk_event(
            "KILL_SWITCH_RESET", {"operator_confirmation": req.operator_confirmation}
        )
        return {"kill_switch_active": oms.risk_engine.kill_switch_active}

    @app.get("/api/risk/rules")
    def get_risk_rules() -> dict[str, Any]:
        oms = _sim()
        lim = oms.risk_engine.limits
        return {
            "limits": {
                "max_single_order_notional": f"{lim.max_single_order_notional_pct * 100}% NAV",
                "max_single_position_weight": str(lim.max_single_symbol_weight),
                "max_total_exposure_weight": str(lim.max_total_exposure_weight),
                "max_daily_loss_pct": str(lim.max_daily_loss_pct),
                "max_drawdown_pct": str(lim.max_drawdown_pct),
                "max_price_deviation_pct": str(lim.max_price_deviation_pct),
                "max_quote_age_seconds": lim.max_quote_age_seconds,
            },
            "kill_switch_active": oms.risk_engine.kill_switch_active,
            "kill_switch_reason": oms.risk_engine.kill_switch_reason,
            "account_frozen": oms.frozen,
            "recent_events": store.list_risk_events(25),
        }

    @app.post("/api/risk/evaluate")
    def evaluate_risk_preview(req: RiskEvaluateRequest) -> dict[str, Any]:
        oms = _sim()
        sym = _validate_symbol(req.symbol)
        inferred_mkt = "HK" if sym.upper().endswith(".HK") else "US"
        mkt = _parse_market(req.market if req.market is not None else inferred_mkt)
        side = _parse_side(req.side)
        px = _parse_decimal(req.price, "price")
        if px <= Decimal("0"):
            raise HTTPException(status_code=400, detail="price must be positive")
        lot_sz = _resolve_lot_size(sym, mkt)
        if mkt == Market.HK and req.quantity % lot_sz != 0:
            raise HTTPException(
                status_code=400,
                detail=f"HK market order quantity must be a multiple of {lot_sz}",
            )
        ref_px, quote_ts, _, _, _ = _resolve_order_reference(sym, px)
        marks, _ = _resolve_mark_prices()
        try:
            fx_eval, _ = _load_pit_fx_table(lake_dir)
            decision = oms.evaluate_local_risk(
                sym,
                mkt,
                Currency.USD if mkt == Market.US else Currency.HKD,
                side,
                req.quantity,
                px,
                ref_px,
                quote_ts,
                datetime.now(UTC),
                "manual_sim",
                mark_prices=marks,
                fx_table=fx_eval,
            )
        except (StaleFxRateError, PitFxUnverifiedError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "approved": decision.action == RiskAction.APPROVE,
            "reason_code": decision.action.value,
            "detail": decision.reason,
        }

    # --- Model-Driven AI Research Console (FIX-004 & FIX-005) ---
    @app.post("/api/ai/research")
    def run_ai_research(req: AiResearchRequest) -> dict[str, Any]:
        sym = _validate_symbol(req.symbol)
        mkt = _parse_market(req.market)
        s_date = _parse_iso_date(req.start_date, "start_date")
        e_date = _parse_iso_date(req.end_date, "end_date")
        if s_date >= e_date:
            raise HTTPException(status_code=400, detail="start_date must be before end_date")
        bars, origin = _load_bars_for_symbol(sym, mkt, s_date, e_date)
        if len(bars) < 25:
            raise HTTPException(status_code=400, detail="Need at least 25 bars for AI workflow")
        split_date = bars[int(len(bars) * 0.65)].market_date
        wf_id = f"AIWF-{uuid4().hex}"
        wf = AutonomousResearchWorkflow(MockModelProvider())
        outcome = wf.run_cycle(
            workflow_id=wf_id,
            symbol=sym,
            bars=bars,
            split_date=split_date,
            research_goal=req.research_goal,
        )
        payload: dict[str, Any] = {
            "workflow_id": outcome.workflow_id,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "symbol": sym,
            "origin_tag": origin,
            "research_goal": outcome.research_goal,
            "model_is_mock": outcome.model_is_mock,
            "execution_mode_badge": "MOCK MODE (本地离线模拟模型，未调用外部付费 LLM API)",
            "roles_executed": list(outcome.roles_executed),
            "lifecycle_state": outcome.lifecycle_state.value,
            "verdict": outcome.verdict,
            "selected_strategy_id": outcome.selected_strategy_id,
            "selected_params": outcome.selected_params,
            "data_quality_score": str(outcome.data_quality_score),
            "is_return_pct": str(outcome.is_return_pct),
            "oos_return_pct": str(outcome.oos_return_pct),
            "stress_2x_return_pct": str(outcome.stress_2x_return_pct),
            "summary": outcome.summary,
            "candidates": [
                {
                    "strategy_id": c.strategy_id,
                    "params": c.params,
                    "is_return_pct": str(c.is_return_pct),
                    "oos_return_pct": str(c.oos_return_pct),
                    "stress_2x_return_pct": str(c.stress_2x_return_pct),
                    "max_drawdown_pct": str(c.oos_max_drawdown_pct),
                    "passed_gates": c.passed_risk_gate,
                    "rejection_reason": c.rejection_reason,
                }
                for c in outcome.candidates_evaluated
            ],
        }
        store.save_ai_run(wf_id, payload)
        return payload

    @app.get("/api/ai/research")
    def list_ai_research() -> list[dict[str, Any]]:
        return store.list_ai_runs()

    # --- Local Scheduler (FIX-008) ---
    @app.get("/api/scheduler/jobs")
    def list_scheduler_jobs() -> list[dict[str, Any]]:
        return store.list_jobs()

    @app.post("/api/scheduler/jobs")
    def create_scheduler_job(req: SchedulerJobRequest) -> dict[str, Any]:
        job_id = f"JOB-{uuid4().hex}"
        tt = req.task_type.upper()
        if tt not in ("BACKTEST", "AI_RESEARCH"):
            raise HTTPException(status_code=400, detail="task_type must be BACKTEST or AI_RESEARCH")
        store.save_job(job_id, req.name, tt, "PENDING", req.payload, None)
        job = store.get_job(job_id)
        assert job is not None
        return job

    @app.post("/api/scheduler/jobs/{job_id}/run")
    def run_scheduler_job(job_id: str) -> dict[str, Any]:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] == "CANCELLED":
            raise HTTPException(status_code=400, detail="Cannot run a cancelled job")
        if job["status"] == "PAUSED":
            raise HTTPException(status_code=400, detail="Job is paused; resume before running")
        try:
            if job["task_type"] == "AI_RESEARCH":
                res = run_ai_research(AiResearchRequest(**job["payload"]))
                summary = {"workflow_id": res["workflow_id"], "verdict": res["verdict"]}
            else:
                res = run_backtest(BacktestRequest(**job["payload"]))
                summary = {
                    "run_id": res["run_id"],
                    "origin_tag": res["origin_tag"],
                    "final_nav": res["metrics"]["final_nav"],
                    "cumulative_return_pct": res["metrics"]["cumulative_return_pct"],
                }
            store.save_job(
                job_id, job["name"], job["task_type"], "COMPLETED", job["payload"], summary
            )
        except Exception as exc:
            store.save_job(
                job_id, job["name"], job["task_type"], "FAILED", job["payload"], {"error": str(exc)}
            )
        updated = store.get_job(job_id)
        assert updated is not None
        return updated

    @app.post("/api/scheduler/jobs/{job_id}/pause")
    def pause_scheduler_job(job_id: str) -> dict[str, Any]:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] not in ("PENDING", "QUEUED"):
            raise HTTPException(
                status_code=400, detail=f"Cannot pause job in status {job['status']}"
            )
        store.save_job(
            job_id, job["name"], job["task_type"], "PAUSED", job["payload"], job["result"]
        )
        updated = store.get_job(job_id)
        assert updated is not None
        return updated

    @app.post("/api/scheduler/jobs/{job_id}/resume")
    def resume_scheduler_job(job_id: str) -> dict[str, Any]:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] != "PAUSED":
            raise HTTPException(
                status_code=400, detail=f"Cannot resume job in status {job['status']}"
            )
        store.save_job(
            job_id, job["name"], job["task_type"], "PENDING", job["payload"], job["result"]
        )
        updated = store.get_job(job_id)
        assert updated is not None
        return updated

    @app.post("/api/scheduler/jobs/{job_id}/cancel")
    def cancel_scheduler_job(job_id: str) -> dict[str, Any]:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        store.save_job(
            job_id, job["name"], job["task_type"], "CANCELLED", job["payload"], job["result"]
        )
        updated = store.get_job(job_id)
        assert updated is not None
        return updated

    # --- Experiments & Multi-Format Export ---
    @app.get("/api/experiments")
    def list_experiments() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in store.list_experiments():
            full = store.get_experiment(item["run_id"])
            if full is not None:
                norm = _normalize_backtest_record(full)
                nm = norm.get("metrics") or {}
                out.append(
                    {
                        **item,
                        "strategy_id": norm["strategy_id"],
                        "symbols": norm["symbols"],
                        "start_date": norm["start_date"],
                        "end_date": norm["end_date"],
                        "base_currency": norm["base_currency"],
                        "fx_source": norm["fx_source"],
                        "cumulative_return_pct": nm.get("cumulative_return_pct", "—"),
                        "max_drawdown_pct": nm.get("max_drawdown_pct", "—"),
                        "excess_return_pct": nm.get("excess_return_pct", "—"),
                        "filled_orders_count": nm.get("filled_orders_count", 0),
                        "closed_trades_count": nm.get("closed_trades_count", 0),
                        "rejected_lot_count": nm.get("rejected_lot_count", 0),
                    }
                )
            else:
                syms = item.get("symbols") or []
                out.append(
                    {
                        **item,
                        "strategy_id": item.get("strategy_id") or "unknown",
                        "symbols": list(syms),
                        "start_date": item.get("start_date") or "",
                        "end_date": item.get("end_date") or "",
                        "base_currency": item.get("base_currency")
                        or (
                            Currency.HKD.value
                            if syms and all(str(s).upper().endswith(".HK") for s in syms)
                            else Currency.USD.value
                        ),
                        "fx_source": item.get("fx_source") or "SYNTHETIC_FX",
                    }
                )
        return out

    @app.get("/api/reports/{run_id}", response_class=HTMLResponse)
    def export_report(run_id: str) -> str:
        rec = store.get_experiment(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Run not found")
        m = rec["metrics"]
        return (
            "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'/>"
            f"<title>AQTS Report {run_id}</title></head><body>"
            f"<h1>AQTS 离线回测研究报告 — {run_id}</h1>"
            f"<p><strong>数据来源：{rec['origin_tag']}（本地模拟研究，非真实市场实盘业绩）</strong></p>"
            f"<pre>{json.dumps(m, indent=2, ensure_ascii=False)}</pre></body></html>"
        )

    @app.get("/api/reports/{run_id}/export")
    def export_report_format(run_id: str, fmt: str = Query(default="json")) -> PlainTextResponse:
        rec = store.get_experiment(run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Run not found")
        f_lower = fmt.lower()
        if f_lower == "json":
            return PlainTextResponse(
                json.dumps(rec, indent=2, ensure_ascii=False), media_type="application/json"
            )
        if f_lower == "md":
            m = rec["metrics"]
            lines = [
                f"# AQTS 回测报告 — {run_id}",
                f"- 数据来源：`{rec['origin_tag']}`",
                f"- 策略：`{rec['request']['strategy_id']}` | 标的：`{rec['request']['symbols']}`",
                f"- 最终净值：`{m['final_nav']}` | 累计收益：`{m['cumulative_return_pct']}%`",
                f"- 最大回撤：`{m['max_drawdown_pct']}%` | 夏普比率：`{m['sharpe_ratio']}`",
                f"- 交易成本：`{m['total_trading_cost']}`",
            ]
            return PlainTextResponse("\n".join(lines), media_type="text/markdown")
        if f_lower == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "order_id",
                    "symbol",
                    "side",
                    "signal_date",
                    "fill_date",
                    "qty",
                    "fill_price",
                    "cost",
                    "origin_tag",
                    "status",
                ]
            )
            for o in rec.get("orders", []):
                writer.writerow(
                    [
                        o["order_id"],
                        o["symbol"],
                        o["side"],
                        o["signal_date"],
                        o["fill_date"] or "",
                        o["quantity"],
                        o["fill_price"] or "",
                        o["all_in_cost"],
                        rec["origin_tag"],
                        o["status"],
                    ]
                )
            return PlainTextResponse(buf.getvalue(), media_type="text/csv")
        if f_lower == "html":
            return PlainTextResponse(export_report(run_id), media_type="text/html")
        raise HTTPException(status_code=400, detail="fmt must be one of json, md, csv, html")

    # --- Diagnostics, Backup & Project Tasks ---
    @app.get("/api/diagnostics")
    def get_diagnostics() -> dict[str, Any]:
        oms = _sim()
        health_info = diagnose_system_health(resolved_state)
        lake_errors = lake.verify_integrity()
        norm_files = (
            list((lake_dir / "normalized").rglob("*.parquet"))
            if (lake_dir / "normalized").exists()
            else []
        )
        oms_path = mode_manager.paths_for().oms_db_path
        de_check = oms.verify_double_entry_invariants()
        return {
            "system": health_info,
            "runtime_mode": mode_manager.active_mode.value,
            "sqlite_state_db": resolved_state.joinpath("aqts_state.db").exists(),
            "sqlite_oms_db": oms_path.exists() or resolved_state.joinpath("local_oms.db").exists(),
            "double_entry_balanced": de_check.get("balanced", True),
            "parquet_lake_verified_files": len(norm_files),
            "parquet_lake_corrupted_files": len(lake_errors),
            "sim_kill_switch_active": oms.risk_engine.kill_switch_active,
        }

    @app.post("/api/ops/backup")
    def create_local_backup() -> dict[str, Any]:
        backups_dir = resolved_state / "backups"
        ts = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        archive = backups_dir / f"aqts_state_backup_{ts}_{uuid4().hex}.zip"
        try:
            return backup_application_state(resolved_state, archive)
        except (PermissionError, OSError, RuntimeError) as exc:
            raise HTTPException(status_code=503, detail=f"Backup failed: {exc}") from exc

    @app.get("/api/tasks")
    def get_project_tasks() -> dict[str, Any]:
        return {
            "baseline_version": APP_VERSION,
            "tasks": [
                {"id": "FIX-001", "name": "组合优化硬上限与不可行性修复", "status": "VERIFIED"},
                {
                    "id": "FIX-002",
                    "name": "本地模拟OMS SQLite持久化与重启恢复",
                    "status": "VERIFIED",
                },
                {
                    "id": "FIX-003",
                    "name": "Parquet/DuckDB 真实数据湖导入与回测",
                    "status": "VERIFIED",
                },
                {
                    "id": "FIX-004",
                    "name": "模型驱动 AI 研究工作流与多厂商适配器",
                    "status": "MOCK_ONLY",
                },
                {"id": "FIX-005..008", "name": "全栈 Web 终端与可视化整合", "status": "VERIFIED"},
                {"id": "TASK-002", "name": "独立服务器硬件探测", "status": "BLOCKED"},
                {"id": "TASK-003", "name": "券商模拟账户资格核验", "status": "BLOCKED"},
                {"id": "RCH-04/05", "name": "AAPL 原型复现", "status": "BLOCKED"},
            ],
        }

    app.include_router(create_quotes_router(hub_provider=_quote_hub))
    app.include_router(create_custom_strategies_router(store))
    app.include_router(create_research_v2_router(state_dir=resolved_state, lake_dir=lake_dir))
    app.include_router(create_adapters_router(lake_dir=lake_dir))
    app.include_router(
        create_safety_router(
            safety_gatekeeper,
            supervisor=safety_supervisor,
            alert_config_store=alert_config_store,
        )
    )
    app.include_router(
        create_v4_router(state_dir=resolved_state, lake_dir=lake_dir, gatekeeper=safety_gatekeeper)
    )
    app.include_router(
        create_intel_router(
            store_provider=lambda: intel_store,
            scheduler_provider=lambda: intel_scheduler,
        )
    )
    app.include_router(
        create_agent_platform_router(
            state_dir=resolved_state,
            lake_dir=lake_dir,
            get_sim_account=_sim,
            get_mark_prices=lambda: _resolve_mark_prices()[0],
            get_fx_table=lambda: _load_pit_fx_table(lake_dir)[0],
        )
    )
    app.include_router(
        create_oms_modes_router(
            mode_manager=mode_manager,
            get_sim_account=_sim,
            get_mark_prices=lambda: _resolve_mark_prices()[0],
            get_fx_table=lambda: _load_pit_fx_table(lake_dir)[0],
            get_price_basis=lambda: _resolve_mark_prices()[1],
            record_risk_event=store.record_risk_event,
            include_valuation_route=True,
        )
    )
    app.include_router(
        create_paper_auto_router(
            trader_provider=lambda: paper_autotrader,
            fetch_account=paper_transport.fetch_account_summary,
            record_risk_event=store.record_risk_event,
            write_enabled=legacy_paper_auto_enabled,
        )
    )

    if STATIC_DIR.exists():
        app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

    return app


_LAZY_APP: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _LAZY_APP
    if name == "app":
        if _LAZY_APP is None:
            _LAZY_APP = create_app()
        return _LAZY_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
