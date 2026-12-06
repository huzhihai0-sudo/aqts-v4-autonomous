# 13 Repair Execution Plan (Wave 3 – Wave 6)

**Plan Date:** `2026-12-04`
**Git Branch Baseline:** `v2/core-rebuild-012` (branched from `1369145`)
**Architecture Target:** AQTS V2 Clean-Room 7-Layer Unified `Decimal` Core + Isolated Longbridge Read-Only / Paper-Only Sidecar (per Docs `02`–`12`).

---

## 1. Execution Governance & Worktree Topology

1. **Zero Direct Edits to Production State:** Production `/root/.gemini/antigravity/scratch/aqts_runtime_state` and `aqts-web.service` (`127.0.0.1:8010`) remain untouched during Wave 3 until Wave 4 staged integration & backup validation.
2. **Wave 3 Parallel Isolated Worktrees (3 Engineering Streams):**
   - **Worktree A (`eng-market-data`)** — Data Engine, Longbridge `QuoteContext` Sidecar, WS Streaming & Lake Repair
   - **Worktree B (`eng-backtest-lab`)** — Backtest Engine, Cost/Calendar Extension, Strategy Registry & Cross-Validation
   - **Worktree C (`eng-ledger-oms-modes`)** — Double-Entry OMS Ledger, Pre-Trade Risk, MTM Valuation & 3-Mode Isolation
3. **Strict File Ownership (Zero Merge Conflicts):**
   - `eng-market-data` owns: `packages/data_engine/**`, `packages/broker_adapters/src/aqts_broker/{longbridge_quote_adapter.py,...}`, `apps/api/src/aqts_api/routers/market_data.py` (new modular router), `apps/web/static/pages/page_market.js`, and external repair scripts for `aqts_paper_secrets` (fixing `fetch_longbridge_raw.py` / `ingest_longbridge_to_lake.py` in Wave 4).
   - `eng-backtest-lab` owns: `packages/backtest_engine/**`, `packages/strategy_engine/**`, `packages/research_os/**`, `apps/api/src/aqts_api/routers/backtest.py` (new modular router), `apps/web/static/pages/page_research.js`.
   - `eng-ledger-oms-modes` owns: `packages/core/src/aqts_core/runtime_mode.py`, `packages/portfolio/**`, `packages/governance_risk_os/**`, `packages/trading_os/**`, `apps/api/src/aqts_api/routers/oms_modes.py` (new modular router), `apps/web/static/pages/page_ops.js`.
   - Shared `apps/api/src/aqts_api/app.py` composition root is wired in **Wave 4 Integration** (`create_app()` mounting the 3 domain routers + mode middleware).

---

## 2. Wave 3 Engineering Streams & Bug Mapping

### Stream A: `eng-market-data` (`BUG-MD-01`, `BUG-MD-02`, `BUG-MD-04`)

| Bug ID | Concrete Engineering Changes | Deliverables / Unit Tests |
| :--- | :--- | :--- |
| **`BUG-MD-04`** | 1. Add TZ-aware Longbridge timestamp normalizer (`naive_local -> UTC -> exchange_tz`) using `datetime.now().astimezone().tzinfo` before extracting `market_date`.<br>2. Update `DataQualityValidator` (`quality.py:191-203`) to verify `self._calendar.is_trading_day(bar.market, bar.market_date)` (quarantining weekend/holiday bars as `MARKET_DATE_MISMATCH`) and reject `is_closed=False` bars from completed-day research.<br>3. Write idempotent Parquet lake repair tool to re-fetch & purge Sunday/shifted HK bars (`700.HK`, `9988.HK`, etc.) in Wave 4 staging. | `tests/test_longbridge_tz_and_quality.py`: verifies `CET` `2026-12-03T17:00:00` HK bar maps to `2026-12-04` (`Asia/Hong_Kong`), and Sunday HK bar is quarantined. |
| **`BUG-MD-01`** | 1. Implement `LongbridgeQuoteAdapter` (`QuoteContext` using `Config.from_apikey_env()`, no `.close()`, no `is_first_push`, `static_info()` cache for exact `lot_size` & currency).<br>2. Remove silent `math.sin()` fallback in `_load_bars_for_symbol`; in `SHADOW_ONLINE`/`BROKER_PAPER` auto-backfill missing symbols (e.g., `9988.HK`) via read-only `history_candlesticks_by_date`; in `OFFLINE_REPLAY` fail closed (`404`) unless `SYN_*` demo symbol.<br>3. Replace hardcoded `lot_sizes[sym] = 100` with `static_info().lot_size` store. | `tests/test_market_data_no_synthetic_fallback.py`: missing real symbol returns `404` in `OFFLINE_REPLAY`, auto-fetches when online adapter mocked/connected; non-100 HK lot sizes verified. |
| **`BUG-MD-02`** | 1. Add WebSocket `/ws/quotes` + `GET /api/quotes/snapshot` + `GET /api/quotes/depth` + minute bar (`1m`, `5m`, `15m`, `1h`) endpoints backed by `QuoteContext` subscription manager & reconnect loop.<br>2. Update `page_market.js` to enable `1m`/`5m`/`15m`/`1h`/`1d` intervals and live WS quote/depth updates. | `tests/test_ws_quotes.py`: WS subscribe/push/reconnect integration test using mock & live-schema `PushQuote`/`PushDepth` payloads. |

### Stream B: `eng-backtest-lab` (`BUG-BT-01`..`09`)

| Bug ID | Concrete Engineering Changes | Deliverables / Unit Tests |
| :--- | :--- | :--- |
| **`BUG-BT-01`** | Replace sequential `avail_cash * per_sym_cap` loop (`event_engine.py:300-308`) with pre-loop target allocation from portfolio NAV (`nav_base` converted to `bar.currency` via PIT FX), respecting `self._max_pos_weight` and pro-rata scaling if total desired buys exceed available cash. | `tests/test_multisym_nav_allocation.py`: 5-symbol `buy_and_hold` allocates equal `~19%` weights invariant to symbol order; `n=100, 200` symbols never exceed cap or zero out. |
| **`BUG-BT-02`** | Add `ParticipationSlippageModel` (configurable max bar-volume participation e.g. `10%`, partial-fill carry-over `PARTIALLY_FILLED`, and square-root/linear volume impact slippage); key timeline by `timestamp_utc` (enabling `1m`/`5m`/`1h`/`1d` bars) and support weight-delta rebalancing. | `tests/test_partial_fills_and_intraday.py`: low-volume bar fills capped share qty and carries remainder; `1h` bars execute without `VERSION_CONFLICT`. |
| **`BUG-BT-03`** | Invoke `CorporateActionProcessor.apply_pit_research_adjustment(prefix, actions, as_of_close)` inside `EventDrivenBacktestEngine` before `strategy.generate_signals()`, scale OHLC consistently by `adj_factor` for research indicators, keep fills/MTM on `open_raw`/`close_raw`, and fix `DonchianBreakoutStrategy` & `PairsTradingResearchStrategy` (`Decimal`, adjusted series). | `tests/test_pit_corporate_action_basis.py`: 2:1 split produces zero false signals across `SmaCrossover`, `Donchian`, `PairsTrading` and exact accounting conservation. |
| **`BUG-BT-04`** | Unify strategy parameter schemas via `StrategyMetadata` across `registry.py`, `app.py`, `autonomous_workflow.py`, and `page_research.js`; implement/clean `ema_crossover`, `bollinger_reversion`, `volatility_target` aliases or explicit registrations; expose real param grids for all strategies in `/api/optimize/params`; fix `MultiTimeframeTrendStrategy` trailing-anchor weekly slice. | `tests/test_strategy_registry_and_optimizer.py`: every registered strategy instantiates with custom params and runs `/api/optimize/params` with non-dummy grids. |
| **`BUG-BT-05`** | Extend `VersionedCostModel` (`US_BASE`, `HK_BASE`) and `MarketCalendarService` (`US_HOLIDAYS`, `HK_HOLIDAYS`) through `2027-12-31`+; add US FINRA TAF (`$0.000166/sh` sell) & CAT fees; replace static `_synthetic_fx_table()` with PIT FX provider (`USD/HKD` daily series in lake). | `tests/test_2027_cost_and_calendar.py`: `2027` trades and holidays succeed; PIT FX rate lookup varies across dates. |
| **`BUG-BT-06`** | Fix `AutonomousResearchWorkflow.run_cycle()` (`autonomous_workflow.py:242-244`) to derive initial currency & `base_currency` from `bars[0].currency` (`HKD` for `.HK`, `USD` for `.US`), pass instrument `lot_size`, and require `trades_executed > 0` before `VALIDATED` verdict. | `tests/test_autonomous_hk_workflow.py`: `700.HK` executes real HKD trades and rejects zero-trade candidates. |
| **`BUG-BT-07` / `08` / `09`** | Add `dataset_sha256`, `snapshot_id`, `cost_rule_version`, `code_commit_sha` to `EventBacktestOutput` & `experiments`; expand `cross_validation.py` across `BASE` costs, HKD, and multiple strategies; FX-convert & date-align `benchmark_symbol` (`BUG-BT-08`); standardize Sortino denominator & open-position reporting (`BUG-BT-09`). | `tests/test_provenance_and_xval.py`: `dataset_sha256` deterministic; cross-validation passes `<0.1%` tolerance across US/HK + `BASE` costs. |

### Stream C: `eng-ledger-oms-modes` (`BUG-SIM-01`..`04`, `BUG-MODE-01`, `BUG-OPS-01`)

| Bug ID | Concrete Engineering Changes | Deliverables / Unit Tests |
| :--- | :--- | :--- |
| **`BUG-SIM-03`** | Upgrade `local_oms.db` to Schema V3:<br>- `account_state` (`usd_frozen`, `hkd_frozen`, `runtime_mode`)<br>- `positions` (`frozen_qty`)<br>- `fills` (immutable per-fill execution + itemized `VersionedCostModel` fees)<br>- `ledger_entries` (balanced `SUM(debit) == SUM(credit)` per journal ID & currency)<br>- `nav_history` (periodic + post-fill equity curve)<br>Implement `MARKET` / `LIMIT` order book, `frozen_cash`/`frozen_qty` reservation, `cancel_order()`, and deterministic quote-driven matching engine. | `tests/test_oms_v3_double_entry.py`: verifies `LIMIT` freeze/cancel release, partial fills, balanced `debit==credit` SQL invariant, and restart persistence. |
| **`BUG-SIM-01`** | Remove `lot.avg_cost` MTM stub (`app.py:1429,1453`); compute real MTM valuation & unrealized PnL from live quote cache / latest closed lake bar (flagging `STALE_MARK` if offline); add `GET /api/sim/nav-history`, `GET /api/sim/ledger`, and optional `POST /api/sim/sync-from-paper-snapshot` in non-live simulation. | `tests/test_sim_mtm_valuation.py`: price move after fill changes `unrealized_pnl` and `nav_base` accurately; unrealized PnL != `0.00`. |
| **`BUG-SIM-02`** | Remove `reference_price=px` & flat `$1.00` fee in `/api/sim/orders` and `LocalPaperBrokerAdapter`; resolve authoritative quote (`reference_price`, `quote_ts_utc`, `lot_size`) from market data store; compute itemized explicit fees via `VersionedCostModel(CostMode.BASE)`. | `tests/test_sim_order_risk_and_fees.py`: off-market price (`$1.00` on `AAPL.US`) returns `RISK_REJECTED`; HK orders charge `0.10%` stamp duty + levies. |
| **`BUG-SIM-04` & `BUG-OPS-01`** | Add `SELL` available-position check (`held - frozen >= qty`) & `BUY` available-cash check (`cash - frozen >= est_total`) to `evaluate_local_risk()` / `IndependentRiskEngine`; evaluate concentration vs total multi-currency `nav_base`; return HTTP `400`/`422` instead of `500` on invalid orders; initialize dual-currency `peak_nav_base`/`day_start_nav_base` & restore fees/receivables cleanly. | `tests/test_risk_short_sell_and_cash.py`: `SELL` on 0 position returns `REJECT` (`200`/`400`), never `500`; dual-currency restart preserves watermarks. |
| **`BUG-MODE-01`** | Wire `RuntimeMode` (`OFFLINE_REPLAY`, `SHADOW_ONLINE`, `BROKER_PAPER`) into `create_app()` via `AQTS_RUNTIME_MODE` + `parse_runtime_mode()`; isolate DB/state directories via `assert_isolated_mode_storage()` (`offline_replay/`, `shadow_online/`, `broker_paper/`); expose `GET /api/mode`; enforce `assert_no_offline_queue_replay()` and read-only `BROKER_PAPER` guards. | `tests/test_runtime_mode_isolation.py`: `LIVE`/`REAL` fails startup; `OFFLINE_REPLAY` vs `SHADOW_ONLINE` vs `BROKER_PAPER` use separate SQLite DBs; cross-mode replay raises `ModeIsolationError`. |

---

## 3. Wave 4–6 Integration, Staging & Production Rollout Schedule

| Wave | Phase | Entry Gate | Key Activities | Exit / Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **Wave 3** | Parallel Worktree Implementation | Docs `01`–`13` signed off | `eng-market-data`, `eng-backtest-lab`, `eng-ledger-oms-modes` implement fixes + unit tests in isolated worktrees. | All new unit tests pass (`pytest`) + `ruff` / `mypy` clean in each worktree. |
| **Wave 4** | Merge, Integration & Staging Verification | Wave 3 worktrees green | 1. Merge Streams A, B, C into `v2/core-rebuild-012` and wire `apps/api/src/aqts_api/app.py`.<br>2. Fix `aqts_paper_secrets/{fetch_longbridge_raw.py,ingest_longbridge_to_lake.py}` for `BUG-MD-04`, clean & re-ingest `parquet_lake` (including `9988.HK` and `700.HK` HK date fix) into a staged copy of `aqts_runtime_state`.<br>3. Patch `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` (`BUG-MD-03`) & verify staging `uvicorn` on isolated test port. | Full `pytest` suite passes; staged `parquet_lake` has `0` weekend HK bars; WS `/ws/quotes` & `wss://` upgrade verified; `BUG-BT-01..09`, `BUG-SIM-01..04`, `BUG-MODE-01` all verified fixed. |
| **Wave 5** | Independent QA Gate | Wave 4 staging green | Independent QA agent (never the author) runs clean-room acceptance suite (`PART 12` honest tag policy): backtest conservation, cross-validation, OMS `LIMIT`/cancel/`debit==credit` replay, `2027` date boundary, HK `.HK` AI workflow, mode isolation, secret-redaction check. | `0` P0/P1 regressions; `100%` of acceptance assertions pass without skipped/relaxed tests. |
| **Wave 6** | Cutover & Final Report | Wave 5 QA PASS | Take pre-cutover snapshot backup of `aqts_runtime_state`, switch `aqts-web.service` to V2 branch + `AQTS_RUNTIME_MODE=SHADOW_ONLINE` (read-only Longbridge quotes, zero live trading), reload OpenResty, verify `/api/health`, `/ws/quotes`, UI pages, and issue final release report. | `aqts-web.service` active on `127.0.0.1:8010`; `https://aqts.quoriva.eu.cc/` serves V2 UI + WSS; zero secrets leaked; `TradeContext` write methods remain physically disabled unless explicit `BROKER_PAPER` gate authorized. |
