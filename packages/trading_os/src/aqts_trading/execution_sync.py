"""Broker Execution Sync Service (fills -> independent local_oms.db).

Verified Longbridge SDK `Execution` fields (from openapi.pyi:5912-5950):
  - trade_id: str (unique Execution ID -> PRIMARY KEY for strict idempotency)
  - order_id: str
  - symbol: str
  - trade_done_at: datetime (UTC ISO string)
  - quantity: Decimal (integer shares)
  - price: Decimal
  - side: OrderSide (BUY / SELL; fallback to order lookup if Unknown)

Note: `Execution` in Longbridge SDK does NOT return fee/commission or currency.
Currency is derived deterministically from symbol (.HK -> HKD, .US -> USD);
fee defaults to 0.00 (small platform fees absorbed by Reconciler cash tolerance).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from aqts_core.types import Currency, Market, Side
from aqts_risk.safety_foundation import SafetyGatekeeper

_Q2 = Decimal("0.01")

# Explicit supported symbol-suffix -> Currency mapping. Unknown suffixes MUST be rejected (fail-closed).
SUPPORTED_SYMBOL_SUFFIX_CURRENCY: dict[str, Currency] = {
    ".US": Currency.USD,
    ".HK": Currency.HKD,
}
SUPPORTED_SYMBOL_SUFFIX_MARKET: dict[str, Market] = {
    ".US": Market.US,
    ".HK": Market.HK,
}


@dataclass(frozen=True)
class BrokerExecutionRecord:
    trade_id: str
    order_id: str
    symbol: str
    side: str  # BUY | SELL (UNKNOWN or any other value MUST be rejected, never guessed)
    quantity: int
    price: Decimal
    trade_done_at_utc: str
    currency: str | None = None
    fee: Decimal = Decimal("0.00")
    fee_source: str = "UNSPECIFIED"

    def resolved_currency(self) -> Currency:
        if self.currency and self.currency.strip():
            try:
                return Currency(self.currency.strip().upper())
            except ValueError as exc:
                raise ValueError(
                    f"UNSUPPORTED_CURRENCY:{self.currency!r} for symbol={self.symbol!r}"
                ) from exc
        sym = self.symbol.strip().upper()
        for suffix, ccy in SUPPORTED_SYMBOL_SUFFIX_CURRENCY.items():
            if sym.endswith(suffix):
                return ccy
        raise ValueError(
            f"UNSUPPORTED_CURRENCY_SUFFIX: cannot infer currency for symbol={self.symbol!r}; "
            f"supported suffixes={sorted(SUPPORTED_SYMBOL_SUFFIX_CURRENCY.keys())}"
        )

    def resolved_market(self) -> Market:
        sym = self.symbol.strip().upper()
        for suffix, mkt in SUPPORTED_SYMBOL_SUFFIX_MARKET.items():
            if sym.endswith(suffix):
                return mkt
        raise ValueError(
            f"UNSUPPORTED_MARKET_SUFFIX: cannot infer market for symbol={self.symbol!r}; "
            f"supported suffixes={sorted(SUPPORTED_SYMBOL_SUFFIX_MARKET.keys())}"
        )


@dataclass(frozen=True)
class ExecutionSyncReport:
    ok: bool
    applied_count: int
    skipped_duplicates: int
    pending_out_of_order: int
    reconcile_paused: bool
    escalated: bool
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "applied_count": self.applied_count,
            "skipped_duplicates": self.skipped_duplicates,
            "pending_out_of_order": self.pending_out_of_order,
            "reconcile_paused": self.reconcile_paused,
            "escalated": self.escalated,
            "error": self.error,
        }


class ExecutionSyncService:
    """Idempotent, out-of-order-safe broker execution sync into local_oms.db."""

    def __init__(
        self,
        *,
        db_path: Path,
        gatekeeper: SafetyGatekeeper,
        fetch_executions: Callable[[], list[BrokerExecutionRecord]],
        apply_fill_to_local_ledger: Callable[[BrokerExecutionRecord], None],
        get_local_position_qty: Callable[[str], int],
        max_write_retries: int = 3,
        retry_backoff_sec: float = 0.05,
        freeze_escalation_seconds: int | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._gatekeeper = gatekeeper
        self._fetch_executions = fetch_executions
        self._apply_fill_to_local_ledger = apply_fill_to_local_ledger
        self._get_local_position_qty = get_local_position_qty
        self._max_write_retries = max(1, int(max_write_retries))
        self._retry_backoff_sec = max(0.0, float(retry_backoff_sec))
        self._freeze_escalation_seconds = freeze_escalation_seconds
        self._lock = threading.RLock()
        self._first_failure_epoch: float | None = None
        self._consecutive_failures = 0
        self._reconcile_paused = False
        self._escalated = False
        self._last_error: str | None = None
        self._last_sync_at_utc: str | None = None
        self._init_tables()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_tables(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS broker_synced_executions (
                    trade_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    price TEXT NOT NULL,
                    fee TEXT NOT NULL DEFAULT '0.00',
                    currency TEXT NOT NULL,
                    trade_done_at_utc TEXT NOT NULL,
                    synced_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_broker_executions (
                    trade_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    price TEXT NOT NULL,
                    fee TEXT NOT NULL DEFAULT '0.00',
                    currency TEXT NOT NULL,
                    trade_done_at_utc TEXT NOT NULL,
                    buffered_at_utc TEXT NOT NULL
                );
                """
            )
            for tbl in ("broker_synced_executions", "pending_broker_executions"):
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "fee" not in cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN fee TEXT NOT NULL DEFAULT '0.00'")
            conn.commit()

    def _escalation_threshold_sec(self) -> int:
        if self._freeze_escalation_seconds is not None:
            return max(1, int(self._freeze_escalation_seconds))
        return max(1, int(getattr(self._gatekeeper.policy, "execution_sync_freeze_escalation_seconds", 600)))

    def get_status(self, *, now_epoch: float | None = None) -> dict[str, Any]:
        with self._lock:
            cur_ep = now_epoch if now_epoch is not None else time.time()
            fail_dur = (
                round(max(0.0, cur_ep - self._first_failure_epoch), 2)
                if self._first_failure_epoch is not None
                else 0.0
            )
            with closing(self._connect()) as conn:
                synced_cnt = int(
                    conn.execute("SELECT COUNT(*) AS c FROM broker_synced_executions").fetchone()["c"]
                )
                pending_cnt = int(
                    conn.execute("SELECT COUNT(*) AS c FROM pending_broker_executions").fetchone()["c"]
                )
            return {
                "reconcile_paused_due_to_sync_failure": self._reconcile_paused,
                "consecutive_failures": self._consecutive_failures,
                "failure_duration_sec": fail_dur,
                "escalation_threshold_sec": self._escalation_threshold_sec(),
                "escalated": self._escalated,
                "last_error": self._last_error,
                "last_sync_at_utc": self._last_sync_at_utc,
                "total_synced_executions": synced_cnt,
                "pending_out_of_order_count": pending_cnt,
            }

    def _record_failure(self, err_msg: str, cur_ep: float) -> ExecutionSyncReport:
        self._consecutive_failures += 1
        self._reconcile_paused = True
        self._last_error = err_msg
        if self._first_failure_epoch is None:
            self._first_failure_epoch = cur_ep
            audit_id = self._gatekeeper.store.append_event(
                event_type="EXECUTION_SYNC_FAILED",
                actor="execution_sync",
                severity="ALERT",
                payload={
                    "error": err_msg,
                    "reconcile_paused": True,
                    "consecutive_failures": self._consecutive_failures,
                    "stop_loss_impact": "STOP_LOSS_MAY_BE_REJECTED_MANUAL_ACTION_REQUIRED",
                    "notice_zh": "成交回写失败，对账已暂停；期间止损提案因依赖本地账本持仓可能被拒，需人工处理",
                },
            )
            self._gatekeeper._emit_alert(
                event_type="EXECUTION_SYNC_FAILED",
                summary=(
                    "成交回写失败，对账已暂停；期间止损提案因依赖本地账本持仓可能被拒，需人工处理 "
                    "(Broker execution sync failed; reconciliation paused; stop-loss proposals may be rejected)."
                ),
                metadata={
                    "audit_id": audit_id,
                    "reconcile_paused": True,
                    "stop_loss_impact": "STOP_LOSS_MAY_BE_REJECTED_MANUAL_ACTION_REQUIRED",
                },
            )

        elapsed = cur_ep - self._first_failure_epoch
        threshold = self._escalation_threshold_sec()
        if elapsed >= threshold and not self._escalated:
            self._escalated = True
            esc_audit_id = self._gatekeeper.store.append_event(
                event_type="EXECUTION_SYNC_TIMEOUT_ESCALATED",
                actor="execution_sync",
                severity="ALERT",
                payload={
                    "elapsed_sec": round(elapsed, 2),
                    "threshold_sec": threshold,
                    "consecutive_failures": self._consecutive_failures,
                    "reconcile_paused_due_to_sync_failure": True,
                    "stop_loss_impact": "STOP_LOSS_MAY_BE_REJECTED_MANUAL_ACTION_REQUIRED",
                    "notice_zh": "成交回写持续失败已超时升级，对账已暂停；期间止损提案因依赖本地账本持仓可能被拒，需人工处理",
                    "error": err_msg,
                },
            )
            self._gatekeeper._emit_alert(
                event_type="EXECUTION_SYNC_TIMEOUT_ESCALATED",
                summary=(
                    f"CRITICAL: 成交回写持续失败 {int(elapsed)}s (>= {threshold}s)，对账已暂停；"
                    "期间止损提案因依赖本地账本持仓可能被拒，需人工处理 "
                    "(Execution sync timeout escalated; manual intervention required)."
                ),
                metadata={
                    "audit_id": esc_audit_id,
                    "elapsed_sec": int(elapsed),
                    "reconcile_paused": True,
                    "stop_loss_impact": "STOP_LOSS_MAY_BE_REJECTED_MANUAL_ACTION_REQUIRED",
                },
            )
        return ExecutionSyncReport(
            ok=False,
            applied_count=0,
            skipped_duplicates=0,
            pending_out_of_order=self._count_pending(),
            reconcile_paused=True,
            escalated=self._escalated,
            error=err_msg,
        )

    def _count_pending(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) AS c FROM pending_broker_executions").fetchone()["c"])

    def _apply_single_with_retry(self, rec: BrokerExecutionRecord, now_iso: str) -> None:
        last_exc: Exception | None = None
        for attempt in range(1, self._max_write_retries + 1):
            try:
                self._apply_fill_to_local_ledger(rec)
                with closing(self._connect()) as conn:
                    conn.execute(
                        """
                        INSERT INTO broker_synced_executions
                        (trade_id, order_id, symbol, side, quantity, price, fee, currency, trade_done_at_utc, synced_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rec.trade_id,
                            rec.order_id,
                            rec.symbol.strip().upper(),
                            rec.side.strip().upper(),
                            int(rec.quantity),
                            str(rec.price.quantize(_Q2, rounding=ROUND_HALF_UP)),
                            str(rec.fee.quantize(_Q2, rounding=ROUND_HALF_UP)),
                            rec.resolved_currency().value,
                            rec.trade_done_at_utc,
                            now_iso,
                        ),
                    )
                    conn.execute("DELETE FROM pending_broker_executions WHERE trade_id = ?", (rec.trade_id,))
                    conn.commit()
                return
            except Exception as exc:
                last_exc = exc
                if attempt < self._max_write_retries and self._retry_backoff_sec > 0:
                    time.sleep(self._retry_backoff_sec * attempt)
        assert last_exc is not None
        raise last_exc

    def sync_once(self, *, now_epoch: float | None = None) -> ExecutionSyncReport:
        """Pull broker executions, sort chronologically, apply idempotently (buffering out-of-order sells)."""
        with self._lock:
            now_dt = datetime.now(UTC)
            now_iso = now_dt.isoformat()
            cur_ep = now_epoch if now_epoch is not None else now_dt.timestamp()

            try:
                fetched = list(self._fetch_executions())
            except Exception as exc:
                # Connectivity errors are handled upstream by RuntimeSafetySupervisor
                raise exc

            # Merge any previously buffered out-of-order pending executions
            with closing(self._connect()) as conn:
                synced_ids = {
                    str(r["trade_id"])
                    for r in conn.execute("SELECT trade_id FROM broker_synced_executions").fetchall()
                }
                pending_rows = conn.execute("SELECT * FROM pending_broker_executions").fetchall()

            combined: dict[str, BrokerExecutionRecord] = {}
            for r in pending_rows:
                tid = str(r["trade_id"])
                combined[tid] = BrokerExecutionRecord(
                    trade_id=tid,
                    order_id=str(r["order_id"]),
                    symbol=str(r["symbol"]),
                    side=str(r["side"]),
                    quantity=int(r["quantity"]),
                    price=Decimal(str(r["price"])),
                    fee=Decimal(str(r["fee"])),
                    trade_done_at_utc=str(r["trade_done_at_utc"]),
                    currency=str(r["currency"]),
                )

            skipped_duplicates = 0
            for rec in fetched:
                tid = rec.trade_id.strip()
                if not tid:
                    continue
                if tid in synced_ids:
                    skipped_duplicates += 1
                    continue
                combined[tid] = rec

            # Sort strictly by (trade_done_at_utc, BUY before SELL on tie, trade_id)
            ordered = sorted(
                combined.values(),
                key=lambda x: (
                    x.trade_done_at_utc,
                    0 if x.side.strip().upper() == Side.BUY.value else 1,
                    x.trade_id,
                ),
            )

            applied = 0
            pending_count = 0
            for rec in ordered:
                sym = rec.symbol.strip().upper()
                side = rec.side.strip().upper()

                # 1c. Strict direction check: UNKNOWN or unrecognized side MUST be rejected (never guessed!)
                if side not in (Side.BUY.value, Side.SELL.value):
                    err_msg = (
                        f"EXECUTION_SYNC_UNKNOWN_SIDE: trade_id={rec.trade_id}, order_id={rec.order_id}, "
                        f"symbol={sym}, side={rec.side!r}; refusing to guess direction."
                    )
                    self._gatekeeper.store.append_event(
                        event_type="EXECUTION_SYNC_UNKNOWN_SIDE",
                        actor="execution_sync",
                        severity="ALERT",
                        payload={
                            "trade_id": rec.trade_id,
                            "order_id": rec.order_id,
                            "symbol": sym,
                            "side": rec.side,
                            "reconcile_paused": True,
                        },
                    )
                    return self._record_failure(err_msg, cur_ep)

                # 1b. Strict currency & market suffix check: unknown suffix MUST be rejected (never default to USD!)
                try:
                    resolved_ccy = rec.resolved_currency()
                    rec.resolved_market()
                except ValueError as exc:
                    err_msg = f"EXECUTION_SYNC_UNKNOWN_CURRENCY: trade_id={rec.trade_id}, {exc}"
                    self._gatekeeper.store.append_event(
                        event_type="EXECUTION_SYNC_UNKNOWN_CURRENCY",
                        actor="execution_sync",
                        severity="ALERT",
                        payload={
                            "trade_id": rec.trade_id,
                            "order_id": rec.order_id,
                            "symbol": sym,
                            "raw_currency": rec.currency,
                            "error": str(exc),
                            "reconcile_paused": True,
                        },
                    )
                    return self._record_failure(err_msg, cur_ep)

                # Out-of-order guard: if SELL arrives before prior BUY, buffer instead of failing ledger
                if side == Side.SELL.value and self._get_local_position_qty(sym) < int(rec.quantity):
                    with closing(self._connect()) as conn:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO pending_broker_executions
                            (trade_id, order_id, symbol, side, quantity, price, fee, currency, trade_done_at_utc, buffered_at_utc)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                rec.trade_id,
                                rec.order_id,
                                sym,
                                side,
                                int(rec.quantity),
                                str(rec.price.quantize(_Q2, rounding=ROUND_HALF_UP)),
                                str(rec.fee.quantize(_Q2, rounding=ROUND_HALF_UP)),
                                resolved_ccy.value,
                                rec.trade_done_at_utc,
                                now_iso,
                            ),
                        )
                        conn.commit()
                    pending_count += 1
                    continue

                try:
                    self._apply_single_with_retry(rec, now_iso)
                    applied += 1
                except Exception as exc:
                    return self._record_failure(f"{type(exc).__name__}: {exc}", cur_ep)

            # Sync succeeded: clear any prior failure/pause state
            was_paused = self._reconcile_paused
            self._first_failure_epoch = None
            self._consecutive_failures = 0
            self._reconcile_paused = False
            self._escalated = False
            self._last_error = None
            self._last_sync_at_utc = now_iso
            if was_paused:
                self._gatekeeper.store.append_event(
                    event_type="EXECUTION_SYNC_RECOVERED",
                    actor="execution_sync",
                    severity="INFO",
                    payload={"applied_count": applied},
                )

            return ExecutionSyncReport(
                ok=True,
                applied_count=applied,
                skipped_duplicates=skipped_duplicates,
                pending_out_of_order=self._count_pending(),
                reconcile_paused=False,
                escalated=False,
                error=None,
            )
