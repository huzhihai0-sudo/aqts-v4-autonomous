# 10 Offline Account & Ledger Audit (Wave 2 — PART 7)

**Audit Date:** `2026-12-04`
**Code Baseline:** `v2/core-rebuild-012` (`1369145`)
**Audited Files:**
- `packages/trading_os/src/aqts_trading/local_oms.py`
- `packages/portfolio/src/aqts_portfolio/multi_currency_ledger.py`
- `packages/portfolio/src/aqts_portfolio/ledger.py`
- `apps/api/src/aqts_api/app.py` (`421-428`, `1300-1489`)
- `aqts_runtime_state/local_oms.db` & `longbridge_paper_snapshot.json` (via `01_SERVER_ENVIRONMENT_AUDIT.md`)

**Status Tags Used:** `CONFIRMED`, `SUSPECTED`, `BLOCKED`, `NOT_TESTED` (strictly per PART 12).

---

## 1. Executive Summary (`CONFIRMED`)

The V1 offline simulation account (`LocalSimulationAccount` + `/api/sim/*`) persists cash, positions, and order intents in SQLite WAL (`local_oms.db`), surviving process restarts (`01_SERVER_ENVIRONMENT_AUDIT.md:52`). However, deep code inspection and live read-only Python reproductions confirm that the offline account is **NOT** a true mark-to-market, double-entry trading ledger (`BUG-SIM-01`, `BUG-SIM-03`):

1. **Unrealized PnL is Always `0.00` (`BUG-SIM-01`):** Both `GET /api/sim/valuation` and `POST /api/sim/reconcile` pass `lot.avg_cost` as the mark price, so `market_value == remaining_basis` and unrealized PnL never moves regardless of market price changes.
2. **Missing Cash Reservation (`frozen_cash`), `fills` Table, Balanced Double-Entry `ledger_entries`, and `nav_history` (`BUG-SIM-03`):** `local_oms.db` only contains 6 application tables (`schema_migrations`, `account_state`, `positions`, `position_cost_basis`, `order_intents`, `event_log`). Resting orders cannot lock cash/shares, fills are not normalized into an immutable `fills` table, accounting entries lack balanced `debit == credit` journal rows, and daily/intraday NAV time-series history is not persisted.
3. **Synthetic Balances Decoupled from Longbridge Snapshot (`CONFIRMED`):** `app.py:422-427` initializes `LocalSimulationAccount` with hardcoded `initial_usd=100000.00`, `initial_hkd=500000.00` (yielding `$164,101.50` base NAV under static `0.128205` FX), completely unrelated to `longbridge_paper_snapshot.json` (`14` real paper holdings + real HKD/USD cash).

---

## 2. Detailed Audit Findings (`CONFIRMED`)

### 2.1 `BUG-SIM-01` — Fake `avg_cost` Mark-to-Market Valuation (`CONFIRMED`, P0)

- **Locations:**
  - `apps/api/src/aqts_api/app.py:1425-1447` (`GET /api/sim/valuation`)
  - `apps/api/src/aqts_api/app.py:1449-1468` (`POST /api/sim/reconcile`)
  - `apps/api/src/aqts_api/app.py:1300-1334` (`GET /api/sim/account`)
  - `packages/trading_os/src/aqts_trading/local_oms.py:533-550` (`_resolve_mark_price`)
- **Code Evidence:**
  - `app.py:1429`: `prices = {sym: lot.avg_cost for sym, lot in ledger.positions.items()}`
  - `app.py:1435`: `"price_basis": "LOCAL_POSITION_AVERAGE_COST"`
  - `app.py:1453`: `prices[sym] = pos.avg_cost if pos.avg_cost > Decimal("0") else Decimal("100.00")`
  - `local_oms.py:550`: `_resolve_mark_price()` falls back to `lot.avg_cost` whenever `mark_prices` is `None`.
- **Reproduced Proof (`Python 3.12`):**
  1. Submitted `BUY 10 AAPL.US @ 1.00` via `TestClient` -> `cash_usd` dropped by `11.00` (`10.00 + 1.00` fee) to `99989.00`.
  2. Called `GET /api/sim/valuation` -> returned `exposure: "10.00"`, `avg_cost: "1.0000"`, `nav: "164101.50"`, `price_basis: "LOCAL_POSITION_AVERAGE_COST"`.
  3. Because `avg_cost` (`1.0000`) is used as the mark price instead of live Longbridge `last_done` (`~348.065`) or latest lake close, unrealized PnL is identically `0.00` and MTM exposure is understated by `$3,470.65`.
  4. Moreover, `reconcile_sim_account()` (`app.py:1450-1468`) always reports `"ok": True` unless `frozen=True`, because marking at `avg_cost` guarantees zero mark-to-market movement against `remaining_basis` (`_replay_conservation_error_base`), masking real drawdown/daily-loss breaches!

### 2.2 `BUG-SIM-03` — Missing `frozen_cash`, `fills`, `ledger_entries` (`debit == credit`), and `nav_history` (`CONFIRMED`, P0)

- **Locations:**
  - `packages/trading_os/src/aqts_trading/local_oms.py:58-108` (`SCHEMA_V1`)
  - `packages/trading_os/src/aqts_trading/local_oms.py:178-189` (`_migrate_to_v2`)
  - `packages/portfolio/src/aqts_portfolio/multi_currency_ledger.py:94-108,154-269` (`MultiCurrencyPortfolioLedger`)
- **Verified SQLite Schema (`Python 3.12` `sqlite_master` inspection):**
  Actual tables created in `local_oms.db`:
  1. `schema_migrations` (`version`, `applied_at_utc`)
  2. `account_state` (`account_id`, `usd_cash`, `hkd_cash`, `frozen`, `kill_switch_active`, `kill_switch_reason`, `updated_at_utc`, `peak_nav_base`, `day_start_nav_base`, `day_start_date`)
  3. `positions` (`account_id`, `symbol`, `market`, `currency`, `quantity`, `avg_cost`, `realized_pnl`)
  4. `position_cost_basis` (`account_id`, `symbol`, `amount`)
  5. `order_intents` (`client_order_id`, `account_id`, `symbol`, `market`, `currency`, `side`, `requested_qty`, `filled_qty`, `price`, `state`, `strategy_id`, `created_at_utc`, `reason`)
  6. `event_log` (`id`, `account_id`, `timestamp_utc`, `event_type`, `detail`)
- **Missing Accounting & Ledger Primitives:**
  1. **No `frozen_cash` / `frozen_shares`:** `account_state` only stores `usd_cash` and `hkd_cash` (total cash), with no `usd_frozen`, `hkd_frozen`, or per-position `frozen_qty` columns. Resting `LIMIT` orders cannot reserve buying power or shares, allowing double-spending of the same cash across multiple resting `BUY` orders or shorting via multiple resting `SELL` orders.
  2. **No `fills` table:** `order_intents` only records aggregate `filled_qty` and `price`. There is no per-fill execution table (`fill_id`, `client_order_id`, `fill_price`, `fill_qty`, `commission`, `stamp_duty`, `regulatory_fee`, `exchange_fee`, `settlement_fee`, `slippage_bps`, `filled_at_utc`, `liquidity_flag`).
  3. **No balanced double-entry `ledger_entries`:** `MultiCurrencyPortfolioLedger._events` (`multi_currency_ledger.py:95-108`) is an in-memory-only list (`_events` is NOT persisted to SQLite; on restart, `record_restored_opening_state()` at `local_oms.py:158` synthesizes `DEPOSIT` + `OPENING_POSITION` events, erasing historical cash-flow provenance!). There is no persistent SQLite `ledger_entries` table enforcing `SUM(debit) == SUM(credit)` per transaction (`journal_id`, `account_code` such as `CASH:USD`, `FROZEN_CASH:USD`, `POSITION:AAPL.US`, `FEE_EXPENSE:USD`, `REALIZED_PNL:USD`, `DIVIDEND_INCOME:USD`, `debit`, `credit`).
  4. **No `nav_history` table:** `peak_nav_base` and `day_start_nav_base` are scalar columns on `account_state`, with zero historical equity curve persistence (`timestamp_utc`, `nav_base`, `cash_base`, `mv_base`, `unrealized_pnl_base`, `realized_pnl_base`, `fx_rate_hkd_usd`, `price_source`).

### 2.3 Synthetic Starting Balances Decoupled from Longbridge Paper Snapshot (`CONFIRMED`, P1)

- **Locations:**
  - `apps/api/src/aqts_api/app.py:422-427`
  - `apps/api/src/aqts_api/app.py:515-538` (`GET /api/paper-snapshot`)
  - `apps/api/src/aqts_api/app.py:1300-1334` (`GET /api/sim/account`)
- **Root Cause:**
  - `create_app()` initializes `LocalSimulationAccount(initial_usd=Decimal("100000.00"), initial_hkd=Decimal("500000.00"))`.
  - Under `_synthetic_fx_table()` (`HKD->USD = 0.128205`), initial NAV is `$164,102.50` (`100,000 + 500,000 * 0.128205`), completely disconnected from `longbridge_paper_snapshot.json` (which contains real Longbridge paper account balances and 14 holdings via `GET /api/paper-snapshot`).
  - Furthermore, `MultiCurrencyPortfolioLedger.record_restored_opening_state()` (`local_oms.py:158` -> `multi_currency_ledger.py:338-361`) cannot distinguish between initial funding, realized PnL, and fees after a restart because `total_fees_by_currency` and `total_dividends_paid_by_currency` are not persisted in `account_state`!

### 2.4 Additional Ledger / Persistence Edge Cases (`CONFIRMED`)

- **Fee & Dividend Loss on Restart (`CONFIRMED`):** `local_oms.py:246-293` (`_restore_from_db`) never restores `ledger.total_fees_by_currency`, `ledger.receivables`, or `ledger.total_dividends_paid_by_currency` (no SQLite tables exist for `receivables` or `fees`).
- **Peak NAV & Daily Loss Watermark Skipped for Dual-Currency Reset (`CONFIRMED`):** In `local_oms.py:404-414` (`reset()`), when `initial_hkd != Decimal("0.00")` (which is ALWAYS true in `app.py:424` where `initial_hkd=500000.00`!), `self.peak_nav_base`, `self.day_start_nav_base`, and `self.day_start_date` are all set to `None`! They are only initialized when the *first order* arrives (`evaluate_local_risk`), meaning the first order's own `price` sets `peak_nav_base`.
- **Single-Currency Base Valuation Assumption in `record_restored_opening_state` (`CONFIRMED`):** `local_oms.py:319-343` only seeds `peak_nav_base` if `not has_non_base_pos and not has_non_base_cash`. In production (`initial_hkd=500000.00`), `has_non_base_cash` is always `True`, leaving `peak_nav_base=None` across restarts until an order executes.

---

## 3. Target V2 Double-Entry & MTM Ledger Requirements

To close `BUG-SIM-01` and `BUG-SIM-03` in Wave 3 (`eng-ledger-oms-modes`):
1. **Live MTM Valuation:** `GET /api/sim/valuation`, `GET /api/sim/account`, and `POST /api/sim/reconcile` must resolve latest quotes from the active market data cache / `QuoteContext` feed (falling back to latest closed lake bar with explicit `STALE_MARK` flag, **never** `lot.avg_cost`), and compute `unrealized_pnl`, `realized_pnl`, and `nav_base` using PIT/live FX.
2. **Schema V3 Additions to `local_oms.db`:**
   - `account_state`: add `usd_frozen TEXT NOT NULL DEFAULT '0.00'`, `hkd_frozen TEXT NOT NULL DEFAULT '0.00'`, `runtime_mode TEXT NOT NULL`.
   - `positions`: add `frozen_qty INTEGER NOT NULL DEFAULT 0`.
   - `fills`: immutable execution records linked to `client_order_id` with itemized `VersionedCostModel` breakdown.
   - `ledger_entries`: double-entry journal rows (`journal_id`, `tx_time_utc`, `account_code`, `currency`, `debit`, `credit`, `ref_type`, `ref_id`) with strict invariant `SUM(debit) == SUM(credit)` per `(journal_id, currency)`.
   - `nav_history`: periodic and post-fill NAV snapshots (`timestamp_utc`, `nav_base`, `cash_base`, `frozen_cash_base`, `mv_base`, `unrealized_pnl_base`, `realized_pnl_base`, `fx_rate`, `price_source`).
3. **Optional Shadow Sync Seed:** Support explicit `POST /api/sim/sync-from-paper-snapshot` (or clean-slate mode-isolated initialization) in `OFFLINE_REPLAY` / `SHADOW_ONLINE` so users can either test with explicit synthetic balances or clone the read-only Longbridge paper snapshot into an isolated local simulation DB.
