"""Automated Longbridge PAPER-ONLY trading engine gated by SinglePaperExecutionGateway."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from aqts_broker.contracts import (
    BrokerAuthorizationError,
    PaperBrokerTransport,
    PaperOrderRequest,
    PaperRunAuthorization,
    SinglePaperExecutionGateway,
)
from aqts_core.runtime_mode import RuntimeMode
from aqts_core.types import Market, Side

_OPTION_RE = re.compile(r"\d{6}[CP]\d+\.(?:US|HK)$", re.IGNORECASE)
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,24}$")
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")

# Default equity holdings from lb_papertrading_****6299 (strictly non-option equities)
DEFAULT_PAPER_HOLDING_EQUITIES: tuple[str, ...] = (
    "TSLA.US",
    "SPCX.US",
    "NVDA.US",
    "GOOG.US",
    "AVGO.US",
    "700.HK",
    "1810.HK",
    "TLT.US",
    "DRAM.US",
)


def _filter_equity_symbols(raw_symbols: list[str]) -> list[str]:
    clean: list[str] = []
    for sym in raw_symbols:
        s = str(sym).strip().upper()
        if not s or not _SYMBOL_RE.match(s):
            continue
        if _OPTION_RE.search(s):
            continue
        if not s.endswith((".US", ".HK")):
            continue
        if s not in clean:
            clean.append(s)
    return clean


@dataclass
class PaperAutoConfig:
    """Persistent configuration for BROKER_PAPER automated execution (Standard Tier defaults)."""

    strategy_id: str = "sma_crossover"
    interval_seconds: int = 300
    allowed_symbols: list[str] = field(default_factory=lambda: list(DEFAULT_PAPER_HOLDING_EQUITIES))
    max_order_notional: Decimal = Decimal("20000")
    max_cumulative_notional: Decimal = Decimal("100000")
    max_quantity: int = 5000
    max_attempts: int = 100
    max_open_orders: int = 10
    max_daily_loss_pct: Decimal = Decimal("0.03")
    max_drawdown_pct: Decimal = Decimal("0.05")
    max_requests_per_minute: int = 10
    order_notional_target: Decimal = Decimal("5000")
    valid_days: int = 30
    # Safety posture: default DISARMED + Kill-Switch PAUSED until operator clicks Start in UI
    armed: bool = False
    kill_switch_active: bool = True
    kill_switch_reason: str = "DEFAULT_PAUSED_AWAITING_OPERATOR_START"
    valid_from_utc: str | None = None
    valid_until_utc: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "interval_seconds": self.interval_seconds,
            "allowed_symbols": list(self.allowed_symbols),
            "max_order_notional": str(self.max_order_notional),
            "max_cumulative_notional": str(self.max_cumulative_notional),
            "max_quantity": self.max_quantity,
            "max_attempts": self.max_attempts,
            "max_open_orders": self.max_open_orders,
            "max_daily_loss_pct": str(self.max_daily_loss_pct),
            "max_drawdown_pct": str(self.max_drawdown_pct),
            "max_requests_per_minute": self.max_requests_per_minute,
            "order_notional_target": str(self.order_notional_target),
            "valid_days": self.valid_days,
            "armed": self.armed,
            "kill_switch_active": self.kill_switch_active,
            "kill_switch_reason": self.kill_switch_reason,
            "valid_from_utc": self.valid_from_utc,
            "valid_until_utc": self.valid_until_utc,
            "allowed_order_types": ["LIMIT"],
            "allow_margin": False,
            "allow_short": False,
            "allow_derivatives": False,
            "allow_extended_hours": False,
            "live_trading_forbidden": True,
        }


class PaperAutoTrader:
    """5-minute regular-hours automated Longbridge PAPER strategy runner."""

    def __init__(
        self,
        *,
        db_path: Path,
        transport: PaperBrokerTransport,
        fetch_quotes: Callable[[list[str]], list[dict[str, Any]]],
        evaluate_signal: Callable[[str, str, Decimal], dict[str, Any]],
        resolve_lot_size: Callable[[str], int],
        fetch_health: Callable[[], dict[str, Any]] | None = None,
        fetch_account: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.transport = transport
        self._fetch_quotes = fetch_quotes
        self._evaluate_signal = evaluate_signal
        self._resolve_lot_size = resolve_lot_size
        self._fetch_health = fetch_health
        self._fetch_account = fetch_account
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._gateway: SinglePaperExecutionGateway | None = None
        self._config = PaperAutoConfig()
        self._init_db()
        self._load_config()
        self._rebuild_gateway()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_auto_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_auto_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at_utc TEXT NOT NULL,
                    completed_at_utc TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    dry_run INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    evaluated_count INTEGER NOT NULL,
                    submitted_count INTEGER NOT NULL,
                    skipped_count INTEGER NOT NULL,
                    rejected_count INTEGER NOT NULL,
                    summary_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_auto_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    intent_id TEXT NOT NULL,
                    broker_order_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    limit_price TEXT NOT NULL,
                    notional TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _load_config(self) -> None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT payload_json FROM paper_auto_config WHERE id = 1").fetchone()
            if row is None:
                self._save_config_locked()
                return
            try:
                raw = json.loads(str(row["payload_json"]))
            except json.JSONDecodeError:
                self._save_config_locked()
                return
            if not isinstance(raw, dict):
                return
            syms = _filter_equity_symbols(
                raw.get("allowed_symbols") or list(DEFAULT_PAPER_HOLDING_EQUITIES)
            )
            self._config = PaperAutoConfig(
                strategy_id=str(raw.get("strategy_id") or "sma_crossover"),
                interval_seconds=max(60, min(3600, int(raw.get("interval_seconds") or 300))),
                allowed_symbols=syms or list(DEFAULT_PAPER_HOLDING_EQUITIES),
                max_order_notional=Decimal(str(raw.get("max_order_notional") or "20000")),
                max_cumulative_notional=Decimal(
                    str(raw.get("max_cumulative_notional") or "100000")
                ),
                max_quantity=max(1, int(raw.get("max_quantity") or 5000)),
                max_attempts=max(1, int(raw.get("max_attempts") or 100)),
                max_open_orders=max(1, int(raw.get("max_open_orders") or 10)),
                max_daily_loss_pct=Decimal(str(raw.get("max_daily_loss_pct") or "0.03")),
                max_drawdown_pct=Decimal(str(raw.get("max_drawdown_pct") or "0.05")),
                max_requests_per_minute=max(1, int(raw.get("max_requests_per_minute") or 10)),
                order_notional_target=Decimal(str(raw.get("order_notional_target") or "5000")),
                valid_days=max(1, min(90, int(raw.get("valid_days") or 30))),
                armed=bool(raw.get("armed", False)),
                kill_switch_active=bool(raw.get("kill_switch_active", True)),
                kill_switch_reason=str(
                    raw.get("kill_switch_reason") or "DEFAULT_PAUSED_AWAITING_OPERATOR_START"
                ),
                valid_from_utc=raw.get("valid_from_utc"),
                valid_until_utc=raw.get("valid_until_utc"),
            )

    def _save_config_locked(self) -> None:
        now_iso = datetime.now(UTC).isoformat()
        payload = json.dumps(self._config.to_dict(), ensure_ascii=False)
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO paper_auto_config (id, payload_json, updated_at_utc)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (payload, now_iso),
            )
            conn.commit()

    def _build_authorization_locked(self) -> PaperRunAuthorization:
        vf = (
            datetime.fromisoformat(self._config.valid_from_utc)
            if self._config.valid_from_utc
            else None
        )
        vu = (
            datetime.fromisoformat(self._config.valid_until_utc)
            if self._config.valid_until_utc
            else None
        )
        return PaperRunAuthorization(
            approved=self._config.armed and not self._config.kill_switch_active,
            allowed_symbols=tuple(self._config.allowed_symbols),
            allowed_order_types=("LIMIT",),
            allowed_sides=("BUY", "SELL"),
            allow_margin=False,
            allow_short=False,
            allow_derivatives=False,
            allow_extended_hours=False,
            valid_from_utc=vf,
            valid_until_utc=vu,
            max_order_notional=self._config.max_order_notional,
            max_cumulative_notional=self._config.max_cumulative_notional,
            max_quantity=self._config.max_quantity,
            max_attempts=self._config.max_attempts,
            max_open_orders=self._config.max_open_orders,
            max_daily_loss_pct=self._config.max_daily_loss_pct,
            max_drawdown_pct=self._config.max_drawdown_pct,
            max_requests_per_minute=self._config.max_requests_per_minute,
        )

    def _rebuild_gateway(self) -> None:
        with self._lock:
            auth = self._build_authorization_locked()
            prev = self._gateway
            gw = SinglePaperExecutionGateway(
                active_mode=RuntimeMode.BROKER_PAPER,
                authorization=auth,
                transport=self.transport,
                max_quote_age_seconds=120,
                kill_switch_active=self._config.kill_switch_active,
                kill_switch_reason=self._config.kill_switch_reason,
            )
            if prev is not None:
                gw.attempts_used = prev.attempts_used
                gw.cumulative_notional = prev.cumulative_notional
                gw.open_order_ids = set(prev.open_order_ids)
                gw.experiment_order_ids = set(prev.experiment_order_ids)
                gw.unknown_frozen = prev.unknown_frozen
            self._gateway = gw

    def start_background_loop(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(
                target=self._loop_worker,
                name="aqts-paper-autotrader",
                daemon=True,
            )
            self._thread = t
            t.start()

    def stop_background_loop(self) -> None:
        self._stop_event.set()
        with self._lock:
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def _loop_worker(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                interval = self._config.interval_seconds
                should_run = self._config.armed and not self._config.kill_switch_active
            if self._stop_event.wait(timeout=float(interval)):
                break
            if should_run:
                try:
                    self.run_cycle(dry_run=False)
                except Exception:  # noqa: S110
                    pass

    def update_config(
        self,
        *,
        strategy_id: str | None = None,
        interval_seconds: int | None = None,
        allowed_symbols: list[str] | None = None,
        max_order_notional: Decimal | None = None,
        max_cumulative_notional: Decimal | None = None,
        max_quantity: int | None = None,
        max_open_orders: int | None = None,
        max_daily_loss_pct: Decimal | None = None,
        max_drawdown_pct: Decimal | None = None,
        order_notional_target: Decimal | None = None,
        valid_days: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if strategy_id is not None and strategy_id.strip():
                self._config.strategy_id = strategy_id.strip()
            if interval_seconds is not None:
                if interval_seconds < 60 or interval_seconds > 3600:
                    raise ValueError("interval_seconds must be between 60 and 3600")
                self._config.interval_seconds = interval_seconds
            if allowed_symbols is not None:
                filtered = _filter_equity_symbols(allowed_symbols)
                if not filtered:
                    raise ValueError(
                        "allowed_symbols must include at least one valid .US/.HK equity "
                        "(options excluded)."
                    )
                self._config.allowed_symbols = filtered
            if max_order_notional is not None:
                if max_order_notional <= Decimal("0"):
                    raise ValueError("max_order_notional must be > 0")
                self._config.max_order_notional = max_order_notional
            if max_cumulative_notional is not None:
                if max_cumulative_notional <= Decimal("0"):
                    raise ValueError("max_cumulative_notional must be > 0")
                self._config.max_cumulative_notional = max_cumulative_notional
            if max_quantity is not None:
                if max_quantity <= 0:
                    raise ValueError("max_quantity must be > 0")
                self._config.max_quantity = max_quantity
            if max_open_orders is not None:
                if max_open_orders <= 0:
                    raise ValueError("max_open_orders must be > 0")
                self._config.max_open_orders = max_open_orders
            if max_daily_loss_pct is not None:
                if max_daily_loss_pct <= Decimal("0") or max_daily_loss_pct > Decimal("0.20"):
                    raise ValueError("max_daily_loss_pct must be within (0, 0.20]")
                self._config.max_daily_loss_pct = max_daily_loss_pct
            if max_drawdown_pct is not None:
                if max_drawdown_pct <= Decimal("0") or max_drawdown_pct > Decimal("0.30"):
                    raise ValueError("max_drawdown_pct must be within (0, 0.30]")
                self._config.max_drawdown_pct = max_drawdown_pct
            if order_notional_target is not None:
                if order_notional_target <= Decimal("0"):
                    raise ValueError("order_notional_target must be > 0")
                self._config.order_notional_target = order_notional_target
            if valid_days is not None:
                if valid_days < 1 or valid_days > 90:
                    raise ValueError("valid_days must be between 1 and 90")
                self._config.valid_days = valid_days
            self._save_config_locked()
            self._rebuild_gateway()
            return self._config.to_dict()

    def sync_holdings_symbols(self) -> dict[str, Any]:
        if self._fetch_account is None:
            raise ValueError("Paper account fetcher is not configured.")
        acct = self._fetch_account()
        raw_syms = [str(s) for s in (acct.get("equity_symbols") or [])]
        filtered = _filter_equity_symbols(raw_syms)
        if not filtered:
            raise ValueError("No non-option .US/.HK equity holdings returned by paper sidecar.")
        with self._lock:
            self._config.allowed_symbols = filtered
            self._save_config_locked()
            self._rebuild_gateway()
        return {
            "synced_symbols": filtered,
            "excluded_option_symbols": list(acct.get("excluded_option_symbols") or []),
            "count": len(filtered),
        }

    def arm(self, *, confirm_paper_only: bool, now_utc: datetime | None = None) -> dict[str, Any]:
        if not confirm_paper_only:
            raise BrokerAuthorizationError(
                "Must explicitly pass confirm_paper_only=true to arm Longbridge Paper auto-trading."
            )
        # Verify server-side paper sandbox proof before arming
        proof = self.transport.query_account_proof()
        proof.validate()
        ts = now_utc or datetime.now(UTC)
        with self._lock:
            self._config.armed = True
            self._config.kill_switch_active = False
            self._config.kill_switch_reason = ""
            self._config.valid_from_utc = (ts - timedelta(minutes=1)).isoformat()
            self._config.valid_until_utc = (
                ts + timedelta(days=self._config.valid_days)
            ).isoformat()
            self._save_config_locked()
            self._rebuild_gateway()
            if self._gateway is not None:
                self._gateway.unknown_frozen = False
        return self.get_status()

    def disarm(self, reason: str = "OPERATOR_PAUSED") -> dict[str, Any]:
        with self._lock:
            self._config.armed = False
            self._config.kill_switch_reason = reason
            self._save_config_locked()
            self._rebuild_gateway()
        return self.get_status()

    def trigger_kill_switch(
        self,
        *,
        reason: str = "OPERATOR_KILL_SWITCH",
        cancel_open_orders: bool = True,
    ) -> dict[str, Any]:
        cancelled: list[str] = []
        cancel_errors: list[str] = []
        with self._lock:
            self._config.armed = False
            self._config.kill_switch_active = True
            self._config.kill_switch_reason = reason
            self._save_config_locked()
            if self._gateway is not None:
                self._gateway.trigger_kill_switch(reason, datetime.now(UTC))
                open_ids = list(self._gateway.open_order_ids)
            else:
                open_ids = []
            self._rebuild_gateway()

        if cancel_open_orders and open_ids:
            for oid in open_ids:
                try:
                    self.transport.cancel_order(oid)
                    cancelled.append(oid)
                    with self._lock:
                        if self._gateway is not None:
                            self._gateway.mark_order_closed(oid)
                except Exception as exc:
                    cancel_errors.append(f"{oid}: {exc}")

        return {
            "kill_switch_active": True,
            "armed": False,
            "reason": reason,
            "cancelled_orders": cancelled,
            "cancel_errors": cancel_errors,
            "status": self.get_status(),
        }

    def cancel_paper_order(self, broker_order_id: str) -> dict[str, Any]:
        res = self.transport.cancel_order(broker_order_id)
        with self._lock:
            if self._gateway is not None:
                self._gateway.mark_order_closed(broker_order_id)
        return {
            "broker_order_id": res.broker_order_id,
            "client_order_id": res.client_order_id,
            "symbol": res.symbol,
            "status": res.status,
            "is_paper": res.is_paper,
            "message": res.message,
        }

    def run_cycle(
        self,
        *,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        ts_start = now_utc or datetime.now(UTC)
        run_id = f"PAUTO-{uuid4().hex[:12]}"

        with self._lock:
            cfg = self._config
            symbols = list(cfg.allowed_symbols)
            strategy_id = cfg.strategy_id
            armed = cfg.armed
            kill_active = cfg.kill_switch_active
            gw = self._gateway

        if not dry_run and (not armed or kill_active):
            return self._record_run(
                run_id=run_id,
                started_at=ts_start,
                strategy_id=strategy_id,
                dry_run=dry_run,
                status="BLOCKED_PAUSED_OR_KILL_SWITCH",
                decisions=[],
            )

        quotes_list = self._fetch_quotes(symbols)
        quote_by_sym = {str(q.get("symbol") or "").upper(): q for q in quotes_list}

        holdings_qty: dict[str, int] = {}
        if self._fetch_account is not None:
            try:
                acct = self._fetch_account()
                for h in acct.get("holdings") or []:
                    if not h.get("is_option"):
                        holdings_qty[str(h.get("symbol") or "").upper()] = int(
                            h.get("available_quantity") or 0
                        )
            except Exception:  # noqa: S110
                pass

        decisions: list[dict[str, Any]] = []
        bucket = ts_start.strftime("%Y%m%d%H%M")

        for sym in symbols:
            q = quote_by_sym.get(sym)
            if q is None or not q.get("last_price"):
                decisions.append(
                    {"symbol": sym, "action": "SKIPPED_NO_QUOTE", "reason": "No live quote"}
                )
                continue

            session_state = str(q.get("market_session_state") or "CLOSED").upper()
            if session_state != "OPEN":
                decisions.append(
                    {
                        "symbol": sym,
                        "action": "SKIPPED_OUTSIDE_RTH",
                        "market_session_state": session_state,
                        "last_price": str(q.get("last_price")),
                        "reason": f"Market session is {session_state} (RTH only)",
                    }
                )
                continue

            last_px = Decimal(str(q["last_price"]))
            if last_px <= Decimal("0"):
                decisions.append(
                    {"symbol": sym, "action": "SKIPPED_INVALID_PRICE", "reason": "Price <= 0"}
                )
                continue

            sig_info = self._evaluate_signal(sym, strategy_id, last_px)
            signal_side = str(sig_info.get("signal") or "HOLD").upper()
            if signal_side not in ("BUY", "SELL"):
                decisions.append(
                    {
                        "symbol": sym,
                        "action": "HOLD",
                        "last_price": str(last_px),
                        "reason": str(sig_info.get("reason") or "Signal is HOLD"),
                    }
                )
                continue

            if sym.endswith(".HK"):
                try:
                    lot_size = max(1, self._resolve_lot_size(sym))
                except ValueError as exc:
                    decisions.append(
                        {
                            "symbol": sym,
                            "action": "SKIPPED_UNKNOWN_BOARD_LOT",
                            "reason": str(exc),
                        }
                    )
                    continue
            else:
                lot_size = 1
            target_notional = min(cfg.order_notional_target, cfg.max_order_notional)
            raw_qty = int((target_notional / last_px).to_integral_value(rounding=ROUND_DOWN))
            qty = (raw_qty // lot_size) * lot_size
            qty = min(qty, (cfg.max_quantity // lot_size) * lot_size)

            if signal_side == "SELL":
                avail = holdings_qty.get(sym, 0)
                max_sell = (avail // lot_size) * lot_size
                qty = min(qty, max_sell)
                if qty <= 0:
                    decisions.append(
                        {
                            "symbol": sym,
                            "action": "SKIPPED_NO_POSITION_NO_SHORT",
                            "reason": (
                                f"SELL signal but available qty={avail} < lot={lot_size} "
                                "(shorting forbidden)"
                            ),
                        }
                    )
                    continue
            elif qty <= 0:
                decisions.append(
                    {
                        "symbol": sym,
                        "action": "SKIPPED_QTY_ZERO",
                        "reason": (
                            f"Notional target {target_notional} too small for price "
                            f"{last_px} x lot {lot_size}"
                        ),
                    }
                )
                continue

            # Limit price: slight marketable cushion (+0.2% BUY / -0.2% SELL) rounded to 2dp
            cushion = Decimal("1.002") if signal_side == "BUY" else Decimal("0.998")
            limit_px = (last_px * cushion).quantize(_Q2, rounding=ROUND_HALF_UP)
            notional = (Decimal(qty) * limit_px).quantize(_Q2, rounding=ROUND_HALF_UP)
            intent_id = f"{bucket}-{sym.replace('.', '')}-{signal_side[0]}"

            if dry_run:
                decisions.append(
                    {
                        "symbol": sym,
                        "action": "DRY_RUN_SIGNAL",
                        "side": signal_side,
                        "quantity": qty,
                        "limit_price": str(limit_px),
                        "notional": str(notional),
                        "intent_id": intent_id,
                        "reason": str(sig_info.get("reason") or ""),
                    }
                )
                continue

            if gw is None:
                decisions.append(
                    {"symbol": sym, "action": "REJECTED", "reason": "Gateway not initialized"}
                )
                continue

            q_ts_raw = str(q.get("received_at_utc") or "")
            q_ts = datetime.fromisoformat(q_ts_raw) if q_ts_raw else ts_start
            if q_ts.tzinfo is None:
                q_ts = q_ts.replace(tzinfo=UTC)

            req = PaperOrderRequest(
                intent_id=intent_id,
                symbol=sym,
                market=Market.HK if sym.endswith(".HK") else Market.US,
                side=Side.BUY if signal_side == "BUY" else Side.SELL,
                order_type="LIMIT",
                quantity=qty,
                limit_price=limit_px,
                quote_timestamp_utc=q_ts,
                data_version=f"paper_auto:{strategy_id}",
                origin_mode=RuntimeMode.BROKER_PAPER,
                is_regular_hours=True,
                is_margin=False,
                is_short=False,
                is_derivative=False,
            )

            try:
                order_status = gw.submit_order(req, now_utc=datetime.now(UTC))
                self._record_order(
                    run_id=run_id,
                    intent_id=intent_id,
                    broker_order_id=order_status.broker_order_id,
                    symbol=sym,
                    side=signal_side,
                    quantity=qty,
                    limit_price=str(limit_px),
                    notional=str(notional),
                    status=order_status.status,
                    message=order_status.message,
                )
                decisions.append(
                    {
                        "symbol": sym,
                        "action": "SUBMITTED",
                        "side": signal_side,
                        "quantity": qty,
                        "limit_price": str(limit_px),
                        "notional": str(notional),
                        "intent_id": intent_id,
                        "broker_order_id": order_status.broker_order_id,
                        "status": order_status.status,
                    }
                )
            except Exception as exc:
                self._record_order(
                    run_id=run_id,
                    intent_id=intent_id,
                    broker_order_id="",
                    symbol=sym,
                    side=signal_side,
                    quantity=qty,
                    limit_price=str(limit_px),
                    notional=str(notional),
                    status="REJECTED",
                    message=str(exc),
                )
                decisions.append(
                    {
                        "symbol": sym,
                        "action": "REJECTED",
                        "side": signal_side,
                        "quantity": qty,
                        "limit_price": str(limit_px),
                        "reason": str(exc),
                    }
                )

        return self._record_run(
            run_id=run_id,
            started_at=ts_start,
            strategy_id=strategy_id,
            dry_run=dry_run,
            status="DRY_RUN_OK" if dry_run else "COMPLETED",
            decisions=decisions,
        )

    def _record_order(
        self,
        *,
        run_id: str,
        intent_id: str,
        broker_order_id: str,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: str,
        notional: str,
        status: str,
        message: str,
    ) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO paper_auto_orders
                (run_id, intent_id, broker_order_id, symbol, side, quantity, limit_price,
                 notional, status, message, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    intent_id,
                    broker_order_id,
                    symbol,
                    side,
                    quantity,
                    limit_price,
                    notional,
                    status,
                    message,
                    datetime.now(UTC).isoformat(),
                ),
            )
            conn.commit()

    def _record_run(
        self,
        *,
        run_id: str,
        started_at: datetime,
        strategy_id: str,
        dry_run: bool,
        status: str,
        decisions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        completed_at = datetime.now(UTC)
        submitted = sum(1 for d in decisions if d.get("action") == "SUBMITTED")
        rejected = sum(1 for d in decisions if d.get("action") == "REJECTED")
        skipped = len(decisions) - submitted - rejected
        summary = {
            "run_id": run_id,
            "started_at_utc": started_at.isoformat(),
            "completed_at_utc": completed_at.isoformat(),
            "strategy_id": strategy_id,
            "dry_run": dry_run,
            "status": status,
            "evaluated_count": len(decisions),
            "submitted_count": submitted,
            "skipped_count": skipped,
            "rejected_count": rejected,
            "decisions": decisions,
        }
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO paper_auto_runs
                (run_id, started_at_utc, completed_at_utc, strategy_id, dry_run, status,
                 evaluated_count, submitted_count, skipped_count, rejected_count, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    started_at.isoformat(),
                    completed_at.isoformat(),
                    strategy_id,
                    int(dry_run),
                    status,
                    len(decisions),
                    submitted,
                    skipped,
                    rejected,
                    json.dumps(decisions, ensure_ascii=False),
                ),
            )
            conn.commit()
        return summary

    def get_status(self) -> dict[str, Any]:
        sidecar_health = (
            self._fetch_health()
            if self._fetch_health is not None
            else {"connection_state": "CUSTOM_TRANSPORT", "paper_sandbox_verified": True}
        )
        with self._lock:
            cfg_dict = self._config.to_dict()
            gw = self._gateway
            gw_stats = {
                "attempts_used": gw.attempts_used if gw else 0,
                "cumulative_notional": str(gw.cumulative_notional) if gw else "0",
                "open_order_count": len(gw.open_order_ids) if gw else 0,
                "open_order_ids": sorted(gw.open_order_ids) if gw else [],
                "unknown_frozen": gw.unknown_frozen if gw else False,
                "kill_switch_active": gw.kill_switch_active if gw else True,
            }
            loop_alive = self._thread is not None and self._thread.is_alive()

        with closing(self._connect()) as conn:
            run_rows = conn.execute(
                "SELECT run_id, started_at_utc, completed_at_utc, strategy_id, dry_run, status, "
                "evaluated_count, submitted_count, skipped_count, rejected_count, summary_json "
                "FROM paper_auto_runs ORDER BY started_at_utc DESC LIMIT 15"
            ).fetchall()
            order_rows = conn.execute(
                "SELECT id, run_id, intent_id, broker_order_id, symbol, side, quantity, "
                "limit_price, notional, status, message, created_at_utc "
                "FROM paper_auto_orders ORDER BY id DESC LIMIT 30"
            ).fetchall()

        recent_runs = [
            {
                "run_id": str(r["run_id"]),
                "started_at_utc": str(r["started_at_utc"]),
                "completed_at_utc": str(r["completed_at_utc"]),
                "strategy_id": str(r["strategy_id"]),
                "dry_run": bool(r["dry_run"]),
                "status": str(r["status"]),
                "evaluated_count": int(r["evaluated_count"]),
                "submitted_count": int(r["submitted_count"]),
                "skipped_count": int(r["skipped_count"]),
                "rejected_count": int(r["rejected_count"]),
                "decisions": json.loads(str(r["summary_json"])),
            }
            for r in run_rows
        ]
        recent_orders = [
            {
                "id": int(o["id"]),
                "run_id": str(o["run_id"]),
                "intent_id": str(o["intent_id"]),
                "broker_order_id": str(o["broker_order_id"]),
                "symbol": str(o["symbol"]),
                "side": str(o["side"]),
                "quantity": int(o["quantity"]),
                "limit_price": str(o["limit_price"]),
                "notional": str(o["notional"]),
                "status": str(o["status"]),
                "message": str(o["message"]),
                "created_at_utc": str(o["created_at_utc"]),
            }
            for o in order_rows
        ]
        return {
            "mode": RuntimeMode.BROKER_PAPER.value,
            "live_trading_forbidden": True,
            "scheduler_running": loop_alive,
            "config": cfg_dict,
            "sidecar_health": sidecar_health,
            "gateway_stats": gw_stats,
            "recent_runs": recent_runs,
            "recent_orders": recent_orders,
        }
