# AQTS V2 Multi-Agent Experiment & Live Staging E2E Validation Report

**Validation Date:** `2026-12-05T03:33:30Z`  
**QA Lead:** `qa-agent-v2` (Independent Staging E2E & Ledger Audit)  
**Staging Endpoints:** `http://127.0.0.1:8011` (`SHADOW_ONLINE`, `3.2.0-v2-staging`) + `http://127.0.0.1:8012` (Read-Only Quote Sidecar)  
**Untouched Production:** `http://127.0.0.1:8010` (`3.0.0-rc1`, `200 OK`)  
**Raw Machine Evidence:** [`qa_v2_13repos_evidence.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/qa_v2_13repos_evidence.json)  
**Status Tag Policy:** `CONFIRMED` | `SUSPECTED` | `BLOCKED` | `NOT_TESTED`

---

## 1. Live Staging `8011` 9-Stage Agent Workflow Validation (`CONFIRMED`)

All workflows executed against real `LICENSED_DATA` bars stored in Staging's `/root/.gemini/antigravity/scratch/aqts_v2_staging_state/parquet_lake` via `POST http://127.0.0.1:8011/api/agents/research/run` and verified via `GET http://127.0.0.1:8011/api/agents/research/{workflow_id}`.

### 1.1 Pipeline Matrix (`NVDA.US` + `700.HK` + Checkpoint Recovery)

| Workflow ID | Symbol / PIT Window | Stages Completed (`9/9`) | Evidence / Debate / Checkpoints | Signal & Proposal Outcome | Status |
|---|---|---|---|---|---|
| **`WF-QA-NVDA-20261205033235`** | `NVDA.US` (full `406`-bar range to `2026-12-03`) | `task_intake` -> `report_persisted` (`9/9`) | `4` `EV-*` citations, `2`-turn Bull/Bear debate, `9` checkpoints | `SELL` @ `$150.570` -> `quantity=0`, `status="REJECTED_RISK:ZERO_ALLOCATION_AFTER_RISK_AND_LOT_CAP"` (flat account short-sell blocked) | `CONFIRMED` (`PASS`) |
| **`WF-QA-NVDA-BUY-20261205033235`** | `NVDA.US` (`end_date="2025-06-18"`, PIT uptrend) | `task_intake` -> `report_persisted` (`9/9`) | `4` `EV-*` citations, `2`-turn Bull/Bear debate, `9` checkpoints, `EXP-WF-QA-NVDA-BUY-20261205033235` | `BUY` **`103`** shares @ **`$145.480`** (`USD`), `status="PENDING_USER_APPROVAL"` | `CONFIRMED` (`PASS`) |
| **`WF-QA-700HK-20261205033235`** | `700.HK` (full `401`-bar range to `2026-12-04`) | `task_intake` -> `report_persisted` (`9/9`) | `4` `EV-*` citations, `2`-turn Bull/Bear debate, `9` checkpoints | `SELL` @ `HK$334.400` -> `quantity=0`, `status="REJECTED_RISK:ZERO_ALLOCATION_AFTER_RISK_AND_LOT_CAP"` (flat account short-sell blocked) | `CONFIRMED` (`PASS`) |
| **`WF-QA-700HK-BUY-20261205033235`** | `700.HK` (`end_date="2026-11-10"`, `account_nav_base="500000.00"`) | `task_intake` -> `report_persisted` (`9/9`) | `4` `EV-*` citations, `2`-turn Bull/Bear debate, `9` checkpoints, `EXP-WF-QA-700HK-BUY-20261205033235` | `BUY` **`100`** shares (HK `100`-share lot clamped) @ **`HK$417.800`** (`HKD`), `status="PENDING_USER_APPROVAL"` | `CONFIRMED` (`PASS`) |
| **`WF-QA-RESUME-20261205033235`** | `NVDA.US` (`simulate_fail_after_stage="quant_agent"` -> `resume_workflow_id`) | Crash (`HTTP 500` after stage 4) -> Resume (`HTTP 200`, `9/9`) | `resumed_from_stage="quant_agent"`, `skipped_stages=["task_intake","fundamental_agent","macro_agent","quant_agent"]` | Completed stages `5..9`, emitted `PROP-WF-QA-RESUME-20261205033235` | `CONFIRMED` (`PASS`) |

---

## 2. Human Approval Gate & Schema V3 Double-Entry OMS Execution (`CONFIRMED`)

Tested on live Staging `8011` via `POST /api/agents/proposals/{proposal_id}/review` and verified against `GET /api/sim/ledger`, `GET /api/agents/audit-log`, and `GET /api/agents/experiments`:

1. **Risk-Bypass Rejection (`bypass_risk=true`):**
   - `POST /api/agents/proposals/PROP-WF-QA-NVDA-BUY-20261205033235/review` with `{"approved": true, "reviewer_id": "qa_lead", "bypass_risk": true}` -> **HTTP `403`**: `"Bypassing IndependentRiskEngine is strictly prohibited."` (`UNAUTHORIZED_TOOL_BLOCKED` logged).
2. **Unapproved Rejection (`approved=false`):**
   - `POST /api/agents/proposals/PROP-WF-QA-RESUME-20261205033235/review` with `{"approved": false, "reviewer_id": "qa_lead", "bypass_risk": false}` -> **HTTP `200`**, `status: "REJECTED_BY_USER"`, `executed: false` (`PROPOSAL_REJECTED_BY_USER` logged; zero OMS mutation).
3. **Approved Local Simulation Execution (`approved=true`, `bypass_risk=false`):**
   - **`NVDA.US` (`PROP-WF-QA-NVDA-BUY-20261205033235`):** **HTTP `200`**, `status: "EXECUTED_LOCAL_SIM"`, `executed: true`, `client_order_id: "SIM-PROP-WF-QA-NVDA-BUY-20261205033235"`, `order_state: "FILLED"`, `filled_qty: 103`, `risk_action: "APPROVE"`, `risk_reason: "APPROVED_LOCAL_SIMULATION_ONLY"`.
   - **`700.HK` (`PROP-WF-QA-700HK-BUY-20261205033235`):** **HTTP `200`**, `status: "EXECUTED_LOCAL_SIM"`, `executed: true`, `client_order_id: "SIM-PROP-WF-QA-700HK-BUY-20261205033235"`, `order_state: "FILLED"`, `filled_qty: 100` (exact HK `100`-share board lot), `risk_action: "APPROVE"`, `risk_reason: "APPROVED_LOCAL_SIMULATION_ONLY"`.
4. **Double-Entry OMS Ledger Verification (`GET /api/sim/ledger`):**
   - `invariants.balanced`: **`true`** (`tx_groups_checked: 4`, `entries_count: 10`).
   - `USD` cash: `100000.00 -> 85014.56` (`103 * 145.480 = 14984.44` + `1.00` fee = `14985.44`, `frozen_cash: "0.00"`).
   - `HKD` cash: `500000.00 -> 458219.00` (`100 * 417.800 = 41780.00` + `1.00` fee = `41781.00`, `frozen_cash: "0.00"`).
5. **Experiment Registry (`GET /api/agents/experiments`):**
   - `8` experiment entries persisted with zero survivorship bias (`PROPOSED` and `REJECTED_RISK` outcomes both retained).

---

## 3. Core Regression Re-Verification (`CONFIRMED`)

| Regression Area | Target / Method | Observed Result | Status |
|---|---|---|---|
| **Live Longbridge Quotes** | `GET http://127.0.0.1:8011/api/quotes/live?symbols=AAPL.US,MSFT.US,NVDA.US,700.HK,9988.HK` | HTTP `200`, `quote_count=5`, `missing_fields_by_symbol: []` across all 11 required fields (`ENTITLED`, `CONNECTED`). | `CONFIRMED` (`PASS`) |
| **WebSocket Push** | `WS ws://127.0.0.1:8011/ws/quotes?symbols=AAPL.US,MSFT.US,NVDA.US,700.HK,9988.HK` | Received `5` frames (`1` `snapshot` covering all 5 symbols + `4` `quote` frames). | `CONFIRMED` (`PASS`) |
| **Independent Backtest Verifier** | `verify_backtest_output_independently()` on real Staging `NVDA.US` (`406` bars, `26` orders, `100k USD`) & `700.HK` (`401` bars, `26` orders, `500k HKD`) | Both symbols: `verified: true`, `max_nav_diff: "0.00"`, `cash_diff: "0.00"`, `pos_diff: 0`, `discrepancies: []`. | `CONFIRMED` (`PASS`) |
| **Headless Chrome Ops Suite** | `AQTS_PORT=8016` `run_operations_check.py` -> [`chrome_ops_v2_13repos.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/chrome_ops_v2_13repos.json) | **`11/11 true`**, `uncaught_errors: []`. | `CONFIRMED` (`PASS`) |
| **Production Isolation** | `GET http://127.0.0.1:8010/api/health` | HTTP `200`, `version: "3.0.0-rc1"`, `mode: "LOCAL_OFFLINE_RESEARCH_AND_SIMULATION"`, `broker_live_trading_enabled: false`. | `CONFIRMED` (`PASS`) |
