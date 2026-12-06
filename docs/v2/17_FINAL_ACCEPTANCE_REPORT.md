# 17 AQTS V2 Final Independent Acceptance Report

**Report Date:** `2026-12-05T03:33:30Z` *(Updated for Wave S1–S3 13-Repo & Multi-Agent Expansion)*  
**Independent QA Lead:** `qa-agent-v2` (Wave S3)  
**Target Codebase:** `/root/.gemini/antigravity/scratch/aqts` (`v2/core-rebuild-012` @ `5bdb77db2870092267cb8388b02002c3d4219006`)  
**Evidence Bundle:** [`qa_v2_13repos_evidence.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/qa_v2_13repos_evidence.json) | [`chrome_ops_v2_13repos.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/chrome_ops_v2_13repos.json) | [`qa_v2_final_evidence.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/qa_v2_final_evidence.json)  
**Agent QA Reports:** [`AGENT_SECURITY_AND_PERMISSION_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_SECURITY_AND_PERMISSION_AUDIT.md) | [`AGENT_EXPERIMENT_VALIDATION_REPORT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_EXPERIMENT_VALIDATION_REPORT.md)  
**Status Tag Policy:** `CONFIRMED` | `SUSPECTED` | `BLOCKED` | `NOT_TESTED`

---

## 1. Executive Verdict

- **AQTS V2 Staging Acceptance (`127.0.0.1:8011` + `127.0.0.1:8012`, 13-Repo Expansion & Multi-Agent Research Platform):** **`PASS` (`CONFIRMED`)** — `0` P0/P1 regressions across all static (`244/244 pytest`), offline (`27/27`), `13/13` OSS repo integrity & license quarantine, `15/15` agent security & DLP gates, live Staging 9-stage `NVDA.US` + `700.HK` agent-to-OMS execution, live market data, WebSocket, backtest (`0.00` diff), double-entry ledger, and Playwright (`11/11`) checks.
- **Staging/Production Boundary & Cutover (`127.0.0.1:8010` + `https://aqts.quoriva.eu.cc/`):** **`BLOCKED` (awaiting explicit user cutover approval)** — Production V1 (`3.0.0-rc1`) and `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` (`BUG-MD-03`) remain deliberately untouched until explicit user cutover approval.
- **Non-Blocking V2.1 Hardening Note:** Concurrent `ResearchOrchestrator` instantiation against a shared `agent_platform.db` rotates built-in agent HMAC hashes (`ON CONFLICT(agent_id) DO UPDATE`) — sequential HTTP calls pass cleanly (`CONFIRMED`).

---

## 2. Criterion-by-Criterion Acceptance Matrix (Criteria A–O)

| Criterion | Acceptance Requirement | Verification Evidence & Numbers | Status |
| :--- | :--- | :--- | :--- |
| **A. Production & Backup Safety** | Production `127.0.0.1:8010` untouched; pre-V2 backup verified | `GET http://127.0.0.1:8010/api/health` -> `200 OK` (`version="3.0.0-rc1"`). Backup at `aqts_backups/pre_v2_20261204` (`9/9` SHA-256 verified, bundle verified). | `CONFIRMED` (`PASS`) |
| **B. Static Quality, Typing & Tests** | `pytest`, `ruff`, `mypy`, `doctor.py` all green | `pytest -q`: **`244 passed` (`27.49s`)** (incl. `16/16` agent security tests); `ruff check .`: `0` errors; `ruff format --check`: `109` files formatted; `mypy packages apps`: `0` errors (`64` files); `doctor.py --port 8011`: `PASS`. | `CONFIRMED` (`PASS`) |
| **C. Offline Autonomy & Determinism** | `run_offline_autonomy_suite.py` & `verify_poc_fixture.py` exact | `27/27 PASS`, `max_accounting_error="0.00"`, `external_network_requests_allowed=0`. `BT-POC-001`: `9721.70 / 0.00 / trade_count=2`. | `CONFIRMED` (`PASS`) |
| **D. AGPL Removal & 13-Repo License Compliance** | Zero AGPL (`backtesting`) in runtime; `13/13` OSS repos audited & quarantined (`ai-trader` zero-copy) | `import backtesting` raises `ModuleNotFoundError`; `13/13` repos pass `git fsck --connectivity-only`; `ai-trader` (`d03ff6c`) `LICENSE_STATUS = UNCONFIRMED` (`0` license files, `0` copied symbols in `aqts/`); `tradingagents` (`Apache-2.0`) clean-room Python patterns only. | `CONFIRMED` (`PASS`) |
| **E. Secret Protection & Security Gate** | `0` security violations; `0` real secrets leaked; `0700`/`0600` perms | `scripts/security_audit.py`: `0 violations` (incl. `ai4trade.ai` blocker); secret scan over `319` files: `0` real secret hits (`3` synthetic test strings); `aqts_paper_secrets` `0700`/`0600`. `SinglePaperExecutionGateway` & `AgentRegistry` block unapproved/forged/forbidden actions. | `CONFIRMED` (`PASS`) |
| **F. Real-Time Longbridge Quotes & WS** | `QuoteContext` read-only sidecar (`8012`) + `/api/quotes/*` + `/ws/quotes` (`8011`) | `AAPL.US`/`MSFT.US`/`NVDA.US` (`OPEN`, `ENTITLED`, `LONGBRIDGE_WS_PUSH`) & `700.HK`/`9988.HK` (`CLOSED`, `ENTITLED`) return all 11 fields; WS delivers `snapshot` + `92` live `quote` frames (`5.5s`); `AAPL261218C250000.US` returns `PERMISSION_INSUFFICIENT`. | `CONFIRMED` (`PASS`) |
| **G. WS Disconnect & Auto-Reconnect** | `/v1/simulate-disconnect` recovers automatically without fake prices | `reconnect_count` incremented `2 -> 3`; all `5` symbols auto-resubscribed; `connection_state="CONNECTED"`; `/api/quotes/live` recovered `200 OK`. | `CONFIRMED` (`PASS`) |
| **H. TZ Fix & Zero Synthetic Fallback** | `BUG-MD-04` (`0` weekend bars) + `BUG-MD-01` (`404` on missing real symbol) | Staging `parquet_lake` (`152` symbols, `55,443` bars) has **`0` non-trading bars**. `GET /api/market-data/bars?symbol=DOESNOTEXIST.US` returns **`404`**. | `CONFIRMED` (`PASS`) |
| **I. Backtest Truthfulness & Multi-Symbol** | `BUG-BT-01`..`09` fixed: NAV allocation, `2027+`, determinism, `dataset_sha256` | `3x` runs on `NVDA.US`, `700.HK`, `9988.HK`, `AAPL.US+700.HK` `100%` deterministic (`LICENSED_DATA`, `0` weekend dates); `AAPL.US+700.HK` `avg_cash_ratio_pct="6.1065"`; `2027-01-04` US/HK costs & calendar succeed (`ASSUMPTION_CARRY_FORWARD`). | `CONFIRMED` (`PASS`) |
| **J. Independent Second-Engine Verification & PIT** | `verify_backtest_output_independently()` `0.00` diff + look-ahead rejection | `NVDA.US` (`406` bars, `26` orders) & `700.HK` (`401` bars, `26` orders): `verified=true`, `max_nav_diff="0.00"`, `cash_diff="0.00"`, `pos_diff=0` (plus Wave 5 `9988.HK` `31` orders `0.00` diff). Look-ahead/leaky strategies & `FutureDataLeakageError` rejected. | `CONFIRMED` (`PASS`) |
| **K. OMS Double-Entry Ledger & Risk Gate** | Schema V3 (`fills`, `ledger_entries` `debit==credit`, `LIMIT` freeze/cancel, real MTM, `SELL` guard) | `MARKET` BUY itemized fees + MTM (`unrealized_pnl != 0.00`); `$1.00` AAPL -> `RISK_REJECTED`; `SELL 0` -> `422`; `SELL` on `0` held -> `RISK_REJECTED (INSUFFICIENT_POSITION)`; `LIMIT` freeze `$1622.25` -> cancel -> `$0.00` (`balanced=true`); `match-resting` -> `FILLED` + `nav_history`. | `CONFIRMED` (`PASS`) |
| **L. Idempotency, Concurrency, Backup & Restart** | Replay (`200`), conflict (`409`), 8-thread burst, zip backup, restart persistence | Replay `idempotent_replay=true`; conflict `409`; `8/8` concurrent orders `200 FILLED` (`balanced=true`); backup zip `290` files (`testzip() is None`); kill & restart preserved exact cash/positions/fills. | `CONFIRMED` (`PASS`) |
| **M. 3-Mode Physical Isolation** | `OFFLINE_REPLAY` / `SHADOW_ONLINE` / `BROKER_PAPER` separated; `LIVE` -> `403` | `OFFLINE_REPLAY` returns `OFFLINE_DISABLED` & blocks `/api/quotes/subscribe` (`403`); `POST /api/mode {"mode":"LIVE"}` returns `403`; DBs isolated under `modes/<slug>/`. | `CONFIRMED` (`PASS`) |
| **N. 9-Stage Agent Platform, 6-Agent Lab & Strategies** | 9-stage agent workflow + human approval -> OMS, factor IC/Quantile, 16 strategies | Staging `8011` `NVDA.US` (`103` sh) & `700.HK` (`100` sh) completed `9/9` stages, Bull/Bear debate, `4` citations, `9` checkpoints, `bypass_risk=true` (`403`), `approved=true` -> `EXECUTED_LOCAL_SIM` (`ledger.balanced=true`); plus `multi-agent`, `factor-analysis` (`384` dates), `16/16` strategies. | `CONFIRMED` (`PASS`) |
| **O. Playwright UI & External WSS Cutover** | Headless Chrome `11/11` ops + live market UI `0` errors; external `wss://` cutover | Local/Staging UI: `chrome_ops_v2_13repos.json` (`AQTS_PORT=8016`) **`11/11 true`**, `uncaught_errors: []`; Staging `/#/market` `11/11` telemetry fields rendered (`0` console/page/5xx errors) (**`CONFIRMED`**). External `wss://aqts.quoriva.eu.cc/ws/quotes` (`BUG-MD-03`): **`BLOCKED` / `NOT_TESTED`** pending user-approved proxy cutover. | `CONFIRMED` (UI) / `BLOCKED` (Prod Cutover) |

---

## 3. Section 8 Items 1–9 Acceptance Matrix (13-Repo Expansion & Agent Platform) (`CONFIRMED`)

| Item | Acceptance Requirement | Verification Evidence | Status |
|---:|---|---|---|
| **1** | **13-Repo Integrity & Clean `git fsck`** | All `13/13` repos in `AQTS-RESEARCH/opensource/` (`backtrader`, `vnpy`, `Qbot`, `jesse`, `freqtrade`, `nautilus_trader`, `qlib`, `hummingbot`, `Lean`, `zipline-reloaded`, `alphalens`, `ai-trader`, `tradingagents`) verified present with `git fsck --connectivity-only` exit `0`. | `CONFIRMED` (`PASS`) |
| **2** | **`ai-trader` License Quarantine & Zero-Copy** | `ai-trader` (`d03ff6c`) confirmed `0` `LICENSE`/`COPYING`/`NOTICE` files (`LICENSE_STATUS = UNCONFIRMED`, `BLOCKED`); `0` copied files/code inside `aqts/`. | `CONFIRMED` (`PASS`) |
| **3** | **Full Static, Offline & Secret Gates** | `pytest -q` (`244 passed`), `ruff check .`, `ruff format --check` (`109` files), `mypy packages apps` (`64` files), `security_audit.py` (`0` violations), `verify_poc_fixture.py` (`9721.70`/`0.00`/`2`), `run_offline_autonomy_suite.py` (`27/27`, `0` egress), secret scan (`319` files, `0` real secrets). | `CONFIRMED` (`PASS`) |
| **4** | **All 15 Section 6 Agent Security Checks** | `15/15` verified via `test_v2_agent_platform_security.py` (`16/16`) + independent probe on temp DB & Staging (`401`/`403`/`409`/`410`, PIT, citations, context isolation, `HOLD` downgrade, timeout fallback, DLP `ai4trade.ai` block, HK `100`-lot clamp, SQLite append-only triggers). | `CONFIRMED` (`PASS`) |
| **5** | **9-Stage Pipeline & Checkpoint Resume** | Staging `8011` `NVDA.US` + `700.HK` completed `9/9` stages (`task_intake` -> `report_persisted`), Bull/Bear 2-turn debate, `4` citations each, `9` checkpoints; `simulate_fail_after_stage="quant_agent"` -> `resume_workflow_id` skipped stages `1..4` and recovered `9/9`. | `CONFIRMED` (`PASS`) |
| **6** | **Human Approval Gate & Double-Entry OMS** | `bypass_risk=true` -> `403`; `approved=false` -> `REJECTED_BY_USER`; `approved=true` (`NVDA.US` `103` sh, `700.HK` `100` sh) -> `EXECUTED_LOCAL_SIM` (`FILLED`) via `IndependentRiskEngine`; `GET /api/sim/ledger` `balanced=true` (`tx_groups_checked=4`, `USD=85014.56`, `HKD=458219.00`). | `CONFIRMED` (`PASS`) |
| **7** | **Live Quotes, WS & Backtest Regressions** | Staging `8011`+`8012`: `GET /api/quotes/live` (`200`, `5` symbols, `11/11` fields), `WS /ws/quotes` (`snapshot` + `quote` frames), `verify_backtest_output_independently()` on `NVDA.US` (`406` bars) & `700.HK` (`401` bars) (`0.00` diff). | `CONFIRMED` (`PASS`) |
| **8** | **Playwright UI & Production Boundary** | `AQTS_PORT=8016` `run_operations_check.py` `11/11 true` (`uncaught_errors=[]`); `127.0.0.1:8010/api/health` untouched (`200 OK`, `3.0.0-rc1`); `aqts_runtime_state` & `aqts_paper_secrets` untouched. | `CONFIRMED` (`PASS`) |
| **9** | **QA Documentation & Machine Evidence** | `qa_v2_13repos_evidence.json`, `AGENT_SECURITY_AND_PERMISSION_AUDIT.md`, `AGENT_EXPERIMENT_VALIDATION_REPORT.md`, `14_TEST_MATRIX.md`, `15_SECURITY_AUDIT.md`, and `17_FINAL_ACCEPTANCE_REPORT.md` authored & verified. | `CONFIRMED` (`PASS`) |

---

## 3. Open Items for Wave 6 Cutover (Requires User Approval)

1. **`BUG-MD-03` (OpenResty WebSocket Headers):** Apply the documented `Upgrade` / `Connection "upgrade"` diff in [`16_DEPLOYMENT_AND_ROLLBACK.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/16_DEPLOYMENT_AND_ROLLBACK.md) and test `wss://aqts.quoriva.eu.cc/ws/quotes`.
2. **Production Service Switch:** Install `aqts-quote-sidecar.service` (`127.0.0.1:8012`), sync the TZ-repaired `parquet_lake`, update `aqts-web.service` (`127.0.0.1:8010`) to V2 `SHADOW_ONLINE`, and re-verify `/api/health` + `https://aqts.quoriva.eu.cc/`.
