"""Persistent SQLite local OMS (Schema V3), double-entry ledger, and risk recovery."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from aqts_core.runtime_mode import (
    RuntimeMode,
    assert_no_offline_queue_replay,
    parse_runtime_mode,
)
from aqts_core.types import Currency, Market, RiskAction, RiskDecision, Side
from aqts_data.storage_guard import assert_safe_local_db_path
from aqts_portfolio.multi_currency_ledger import (
    MultiCurrencyPortfolioLedger,
    PitFxRateTable,
    PositionLot,
    _LedgerEvent,
)
from aqts_risk.risk_engine import IndependentRiskEngine, OrderRiskContext
from aqts_trading.matching_engine import (
    DeterministicMatchingEngine,
    MatchResult,
    OrderType,
    QuoteTick,
)

HK_LOT_SIZE = 100
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")


def _is_positive_finite_decimal(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value > Decimal("0")


class LocalOrderState(StrEnum):
    INTENT = "INTENT"
    RISK_REJECTED = "RISK_REJECTED"
    SUBMITTED_LOCAL = "SUBMITTED_LOCAL"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    UNKNOWN_FROZEN = "UNKNOWN_FROZEN"


@dataclass
class LocalOrder:
    client_order_id: str
    symbol: str
    market: Market
    currency: Currency
    side: Side
    requested_qty: int
    filled_qty: int
    limit_or_ref_price: Decimal
    state: LocalOrderState
    strategy_id: str
    created_at_utc: datetime
    reason: str = ""
    order_type: OrderType = OrderType.MARKET
    frozen_amount: Decimal = Decimal("0.00")
    remaining_qty: int = 0


SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_state (
    account_id TEXT PRIMARY KEY,
    usd_cash TEXT NOT NULL,
    hkd_cash TEXT NOT NULL,
    frozen INTEGER NOT NULL,
    kill_switch_active INTEGER NOT NULL,
    kill_switch_reason TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    currency TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    avg_cost TEXT NOT NULL,
    realized_pnl TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);
CREATE TABLE IF NOT EXISTS position_cost_basis (
    account_id TEXT NOT NULL, symbol TEXT NOT NULL, amount TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);
CREATE TABLE IF NOT EXISTS order_intents (
    client_order_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    currency TEXT NOT NULL,
    side TEXT NOT NULL,
    requested_qty INTEGER NOT NULL,
    filled_qty INTEGER NOT NULL,
    price TEXT NOT NULL,
    state TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""


@dataclass
class LocalSimulationAccount:
    """SQLite-persisted local simulation account with Schema V3 double-entry ledger."""

    SCHEMA_VERSION = 3

    account_id: str = "LOCAL_SIM_001"
    initial_usd: Decimal = Decimal("100000.00")
    initial_hkd: Decimal = Decimal("0.00")
    db_path: str | Path | None = None
    frozen: bool = False
    ledger: MultiCurrencyPortfolioLedger = field(default_factory=MultiCurrencyPortfolioLedger)
    risk_engine: IndependentRiskEngine = field(default_factory=IndependentRiskEngine)
    orders: dict[str, LocalOrder] = field(default_factory=dict)
    event_log: list[dict[str, str]] = field(default_factory=list)
    peak_nav_base: Decimal | None = None
    day_start_nav_base: Decimal | None = None
    day_start_date: date | None = None
    runtime_mode: str = RuntimeMode.OFFLINE_REPLAY.value
    initial_fx_table: PitFxRateTable | None = None
    matching_engine: DeterministicMatchingEngine = field(
        default_factory=DeterministicMatchingEngine
    )
    frozen_cash: dict[Currency, Decimal] = field(
        default_factory=lambda: {Currency.USD: Decimal("0.00"), Currency.HKD: Decimal("0.00")}
    )
    frozen_positions: dict[str, int] = field(default_factory=dict)
    _db: sqlite3.Connection = field(init=False, repr=False)
    _lock: threading.RLock = field(init=False, repr=False)
    _in_write_tx: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        self._in_write_tx = False
        parsed_mode = parse_runtime_mode(str(self.runtime_mode))
        self.runtime_mode = parsed_mode.value
        for ccy in (Currency.USD, Currency.HKD):
            self.frozen_cash.setdefault(ccy, Decimal("0.00"))

        if self.db_path is None:
            conn_str = ":memory:"
        else:
            safe = assert_safe_local_db_path(self.db_path)
            safe.parent.mkdir(parents=True, exist_ok=True)
            conn_str = str(safe)
        self._db = sqlite3.connect(
            conn_str,
            check_same_thread=False,
            timeout=15.0,
            isolation_level=None,
        )
        self._db.execute("PRAGMA journal_mode=WAL;")
        self._db.execute("PRAGMA busy_timeout=15000;")
        self._db.executescript(SCHEMA_V1)
        with self._write_tx():
            self._db.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at_utc) VALUES (1, ?)",
                (datetime.now(UTC).isoformat(),),
            )
            self._migrate_to_v2()
            self._migrate_to_v3()
        if not self._restore_from_db():
            self.reset()
        else:
            self.ledger.record_restored_opening_state()

    @contextmanager
    def _write_tx(self) -> Iterator[None]:
        with self._lock:
            if self._in_write_tx:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            self._in_write_tx = True
            try:
                yield
            except Exception:
                self._db.execute("ROLLBACK")
                raise
            else:
                self._db.execute("COMMIT")
            finally:
                self._in_write_tx = False

    def _migrate_to_v2(self) -> None:
        cols = {str(r[1]) for r in self._db.execute("PRAGMA table_info(account_state)").fetchall()}
        if "peak_nav_base" not in cols:
            self._db.execute("ALTER TABLE account_state ADD COLUMN peak_nav_base TEXT")
        if "day_start_nav_base" not in cols:
            self._db.execute("ALTER TABLE account_state ADD COLUMN day_start_nav_base TEXT")
        if "day_start_date" not in cols:
            self._db.execute("ALTER TABLE account_state ADD COLUMN day_start_date TEXT")
        self._db.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, applied_at_utc) VALUES (2, ?)",
            (datetime.now(UTC).isoformat(),),
        )

    def _migrate_to_v3(self) -> None:
        acct_cols = {
            str(r[1]) for r in self._db.execute("PRAGMA table_info(account_state)").fetchall()
        }
        if "usd_frozen" not in acct_cols:
            self._db.execute(
                "ALTER TABLE account_state ADD COLUMN usd_frozen TEXT NOT NULL DEFAULT '0.00'"
            )
        if "hkd_frozen" not in acct_cols:
            self._db.execute(
                "ALTER TABLE account_state ADD COLUMN hkd_frozen TEXT NOT NULL DEFAULT '0.00'"
            )
        if "runtime_mode" not in acct_cols:
            self._db.execute(
                "ALTER TABLE account_state "
                "ADD COLUMN runtime_mode TEXT NOT NULL DEFAULT 'OFFLINE_REPLAY'"
            )
        if "initial_usd" not in acct_cols:
            self._db.execute("ALTER TABLE account_state ADD COLUMN initial_usd TEXT")
        if "initial_hkd" not in acct_cols:
            self._db.execute("ALTER TABLE account_state ADD COLUMN initial_hkd TEXT")
        if "usd_fees" not in acct_cols:
            self._db.execute(
                "ALTER TABLE account_state ADD COLUMN usd_fees TEXT NOT NULL DEFAULT '0.00'"
            )
        if "hkd_fees" not in acct_cols:
            self._db.execute(
                "ALTER TABLE account_state ADD COLUMN hkd_fees TEXT NOT NULL DEFAULT '0.00'"
            )

        pos_cols = {str(r[1]) for r in self._db.execute("PRAGMA table_info(positions)").fetchall()}
        if "frozen_qty" not in pos_cols:
            self._db.execute(
                "ALTER TABLE positions ADD COLUMN frozen_qty INTEGER NOT NULL DEFAULT 0"
            )

        ord_cols = {
            str(r[1]) for r in self._db.execute("PRAGMA table_info(order_intents)").fetchall()
        }
        if "order_type" not in ord_cols:
            self._db.execute(
                "ALTER TABLE order_intents ADD COLUMN order_type TEXT NOT NULL DEFAULT 'MARKET'"
            )
        if "frozen_amount" not in ord_cols:
            self._db.execute(
                "ALTER TABLE order_intents ADD COLUMN frozen_amount TEXT NOT NULL DEFAULT '0.00'"
            )
        if "remaining_qty" not in ord_cols:
            self._db.execute(
                "ALTER TABLE order_intents ADD COLUMN remaining_qty INTEGER NOT NULL DEFAULT 0"
            )

        for stmt in (
            """
            CREATE TABLE IF NOT EXISTS oms_schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS fills (
                fill_id TEXT PRIMARY KEY,
                client_order_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                currency TEXT NOT NULL,
                side TEXT NOT NULL,
                fill_qty INTEGER NOT NULL,
                fill_price TEXT NOT NULL,
                commission TEXT NOT NULL,
                fixed_fee TEXT NOT NULL,
                exchange_fee TEXT NOT NULL,
                settlement_fee TEXT NOT NULL,
                regulatory_fee TEXT NOT NULL,
                stamp_duty TEXT NOT NULL,
                slippage TEXT NOT NULL,
                total_fee TEXT NOT NULL,
                realized_pnl TEXT NOT NULL,
                price_source TEXT NOT NULL,
                filled_at_utc TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ledger_entries (
                entry_id TEXT PRIMARY KEY,
                tx_group_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                client_order_id TEXT,
                fill_id TEXT,
                account_code TEXT NOT NULL,
                currency TEXT NOT NULL,
                debit TEXT NOT NULL,
                credit TEXT NOT NULL,
                balance_after TEXT NOT NULL,
                memo TEXT NOT NULL,
                created_at_utc TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS nav_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                base_currency TEXT NOT NULL,
                fx_rate TEXT NOT NULL,
                fx_source TEXT NOT NULL,
                cash_available_base TEXT NOT NULL,
                cash_frozen_base TEXT NOT NULL,
                market_value_base TEXT NOT NULL,
                unrealized_pnl_base TEXT NOT NULL,
                realized_pnl_base TEXT NOT NULL,
                total_fees_base TEXT NOT NULL,
                nav_base TEXT NOT NULL,
                accounting_error TEXT NOT NULL,
                price_basis TEXT NOT NULL
            )
            """,
        ):
            self._db.execute(stmt)
        self._db.execute(
            "INSERT OR IGNORE INTO oms_schema_meta (key, value) VALUES ('schema_version', '3')"
        )
        self._db.execute(
            "INSERT OR IGNORE INTO oms_schema_meta (key, value) VALUES ('v3_applied_at_utc', ?)",
            (datetime.now(UTC).isoformat(),),
        )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def available_cash(self, currency: Currency) -> Decimal:
        """Return unencumbered available cash (total - frozen) for a currency."""
        total = self.ledger.cash.get(currency, Decimal("0.00"))
        frozen = self.frozen_cash.get(currency, Decimal("0.00"))
        return (total - frozen).quantize(_Q2, rounding=ROUND_HALF_UP)

    def available_position_qty(self, symbol: str) -> int:
        """Return unencumbered held share quantity (held - frozen) for a symbol."""
        lot = self.ledger.positions.get(symbol)
        held = lot.quantity if lot is not None else 0
        frozen = self.frozen_positions.get(symbol, 0)
        return max(0, held - frozen)

    @staticmethod
    def _row_to_order(row: tuple[object, ...]) -> LocalOrder:
        raw_otype = str(row[12]) if len(row) > 12 and row[12] is not None else "MARKET"
        raw_frozen = str(row[13]) if len(row) > 13 and row[13] is not None else "0.00"
        raw_rem = int(str(row[14])) if len(row) > 14 and row[14] is not None else 0
        return LocalOrder(
            client_order_id=str(row[0]),
            symbol=str(row[1]),
            market=Market(str(row[2])),
            currency=Currency(str(row[3])),
            side=Side(str(row[4])),
            requested_qty=int(str(row[5])),
            filled_qty=int(str(row[6])),
            limit_or_ref_price=Decimal(str(row[7])),
            state=LocalOrderState(str(row[8])),
            strategy_id=str(row[9]),
            created_at_utc=datetime.fromisoformat(str(row[10])),
            reason=str(row[11]),
            order_type=OrderType(raw_otype),
            frozen_amount=Decimal(raw_frozen),
            remaining_qty=raw_rem,
        )

    def _fetch_order_from_db(
        self, client_order_id: str, *, any_account: bool = False
    ) -> tuple[str, LocalOrder] | None:
        cols = (
            "account_id, client_order_id, symbol, market, currency, side, "
            "requested_qty, filled_qty, price, state, strategy_id, created_at_utc, "
            "reason, order_type, frozen_amount, remaining_qty"
        )
        if any_account:
            row = self._db.execute(
                f"SELECT {cols} FROM order_intents WHERE client_order_id = ?",  # noqa: S608
                (client_order_id,),
            ).fetchone()
        else:
            row = self._db.execute(
                f"SELECT {cols} FROM order_intents "  # noqa: S608
                "WHERE client_order_id = ? AND account_id = ?",
                (client_order_id, self.account_id),
            ).fetchone()
        if row is None:
            return None
        return str(row[0]), self._row_to_order(row[1:])

    def get_order(self, client_order_id: str) -> LocalOrder | None:
        """Fetch an order by client_order_id from memory or persisted SQLite state."""
        with self._lock:
            cached = self.orders.get(client_order_id)
            if cached is not None:
                return cached
            found = self._fetch_order_from_db(client_order_id, any_account=False)
            if found is None:
                return None
            _, order = found
            self.orders[client_order_id] = order
            return order

    def _ledger_account_balance(self, account_code: str, currency: Currency) -> Decimal:
        row = self._db.execute(
            "SELECT COALESCE(SUM(CAST(debit AS REAL) - CAST(credit AS REAL)), 0) "
            "FROM ledger_entries WHERE account_id = ? AND account_code = ? AND currency = ?",
            (self.account_id, account_code, currency.value),
        ).fetchone()
        # Use exact Decimal summation to avoid IEEE-754 rounding drift.
        rows = self._db.execute(
            "SELECT debit, credit FROM ledger_entries "
            "WHERE account_id = ? AND account_code = ? AND currency = ?",
            (self.account_id, account_code, currency.value),
        ).fetchall()
        _ = row
        total = Decimal("0.00")
        for r in rows:
            total += Decimal(str(r[0])) - Decimal(str(r[1]))
        return total.quantize(_Q2, rounding=ROUND_HALF_UP)

    def _insert_ledger_entry(
        self,
        *,
        tx_group_id: str,
        client_order_id: str | None,
        fill_id: str | None,
        account_code: str,
        currency: Currency,
        debit: Decimal,
        credit: Decimal,
        balance_after: Decimal,
        memo: str,
        created_at_utc: datetime,
    ) -> str:
        entry_id = f"LE-{uuid4().hex}"
        self._db.execute(
            "INSERT INTO ledger_entries "
            "(entry_id, tx_group_id, account_id, client_order_id, fill_id, account_code, "
            "currency, debit, credit, balance_after, memo, created_at_utc) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry_id,
                tx_group_id,
                self.account_id,
                client_order_id,
                fill_id,
                account_code,
                currency.value,
                str(debit.quantize(_Q2, rounding=ROUND_HALF_UP)),
                str(credit.quantize(_Q2, rounding=ROUND_HALF_UP)),
                str(balance_after.quantize(_Q2, rounding=ROUND_HALF_UP)),
                memo,
                created_at_utc.isoformat(),
            ),
        )
        return entry_id

    def _seed_v3_opening_ledger_if_empty(self, now: datetime) -> None:
        """Backfill balanced V3 opening ledger entries when upgrading a V1/V2 database."""
        cnt_row = self._db.execute(
            "SELECT COUNT(*) FROM ledger_entries WHERE account_id = ?",
            (self.account_id,),
        ).fetchone()
        if cnt_row is not None and int(str(cnt_row[0])) > 0:
            return
        tx_group = f"TX-V3-MIG-{uuid4().hex[:12]}"
        for ccy in (Currency.USD, Currency.HKD):
            avail = self.available_cash(ccy)
            frozen = self.frozen_cash.get(ccy, Decimal("0.00")).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            if avail > Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CASH_AVAILABLE",
                    currency=ccy,
                    debit=avail,
                    credit=Decimal("0.00"),
                    balance_after=avail,
                    memo="V3 migration opening available cash",
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CAPITAL_DEPOSIT",
                    currency=ccy,
                    debit=Decimal("0.00"),
                    credit=avail,
                    balance_after=avail,
                    memo="V3 migration opening capital equity",
                    created_at_utc=now,
                )
            if frozen > Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CASH_FROZEN",
                    currency=ccy,
                    debit=frozen,
                    credit=Decimal("0.00"),
                    balance_after=frozen,
                    memo="V3 migration opening frozen cash",
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CAPITAL_DEPOSIT",
                    currency=ccy,
                    debit=Decimal("0.00"),
                    credit=frozen,
                    balance_after=(avail + frozen).quantize(_Q2, rounding=ROUND_HALF_UP),
                    memo="V3 migration opening frozen equity",
                    created_at_utc=now,
                )
        for lot in sorted(self.ledger.positions.values(), key=lambda x: x.symbol):
            if lot.remaining_basis > Decimal("0.00"):
                basis = lot.remaining_basis.quantize(_Q2, rounding=ROUND_HALF_UP)
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="POSITION_COST",
                    currency=lot.currency,
                    debit=basis,
                    credit=Decimal("0.00"),
                    balance_after=basis,
                    memo=f"V3 migration opening basis {lot.symbol}",
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CAPITAL_DEPOSIT",
                    currency=lot.currency,
                    debit=Decimal("0.00"),
                    credit=basis,
                    balance_after=basis,
                    memo=f"V3 migration opening position equity {lot.symbol}",
                    created_at_utc=now,
                )

    def _restore_from_db(self) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT usd_cash, hkd_cash, frozen, kill_switch_active, kill_switch_reason, "
                "peak_nav_base, day_start_nav_base, day_start_date, "
                "usd_frozen, hkd_frozen, runtime_mode, initial_usd, initial_hkd, "
                "usd_fees, hkd_fees "
                "FROM account_state WHERE account_id = ?",
                (self.account_id,),
            ).fetchone()
            if row is None:
                return False
            self.ledger = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
            self.ledger.cash[Currency.USD] = Decimal(str(row[0]))
            self.ledger.cash[Currency.HKD] = Decimal(str(row[1]))
            self.frozen = bool(row[2])
            self.risk_engine.kill_switch_active = bool(row[3])
            self.risk_engine.kill_switch_reason = str(row[4])
            self.peak_nav_base = Decimal(str(row[5])) if row[5] is not None else None
            self.day_start_nav_base = Decimal(str(row[6])) if row[6] is not None else None
            self.day_start_date = date.fromisoformat(str(row[7])) if row[7] is not None else None
            self.frozen_cash = {
                Currency.USD: Decimal(str(row[8] if row[8] is not None else "0.00")),
                Currency.HKD: Decimal(str(row[9] if row[9] is not None else "0.00")),
            }
            if row[10] is not None:
                self.runtime_mode = parse_runtime_mode(str(row[10])).value
            if row[11] is not None:
                self.initial_usd = Decimal(str(row[11]))
            if row[12] is not None:
                self.initial_hkd = Decimal(str(row[12]))

            usd_fees = Decimal(str(row[13] if row[13] is not None else "0.00"))
            hkd_fees = Decimal(str(row[14] if row[14] is not None else "0.00"))
            self.ledger.total_fees_by_currency[Currency.USD] = usd_fees
            self.ledger.total_fees_by_currency[Currency.HKD] = hkd_fees

            # Fallback fee reconstruction from fills if upgrading an older DB with fills.
            if usd_fees == Decimal("0.00") and hkd_fees == Decimal("0.00"):
                for f_row in self._db.execute(
                    "SELECT currency, total_fee FROM fills WHERE account_id = ?",
                    (self.account_id,),
                ).fetchall():
                    fccy = Currency(str(f_row[0]))
                    self.ledger.total_fees_by_currency[fccy] = (
                        self.ledger.total_fees_by_currency[fccy] + Decimal(str(f_row[1]))
                    ).quantize(_Q2, rounding=ROUND_HALF_UP)

            self.ledger.positions.clear()
            self.frozen_positions.clear()
            for p in self._db.execute(
                "SELECT p.symbol, market, currency, quantity, avg_cost, realized_pnl, "
                "p.frozen_qty, b.amount "
                "FROM positions p LEFT JOIN position_cost_basis b USING (account_id, symbol) "
                "WHERE p.account_id = ?",
                (self.account_id,),
            ).fetchall():
                sym = str(p[0])
                quantity = int(str(p[3]))
                avg_cost = Decimal(str(p[4]))
                frozen_qty = int(str(p[6] if p[6] is not None else 0))
                if p[7] is None:
                    basis = (avg_cost * quantity).quantize(_Q2, rounding=ROUND_HALF_UP)
                    if quantity:
                        avg_cost = (basis / quantity).quantize(
                            Decimal("0.0001"), rounding=ROUND_HALF_UP
                        )
                else:
                    basis = Decimal(str(p[7]))
                self.ledger.positions[sym] = PositionLot(
                    symbol=sym,
                    market=Market(str(p[1])),
                    currency=Currency(str(p[2])),
                    quantity=quantity,
                    avg_cost=avg_cost,
                    realized_pnl=Decimal(str(p[5])),
                    remaining_basis=basis,
                )
                if frozen_qty > 0:
                    self.frozen_positions[sym] = frozen_qty

            self.orders.clear()
            for o in self._db.execute(
                "SELECT client_order_id, symbol, market, currency, side, requested_qty, "
                "filled_qty, price, state, strategy_id, created_at_utc, reason, "
                "order_type, frozen_amount, remaining_qty "
                "FROM order_intents WHERE account_id = ?",
                (self.account_id,),
            ).fetchall():
                order = self._row_to_order(o)
                self.orders[order.client_order_id] = order

            self.event_log = [
                {
                    "timestamp_utc": str(r[0]),
                    "mode": self.runtime_mode,
                    "event_type": str(r[1]),
                    "detail": str(r[2]),
                }
                for r in self._db.execute(
                    "SELECT timestamp_utc, event_type, detail FROM event_log "
                    "WHERE account_id = ? ORDER BY id ASC",
                    (self.account_id,),
                ).fetchall()
            ]

            with self._write_tx():
                self._seed_v3_opening_ledger_if_empty(datetime.now(UTC))

            # Seed watermarks if upgrading from v1 or when dual-currency FX table is supplied.
            if self.peak_nav_base is None:
                has_non_base_pos = any(
                    lot.quantity > 0 and lot.currency != self.ledger.base_currency
                    for lot in self.ledger.positions.values()
                )
                has_non_base_cash = any(
                    amt > Decimal("0.00") and ccy != self.ledger.base_currency
                    for ccy, amt in self.ledger.cash.items()
                )
                if not has_non_base_pos and not has_non_base_cash:
                    base_cash = self.ledger.cash[self.ledger.base_currency]
                    base_mv = sum(
                        (
                            lot.remaining_basis
                            for lot in self.ledger.positions.values()
                            if lot.quantity > 0
                        ),
                        Decimal("0.00"),
                    )
                    seeded_nav = (base_cash + base_mv).quantize(_Q2, rounding=ROUND_HALF_UP)
                    self.peak_nav_base = seeded_nav
                    self.day_start_nav_base = seeded_nav
                    if self.day_start_date is None:
                        self.day_start_date = datetime.now(UTC).date()
                    self._persist_account_and_positions()
                elif self.initial_fx_table is not None:
                    self.seed_watermarks(self.initial_fx_table)

            return True

    def seed_watermarks(
        self,
        fx_table: PitFxRateTable,
        mark_prices: dict[str, Decimal] | None = None,
        as_of_utc: datetime | None = None,
    ) -> Decimal:
        """Seed or refresh dual-currency watermarks cleanly using an explicit PIT FX table."""
        with self._lock:
            now = as_of_utc or datetime.now(UTC)
            nav_base = self._compute_nav_base(
                as_of_utc=now,
                order_currency=self.ledger.base_currency,
                mark_prices=mark_prices,
                fx_table=fx_table,
            )
            if self.peak_nav_base is None or nav_base > self.peak_nav_base:
                self.peak_nav_base = nav_base
            if self.day_start_nav_base is None:
                self.day_start_nav_base = nav_base
            if self.day_start_date is None:
                self.day_start_date = now.astimezone(UTC).date()
            self._persist_account_and_positions()
            return nav_base

    def _persist_account_and_positions(self) -> None:
        now = datetime.now(UTC).isoformat()
        with self._write_tx():
            self._db.execute(
                "INSERT OR REPLACE INTO account_state "
                "(account_id, usd_cash, hkd_cash, frozen, kill_switch_active, "
                "kill_switch_reason, updated_at_utc, peak_nav_base, day_start_nav_base, "
                "day_start_date, usd_frozen, hkd_frozen, runtime_mode, initial_usd, "
                "initial_hkd, usd_fees, hkd_fees) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.account_id,
                    str(self.ledger.cash[Currency.USD]),
                    str(self.ledger.cash[Currency.HKD]),
                    int(self.frozen),
                    int(self.risk_engine.kill_switch_active),
                    self.risk_engine.kill_switch_reason,
                    now,
                    str(self.peak_nav_base) if self.peak_nav_base is not None else None,
                    str(self.day_start_nav_base) if self.day_start_nav_base is not None else None,
                    self.day_start_date.isoformat() if self.day_start_date is not None else None,
                    str(self.frozen_cash[Currency.USD]),
                    str(self.frozen_cash[Currency.HKD]),
                    self.runtime_mode,
                    str(self.initial_usd),
                    str(self.initial_hkd),
                    str(self.ledger.total_fees_by_currency[Currency.USD]),
                    str(self.ledger.total_fees_by_currency[Currency.HKD]),
                ),
            )
            self._db.execute("DELETE FROM positions WHERE account_id = ?", (self.account_id,))
            self._db.execute(
                "DELETE FROM position_cost_basis WHERE account_id = ?", (self.account_id,)
            )
            for lot in self.ledger.positions.values():
                f_qty = self.frozen_positions.get(lot.symbol, 0)
                if lot.quantity > 0 or lot.realized_pnl != Decimal("0.00") or f_qty > 0:
                    self._db.execute(
                        "INSERT INTO position_cost_basis VALUES (?, ?, ?)",
                        (self.account_id, lot.symbol, str(lot.remaining_basis)),
                    )
                    self._db.execute(
                        "INSERT INTO positions (account_id, symbol, market, currency, quantity, "
                        "avg_cost, realized_pnl, frozen_qty) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            self.account_id,
                            lot.symbol,
                            lot.market.value,
                            lot.currency.value,
                            lot.quantity,
                            str(lot.avg_cost),
                            str(lot.realized_pnl),
                            f_qty,
                        ),
                    )

    def reset(self) -> None:
        now = datetime.now(UTC)
        with self._write_tx():
            self.frozen = False
            self.risk_engine.kill_switch_active = False
            self.risk_engine.kill_switch_reason = ""
            self.ledger = MultiCurrencyPortfolioLedger(base_currency=Currency.USD)
            self.frozen_cash = {Currency.USD: Decimal("0.00"), Currency.HKD: Decimal("0.00")}
            self.frozen_positions.clear()
            if self.initial_usd > Decimal("0"):
                self.ledger.deposit(Currency.USD, self.initial_usd)
            if self.initial_hkd > Decimal("0"):
                self.ledger.deposit(Currency.HKD, self.initial_hkd)
            self.orders.clear()
            self.event_log.clear()
            if self.initial_hkd == Decimal("0.00"):
                init_nav = self.ledger.cash[self.ledger.base_currency].quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
                self.peak_nav_base = init_nav
                self.day_start_nav_base = init_nav
                self.day_start_date = now.date()
            elif self.initial_fx_table is not None:
                init_nav = self._compute_nav_base(
                    as_of_utc=now,
                    order_currency=self.ledger.base_currency,
                    fx_table=self.initial_fx_table,
                )
                self.peak_nav_base = init_nav
                self.day_start_nav_base = init_nav
                self.day_start_date = now.date()
            else:
                self.peak_nav_base = None
                self.day_start_nav_base = None
                self.day_start_date = None

            self._db.execute("DELETE FROM order_intents WHERE account_id = ?", (self.account_id,))
            self._db.execute("DELETE FROM positions WHERE account_id = ?", (self.account_id,))
            self._db.execute(
                "DELETE FROM position_cost_basis WHERE account_id = ?", (self.account_id,)
            )
            self._db.execute("DELETE FROM event_log WHERE account_id = ?", (self.account_id,))
            self._db.execute("DELETE FROM fills WHERE account_id = ?", (self.account_id,))
            self._db.execute("DELETE FROM ledger_entries WHERE account_id = ?", (self.account_id,))
            self._db.execute("DELETE FROM nav_history WHERE account_id = ?", (self.account_id,))

            tx_group = f"TX-INIT-{uuid4().hex[:12]}"
            for ccy in (Currency.USD, Currency.HKD):
                bal = self.ledger.cash[ccy].quantize(_Q2, rounding=ROUND_HALF_UP)
                if bal > Decimal("0.00"):
                    self._insert_ledger_entry(
                        tx_group_id=tx_group,
                        client_order_id=None,
                        fill_id=None,
                        account_code="CASH_AVAILABLE",
                        currency=ccy,
                        debit=bal,
                        credit=Decimal("0.00"),
                        balance_after=bal,
                        memo=f"Initial {ccy.value} capital deposit",
                        created_at_utc=now,
                    )
                    self._insert_ledger_entry(
                        tx_group_id=tx_group,
                        client_order_id=None,
                        fill_id=None,
                        account_code="CAPITAL_DEPOSIT",
                        currency=ccy,
                        debit=Decimal("0.00"),
                        credit=bal,
                        balance_after=bal,
                        memo=f"Initial {ccy.value} capital deposit",
                        created_at_utc=now,
                    )

            self._persist_account_and_positions()
            self._log("ACCOUNT_RESET", f"Reset local simulation account {self.account_id}")

    def trigger_kill_switch(self, reason: str) -> None:
        with self._write_tx():
            self.risk_engine.trigger_kill_switch(reason)
            self._persist_account_and_positions()
            self._log("KILL_SWITCH_TRIGGERED", reason)

    def reset_kill_switch_manual(self, operator_confirmation: str) -> None:
        with self._write_tx():
            self.risk_engine.reset_kill_switch_manual(operator_confirmation)
            self._persist_account_and_positions()
            self._log("KILL_SWITCH_RESET", "Manual operator resume confirmed")

    def _log(self, event_type: str, detail: str) -> None:
        ts = datetime.now(UTC).isoformat()
        with self._write_tx():
            self.event_log.append(
                {
                    "timestamp_utc": ts,
                    "mode": self.runtime_mode,
                    "event_type": event_type,
                    "detail": detail,
                }
            )
            self._db.execute(
                "INSERT INTO event_log (account_id, timestamp_utc, event_type, detail) "
                "VALUES (?, ?, ?, ?)",
                (self.account_id, ts, event_type, detail),
            )

    def _compute_nav_base(
        self,
        *,
        as_of_utc: datetime,
        order_currency: Currency,
        order_symbol: str | None = None,
        order_price: Decimal | None = None,
        mark_prices: dict[str, Decimal] | None = None,
        fx_table: PitFxRateTable | None = None,
    ) -> Decimal:
        """Compute portfolio MTM NAV in base currency; fail closed on missing FX."""
        base_ccy = self.ledger.base_currency
        has_non_base_order = order_currency != base_ccy
        has_non_base_pos = any(
            lot.quantity > 0 and lot.currency != base_ccy for lot in self.ledger.positions.values()
        )
        has_non_base_rec = any(
            rec.amount > Decimal("0") and rec.currency != base_ccy
            for rec in self.ledger.receivables
        )

        if fx_table is None:
            if has_non_base_order or has_non_base_pos or has_non_base_rec:
                raise LookupError(
                    f"Missing FX table for non-base currency valuation (base={base_ccy.value})"
                )
            total_base = self.ledger.cash[base_ccy]
            for s, lot in self.ledger.positions.items():
                if lot.quantity <= 0:
                    continue
                px = self._resolve_mark_price(
                    s,
                    lot,
                    order_symbol=order_symbol,
                    order_price=order_price,
                    mark_prices=mark_prices,
                )
                total_base += Decimal(lot.quantity) * px
            for rec in self.ledger.receivables:
                total_base += rec.amount
            return total_base.quantize(_Q2, rounding=ROUND_HALF_UP)

        rates: dict[Currency, Decimal] = {base_ccy: Decimal("1.000000")}
        needed_ccys: set[Currency] = {order_currency}
        for ccy, amt in self.ledger.cash.items():
            if amt > Decimal("0"):
                needed_ccys.add(ccy)
        for lot in self.ledger.positions.values():
            if lot.quantity > 0:
                needed_ccys.add(lot.currency)
        for rec in self.ledger.receivables:
            if rec.amount > Decimal("0"):
                needed_ccys.add(rec.currency)
        for ccy in needed_ccys:
            if ccy not in rates:
                rates[ccy] = fx_table.get_rate(ccy, base_ccy, as_of_utc)

        total_base = Decimal("0.00")
        for ccy, amt in self.ledger.cash.items():
            if amt > Decimal("0"):
                total_base += (amt * rates[ccy]).quantize(_Q2, rounding=ROUND_HALF_UP)
        for rec in self.ledger.receivables:
            if rec.amount > Decimal("0"):
                total_base += (rec.amount * rates[rec.currency]).quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
        for s, lot in self.ledger.positions.items():
            if lot.quantity <= 0:
                continue
            px = self._resolve_mark_price(
                s, lot, order_symbol=order_symbol, order_price=order_price, mark_prices=mark_prices
            )
            total_base += (Decimal(lot.quantity) * px * rates[lot.currency]).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
        return total_base.quantize(_Q2, rounding=ROUND_HALF_UP)

    @staticmethod
    def _resolve_mark_price(
        symbol: str,
        lot: PositionLot,
        *,
        order_symbol: str | None,
        order_price: Decimal | None,
        mark_prices: dict[str, Decimal] | None,
    ) -> Decimal:
        if mark_prices is not None and symbol in mark_prices:
            return mark_prices[symbol]
        if (
            order_symbol is not None
            and symbol == order_symbol
            and _is_positive_finite_decimal(order_price)
        ):
            assert order_price is not None
            return order_price
        return lot.avg_cost

    def _compute_and_update_risk_ratios(
        self, nav_base: Decimal, eval_date: date, *, allow_update: bool
    ) -> tuple[Decimal, Decimal, bool]:
        """Compute (drawdown_pct, daily_loss_pct) and update watermarks if allowed."""
        changed = False
        if self.peak_nav_base is None or self.peak_nav_base <= Decimal("0"):
            if allow_update and nav_base > Decimal("0"):
                self.peak_nav_base = nav_base
                changed = True
            drawdown_pct = Decimal("0")
        elif nav_base > self.peak_nav_base:
            if allow_update:
                self.peak_nav_base = nav_base
                changed = True
            drawdown_pct = Decimal("0")
        else:
            drawdown_pct = max(Decimal("0"), (self.peak_nav_base - nav_base) / self.peak_nav_base)

        if (
            self.day_start_date is None
            or eval_date > self.day_start_date
            or self.day_start_nav_base is None
            or self.day_start_nav_base <= Decimal("0")
        ):
            if allow_update:
                self.day_start_date = eval_date
                self.day_start_nav_base = nav_base
                changed = True
            daily_loss_pct = Decimal("0")
        else:
            daily_loss_pct = max(
                Decimal("0"), (self.day_start_nav_base - nav_base) / self.day_start_nav_base
            )

        return drawdown_pct, daily_loss_pct, changed

    def evaluate_local_risk(
        self,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        reference_price: Decimal,
        quote_ts_utc: datetime,
        now: datetime,
        strategy_id: str,
        mark_prices: dict[str, Decimal] | None = None,
        fx_table: PitFxRateTable | None = None,
        enforce_lot_size: bool = True,
        estimated_fee: Decimal | None = None,
        lot_size: int | None = None,
    ) -> RiskDecision:
        """Evaluate order against MTM risk, available cash (BUY), and available shares (SELL)."""
        with self._lock:
            if self.frozen:
                return RiskDecision(RiskAction.FREEZE, now, "risk-v1.0", "ACCOUNT_FROZEN")
            if (
                not isinstance(quantity, int)
                or isinstance(quantity, bool)
                or quantity <= 0
                or side not in (Side.BUY, Side.SELL)
            ):
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_ORDER")
            eff_lot = self.matching_engine.lot_size_for(market, lot_size)
            if enforce_lot_size and market == Market.HK and quantity % eff_lot != 0:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_LOT_SIZE")
            if mark_prices is not None:
                for px in mark_prices.values():
                    if not _is_positive_finite_decimal(px):
                        return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_PRICE")

            price_valid = _is_positive_finite_decimal(price)
            ref_valid = _is_positive_finite_decimal(reference_price)

            try:
                nav_base = self._compute_nav_base(
                    as_of_utc=now,
                    order_currency=currency,
                    order_symbol=symbol,
                    order_price=price if price_valid else None,
                    mark_prices=mark_prices,
                    fx_table=fx_table,
                )
            except LookupError:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "MISSING_FX_RATE")
            except ValueError:
                return RiskDecision(RiskAction.REJECT, now, "risk-v1.0", "INVALID_QUOTE_TIMESTAMP")

            eval_date = (
                now.astimezone(UTC).date()
                if now.tzinfo is not None and now.utcoffset() is not None
                else now.date()
            )
            drawdown_pct, daily_loss_pct, watermark_changed = self._compute_and_update_risk_ratios(
                nav_base, eval_date, allow_update=price_valid and ref_valid
            )

            cur_mv = Decimal("0.00")
            sym_mv = Decimal("0.00")
            for s, lot in self.ledger.positions.items():
                if lot.currency != currency or lot.quantity <= 0:
                    continue
                px = self._resolve_mark_price(
                    s,
                    lot,
                    order_symbol=symbol,
                    order_price=price if price_valid else None,
                    mark_prices=mark_prices,
                )
                mv = Decimal(lot.quantity) * px
                cur_mv += mv
                if s == symbol:
                    sym_mv = mv
            sleeve_nav = self.ledger.cash[currency] + cur_mv

            avail_cash = self.available_cash(currency)
            avail_pos = self.available_position_qty(symbol)
            est_fee = (
                estimated_fee.quantize(_Q2, rounding=ROUND_HALF_UP)
                if estimated_fee is not None and _is_positive_finite_decimal(estimated_fee)
                else (
                    Decimal("0.00")
                    if estimated_fee == Decimal("0")
                    else (
                        estimated_fee
                        if estimated_fee is not None and estimated_fee >= Decimal("0")
                        else Decimal("0.00")
                    )
                )
            )
            est_total = (
                (Decimal(quantity) * price + est_fee).quantize(_Q2, rounding=ROUND_HALF_UP)
                if price_valid
                else Decimal("0.00")
            )

            prev_ks = self.risk_engine.kill_switch_active
            decision = self.risk_engine.evaluate_order(
                OrderRiskContext(
                    symbol=symbol,
                    market=market,
                    side=side,
                    quantity=quantity,
                    order_price=price,
                    reference_price=reference_price,
                    quote_timestamp_utc=quote_ts_utc,
                    now_utc=now,
                    account_nav=sleeve_nav,
                    current_symbol_mv=sym_mv,
                    current_total_mv=cur_mv,
                    current_drawdown_pct=drawdown_pct,
                    current_daily_loss_pct=daily_loss_pct,
                    strategy_id=strategy_id,
                    available_cash=avail_cash,
                    estimated_order_total=est_total,
                    available_position_qty=avail_pos,
                )
            )
            if not self._in_write_tx and (
                watermark_changed or self.risk_engine.kill_switch_active != prev_ks
            ):
                self._persist_account_and_positions()
            return decision

    @staticmethod
    def _validate_order_inputs(
        client_order_id: str,
        market: Market,
        quantity: int,
        fill_ratio: Decimal,
        fee: Decimal,
        enforce_lot_size: bool,
        lot_size: int | None = None,
    ) -> None:
        if not client_order_id or not client_order_id.strip():
            raise ValueError("client_order_id must be a non-empty string")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise ValueError(f"quantity must be a positive integer (non-bool), got {quantity!r}")
        eff_lot = DeterministicMatchingEngine.lot_size_for(market, lot_size)
        if enforce_lot_size and market == Market.HK and quantity % eff_lot != 0:
            raise ValueError(
                f"HK market order quantity must be a multiple of {eff_lot}, got {quantity}"
            )
        if (
            not isinstance(fill_ratio, Decimal)
            or not fill_ratio.is_finite()
            or fill_ratio < Decimal("0")
            or fill_ratio > Decimal("1")
        ):
            raise ValueError(f"fill_ratio must be a finite Decimal in [0, 1], got {fill_ratio!r}")
        if not isinstance(fee, Decimal) or not fee.is_finite() or fee < Decimal("0"):
            raise ValueError(f"fee must be a non-negative finite Decimal, got {fee!r}")

    @staticmethod
    def _idempotent_params_match(
        existing: LocalOrder,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        order_type: OrderType = OrderType.MARKET,
    ) -> bool:
        return (
            existing.symbol == symbol
            and existing.market == market
            and existing.currency == currency
            and existing.side == side
            and existing.requested_qty == quantity
            and existing.limit_or_ref_price == price
            and existing.order_type == order_type
        )

    def submit_local_order_idempotent(
        self,
        client_order_id: str,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        reference_price: Decimal,
        quote_ts_utc: datetime,
        strategy_id: str = "manual_sim",
        fill_ratio: Decimal = Decimal("1.0"),
        fee: Decimal = Decimal("1.00"),
        mark_prices: dict[str, Decimal] | None = None,
        fx_table: PitFxRateTable | None = None,
        enforce_lot_size: bool = True,
        **extra_kwargs: object,
    ) -> LocalOrder:
        """Idempotent wrapper over submit_local_order returning matching existing orders."""
        return self.submit_local_order(
            client_order_id=client_order_id,
            symbol=symbol,
            market=market,
            currency=currency,
            side=side,
            quantity=quantity,
            price=price,
            reference_price=reference_price,
            quote_ts_utc=quote_ts_utc,
            strategy_id=strategy_id,
            fill_ratio=fill_ratio,
            fee=fee,
            mark_prices=mark_prices,
            fx_table=fx_table,
            enforce_lot_size=enforce_lot_size,
            allow_idempotent_replay=True,
            **extra_kwargs,  # type: ignore[arg-type]
        )

    def _estimate_reserve_fee(
        self,
        *,
        market: Market,
        side: Side,
        price: Decimal,
        quantity: int,
        trade_date: date,
        stamp_exempt: bool,
        use_cost_model: bool,
        flat_fee: Decimal,
    ) -> Decimal:
        if not use_cost_model:
            return flat_fee.quantize(_Q2, rounding=ROUND_HALF_UP)
        bd = self.matching_engine.estimate_order_fees(
            market=market,
            side=side,
            price=price,
            quantity=quantity,
            trade_date=trade_date,
            stamp_exempt=stamp_exempt,
        )
        return bd.total_explicit_fees

    def _record_fill_and_journal(
        self,
        *,
        order: LocalOrder,
        fill_qty: int,
        exec_price: Decimal,
        explicit_fee: Decimal,
        commission: Decimal,
        fixed_fee: Decimal,
        exchange_fee: Decimal,
        settlement_fee: Decimal,
        regulatory_fee: Decimal,
        stamp_duty: Decimal,
        slippage: Decimal,
        price_source: str,
        now: datetime,
        unfreeze_amount: Decimal = Decimal("0.00"),
        unfreeze_shares: int = 0,
    ) -> str:
        """Apply fill to portfolio ledger and insert immutable fill + balanced double-entry rows."""
        lot_before = self.ledger.positions.get(order.symbol)
        basis_before = lot_before.remaining_basis if lot_before is not None else Decimal("0.00")

        realized_delta = self.ledger.apply_fill(
            order.symbol,
            order.market,
            order.currency,
            order.side,
            fill_qty,
            exec_price,
            explicit_fee,
        )

        lot_after = self.ledger.positions.get(order.symbol)
        basis_after = lot_after.remaining_basis if lot_after is not None else Decimal("0.00")

        gross = (Decimal(fill_qty) * exec_price).quantize(_Q2, rounding=ROUND_HALF_UP)
        fee_q = explicit_fee.quantize(_Q2, rounding=ROUND_HALF_UP)
        ccy = order.currency
        fill_id = f"FILL-{uuid4().hex[:16]}"
        tx_group_id = f"TX-FILL-{uuid4().hex[:16]}"

        self._db.execute(
            "INSERT INTO fills (fill_id, client_order_id, account_id, symbol, market, currency, "
            "side, fill_qty, fill_price, commission, fixed_fee, exchange_fee, settlement_fee, "
            "regulatory_fee, stamp_duty, slippage, total_fee, realized_pnl, price_source, "
            "filled_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fill_id,
                order.client_order_id,
                self.account_id,
                order.symbol,
                order.market.value,
                ccy.value,
                order.side.value,
                fill_qty,
                str(exec_price),
                str(commission),
                str(fixed_fee),
                str(exchange_fee),
                str(settlement_fee),
                str(regulatory_fee),
                str(stamp_duty),
                str(slippage),
                str(fee_q),
                str(realized_delta),
                price_source,
                now.isoformat(),
            ),
        )

        if unfreeze_amount > Decimal("0.00"):
            u_amt = min(unfreeze_amount, self.frozen_cash[ccy]).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            if u_amt > Decimal("0.00"):
                self.frozen_cash[ccy] = (self.frozen_cash[ccy] - u_amt).quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
                order.frozen_amount = max(
                    Decimal("0.00"),
                    (order.frozen_amount - u_amt).quantize(_Q2, rounding=ROUND_HALF_UP),
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="CASH_AVAILABLE",
                    currency=ccy,
                    debit=u_amt,
                    credit=Decimal("0.00"),
                    balance_after=(self.available_cash(ccy)).quantize(_Q2, rounding=ROUND_HALF_UP),
                    memo=f"Release frozen cash for fill {order.client_order_id}",
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="CASH_FROZEN",
                    currency=ccy,
                    debit=Decimal("0.00"),
                    credit=u_amt,
                    balance_after=self.frozen_cash[ccy],
                    memo=f"Unfreeze cash on fill {order.client_order_id}",
                    created_at_utc=now,
                )

        if unfreeze_shares > 0 and order.symbol in self.frozen_positions:
            rem_f = max(0, self.frozen_positions[order.symbol] - unfreeze_shares)
            if rem_f == 0:
                self.frozen_positions.pop(order.symbol, None)
            else:
                self.frozen_positions[order.symbol] = rem_f

        avail_after = self.available_cash(ccy)
        if order.side == Side.BUY:
            outflow = (gross + fee_q).quantize(_Q2, rounding=ROUND_HALF_UP)
            self._insert_ledger_entry(
                tx_group_id=tx_group_id,
                client_order_id=order.client_order_id,
                fill_id=fill_id,
                account_code="POSITION_COST",
                currency=ccy,
                debit=gross,
                credit=Decimal("0.00"),
                balance_after=basis_after,
                memo=f"BUY {fill_qty} {order.symbol} @ {exec_price}",
                created_at_utc=now,
            )
            if fee_q > Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="FEES_EXPENSE",
                    currency=ccy,
                    debit=fee_q,
                    credit=Decimal("0.00"),
                    balance_after=self.ledger.total_fees_by_currency[ccy],
                    memo=f"Execution fees for {order.client_order_id}",
                    created_at_utc=now,
                )
            self._insert_ledger_entry(
                tx_group_id=tx_group_id,
                client_order_id=order.client_order_id,
                fill_id=fill_id,
                account_code="CASH_AVAILABLE",
                currency=ccy,
                debit=Decimal("0.00"),
                credit=outflow,
                balance_after=avail_after,
                memo=f"Cash outflow BUY {order.symbol}",
                created_at_utc=now,
            )
        else:
            cost_sold = (basis_before - basis_after).quantize(_Q2, rounding=ROUND_HALF_UP)
            proceeds = (gross - fee_q).quantize(_Q2, rounding=ROUND_HALF_UP)
            gross_pnl = (gross - cost_sold).quantize(_Q2, rounding=ROUND_HALF_UP)
            if proceeds >= Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="CASH_AVAILABLE",
                    currency=ccy,
                    debit=proceeds,
                    credit=Decimal("0.00"),
                    balance_after=avail_after,
                    memo=f"SELL proceeds {fill_qty} {order.symbol} @ {exec_price}",
                    created_at_utc=now,
                )
            else:
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="CASH_AVAILABLE",
                    currency=ccy,
                    debit=Decimal("0.00"),
                    credit=abs(proceeds),
                    balance_after=avail_after,
                    memo=f"SELL net fee outflow {order.symbol}",
                    created_at_utc=now,
                )
            if fee_q > Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="FEES_EXPENSE",
                    currency=ccy,
                    debit=fee_q,
                    credit=Decimal("0.00"),
                    balance_after=self.ledger.total_fees_by_currency[ccy],
                    memo=f"Execution fees for {order.client_order_id}",
                    created_at_utc=now,
                )
            if cost_sold > Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="POSITION_COST",
                    currency=ccy,
                    debit=Decimal("0.00"),
                    credit=cost_sold,
                    balance_after=basis_after,
                    memo=f"Cost basis relieved {order.symbol}",
                    created_at_utc=now,
                )
            if gross_pnl > Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="REALIZED_PNL",
                    currency=ccy,
                    debit=Decimal("0.00"),
                    credit=gross_pnl,
                    balance_after=gross_pnl,
                    memo=f"Realized gain {order.symbol}",
                    created_at_utc=now,
                )
            elif gross_pnl < Decimal("0.00"):
                self._insert_ledger_entry(
                    tx_group_id=tx_group_id,
                    client_order_id=order.client_order_id,
                    fill_id=fill_id,
                    account_code="REALIZED_PNL",
                    currency=ccy,
                    debit=abs(gross_pnl),
                    credit=Decimal("0.00"),
                    balance_after=gross_pnl,
                    memo=f"Realized loss {order.symbol}",
                    created_at_utc=now,
                )

        return fill_id

    def _freeze_for_resting_order(self, order: LocalOrder, amount: Decimal, now: datetime) -> None:
        if order.side == Side.BUY and amount > Decimal("0.00"):
            q_amt = amount.quantize(_Q2, rounding=ROUND_HALF_UP)
            if self.available_cash(order.currency) < q_amt:
                raise ValueError(
                    f"Insufficient available {order.currency.value} cash to freeze {q_amt}"
                )
            self.frozen_cash[order.currency] = (self.frozen_cash[order.currency] + q_amt).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            order.frozen_amount = (order.frozen_amount + q_amt).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            tx_group = f"TX-FREEZE-{uuid4().hex[:12]}"
            self._insert_ledger_entry(
                tx_group_id=tx_group,
                client_order_id=order.client_order_id,
                fill_id=None,
                account_code="CASH_FROZEN",
                currency=order.currency,
                debit=q_amt,
                credit=Decimal("0.00"),
                balance_after=self.frozen_cash[order.currency],
                memo=f"Freeze cash for resting BUY LIMIT {order.client_order_id}",
                created_at_utc=now,
            )
            self._insert_ledger_entry(
                tx_group_id=tx_group,
                client_order_id=order.client_order_id,
                fill_id=None,
                account_code="CASH_AVAILABLE",
                currency=order.currency,
                debit=Decimal("0.00"),
                credit=q_amt,
                balance_after=self.available_cash(order.currency),
                memo=f"Reserve available cash for {order.client_order_id}",
                created_at_utc=now,
            )
        elif order.side == Side.SELL and order.remaining_qty > 0:
            if self.available_position_qty(order.symbol) < order.remaining_qty:
                raise ValueError(
                    f"Insufficient available {order.symbol} shares to freeze {order.remaining_qty}"
                )
            self.frozen_positions[order.symbol] = (
                self.frozen_positions.get(order.symbol, 0) + order.remaining_qty
            )

    def submit_local_order(
        self,
        client_order_id: str,
        symbol: str,
        market: Market,
        currency: Currency,
        side: Side,
        quantity: int,
        price: Decimal,
        reference_price: Decimal,
        quote_ts_utc: datetime,
        strategy_id: str = "manual_sim",
        fill_ratio: Decimal = Decimal("1.0"),
        fee: Decimal = Decimal("1.00"),
        mark_prices: dict[str, Decimal] | None = None,
        fx_table: PitFxRateTable | None = None,
        enforce_lot_size: bool = True,
        allow_idempotent_replay: bool = False,
        order_type: OrderType | str = OrderType.MARKET,
        use_cost_model: bool | None = None,
        available_volume: int | None = None,
        quote_bid: Decimal | None = None,
        quote_ask: Decimal | None = None,
        price_source: str = "LOCAL_SIM",
        lot_size: int | None = None,
        stamp_exempt: bool = False,
        origin_mode: RuntimeMode | str | None = None,
    ) -> LocalOrder:
        """Execute or rest a persisted local simulated order with V3 double-entry ledger."""
        otype = OrderType(str(order_type).upper())
        if origin_mode is not None:
            parsed_origin = (
                origin_mode
                if isinstance(origin_mode, RuntimeMode)
                else parse_runtime_mode(str(origin_mode))
            )
            assert_no_offline_queue_replay(parsed_origin, parse_runtime_mode(self.runtime_mode))

        self._validate_order_inputs(
            client_order_id, market, quantity, fill_ratio, fee, enforce_lot_size, lot_size=lot_size
        )
        effective_use_cost = (
            use_cost_model
            if use_cost_model is not None
            else (
                otype == OrderType.LIMIT
                or available_volume is not None
                or quote_bid is not None
                or quote_ask is not None
            )
        )

        with self._lock:
            if self.frozen and not allow_idempotent_replay:
                raise PermissionError("Local simulation account is frozen.")
            now = datetime.now(UTC)
            with self._write_tx():
                found = self._fetch_order_from_db(client_order_id, any_account=True)
                if found is not None:
                    found_account_id, existing = found
                    if allow_idempotent_replay and found_account_id == self.account_id:
                        if self._idempotent_params_match(
                            existing, symbol, market, currency, side, quantity, price, otype
                        ):
                            self.orders[client_order_id] = existing
                            return existing
                        raise ValueError(
                            f"Idempotency key conflict for client_order_id {client_order_id!r}: "
                            "existing order parameters do not match"
                        )
                    raise ValueError(f"Duplicate client_order_id blocked: {client_order_id!r}")

                if self.frozen:
                    raise PermissionError("Local simulation account is frozen.")

                try:
                    self._db.execute(
                        "INSERT INTO order_intents (client_order_id, account_id, symbol, market, "
                        "currency, side, requested_qty, filled_qty, price, state, strategy_id, "
                        "created_at_utc, reason, order_type, frozen_amount, remaining_qty) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, '', ?, '0.00', ?)",
                        (
                            client_order_id,
                            self.account_id,
                            symbol,
                            market.value,
                            currency.value,
                            side.value,
                            quantity,
                            str(price),
                            LocalOrderState.INTENT.value,
                            strategy_id,
                            now.isoformat(),
                            otype.value,
                            quantity,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        f"Duplicate client_order_id blocked: {client_order_id!r}"
                    ) from exc

                est_fee = (
                    self._estimate_reserve_fee(
                        market=market,
                        side=side,
                        price=price,
                        quantity=quantity,
                        trade_date=now.date(),
                        stamp_exempt=stamp_exempt,
                        use_cost_model=effective_use_cost,
                        flat_fee=fee,
                    )
                    if _is_positive_finite_decimal(price)
                    else Decimal("0.00")
                )

                decision = self.evaluate_local_risk(
                    symbol,
                    market,
                    currency,
                    side,
                    quantity,
                    price,
                    reference_price,
                    quote_ts_utc,
                    now,
                    strategy_id,
                    mark_prices=mark_prices,
                    fx_table=fx_table,
                    enforce_lot_size=enforce_lot_size,
                    estimated_fee=est_fee,
                    lot_size=lot_size,
                )
                if decision.action != RiskAction.APPROVE:
                    ord_obj = LocalOrder(
                        client_order_id,
                        symbol,
                        market,
                        currency,
                        side,
                        quantity,
                        0,
                        price,
                        LocalOrderState.RISK_REJECTED,
                        strategy_id,
                        now,
                        decision.reason,
                        order_type=otype,
                        frozen_amount=Decimal("0.00"),
                        remaining_qty=0,
                    )
                    self.orders[client_order_id] = ord_obj
                    self._update_order(ord_obj)
                    self._persist_account_and_positions()
                    self._log("ORDER_REJECTED", f"{client_order_id}: {decision.reason}")
                    return ord_obj

                ord_obj = LocalOrder(
                    client_order_id=client_order_id,
                    symbol=symbol,
                    market=market,
                    currency=currency,
                    side=side,
                    requested_qty=quantity,
                    filled_qty=0,
                    limit_or_ref_price=price,
                    state=LocalOrderState.INTENT,
                    strategy_id=strategy_id,
                    created_at_utc=now,
                    reason="",
                    order_type=otype,
                    frozen_amount=Decimal("0.00"),
                    remaining_qty=quantity,
                )

                if otype == OrderType.LIMIT:
                    quote = QuoteTick(
                        symbol=symbol,
                        market=market,
                        currency=currency,
                        bid=quote_bid,
                        ask=quote_ask,
                        last_price=reference_price,
                        available_volume=available_volume,
                        quote_ts_utc=quote_ts_utc,
                        price_source=price_source,
                        lot_size=lot_size,
                        stamp_exempt=stamp_exempt,
                    )
                    match_res = self.matching_engine.match_order(
                        symbol=symbol,
                        market=market,
                        side=side,
                        order_type=OrderType.LIMIT,
                        remaining_qty=quantity,
                        limit_or_ref_price=price,
                        quote=quote,
                        trade_date=now.date(),
                    )
                    if match_res.matched and match_res.fill_qty > 0:
                        if effective_use_cost:
                            exec_px = match_res.effective_fill_price
                            exp_fee = match_res.total_explicit_fee
                            comm = match_res.commission
                            fix_f = match_res.fixed_fee
                            exch_f = match_res.exchange_fee
                            settle_f = match_res.settlement_fee
                            reg_f = match_res.regulatory_fee
                            stamp_f = match_res.stamp_duty
                            slip_f = match_res.slippage
                        else:
                            exec_px = price
                            exp_fee = fee
                            comm = fee
                            fix_f = Decimal("0.00")
                            exch_f = Decimal("0.00")
                            settle_f = Decimal("0.00")
                            reg_f = Decimal("0.00")
                            stamp_f = Decimal("0.00")
                            slip_f = Decimal("0.00")

                        self._record_fill_and_journal(
                            order=ord_obj,
                            fill_qty=match_res.fill_qty,
                            exec_price=exec_px,
                            explicit_fee=exp_fee,
                            commission=comm,
                            fixed_fee=fix_f,
                            exchange_fee=exch_f,
                            settlement_fee=settle_f,
                            regulatory_fee=reg_f,
                            stamp_duty=stamp_f,
                            slippage=slip_f,
                            price_source=match_res.price_source,
                            now=now,
                        )
                        ord_obj.filled_qty = match_res.fill_qty
                        ord_obj.remaining_qty = quantity - match_res.fill_qty
                        if ord_obj.remaining_qty == 0:
                            ord_obj.state = LocalOrderState.FILLED
                            ord_obj.reason = "local_limit_matched"
                        else:
                            ord_obj.state = LocalOrderState.PARTIALLY_FILLED
                            ord_obj.reason = "local_limit_partial_resting"
                            rem_fee = self._estimate_reserve_fee(
                                market=market,
                                side=side,
                                price=price,
                                quantity=ord_obj.remaining_qty,
                                trade_date=now.date(),
                                stamp_exempt=stamp_exempt,
                                use_cost_model=effective_use_cost,
                                flat_fee=fee,
                            )
                            reserve = (Decimal(ord_obj.remaining_qty) * price + rem_fee).quantize(
                                _Q2, rounding=ROUND_HALF_UP
                            )
                            self._freeze_for_resting_order(ord_obj, reserve, now)
                    else:
                        ord_obj.state = LocalOrderState.SUBMITTED_LOCAL
                        ord_obj.reason = f"resting_limit:{match_res.reason}"
                        reserve = (Decimal(quantity) * price + est_fee).quantize(
                            _Q2, rounding=ROUND_HALF_UP
                        )
                        self._freeze_for_resting_order(ord_obj, reserve, now)
                else:
                    # MARKET order path
                    if effective_use_cost:
                        quote = QuoteTick(
                            symbol=symbol,
                            market=market,
                            currency=currency,
                            bid=quote_bid,
                            ask=quote_ask,
                            last_price=reference_price,
                            available_volume=available_volume,
                            quote_ts_utc=quote_ts_utc,
                            price_source=price_source,
                            lot_size=lot_size,
                            stamp_exempt=stamp_exempt,
                        )
                        desired = int(
                            (Decimal(quantity) * fill_ratio).to_integral_value(ROUND_HALF_UP)
                        )
                        match_res = (
                            self.matching_engine.match_order(
                                symbol=symbol,
                                market=market,
                                side=side,
                                order_type=OrderType.MARKET,
                                remaining_qty=desired,
                                limit_or_ref_price=price,
                                quote=quote,
                                trade_date=now.date(),
                            )
                            if desired > 0
                            else MatchResult(
                                False,
                                0,
                                quantity,
                                Decimal("0.0000"),
                                Decimal("0.0000"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                Decimal("0.00"),
                                price_source,
                                "ZERO_FILL",
                            )
                        )
                        fill_qty = match_res.fill_qty
                        if fill_qty <= 0:
                            ord_obj.state = LocalOrderState.CANCELLED
                            ord_obj.remaining_qty = 0
                            ord_obj.reason = "zero_fill_cancelled"
                        else:
                            self._record_fill_and_journal(
                                order=ord_obj,
                                fill_qty=fill_qty,
                                exec_price=match_res.effective_fill_price,
                                explicit_fee=match_res.total_explicit_fee,
                                commission=match_res.commission,
                                fixed_fee=match_res.fixed_fee,
                                exchange_fee=match_res.exchange_fee,
                                settlement_fee=match_res.settlement_fee,
                                regulatory_fee=match_res.regulatory_fee,
                                stamp_duty=match_res.stamp_duty,
                                slippage=match_res.slippage,
                                price_source=match_res.price_source,
                                now=now,
                            )
                            ord_obj.filled_qty = fill_qty
                            ord_obj.remaining_qty = quantity - fill_qty
                            ord_obj.state = (
                                LocalOrderState.FILLED
                                if fill_qty == quantity
                                else LocalOrderState.PARTIALLY_FILLED
                            )
                            ord_obj.reason = "local_sim_matched"
                    else:
                        fill_qty = int(
                            (Decimal(quantity) * fill_ratio).to_integral_value(ROUND_HALF_UP)
                        )
                        if fill_qty <= 0:
                            ord_obj.state = LocalOrderState.CANCELLED
                            ord_obj.remaining_qty = 0
                            ord_obj.reason = "zero_fill_cancelled"
                        else:
                            self._record_fill_and_journal(
                                order=ord_obj,
                                fill_qty=fill_qty,
                                exec_price=price,
                                explicit_fee=fee,
                                commission=fee,
                                fixed_fee=Decimal("0.00"),
                                exchange_fee=Decimal("0.00"),
                                settlement_fee=Decimal("0.00"),
                                regulatory_fee=Decimal("0.00"),
                                stamp_duty=Decimal("0.00"),
                                slippage=Decimal("0.00"),
                                price_source=price_source,
                                now=now,
                            )
                            ord_obj.filled_qty = fill_qty
                            ord_obj.remaining_qty = quantity - fill_qty
                            ord_obj.state = (
                                LocalOrderState.FILLED
                                if fill_qty == quantity
                                else LocalOrderState.PARTIALLY_FILLED
                            )
                            ord_obj.reason = "local_sim_matched"

                if ord_obj.filled_qty > 0 and _is_positive_finite_decimal(price):
                    post_nav = self._compute_nav_base(
                        as_of_utc=now,
                        order_currency=currency,
                        order_symbol=symbol,
                        order_price=price,
                        mark_prices=mark_prices,
                        fx_table=fx_table,
                    )
                    self._compute_and_update_risk_ratios(post_nav, now.date(), allow_update=True)

                self.orders[client_order_id] = ord_obj
                self._update_order(ord_obj)
                self._persist_account_and_positions()
                self._log(
                    "ORDER_MATCHED" if ord_obj.filled_qty > 0 else "ORDER_SUBMITTED",
                    f"{client_order_id} {otype.value} {side.value} "
                    f"{ord_obj.filled_qty}/{quantity} @ {price}",
                )
                return ord_obj

    def cancel_order(self, client_order_id: str) -> LocalOrder:
        """Cancel a resting or partially filled order and release frozen cash or shares."""
        with self._lock:
            order = self.get_order(client_order_id)
            if order is None:
                raise KeyError(f"Order not found: {client_order_id}")
            if order.state not in (
                LocalOrderState.SUBMITTED_LOCAL,
                LocalOrderState.PARTIALLY_FILLED,
            ):
                raise ValueError(
                    f"Order {client_order_id} in state {order.state.value} cannot be cancelled"
                )
            now = datetime.now(UTC)
            with self._write_tx():
                if order.side == Side.BUY and order.frozen_amount > Decimal("0.00"):
                    rel_amt = min(order.frozen_amount, self.frozen_cash[order.currency]).quantize(
                        _Q2, rounding=ROUND_HALF_UP
                    )
                    if rel_amt > Decimal("0.00"):
                        self.frozen_cash[order.currency] = (
                            self.frozen_cash[order.currency] - rel_amt
                        ).quantize(_Q2, rounding=ROUND_HALF_UP)
                        tx_group = f"TX-CANCEL-{uuid4().hex[:12]}"
                        self._insert_ledger_entry(
                            tx_group_id=tx_group,
                            client_order_id=order.client_order_id,
                            fill_id=None,
                            account_code="CASH_AVAILABLE",
                            currency=order.currency,
                            debit=rel_amt,
                            credit=Decimal("0.00"),
                            balance_after=self.available_cash(order.currency),
                            memo=f"Release frozen cash on cancel {order.client_order_id}",
                            created_at_utc=now,
                        )
                        self._insert_ledger_entry(
                            tx_group_id=tx_group,
                            client_order_id=order.client_order_id,
                            fill_id=None,
                            account_code="CASH_FROZEN",
                            currency=order.currency,
                            debit=Decimal("0.00"),
                            credit=rel_amt,
                            balance_after=self.frozen_cash[order.currency],
                            memo=f"Unfreeze cash on cancel {order.client_order_id}",
                            created_at_utc=now,
                        )
                    order.frozen_amount = Decimal("0.00")
                elif order.side == Side.SELL and order.remaining_qty > 0:
                    cur_f = self.frozen_positions.get(order.symbol, 0)
                    new_f = max(0, cur_f - order.remaining_qty)
                    if new_f == 0:
                        self.frozen_positions.pop(order.symbol, None)
                    else:
                        self.frozen_positions[order.symbol] = new_f

                order.remaining_qty = 0
                order.state = LocalOrderState.CANCELLED
                order.reason = "cancelled_by_user"
                self.orders[order.client_order_id] = order
                self._update_order(order)
                self._persist_account_and_positions()
                self._log("ORDER_CANCELLED", f"Cancelled {client_order_id}")
                return order

    def match_resting_orders(
        self,
        quotes: dict[str, QuoteTick | dict[str, object]],
        fx_table: PitFxRateTable | None = None,
        *,
        use_cost_model: bool = True,
    ) -> list[dict[str, object]]:
        """Deterministically match resting LIMIT orders against incoming market quotes."""
        with self._lock:
            now = datetime.now(UTC)
            fills_out: list[dict[str, object]] = []
            remaining_vol: dict[str, int | None] = {}

            resting = sorted(
                (
                    o
                    for o in self.orders.values()
                    if o.order_type == OrderType.LIMIT
                    and o.state
                    in (LocalOrderState.SUBMITTED_LOCAL, LocalOrderState.PARTIALLY_FILLED)
                    and o.remaining_qty > 0
                ),
                key=lambda o: (o.created_at_utc, o.client_order_id),
            )

            for order in resting:
                raw_q = quotes.get(order.symbol)
                if raw_q is None:
                    continue
                if isinstance(raw_q, QuoteTick):
                    tick = raw_q
                else:
                    bid_v = raw_q.get("bid")
                    ask_v = raw_q.get("ask")
                    last_v = raw_q.get("last_price")
                    vol_v = raw_q.get("available_volume")
                    lot_v = raw_q.get("lot_size")
                    tick = QuoteTick(
                        symbol=order.symbol,
                        market=order.market,
                        currency=order.currency,
                        bid=Decimal(str(bid_v)) if bid_v is not None else None,
                        ask=Decimal(str(ask_v)) if ask_v is not None else None,
                        last_price=Decimal(str(last_v)) if last_v is not None else None,
                        available_volume=int(str(vol_v)) if vol_v is not None else None,
                        quote_ts_utc=now,
                        price_source=str(raw_q.get("price_source", "MARKET_QUOTE")),
                        lot_size=int(str(lot_v)) if lot_v is not None else None,
                        stamp_exempt=bool(raw_q.get("stamp_exempt", False)),
                    )

                if order.symbol not in remaining_vol:
                    remaining_vol[order.symbol] = tick.available_volume
                sym_vol = remaining_vol[order.symbol]
                if sym_vol is not None and sym_vol <= 0:
                    continue
                eff_tick = QuoteTick(
                    symbol=tick.symbol,
                    market=tick.market,
                    currency=tick.currency,
                    bid=tick.bid,
                    ask=tick.ask,
                    last_price=tick.last_price,
                    available_volume=sym_vol,
                    quote_ts_utc=tick.quote_ts_utc,
                    price_source=tick.price_source,
                    lot_size=tick.lot_size,
                    stamp_exempt=tick.stamp_exempt,
                )

                match_res = self.matching_engine.match_order(
                    symbol=order.symbol,
                    market=order.market,
                    side=order.side,
                    order_type=OrderType.LIMIT,
                    remaining_qty=order.remaining_qty,
                    limit_or_ref_price=order.limit_or_ref_price,
                    quote=eff_tick,
                    trade_date=now.date(),
                )
                if not match_res.matched or match_res.fill_qty <= 0:
                    continue

                with self._write_tx():
                    exec_px = (
                        match_res.effective_fill_price
                        if use_cost_model
                        else order.limit_or_ref_price
                    )
                    exp_fee = match_res.total_explicit_fee if use_cost_model else Decimal("0.00")
                    gross = (Decimal(match_res.fill_qty) * exec_px).quantize(
                        _Q2, rounding=ROUND_HALF_UP
                    )
                    rem_after = order.remaining_qty - match_res.fill_qty

                    unfreeze_amt = Decimal("0.00")
                    unfreeze_shares = 0
                    if order.side == Side.BUY:
                        outflow = (gross + exp_fee).quantize(_Q2, rounding=ROUND_HALF_UP)
                        if rem_after == 0:
                            unfreeze_amt = order.frozen_amount
                        else:
                            unfreeze_amt = min(order.frozen_amount, outflow)
                        avail_after_release = self.available_cash(order.currency) + unfreeze_amt
                        if avail_after_release < outflow:
                            continue
                    else:
                        unfreeze_shares = match_res.fill_qty

                    fill_id = self._record_fill_and_journal(
                        order=order,
                        fill_qty=match_res.fill_qty,
                        exec_price=exec_px,
                        explicit_fee=exp_fee,
                        commission=match_res.commission if use_cost_model else Decimal("0.00"),
                        fixed_fee=match_res.fixed_fee if use_cost_model else Decimal("0.00"),
                        exchange_fee=match_res.exchange_fee if use_cost_model else Decimal("0.00"),
                        settlement_fee=(
                            match_res.settlement_fee if use_cost_model else Decimal("0.00")
                        ),
                        regulatory_fee=(
                            match_res.regulatory_fee if use_cost_model else Decimal("0.00")
                        ),
                        stamp_duty=match_res.stamp_duty if use_cost_model else Decimal("0.00"),
                        slippage=match_res.slippage if use_cost_model else Decimal("0.00"),
                        price_source=match_res.price_source,
                        now=now,
                        unfreeze_amount=unfreeze_amt,
                        unfreeze_shares=unfreeze_shares,
                    )

                    order.filled_qty += match_res.fill_qty
                    order.remaining_qty = rem_after
                    if rem_after == 0:
                        order.state = LocalOrderState.FILLED
                        order.reason = "resting_limit_filled"
                    else:
                        order.state = LocalOrderState.PARTIALLY_FILLED
                        order.reason = "resting_limit_partial"

                    if sym_vol is not None:
                        remaining_vol[order.symbol] = max(0, sym_vol - match_res.fill_qty)

                    if fx_table is not None or (
                        order.currency == self.ledger.base_currency
                        and all(
                            lot.currency == self.ledger.base_currency
                            for lot in self.ledger.positions.values()
                            if lot.quantity > 0
                        )
                    ):
                        post_nav = self._compute_nav_base(
                            as_of_utc=now,
                            order_currency=order.currency,
                            order_symbol=order.symbol,
                            order_price=exec_px,
                            fx_table=fx_table,
                        )
                        self._compute_and_update_risk_ratios(
                            post_nav, now.date(), allow_update=True
                        )

                    self._update_order(order)
                    self._persist_account_and_positions()
                    self._log(
                        "RESTING_ORDER_MATCHED",
                        f"{order.client_order_id} {order.side.value} "
                        f"{match_res.fill_qty} @ {exec_px}",
                    )
                    fills_out.append(
                        {
                            "fill_id": fill_id,
                            "client_order_id": order.client_order_id,
                            "symbol": order.symbol,
                            "side": order.side.value,
                            "fill_qty": match_res.fill_qty,
                            "fill_price": str(exec_px),
                            "total_fee": str(exp_fee),
                            "state": order.state.value,
                            "remaining_qty": order.remaining_qty,
                        }
                    )
            return fills_out

    def convert_fx(
        self,
        from_ccy: Currency,
        to_ccy: Currency,
        amount: Decimal,
        fx_rate: Decimal,
        fx_source: str = "MANUAL_FX",
    ) -> dict[str, object]:
        """Convert available cash between USD and HKD with balanced FX_CLEARING entries."""
        if from_ccy == to_ccy:
            raise ValueError("from_ccy and to_ccy must be different currencies")
        if not _is_positive_finite_decimal(amount):
            raise ValueError(f"FX conversion amount must be positive, got {amount!r}")
        if not _is_positive_finite_decimal(fx_rate):
            raise ValueError(f"fx_rate must be positive, got {fx_rate!r}")
        if not fx_source.strip():
            raise ValueError("fx_source must not be empty")

        q_in = amount.quantize(_Q2, rounding=ROUND_HALF_UP)
        q_out = (q_in * fx_rate).quantize(_Q2, rounding=ROUND_HALF_UP)
        if q_out <= Decimal("0.00"):
            raise ValueError("Converted FX amount rounds to 0.00")

        now = datetime.now(UTC)
        with self._lock:
            avail_from = self.available_cash(from_ccy)
            if avail_from < q_in:
                raise ValueError(
                    f"Insufficient available {from_ccy.value} cash: need {q_in}, have {avail_from}"
                )
            tx_group = f"TX-FX-{uuid4().hex[:14]}"
            with self._write_tx():
                self.ledger.cash[from_ccy] = (self.ledger.cash[from_ccy] - q_in).quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
                self.ledger.cash[to_ccy] = (self.ledger.cash[to_ccy] + q_out).quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
                # Keep MultiCurrencyPortfolioLedger conservation replay exact across FX transfer.
                self.ledger._events.append(
                    _LedgerEvent(kind="DEPOSIT", currency=from_ccy, price_or_value=-q_in)
                )
                self.ledger._events.append(
                    _LedgerEvent(kind="DEPOSIT", currency=to_ccy, price_or_value=q_out)
                )

                avail_from_after = self.available_cash(from_ccy)
                avail_to_after = self.available_cash(to_ccy)
                memo = f"FX convert {q_in} {from_ccy.value} -> {q_out} {to_ccy.value} ({fx_source})"

                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="FX_CLEARING",
                    currency=from_ccy,
                    debit=q_in,
                    credit=Decimal("0.00"),
                    balance_after=q_in,
                    memo=memo,
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CASH_AVAILABLE",
                    currency=from_ccy,
                    debit=Decimal("0.00"),
                    credit=q_in,
                    balance_after=avail_from_after,
                    memo=memo,
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="CASH_AVAILABLE",
                    currency=to_ccy,
                    debit=q_out,
                    credit=Decimal("0.00"),
                    balance_after=avail_to_after,
                    memo=memo,
                    created_at_utc=now,
                )
                self._insert_ledger_entry(
                    tx_group_id=tx_group,
                    client_order_id=None,
                    fill_id=None,
                    account_code="FX_CLEARING",
                    currency=to_ccy,
                    debit=Decimal("0.00"),
                    credit=q_out,
                    balance_after=Decimal("0.00"),
                    memo=memo,
                    created_at_utc=now,
                )
                self._persist_account_and_positions()
                self._log("FX_CONVERSION", memo)
                return {
                    "tx_group_id": tx_group,
                    "from_currency": from_ccy.value,
                    "to_currency": to_ccy.value,
                    "amount_in": str(q_in),
                    "amount_out": str(q_out),
                    "fx_rate": str(fx_rate),
                    "fx_source": fx_source,
                    "cash_after": {
                        Currency.USD.value: str(self.ledger.cash[Currency.USD]),
                        Currency.HKD.value: str(self.ledger.cash[Currency.HKD]),
                    },
                }

    def get_fills(
        self, client_order_id: str | None = None, limit: int = 200
    ) -> list[dict[str, object]]:
        """Query immutable fill records ordered chronologically."""
        with self._lock:
            if client_order_id is not None:
                rows = self._db.execute(
                    "SELECT fill_id, client_order_id, symbol, market, currency, side, "
                    "fill_qty, fill_price, commission, fixed_fee, exchange_fee, settlement_fee, "
                    "regulatory_fee, stamp_duty, slippage, total_fee, realized_pnl, price_source, "
                    "filled_at_utc FROM fills WHERE account_id = ? AND client_order_id = ? "
                    "ORDER BY filled_at_utc ASC LIMIT ?",
                    (self.account_id, client_order_id, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT fill_id, client_order_id, symbol, market, currency, side, "
                    "fill_qty, fill_price, commission, fixed_fee, exchange_fee, settlement_fee, "
                    "regulatory_fee, stamp_duty, slippage, total_fee, realized_pnl, price_source, "
                    "filled_at_utc FROM fills WHERE account_id = ? "
                    "ORDER BY filled_at_utc ASC LIMIT ?",
                    (self.account_id, limit),
                ).fetchall()
            return [
                {
                    "fill_id": str(r[0]),
                    "client_order_id": str(r[1]),
                    "symbol": str(r[2]),
                    "market": str(r[3]),
                    "currency": str(r[4]),
                    "side": str(r[5]),
                    "fill_qty": int(str(r[6])),
                    "fill_price": str(r[7]),
                    "commission": str(r[8]),
                    "fixed_fee": str(r[9]),
                    "exchange_fee": str(r[10]),
                    "settlement_fee": str(r[11]),
                    "regulatory_fee": str(r[12]),
                    "stamp_duty": str(r[13]),
                    "slippage": str(r[14]),
                    "total_fee": str(r[15]),
                    "realized_pnl": str(r[16]),
                    "price_source": str(r[17]),
                    "filled_at_utc": str(r[18]),
                }
                for r in rows
            ]

    def get_ledger_entries(
        self, tx_group_id: str | None = None, limit: int = 500
    ) -> list[dict[str, object]]:
        """Query double-entry journal rows."""
        with self._lock:
            if tx_group_id is not None:
                rows = self._db.execute(
                    "SELECT entry_id, tx_group_id, client_order_id, fill_id, account_code, "
                    "currency, debit, credit, balance_after, memo, created_at_utc "
                    "FROM ledger_entries WHERE account_id = ? AND tx_group_id = ? "
                    "ORDER BY rowid ASC LIMIT ?",
                    (self.account_id, tx_group_id, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT entry_id, tx_group_id, client_order_id, fill_id, account_code, "
                    "currency, debit, credit, balance_after, memo, created_at_utc "
                    "FROM ledger_entries WHERE account_id = ? "
                    "ORDER BY rowid ASC LIMIT ?",
                    (self.account_id, limit),
                ).fetchall()
            return [
                {
                    "entry_id": str(r[0]),
                    "tx_group_id": str(r[1]),
                    "client_order_id": str(r[2]) if r[2] is not None else None,
                    "fill_id": str(r[3]) if r[3] is not None else None,
                    "account_code": str(r[4]),
                    "currency": str(r[5]),
                    "debit": str(r[6]),
                    "credit": str(r[7]),
                    "balance_after": str(r[8]),
                    "memo": str(r[9]),
                    "created_at_utc": str(r[10]),
                }
                for r in rows
            ]

    def get_nav_history(self, limit: int = 500) -> list[dict[str, object]]:
        """Query persisted timestamped NAV snapshots."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, timestamp_utc, base_currency, fx_rate, fx_source, "
                "cash_available_base, cash_frozen_base, market_value_base, unrealized_pnl_base, "
                "realized_pnl_base, total_fees_base, nav_base, accounting_error, price_basis "
                "FROM nav_history WHERE account_id = ? ORDER BY id ASC LIMIT ?",
                (self.account_id, limit),
            ).fetchall()
            return [
                {
                    "id": int(str(r[0])),
                    "timestamp_utc": str(r[1]),
                    "base_currency": str(r[2]),
                    "fx_rate": str(r[3]),
                    "fx_source": str(r[4]),
                    "cash_available_base": str(r[5]),
                    "cash_frozen_base": str(r[6]),
                    "market_value_base": str(r[7]),
                    "unrealized_pnl_base": str(r[8]),
                    "realized_pnl_base": str(r[9]),
                    "total_fees_base": str(r[10]),
                    "nav_base": str(r[11]),
                    "accounting_error": str(r[12]),
                    "price_basis": str(r[13]),
                }
                for r in rows
            ]

    def record_nav_snapshot(
        self,
        mark_prices: dict[str, Decimal],
        fx_table: PitFxRateTable | None = None,
        price_basis: str = "MARKET_QUOTE",
    ) -> dict[str, object]:
        """Compute MTM valuation + conservation check and persist a row into nav_history."""
        with self._lock:
            now = datetime.now(UTC)
            fx = fx_table or self.initial_fx_table or PitFxRateTable()
            base_ccy = self.ledger.base_currency
            resolved_marks: dict[str, Decimal] = {}
            basis_tags = [price_basis]
            stale = False
            for sym, lot in self.ledger.positions.items():
                if lot.quantity > 0:
                    if sym in mark_prices:
                        resolved_marks[sym] = mark_prices[sym]
                    else:
                        resolved_marks[sym] = lot.avg_cost
                        stale = True
            if stale and "STALE_MARK" not in price_basis:
                basis_tags.append("STALE_MARK")
            effective_basis = "+".join(basis_tags)

            snap = self.ledger.snapshot(now, now.date(), resolved_marks, fx)
            rates: dict[Currency, Decimal] = {base_ccy: Decimal("1.000000")}
            fx_rate_display = "1.000000"
            fx_sources: set[str] = set()
            for ccy in (Currency.USD, Currency.HKD):
                if ccy == base_ccy:
                    continue
                if (
                    self.ledger.cash.get(ccy, Decimal("0.00")) > Decimal("0.00")
                    or self.ledger.total_fees_by_currency.get(ccy, Decimal("0.00"))
                    > Decimal("0.00")
                    or any(
                        lot.currency == ccy
                        and (lot.quantity > 0 or lot.realized_pnl != Decimal("0.00"))
                        for lot in self.ledger.positions.values()
                    )
                ):
                    q = fx.get_quote(ccy, base_ccy, now)
                    rates[ccy] = q.rate
                    fx_rate_display = str(q.rate)
                    fx_sources.add(q.source)

            cash_avail_base = Decimal("0.00")
            cash_frozen_base = Decimal("0.00")
            total_fees_base = Decimal("0.00")
            for ccy in (Currency.USD, Currency.HKD):
                rate = rates.get(ccy, Decimal("1.000000"))
                cash_avail_base += (self.available_cash(ccy) * rate).quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
                cash_frozen_base += (self.frozen_cash.get(ccy, Decimal("0.00")) * rate).quantize(
                    _Q2, rounding=ROUND_HALF_UP
                )
                total_fees_base += (
                    self.ledger.total_fees_by_currency.get(ccy, Decimal("0.00")) * rate
                ).quantize(_Q2, rounding=ROUND_HALF_UP)

            unrealized_base = Decimal("0.00")
            realized_base = Decimal("0.00")
            for sym, lot in self.ledger.positions.items():
                rate = rates.get(lot.currency, Decimal("1.000000"))
                realized_base += (lot.realized_pnl * rate).quantize(_Q2, rounding=ROUND_HALF_UP)
                if lot.quantity > 0:
                    mv_local = (Decimal(lot.quantity) * resolved_marks[sym]).quantize(
                        _Q2, rounding=ROUND_HALF_UP
                    )
                    unr_local = (mv_local - lot.remaining_basis).quantize(
                        _Q2, rounding=ROUND_HALF_UP
                    )
                    unrealized_base += (unr_local * rate).quantize(_Q2, rounding=ROUND_HALF_UP)

            fx_source_str = "+".join(sorted(fx_sources)) if fx_sources else snap.fx_source
            nav_base = (cash_avail_base + cash_frozen_base + snap.market_value_base).quantize(
                _Q2, rounding=ROUND_HALF_UP
            )
            with self._write_tx():
                self._db.execute(
                    "INSERT INTO nav_history (account_id, timestamp_utc, base_currency, fx_rate, "
                    "fx_source, cash_available_base, cash_frozen_base, market_value_base, "
                    "unrealized_pnl_base, realized_pnl_base, total_fees_base, nav_base, "
                    "accounting_error, price_basis) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        self.account_id,
                        now.isoformat(),
                        base_ccy.value,
                        fx_rate_display,
                        fx_source_str,
                        str(cash_avail_base),
                        str(cash_frozen_base),
                        str(snap.market_value_base),
                        str(unrealized_base),
                        str(realized_base),
                        str(total_fees_base),
                        str(nav_base),
                        str(snap.accounting_error),
                        effective_basis,
                    ),
                )
            return {
                "timestamp_utc": now.isoformat(),
                "base_currency": base_ccy.value,
                "fx_rate": fx_rate_display,
                "fx_source": fx_source_str,
                "cash_available_base": str(cash_avail_base),
                "cash_frozen_base": str(cash_frozen_base),
                "market_value_base": str(snap.market_value_base),
                "unrealized_pnl_base": str(unrealized_base),
                "realized_pnl_base": str(realized_base),
                "total_fees_base": str(total_fees_base),
                "nav_base": str(nav_base),
                "accounting_error": str(snap.accounting_error),
                "price_basis": effective_basis,
            }

    def verify_double_entry_invariants(self) -> dict[str, object]:
        """Assert SUM(debit)==SUM(credit) per (tx_group_id, currency), non-negativity & cash eq."""
        with self._lock:
            rows = self._db.execute(
                "SELECT tx_group_id, currency, debit, credit FROM ledger_entries "
                "WHERE account_id = ?",
                (self.account_id,),
            ).fetchall()
            grouped: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
            for r in rows:
                key = (str(r[0]), str(r[1]))
                d_prev, c_prev = grouped.get(key, (Decimal("0.00"), Decimal("0.00")))
                grouped[key] = (
                    (d_prev + Decimal(str(r[2]))).quantize(_Q2, rounding=ROUND_HALF_UP),
                    (c_prev + Decimal(str(r[3]))).quantize(_Q2, rounding=ROUND_HALF_UP),
                )
            for (tx_grp, ccy_str), (tot_d, tot_c) in grouped.items():
                if tot_d != tot_c:
                    raise AssertionError(
                        f"Unbalanced double-entry tx_group {tx_grp} ({ccy_str}): "
                        f"debit={tot_d} != credit={tot_c}"
                    )

            acct_row = self._db.execute(
                "SELECT usd_cash, hkd_cash, usd_frozen, hkd_frozen "
                "FROM account_state WHERE account_id = ?",
                (self.account_id,),
            ).fetchone()
            if acct_row is None:
                raise AssertionError(f"Missing account_state row for {self.account_id}")

            db_cash = {
                Currency.USD: Decimal(str(acct_row[0])).quantize(_Q2, rounding=ROUND_HALF_UP),
                Currency.HKD: Decimal(str(acct_row[1])).quantize(_Q2, rounding=ROUND_HALF_UP),
            }
            db_frozen = {
                Currency.USD: Decimal(str(acct_row[2])).quantize(_Q2, rounding=ROUND_HALF_UP),
                Currency.HKD: Decimal(str(acct_row[3])).quantize(_Q2, rounding=ROUND_HALF_UP),
            }

            ledger_avail_map: dict[str, str] = {}
            ledger_frozen_map: dict[str, str] = {}
            account_total_map: dict[str, str] = {}
            for ccy in (Currency.USD, Currency.HKD):
                total_c = db_cash[ccy]
                frozen_c = db_frozen[ccy]
                avail_c = (total_c - frozen_c).quantize(_Q2, rounding=ROUND_HALF_UP)
                if frozen_c < Decimal("0.00"):
                    raise AssertionError(f"Negative frozen cash in {ccy.value}: {frozen_c}")
                if avail_c < Decimal("0.00"):
                    raise AssertionError(f"Negative available cash in {ccy.value}: {avail_c}")

                led_avail = self._ledger_account_balance("CASH_AVAILABLE", ccy)
                led_frozen = self._ledger_account_balance("CASH_FROZEN", ccy)
                if led_avail != avail_c:
                    raise AssertionError(
                        f"Ledger CASH_AVAILABLE mismatch for {ccy.value}: "
                        f"ledger={led_avail} != account_available={avail_c}"
                    )
                if led_frozen != frozen_c:
                    raise AssertionError(
                        f"Ledger CASH_FROZEN mismatch for {ccy.value}: "
                        f"ledger={led_frozen} != account_frozen={frozen_c}"
                    )
                if (led_avail + led_frozen).quantize(_Q2, rounding=ROUND_HALF_UP) != total_c:
                    raise AssertionError(
                        f"Ledger cash total mismatch for {ccy.value}: "
                        f"{led_avail + led_frozen} != {total_c}"
                    )
                ledger_avail_map[ccy.value] = str(led_avail)
                ledger_frozen_map[ccy.value] = str(led_frozen)
                account_total_map[ccy.value] = str(total_c)

            for sym, lot in self.ledger.positions.items():
                f_qty = self.frozen_positions.get(sym, 0)
                if lot.quantity < 0 or f_qty < 0 or (lot.quantity - f_qty) < 0:
                    raise AssertionError(
                        f"Invalid position quantities for {sym}: "
                        f"held={lot.quantity}, frozen={f_qty}"
                    )

            return {
                "balanced": True,
                "tx_groups_checked": len(grouped),
                "ledger_available_cash": ledger_avail_map,
                "ledger_frozen_cash": ledger_frozen_map,
                "account_total_cash": account_total_map,
            }

    def mark_unknown_and_freeze(self, client_order_id: str) -> None:
        with self._write_tx():
            if client_order_id in self.orders:
                self.orders[client_order_id].state = LocalOrderState.UNKNOWN_FROZEN
                self._update_order(self.orders[client_order_id])
            self.frozen = True
            self._persist_account_and_positions()
            self._log(
                "UNKNOWN_ORDER_FREEZE", f"Frozen account due to unknown order {client_order_id}"
            )

    def reconcile(
        self, prices: dict[str, Decimal], fx_table: PitFxRateTable | None = None
    ) -> dict[str, object]:
        with self._lock:
            now = datetime.now(UTC)
            snap = self.ledger.snapshot(
                now, now.date(), prices, fx_table or self.initial_fx_table or PitFxRateTable()
            )
            self._compute_and_update_risk_ratios(snap.nav_base, now.date(), allow_update=True)
            self._persist_account_and_positions()
            invariants = self.verify_double_entry_invariants()
            return {
                "mode": self.runtime_mode,
                "account_id": self.account_id,
                "persisted": self.db_path is not None,
                "frozen": self.frozen,
                "kill_switch_active": self.risk_engine.kill_switch_active,
                "reconciled": (
                    snap.accounting_error == Decimal("0.00") and bool(invariants["balanced"])
                ),
                "accounting_error": str(snap.accounting_error),
                "double_entry_balanced": bool(invariants["balanced"]),
                "nav_base": str(snap.nav_base),
                "cash": snap.cash_by_currency,
                "frozen_cash": {k.value: str(v) for k, v in self.frozen_cash.items()},
                "available_cash": {
                    ccy.value: str(self.available_cash(ccy)) for ccy in (Currency.USD, Currency.HKD)
                },
                "positions": {
                    k: {
                        "qty": v.quantity,
                        "frozen_qty": self.frozen_positions.get(k, 0),
                        "avg_cost": str(v.avg_cost),
                    }
                    for k, v in self.ledger.positions.items()
                    if v.quantity > 0
                },
                "order_count": len(self.orders),
            }

    def _update_order(self, order: LocalOrder) -> None:
        with self._write_tx():
            self._db.execute(
                "UPDATE order_intents SET filled_qty = ?, state = ?, reason = ?, "
                "order_type = ?, frozen_amount = ?, remaining_qty = ? "
                "WHERE client_order_id = ?",
                (
                    order.filled_qty,
                    order.state.value,
                    order.reason,
                    order.order_type.value,
                    str(order.frozen_amount),
                    order.remaining_qty,
                    order.client_order_id,
                ),
            )
