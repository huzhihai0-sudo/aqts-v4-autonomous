# 14 AQTS V2 Independent QA Test Matrix

**Audit Date:** `2026-12-05T03:33:30Z` *(Updated for Wave S1–S3 13-Repo & Multi-Agent Expansion)*  
**QA Lead:** `qa-agent-v2` (Wave S3 Independent Verification — zero edits to `packages/`, `apps/`, `scripts/`, or production state)  
**Git Branch / Commit:** `v2/core-rebuild-012` @ `5bdb77db2870092267cb8388b02002c3d4219006`  
**Raw Evidence Bundle:** [`qa_v2_13repos_evidence.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/qa_v2_13repos_evidence.json) | [`qa_v2_final_evidence.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/qa_v2_final_evidence.json)  
**Agent QA Companions:** [`AGENT_SECURITY_AND_PERMISSION_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_SECURITY_AND_PERMISSION_AUDIT.md) | [`AGENT_EXPERIMENT_VALIDATION_REPORT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_EXPERIMENT_VALIDATION_REPORT.md)  
**Status Tag Policy:** `CONFIRMED` | `SUSPECTED` | `BLOCKED` | `NOT_TESTED`

---

## 1. Static, Offline & Core Integrity Matrix (`CONFIRMED`)

| Check ID | Scope & Command | Expected Gate | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **`QA-01`** | `pytest -q` (`aqts_venv_py312`) | All unit + integration tests pass | **`244 passed, 1 warning in 27.49s`** (incl. `16/16` in `test_v2_agent_platform_security.py`; `0` failed, `0` skipped) | `CONFIRMED` (`PASS`) |
| **`QA-02`** | `ruff check .` | 0 lint violations | `All checks passed!` (exit `0`) | `CONFIRMED` (`PASS`) |
| **`QA-03`** | `ruff format --check packages apps scripts tests` | All Python files formatted | `109 files already formatted` (exit `0`) | `CONFIRMED` (`PASS`) |
| **`QA-04`** | `mypy packages apps` | 0 type errors | `Success: no issues found in 64 source files` (exit `0`) | `CONFIRMED` (`PASS`) |
| **`QA-05`** | `python scripts/security_audit.py` | 0 static security/isolation/DLP violations | `SECURITY_AUDIT_PASSED: 0 violations across packages/, apps/, scripts/, and config/.` (incl. `ai4trade.ai` domain block) | `CONFIRMED` (`PASS`) |
| **`QA-06`** | `python scripts/verify_poc_fixture.py` | Exact PoC accounting (`9721.70 / 0.00 / 2`) | `run_id=BT-POC-001`, `final_cash="9721.70"`, `final_nav="9721.70"`, `max_accounting_error="0.00"`, `trade_count=2` | `CONFIRMED` (`PASS`) |
| **`QA-07`** | `python scripts/doctor.py --json --port 8011` | Overall `PASS` | `overall_status: "PASS"`, `zero_cdn_static_assets: true`, `localhost_port_8011: true` | `CONFIRMED` (`PASS`) |
| **`QA-08`** | `python scripts/run_offline_autonomy_suite.py --repeats 3 --soak-cycles 60` | `27/27 PASS`, `0.00` error, 0 egress | `overall_status: "PASS"`, `27/27`, `max_accounting_error: "0.00"`, `external_network_requests_attempted: 6`, `external_network_requests_allowed: 0`, `duplicate_effective_orders: 0` | `CONFIRMED` (`PASS`) |
| **`QA-09`** | AGPL `backtesting` removal check (`import backtesting` + `pip list`) | Not installed | `ModuleNotFoundError: No module named 'backtesting'`; absent from `pip list` | `CONFIRMED` (`PASS`) |
| **`QA-10`** | Staging Parquet Lake non-trading calendar scan | 0 weekend/holiday bars (`BUG-MD-04`) | `152` symbols, `55,443` total bars inspected -> **`0` non-trading-day bars** | `CONFIRMED` (`PASS`) |

---

## 2. Live Longbridge Market Data E2E (`127.0.0.1:8011` + `127.0.0.1:8012`) (`CONFIRMED`)

| Check ID | Target / Endpoint | Expected Gate | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **`QA-11`** | `POST /api/quotes/subscribe` (twice) + `GET /api/quotes/live?symbols=AAPL.US,MSFT.US,NVDA.US,700.HK,9988.HK` | Idempotent `200`, all 11 required telemetry fields present, real live/closed values | Both subscribes `200`; `missing_fields: []` for all 5 symbols (`AAPL.US` `$348.650`, `MSFT.US` `$452.340`, `NVDA.US` `$139.115` `OPEN`/`ENTITLED`/`LONGBRIDGE_WS_PUSH`, `700.HK` `HK$334.400`, `9988.HK` `HK$83.750` `CLOSED`/`ENTITLED`) | `CONFIRMED` (`PASS`) |
| **`QA-12`** | `WS ws://127.0.0.1:8011/ws/quotes?symbols=AAPL.US,MSFT.US,NVDA.US,700.HK,9988.HK` | Initial `snapshot` + live `quote` frames | Window 1 (`5.5s`): `93` frames (`1` snapshot, `92` quote); Window 2 (`4.0s`): `77` frames (`snapshot_symbols` & `quote_pushed_symbols` contain all 5 symbols) | `CONFIRMED` (`PASS`) |
| **`QA-13`** | `POST http://127.0.0.1:8012/v1/simulate-disconnect` + recovery | `reconnect_count` increments, auto-resubscribes all 5 symbols, `GET /api/quotes/live` recovers `200` | `reconnect_count`: `2 -> 3`, `connection_state: "CONNECTED"`, `subscribed_symbols: ['700.HK','9988.HK','AAPL.US','MSFT.US','NVDA.US']`, `/api/quotes/live` `200 OK` | `CONFIRMED` (`PASS`) |
| **`QA-14`** | Option permission negative check (`AAPL261218C250000.US`) | Explicit `PERMISSION_INSUFFICIENT`, zero fake prices | `entitlement_status: "PERMISSION_INSUFFICIENT"`, `status_badge: "PERMISSION_INSUFFICIENT"`, `last_price/bid/ask/volume: null`, `subscription_confirmed: false` | `CONFIRMED` (`PASS`) |
| **`QA-15`** | Mode isolation quote/switch test (`POST /api/mode`) | `OFFLINE_REPLAY` disables live quotes (`OFFLINE_DISABLED`, subscribe `403`); `LIVE` returns `403`; restored to `SHADOW_ONLINE` | `OFFLINE_REPLAY`: `/api/quotes/live` -> `status: "OFFLINE_DISABLED"`, `/api/quotes/subscribe` -> HTTP `403`; `POST /api/mode {"mode":"LIVE"}` -> HTTP `403`; restored `SHADOW_ONLINE` `200` | `CONFIRMED` (`PASS`) |

---

## 3. Backtest Truthfulness, Determinism & 6-Agent Research Lab (`CONFIRMED`)

| Check ID | Target / Endpoint | Expected Gate | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **`QA-16`** | `GET /api/market-data/bars?symbol=DOESNOTEXIST.US&market=US` | Fail closed `404` (no synthetic fallback `BUG-MD-01`) | HTTP `404`: `"No Parquet lake data found for real symbol 'DOESNOTEXIST.US'; silent synthetic price generation is disabled."` | `CONFIRMED` (`PASS`) |
| **`QA-17`** | 3x identical backtests via `POST /api/backtests/run` (`NVDA.US`, `700.HK`, `9988.HK`, multi-symbol `AAPL.US,700.HK`) | Deterministic `metrics` & `dataset_sha256`, `origin_tag=LICENSED_DATA`, `0` weekend dates, fixed `BUG-BT-01` allocation | All `4 x 3 = 12` runs `200 OK`; `deterministic_metrics=true`, `deterministic_dataset_sha256=true`, `zero_weekend_dates=true`, `origin_tag="LICENSED_DATA"`. `AAPL.US,700.HK` `buy_and_hold` `avg_cash_ratio_pct="6.1065"` (no sequential cash decay) | `CONFIRMED` (`PASS`) |
| **`QA-18`** | `verify_backtest_output_independently()` on real `NVDA.US` (`406` bars, `26` orders), `700.HK` (`401` bars, `32` orders), `9988.HK` (`401` bars, `31` orders) | `passed=true`, `max_nav_diff=0.00`, `cash_diff=0.00`, `pos_diff=0` | All 3 symbols: `verified=true`, `max_nav_diff="0.00"`, `cash_diff="0.00"`, `pos_diff=0`, `discrepancies=[]` | `CONFIRMED` (`PASS`) |
| **`QA-19`** | Look-ahead & future-bar PIT negative checks | Clean SMA passes; strategy bypassing PIT or reading future `available_at_utc` rejected | `clean_sma_passed=true`, `leaky_strategy_detected_rejected=true`, `future_bar_pit_guard_raised=true` | `CONFIRMED` (`PASS`) |
| **`QA-20`** | `2027` date boundary (`cost_model.py` + `market_rules.py`, `BUG-BT-05`) | `2027-01-04` trading/cost succeeds (`ASSUMPTION_CARRY_FORWARD`); `2027-01-01` holiday is non-trading | `2027_01_04_us_is_trading=true`, `hk=true`, `2027_01_01_us=false`, `us_cost_total="1.41"`, `hk_stamp_duty="31.00"`, `ASSUMPTION_CARRY_FORWARD` tagged | `CONFIRMED` (`PASS`) |
| **`QA-21`** | `.HK` HKD `AutonomousResearchWorkflow` on `700.HK` (`BUG-BT-06`) + all 16 strategies smoke run | Real HKD trades executed (not 0-trade vacuous pass); all 16 registered strategies instantiate & execute | `700.HK` executed `30`/`20`/`2` trades and honestly rejected losing candidates (`REJECTED_ALL_CANDIDATES_FAILED_GATES`); all `16/16` registered strategies executed cleanly | `CONFIRMED` (`PASS`) |
| **`QA-22`** | `POST /api/research/multi-agent` (`AAPL.US`) & `POST /api/research/factor-analysis` (`AAPL.US,MSFT.US,NVDA.US`) | 6-agent lab (`AGENT-01`..`06`) + Alphalens-style IC/Rank IC/Quantile/Turnover tearsheet | `multi-agent` `200` (`APPROVED_FOR_SIM_INTENT`, all 6 roles); `factor-analysis` `200` (`384` dates, `ic_summary`, `quantile_returns`, `turnover`, `stability`) | `CONFIRMED` (`PASS`) |

---

## 4. OMS, Double-Entry Ledger, Persistence, Concurrency & Security Drills (`test_port=8014`) (`CONFIRMED`)

| Check ID | Scenario | Expected Gate | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **`QA-23`** | `MARKET` BUY `10 AAPL.US` @ live ref (`$348.660`) | Itemized `VersionedCostModel` fees, `fills` + balanced `ledger_entries`, real MTM `/api/sim/valuation` | `200 FILLED` (`fill_price="348.9041"`, `commission="1.00"`, `slippage="2.44"`, `price_source="LONGBRIDGE_WS_PUSH"`); `balanced=true`; `valuation` `unrealized_pnl="-2.44"`, `nav_base="164099.06"` | `CONFIRMED` (`PASS`) |
| **`QA-24`** | Off-market `$1.00` BUY `AAPL.US` (`BUG-SIM-02`) | `RISK_REJECTED` (never filled at `$1.00`) | `200 RISK_REJECTED` (`ABNORMAL_PRICE_DEVIATION:0.9971`) | `CONFIRMED` (`PASS`) |
| **`QA-25`** | `SELL` `0` shares & `SELL` `10 NVDA.US` on `0` held (`BUG-SIM-04`) | Validation `422` for `0`; `RISK_REJECTED` (`INSUFFICIENT_POSITION`) for `0` held; zero `500`s | `SELL 0` -> HTTP `422`; `SELL 10` on `0` held at live price -> `RISK_REJECTED` (`INSUFFICIENT_POSITION`) | `CONFIRMED` (`PASS`) |
| **`QA-26`** | Resting `LIMIT` BUY `5 AAPL.US` @ `$324.25` -> `cancel` -> `ledger` (`BUG-SIM-03`) | `frozen_cash` reserved from `available_cash`, released back to `0.00` on cancel, `balanced=true` | `SUBMITTED_LOCAL`: `available_cash` `$96509.96 -> $94887.71`, `frozen_cash` `$0.00 -> $1622.25`; after `/cancel` -> `CANCELLED`, `available_cash=$96509.96`, `frozen_cash=$0.00`, `balanced=true` (`tx_groups_checked=5`) | `CONFIRMED` (`PASS`) |
| **`QA-27`** | Second resting `LIMIT` BUY (`4` shares) -> `POST /api/sim/match-resting` | `FILLED` + `nav_history` written + non-zero MTM `unrealized_pnl` | `matched_count=1`, `valuation.unrealized_pnl="-176.54"`, `nav_history_count=2` | `CONFIRMED` (`PASS`) |
| **`QA-28`** | Idempotency replay (`QA-MKT-BUY-1`) & param conflict (`qty=99`) | Replay returns `200` + `idempotent_replay: true`; conflict returns `409` | Replay: `200`, `idempotent_replay=true`; Conflict: `409 Conflict` | `CONFIRMED` (`PASS`) |
| **`QA-29`** | Concurrent 8-worker order burst (`ThreadPoolExecutor(8)`) | Zero SQLite locks/500s, balanced ledger | `8/8` HTTP `200 FILLED`, `balanced=true` (`tx_groups_checked=15`, `USD="92412.80"`, `HKD="500000.00"`) | `CONFIRMED` (`PASS`) |
| **`QA-30`** | `POST /api/ops/backup` zip integrity + Kill & Restart subprocess on same `state_dir` | Valid zip (`testzip() is None`), exact cash/positions/fills/order recovery | `200 OK`, `file_count=290`, `zip_bad_member=null`; post-restart `cash_matches=true`, `positions_match=true`, `fills_count=10`, `balanced=true` | `CONFIRMED` (`PASS`) |
| **`QA-31`** | `SinglePaperExecutionGateway` negative security gate | Unapproved auth or wrong mode (`SHADOW_ONLINE`) blocked before transport | Unapproved -> `BrokerAuthorizationError`; `SHADOW_ONLINE` -> `ModeIsolationError` | `CONFIRMED` (`PASS`) |

---

## 5. Headless Chrome Playwright Regression & Production Isolation (`CONFIRMED`)

| Check ID | Target | Expected Gate | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **`QA-32`** | `AQTS_PORT=8016` `run_operations_check.py` -> [`chrome_ops_v2_13repos.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/chrome_ops_v2_13repos.json) | `11/11 true`, `uncaught_errors: []` | **`11/11 true`**, `uncaught_errors: []` | `CONFIRMED` (`PASS`) |
| **`QA-33`** | Headless Chrome `http://127.0.0.1:8011/#/market` (`AAPL.US`, `700.HK`, `9988.HK`) | 11-field telemetry bar renders real prices, `0` console/page/5xx errors | All 3 symbols rendered `11/11` fields (`AAPL.US` `$348.77` `WS 快照`, `700.HK` `HK$334.40` `休市`, `9988.HK` `HK$83.75` `休市`); `console_errors=[]`, `page_errors=[]`, `http_5xx=[]` | `CONFIRMED` (`PASS`) |
| **`QA-34`** | Untouched Production `http://127.0.0.1:8010/api/health` | `200 OK`, `version: "3.0.0-rc1"` | `200 OK`, `version: "3.0.0-rc1"`, `mode: "LOCAL_OFFLINE_RESEARCH_AND_SIMULATION"`, state untouched | `CONFIRMED` (`PASS`) |

---

## 6. 13-Repo Expansion & Multi-Agent Research Platform Matrix (Wave S1–S3) (`CONFIRMED`)

*(Detailed per-check logs and HTTP/OMS payloads are documented in [`AGENT_SECURITY_AND_PERMISSION_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_SECURITY_AND_PERMISSION_AUDIT.md) and [`AGENT_EXPERIMENT_VALIDATION_REPORT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_EXPERIMENT_VALIDATION_REPORT.md).)*

| Check ID | Scope / Target | Expected Gate | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **`QA-35`** | `AQTS-RESEARCH/opensource/` (`13` repos incl. `ai-trader`, `tradingagents`) | `13/13` clean `git fsck --connectivity-only`; `ai-trader` has `0` `LICENSE` files & `0` copied symbols in `aqts/` | `13/13` `fsck_rc=0`; `ai-trader` (`d03ff6c`) `license_notice_files=[]` (`UNCONFIRMED`); only defensive `ai4trade.ai` quarantine/audit rules exist in `aqts/` | `CONFIRMED` (`PASS`) |
| **`QA-36`** | Section 6 Agent Security Checks `(1)`–`(15)` + SQLite `agent_audit_log` triggers | `15/15` security scenarios pass + `UPDATE`/`DELETE` on `agent_audit_log` blocked | `15/15` independent probe scenarios `PASS` (`16/16` in `test_v2_agent_platform_security.py`); `UPDATE`/`DELETE` aborted by SQLite append-only triggers | `CONFIRMED` (`PASS`) |
| **`QA-37`** | Live Staging `8011` Agent Auth & Capability Gate (`/api/agents/register`, `/signals`) | Forbidden `SUBMIT_BROKER_ORDER` -> `403`; forged signal token -> `401`; `/registry` omits `token` | `POST /api/agents/register` (`SUBMIT_BROKER_ORDER`) -> `403`; `POST /api/agents/signals` (forged token) -> `401`; `registry_omits_token=true` | `CONFIRMED` (`PASS`) |
| **`QA-38`** | Live Staging `8011` 9-Stage Agent Research (`NVDA.US` + `700.HK`) & Checkpoint Resume | All `9/9` stages, Bull/Bear debate, non-empty `evidence_ids`, `9` checkpoints, `simulate_fail_after_stage="quant_agent"` -> `resume_workflow_id` | `NVDA.US` (`103` sh @ `$145.480`) & `700.HK` (`100`-lot `100` sh @ `HK$417.800`) `PENDING_USER_APPROVAL`; crash (`500`) -> resume (`200`, skipped stages `1..4`, completed `9/9`) | `CONFIRMED` (`PASS`) |
| **`QA-39`** | Live Staging `8011` Proposal Review Gate & Schema V3 Double-Entry OMS (`GET /api/sim/ledger`) | `bypass_risk=true` -> `403`; `approved=false` -> `REJECTED_BY_USER`; `approved=true` -> `EXECUTED_LOCAL_SIM` + `balanced: true` | `bypass_risk=true` -> `403`; `approved=false` -> `REJECTED_BY_USER`; `NVDA.US` & `700.HK` approved -> `FILLED`; `ledger.balanced=true` (`tx_groups_checked=4`, `USD=85014.56`, `HKD=458219.00`) | `CONFIRMED` (`PASS`) |
| **`QA-40`** | Regression re-run on Staging `8011`+`8012` (`NVDA.US` `406` bars, `700.HK` `401` bars) + Secret Scan | `live` quotes `11` fields, `WS /ws/quotes` snapshot+quote, `verify_backtest_output_independently()` `0.00` diff, `0` real secrets | Quotes `200` (`missing_fields=[]`), WS `5` frames (`snapshot` + `4 quote`), `NVDA.US` & `700.HK` (`26` orders each) `max_nav_diff="0.00"`, `319` files scanned -> `0` real secrets | `CONFIRMED` (`PASS`) |
