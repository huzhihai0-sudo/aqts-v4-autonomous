# 11 Order Management, Risk Gate & Mode Isolation Audit (Wave 2)

**Audit Date:** `2026-12-04`
**Code Baseline:** `v2/core-rebuild-012` (`1369145`)
**Audited Files:**
- `apps/api/src/aqts_api/app.py` (`374-396`, `411-434`, `468-501`, `1356-1545`)
- `packages/trading_os/src/aqts_trading/local_oms.py`
- `packages/trading_os/src/aqts_trading/readonly_stub.py`
- `packages/governance_risk_os/src/aqts_risk/risk_engine.py`
- `packages/core/src/aqts_core/runtime_mode.py`
- `packages/broker_adapters/src/aqts_broker/contracts.py`

**Status Tags Used:** `CONFIRMED`, `SUSPECTED`, `BLOCKED`, `NOT_TESTED` (strictly per PART 12).

---

## 1. Executive Summary (`CONFIRMED`)

Deep audit and live `FastAPI TestClient` reproductions confirm **two P0 OMS/Risk defects (`BUG-SIM-02`, `BUG-SIM-04`)**, **one P0 structural OMS gap (`BUG-SIM-03` order book/cancel)**, and **one P0 mode-isolation gap (`BUG-MODE-01`)**:

1. **`BUG-SIM-02` (Risk & Cost Bypass in `/api/sim/orders`):** `POST /api/sim/orders` passes caller-supplied `req.price` as both `price` and `reference_price` with `quote_ts_utc=datetime.now(UTC)` and flat `$1.00` fee, completely neutralizing price-deviation (`10%`), stale-quote (`300s`), and `VersionedCostModel` stamp/regulatory fee checks.
2. **`BUG-SIM-04` (Uncaught Short-Sell / Insufficient-Cash 500 Crash):** `IndependentRiskEngine` and `LocalSimulationAccount.evaluate_local_risk()` do **not** validate held position quantity on `SELL` orders or available cash on `BUY` orders. `POST /api/risk/evaluate` returns `approved: True` for selling `10` shares with `0` held, while `POST /api/sim/orders` crashes with `500 Internal Server Error` (`ValueError: Over-selling prohibited`).
3. **`BUG-SIM-03` (No Resting `LIMIT` Orders, Deterministic Matching, or `cancel_order()`):** `LocalSimulationAccount.submit_local_order()` immediately fills every approved order at `price` with `fill_ratio=1.0`, has no `order_type` (`MARKET` vs `LIMIT`), no resting order book, no deterministic tick/bar matching, and no `cancel_order()`.
4. **`BUG-MODE-01` (`RuntimeMode` Unwired):** `aqts_core/runtime_mode.py` (`RuntimeMode`, `assert_isolated_mode_storage`, `assert_no_offline_queue_replay`) is never imported or called anywhere in `apps/api/src/aqts_api/app.py` or `local_oms.py`. All endpoints share one `aqts_state.db` and `local_oms.db`.

---

## 2. Detailed OMS & Risk Gate Findings (`CONFIRMED`)

### 2.1 `BUG-SIM-02` — `/api/sim/orders` Risk & Fee Bypass (`CONFIRMED`, P0)

- **Locations:**
  - `apps/api/src/aqts_api/app.py:1363-1423` (`submit_sim_order`)
  - `packages/trading_os/src/aqts_trading/local_oms.py:749-750,787-788` (default `fee=Decimal("1.00")`)
  - `packages/broker_adapters/src/aqts_broker/contracts.py:66-85` (`LocalPaperBrokerAdapter.submit_local_paper_order` also sets `reference_price=price`)
- **Code Evidence (`app.py:1403-1415`):**
  ```python
  rec = sim_account.submit_local_order(
      client_order_id=idempotency_key,
      symbol=sym,
      market=mkt,
      currency=ccy,
      side=side,
      quantity=req.quantity,
      price=px,
      reference_price=px,          # <-- BYPASSES max_price_deviation_pct (10%)
      quote_ts_utc=datetime.now(UTC),  # <-- BYPASSES max_quote_age_seconds (300s)
      strategy_id=req.signal_id,
      **submit_kwargs,             # <-- OMITS VersionedCostModel fee; uses default $1.00!
  )
  ```
- **Reproduced Proof (`Python 3.12` `TestClient`):**
  - Submitted `POST /api/sim/orders` for `{"symbol": "AAPL.US", "market": "US", "side": "BUY", "quantity": 10, "price": "1.00", "idempotency_key": "K1"}` (when live/lake `AAPL.US` is `~$348`).
  - Returned **`200 OK`**, `status: "FILLED"`, `filled_qty: 10`, `price: "1.00"`, `cash_usd: "99989.00"` (charged `$10.00` notional + `$1.00` flat fee).
  - For HK orders (e.g., `700.HK`), the same bypass charges `HK$1.00` instead of HKEX stamp duty (`0.10%` integer ceil), `HK$15.00` platform fee, `0.03%` commission (min `HK$3.00`), SFC/AFRC/HKEX levies, and CCASS `0.0042%` settlement fee!
  - Additionally, `app.py:900` & `local_oms.py:24` hardcode `HK_LOT_SIZE = 100` (`quantity % 100 != 0`) instead of reading symbol-specific `static_info().lot_size` (which is `200`/`400`/`500`/`1000` on many HKEX stocks).

### 2.2 `BUG-SIM-04` — Unchecked Short-Sell / Cash-Sufficiency Risk & 500 Crash (`CONFIRMED`, P0, Newly Discovered)

- **Locations:**
  - `packages/governance_risk_os/src/aqts_risk/risk_engine.py:128-142` (`evaluate_order`)
  - `packages/trading_os/src/aqts_trading/local_oms.py:648-689` (`evaluate_local_risk`), `:845-892` (`submit_local_order`)
  - `apps/api/src/aqts_api/app.py:1399-1423` (`submit_sim_order`) & `:1509-1544` (`evaluate_risk_preview`)
- **Root Cause:**
  1. `IndependentRiskEngine.evaluate_order()` (`risk_engine.py:128`) wraps all notional/exposure checks inside `if ctx.side == Side.BUY:`. For `Side.SELL`, there is **zero** check against held shares.
  2. `evaluate_local_risk()` (`local_oms.py:648-689`) computes `sleeve_nav = self.ledger.cash[currency] + cur_mv` (`local_oms.py:664`) and passes `account_nav=sleeve_nav` (single-currency sleeve rather than total multi-currency portfolio NAV!), and **never** checks `avail_cash >= notional + fees` on `BUY` or `held_qty >= quantity` on `SELL`.
  3. In `submit_local_order()` (`local_oms.py:886`), `self.ledger.apply_fill(...)` raises `ValueError("Over-selling prohibited...")` or `ValueError("Insufficient cash...")` *after* `evaluate_local_risk` returned `APPROVE`.
  4. In `app.py:1416-1417`, `submit_sim_order()` only catches `except PermissionError`, letting `ValueError` bubble up as an unhandled **HTTP `500 Internal Server Error`**!
- **Reproduced Proof (`Python 3.12` `TestClient`):**
  - `POST /api/risk/evaluate` with `{"symbol": "AAPL.US", "market": "US", "side": "SELL", "quantity": 10, "price": "200.00"}` on an empty account returned: **`200 {"approved": true, "reason_code": "APPROVE", "detail": "APPROVED_LOCAL_SIMULATION_ONLY"}`**.
  - `POST /api/sim/orders` with the same `SELL` payload returned: **`500 Internal Server Error`** (plain text, non-JSON).

### 2.3 `BUG-SIM-03` (OMS Scope) — Missing `LIMIT` Resting Book, Deterministic Matching & `cancel_order()` (`CONFIRMED`, P0)

- **Locations:**
  - `apps/api/src/aqts_api/app.py:374-382` (`SimOrderRequest` lacks `order_type: MARKET | LIMIT`, `limit_price`)
  - `packages/trading_os/src/aqts_trading/local_oms.py:42-56,775-928` (`LocalOrder` & `submit_local_order`)
- **Findings:**
  1. `LocalOrderState` defines `SUBMITTED_LOCAL`, `PARTIALLY_FILLED`, `CANCELLED` (`local_oms.py:32-40`), **yet no production code path ever leaves an order in `SUBMITTED_LOCAL`** (`submit_local_order` only uses `fill_ratio=Decimal("1.0")` and fills immediately at user-supplied `price`, or cancels if `fill_qty <= 0`).
  2. There is no `order_type` (`MARKET` vs `LIMIT`), no `cancel_order(client_order_id)` method on `LocalSimulationAccount`, and no `DELETE /api/sim/orders/{client_order_id}` or `POST /api/sim/orders/{client_order_id}/cancel` endpoint in `app.py`.
  3. There is no deterministic matching loop matching resting `LIMIT` orders against incoming market quotes/depth (`bid <= limit` for `SELL`, `ask >= limit`? i.e., `ask <= limit` for `BUY` / `bid >= limit` for `SELL`, respecting volume/queue and releasing `frozen_cash` / `frozen_qty` on cancel or expiry).
  4. Also note: `app.py:1357-1361` (`GET /api/sim/orders/{client_order_id}`) and `app.py:1381-1397` (`submit_sim_order` idempotency check) read `sim_account.orders.get(...)` directly instead of delegating to `sim_account.get_order()` / `sim_account.submit_local_order_idempotent()`.

---

## 3. Mode Isolation Audit (`BUG-MODE-01`, `CONFIRMED`, P0)

- **Existing Contract (`packages/core/src/aqts_core/runtime_mode.py:1-192`):**
  - Defines `RuntimeMode` (`OFFLINE_REPLAY`, `SHADOW_ONLINE`, `BROKER_PAPER`), `parse_runtime_mode()` (rejects `LIVE`/`REAL`/`PROD`), `assert_isolated_mode_storage(mode, db_path, config_path, cred_store_path)`, and `assert_no_offline_queue_replay()`.
- **Actual Wiring in `apps/api/src/aqts_api/app.py` & `local_oms.py`:**
  - `grep` across `apps/api/src/aqts_api/app.py` confirms **`runtime_mode` is NEVER imported or called** (`0` occurrences).
  - `app.py:419-427` always opens the exact same two SQLite files regardless of mode:
    - `resolved_state / "aqts_state.db"`
    - `resolved_state / "local_oms.db"`
  - `app.py:473,487,521,994,1310` and `local_oms.py:307,442,949` return **5 different ad-hoc hardcoded mode strings**:
    - `/api/health`: `"LOCAL_OFFLINE_RESEARCH_AND_SIMULATION"`
    - `/api/status`: `"LOCAL_SIMULATION_ONLY"`
    - `/api/paper-snapshot`: `"OFFLINE_REPLAY"` (fallback) or `"SHADOW_ONLINE_LOCAL_COPY"` (from JSON)
    - `/api/backtests/run`: `"LOCAL_SIMULATION"`
    - `/api/sim/account` & `local_oms`: `"LOCAL_SIMULATION_SQLITE"` / `"LOCAL_SIMULATION"`
  - There is **no** startup `AQTS_RUNTIME_MODE` parsing, **no** `GET /api/mode` / mode-gated route guards, and **no** physical DB separation (`offline_replay/local_oms.db`, `shadow_online/shadow_oms.db`, `broker_paper/paper_oms.db`) enforced by `assert_isolated_mode_storage()`.
  - Note on `BROKER_PAPER` (`packages/broker_adapters/src/aqts_broker/contracts.py`): `PaperTradingGateway` and `ShadowReadonlyProbe` implement fail-closed contracts in `contracts.py`, **but** neither is wired into `app.py` or Longbridge SDK (`longbridge_quotes.py` has no `QuoteContext` / `TradeContext` paper adapter).

---

## 4. Target V2 OMS, Risk & Mode Isolation Architecture

1. **Mode Wiring (`BUG-MODE-01`):** Parse `AQTS_RUNTIME_MODE` (default `OFFLINE_REPLAY`, strictly rejecting `LIVE`/`REAL`/`PROD`) in `create_app()`, invoke `assert_isolated_mode_storage()` so each mode uses its own subdirectory (`<state_dir>/<mode_slug>/{aqts_state.db,oms.db}`), expose `GET /api/mode` and unified mode fields across `/api/health`, `/api/status`, `/api/sim/account`, and enforce `assert_no_offline_queue_replay()`.
2. **Real Market Reference & Versioned Fees (`BUG-SIM-02`):** `POST /api/sim/orders` must look up latest market quote (`reference_price`, `quote_ts_utc`, `lot_size`) from live quote cache / lake (rejecting if missing unless explicitly in deterministic replay clock mode), pass `VersionedCostModel(CostMode.BASE)` itemized fees into `LocalSimulationAccount`, and validate symbol-specific HK lot sizes.
3. **Pre-Trade Risk Completeness (`BUG-SIM-04`):** Add `SELL` available-position check (`held_qty - frozen_qty >= quantity`) and `BUY` available-cash check (`cash - frozen_cash >= est_notional + est_fees`) inside `evaluate_local_risk()` / `IndependentRiskEngine`, compute portfolio-wide `nav_base` for concentration limits, and map `ValueError` cleanly to HTTP `400`/`422` (never `500`).
4. **Resting `LIMIT` Book & Deterministic Matching (`BUG-SIM-03`):** Support `MARKET` and `LIMIT` orders, reserve `frozen_cash` / `frozen_qty` on `SUBMITTED_LOCAL`, implement `cancel_order()` (`POST /api/sim/orders/{id}/cancel`), and run a deterministic matching engine against incoming `PushQuote` / bar updates.
