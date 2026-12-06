# AQTS V2 Wave 6B Independent QA & Security Verification Report

- **Verification Timestamp (UTC):** `2026-12-05T04:21:27Z`
- **Evaluator Role:** `qa-wave6-final` (read-only detached worktree verification)
- **Target Worktree & Commit:** `/root/.gemini/antigravity/scratch/aqts_v2_wt/qa_wave6_final` @ `5fac954` (`v2/core-rebuild-012`)
- **Python Runtime:** `/root/.gemini/antigravity/scratch/aqts_venv_py312/bin/python`
- **Live Endpoints Verified (Read-Only / Staging):**
  - Staging API: `http://127.0.0.1:8011` (`3.2.0-v2-staging`, `SHADOW_ONLINE`)
  - Quote Sidecar: `http://127.0.0.1:8012/v1/health` (`CONNECTED`, `read_only: true`, `trade_context_enabled: false`)
  - Production Health Check (untouched): `http://127.0.0.1:8010/api/status` (`3.0.0-rc1`, `LOCAL_SIMULATION_ONLY`)
- **Raw Log Directory:** `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/`

---

## 1. Executive Summary & Sign-Off Conclusion

**Overall Verdict:** **`STAGING_VERIFIED_READY_FOR_CUTOVER_DECISION` (`18 / 19` Registered Bugs Closed & Staging Verified; `BUG-MD-03` Open/Blocked Pending Operator Production Cutover)**

All **10 independent QA checks** executed cleanly from scratch against the isolated worktree `5fac954` and live Staging/Sidecar services (`127.0.0.1:8011`, `127.0.0.1:8012`), with **0 test failures** across **`252` pytest tests** (including all 5 new regression tests in `tests/unit/test_v2_wave6_residual_closures.py`), `0` ruff/mypy/security-audit violations, `0` known CVEs in `pip-audit`, exact offline PoC & autonomy soak convergence (`9721.70`, `max_accounting_error=0.00`), full double-entry ledger conservation and 12-thread concurrent idempotency verification, live verification of all 5 newly closed engineering residuals on `127.0.0.1:8011`, and untouched Production (`127.0.0.1:8010`).

Across the **19 registered defects** (`AQTS_19_BUG_CLOSURE_MATRIX.md`):
- **`18` Bugs `CLOSED_STAGING_VERIFIED`**:
  - Prior 13 closed bugs re-verified on `5fac954`: `BUG-MD-02`, `BUG-MD-04`, `BUG-BT-01`, `BUG-BT-02`, `BUG-BT-03`, `BUG-BT-06`, `BUG-BT-08`, `BUG-SIM-01`, `BUG-SIM-02`, `BUG-SIM-03`, `BUG-SIM-04`, `BUG-MODE-01`, `BUG-OPS-01`.
  - Newly closed & verified 5 engineering residuals in commit `5fac954`:
    1. **`BUG-MD-01` (P0)**: Dynamic HK `lot_size` resolution via `_resolve_lot_size()` (`_lot_size_cache` + `RealtimeQuoteHub.get_static_info()`) wired into `apps/api/src/aqts_api/app.py` (`/api/backtests/run`, `/api/optimize/params`, `/api/sim/orders`, `/api/risk/evaluate`); `BADREAL99.US` -> `404`.
    2. **`BUG-BT-04` (P1)**: `_PARAM_OPTIMIZE_GRIDS` & `_instantiate_strategy()` parameter wiring across all `16` registered strategies in `apps/api/src/aqts_api/app.py` (`/api/optimize/params` returns `trials_executed > 1` on `ema_crossover`, `ma_macd`, `volatility_targeting`, etc.).
    3. **`BUG-BT-05` (P0)**: Explicit US FINRA TAF (`$0.000166/sh` sell, `$8.30` cap) and CAT (`$0.000035/sh` both sides) in `VersionedCostModel(include_us_taf_cat=True)` (`US_FULL_REGULATORY_2025_2026`), plus `_load_pit_fx_table()` reading `parquet_lake/fx/usdhkd_pit.json` (`fx_source == "PIT_FX_LAKE"`).
    4. **`BUG-BT-07` (P1)**: `code_commit_sha` (`_resolve_code_commit_sha()` -> `"5fac954"`) persisted in `EventBacktestOutput` & `/api/backtests/run`, plus `run_multi_scenario_cross_validation()` covering `CostMode.BASE`, HKD 100-lot, splits, and multiple strategies (`5/5` scenarios `max_nav_diff == 0.00`).
    5. **`BUG-BT-09` (P2)**: Sortino downside deviation denominator aligned to `(len(daily_rets) - 1)` matching Sharpe sample std in `performance.py`, dynamic `annualization_factor=260` (`calendar_basis="UNION_US_HK_260"`) for multi-market backtests, and FX-converted `open_positions_count` + `open_positions_mtm_pnl` reporting when `closed_trades_count == 0`.
- **`1` Bug `OPEN / BLOCKED`**: `BUG-MD-03` (P0) — Production OpenResty vhost `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` still points to `127.0.0.1:8010` without WebSocket `Upgrade` headers, intentionally untouched per safety policy until production cutover approval.

---

## 2. Independent Execution Matrix (Checks 1–10)

| Check # | Verification Scope | Exact Command | Exit Code | Key Observed Metrics / Result | Raw Log Path |
| :--- | :--- | :--- | :---: | :--- | :--- |
| **1** | Full Pytest Suite | `/root/.gemini/antigravity/scratch/aqts_venv_py312/bin/python -m pytest -v` | `0` | **`252 passed`**, `0 failed`, `1` Starlette httpx deprecation warning (`29.57s`) | [01_pytest.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/01_pytest.log) |
| **2** | Ruff Lint & Format | `python -m ruff check .` & `python -m ruff format --check packages apps scripts tests` | `0` | `All checks passed!`; `113 files already formatted` | [02_ruff.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/02_ruff.log) |
| **3** | Mypy Strict Type Check | `python -m mypy packages apps` | `0` | `Success: no issues found in 66 source files` | [03_mypy.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/03_mypy.log) |
| **4** | Security Audit & Secret Scan | `python scripts/security_audit.py` + `git grep` secret scan + `git grep -i ai4trade` | `0` | `SECURITY_AUDIT_PASSED: 0 violations`; `0` real secrets leaked; `ai4trade` only in DLP blocklist/audit/tests/docs | [04_security_audit.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/04_security_audit.log) |
| **5** | Isolated `pip-audit` CVE Scan | Temp venv `/tmp/aqts_pip_audit_final`: `pip-audit -r requirements-v2.0.lock` & `pip-audit -r venv_freeze.txt` | `0` | `No known vulnerabilities found` (both lockfile & `aqts_venv_py312` freeze; `0` CVEs; temp venv removed) | [05_pip_audit.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/05_pip_audit.log) |
| **6** | Offline PoC Fixture | `python scripts/verify_poc_fixture.py` | `0` | `run_id: BT-POC-001`, `final_cash: 9721.70`, `final_nav: 9721.70`, `max_accounting_error: 0.00`, `trade_count: 2` | [06_poc_fixture.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/06_poc_fixture.log) |
| **7** | Offline Autonomy & Soak Suite | `python scripts/run_offline_autonomy_suite.py --repeats 3 --soak-cycles 60` | `0` | `overall_status: PASS`; `27/27` scenario runs passed; `60/60` soak cycles per repeat; `60/60` privilege escalations blocked; `max_accounting_error: 0.00` | [07_offline_autonomy.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/07_offline_autonomy.log) |
| **8** | Ledger Conservation, OMS Idempotency, Concurrency & Math | Isolated temp-dir Python verification (OMS + 3-mode + `CostModel` + `cross_validation` + Sortino `N-1`) | `0` | `tx_groups=8`, `sum_debit=321498.72 == sum_credit=321498.72`, `usd_frozen=0.00`; 12-thread idempotency `1` filled / `11` duplicate blocked (`1` fill, `cash_deducted=1001.70`); oversell & `$1.00` vs `$348.00` `RISK_REJECTED`; 3 isolated DBs & `LIVE` refused; TAF/CAT, 5-scenario cross-val (`0.00` diff), Sortino `-10.6489` (`N-1`) verified | [08_ledger_oms_stress.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/08_ledger_oms_stress.log) |
| **9** | Live Staging API & Sidecar Check | Live HTTP verification (`127.0.0.1:8011` + `127.0.0.1:8012/v1/health`) | `0` | Sidecar `CONNECTED` (`read_only=true`, `trade_context_enabled=false`); Staging `SHADOW_ONLINE` (`registered_strategies=16`); `700.HK` `247` bars (`0` weekends, `2026-12-04` present); `BADREAL99.US` -> `404`; DSL CRUD/422/export SHA-256/backtest/compare + cleanup; `/api/optimize/params` (`ema_crossover=9`, `ma_macd=9`, `volatility_targeting=4`); `buy_and_hold` `NVDA.US,700.HK` (`fx_source=PIT_FX_LAKE`, `code_commit_sha=5fac954`, `calendar_basis=UNION_US_HK_260`, `open_positions_count=2`, `open_positions_mtm_pnl=-29572.73`); `/api/sim/valuation` (`unrealized_pnl=-2292.49`); `/api/sim/ledger` (`balanced=True`) | [09_staging_api.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/09_staging_api.log) |
| **10** | Safety Boundaries & Git History | `curl 127.0.0.1:8010/api/status`, `PAPER_RUN_AUTHORIZATION.md`, `ai-trader` `LICENSE`, OpenResty config, `git log -n 10` | `0` | Prod `8010` untouched (`3.0.0-rc1`, `LOCAL_SIMULATION_ONLY`); `approved: false`; `ai-trader` has no `LICENSE` & `0` copied code; OpenResty still on `8010` without `Upgrade`; `HEAD` = `5fac954`, clean worktree | [10_safety_boundaries.log](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/10_safety_boundaries.log) |

---

## 3. Detailed Verification Findings

### 3.1 `pip-audit` Details (Check 5)
- Executed in isolated temporary venv `/tmp/aqts_pip_audit_final` (then deleted) without modifying `/root/.gemini/antigravity/scratch/aqts_venv_py312` or `requirements-v2.0.lock`.
- Both `pip-audit -r requirements-v2.0.lock` and `pip-audit` against `aqts_venv_py312` `pip freeze` returned exit code `0` (`No known vulnerabilities found`).

### 3.2 Independent Ledger, OMS, Concurrency & Mathematical Checks (Check 8)
- **Double-entry conservation (`ledger_entries`)**: Across Market BUY (`10 AAPL.US @ 200.00`), resting LIMIT BUY (`20 AAPL.US @ 190.00`), partial fill (`10/20` via `match_resting_orders`), `cancel_order()`, full cancel (`5 NVDA.US @ 120.00`), and `convert_fx(1000.00 USD -> 7800.00 HKD @ 7.800000)`, direct SQLite query over `ledger_entries` confirmed `8` `tx_group_id` groups (`24` rows) with **`sum_debit = 321498.72 == sum_credit = 321498.72`** and `usd_frozen == 0.00`.
- **12-Thread Concurrent Duplicate `idempotency_key`**: `ThreadPoolExecutor(max_workers=12)` submitting `QA-CONCURRENT-IDEMP-FINAL` (`BUY 5 AAPL.US @ 200.00`) resulted in **`1` `FILLED` and `11` `ValueError` duplicate rejections**, `fills_recorded = 1`, `shares_added = 5`, `cash_deducted = 1001.70`, and balanced double-entry invariants.
- **Negative Risk Gates**: `SELL 99999 AAPL.US` -> `RISK_REJECTED` (`INSUFFICIENT_POSITION`); `BUY 10 AAPL.US @ 1.00` vs `348.00` reference -> `RISK_REJECTED` (`ABNORMAL_PRICE_DEVIATION:0.9971`).
- **Mode Isolation & `LIVE` Refusal**: `ModeIsolatedRuntimeManager` created distinct DBs (`offline_oms.db`, `shadow_oms.db`, `paper_oms.db`); both `parse_runtime_mode("LIVE")` and `create_app(..., runtime_mode="LIVE")` raised `ModeIsolationError`.
- **Newly Closed Wave 6B Mathematical Checks**:
  - `VersionedCostModel(mode=CostMode.BASE, include_us_taf_cat=True)`: `BUY 1000 @ 100` -> `finra_taf_fee=0.00`, `cat_fee=0.04`; `SELL 100000 @ 100` -> `finra_taf_fee=8.30` (cap), `cat_fee=3.50`.
  - `run_multi_scenario_cross_validation()`: `5/5` scenarios (`US_BASE_SMA`, `US_BASE_RSI`, `US_BASE_DONCHIAN`, `US_BASE_SPLIT_CA`, `HK_HKD_BASE_SMA`) passed in `CostMode.BASE` with `max_nav_diff=0.00`.
  - `BUG-BT-09` Sortino `(N-1)`: On NAV path `100.00 -> 90.00 -> 72.00` (`r1=-0.10, r2=-0.20, mean=-0.15`), `compute_performance_metrics()` produced **`sortino_ratio = -10.6489`** (exact `N-1=1` denominator vs `-15.0598` under `N`) and emitted the open-position MTM warning with `open_positions_mtm_pnl=-28.00`.

### 3.3 Live Staging API Verification Details (Check 9)
- **Sidecar (`127.0.0.1:8012/v1/health`)**: `200`, `connection_state: CONNECTED`, `read_only: true`, `trade_context_enabled: false`, `papertrading: true`, `6` subscribed symbols (`700.HK`, `9988.HK`, `AAPL.US`, `MSFT.US`, `NVDA.US`, `TSLA.US`).
- **Status & Mode (`127.0.0.1:8011`)**: `GET /api/status` (`200`, `version: 3.2.0-v2-staging`, `mode: SHADOW_ONLINE`, `registered_strategies: 16`); `GET /api/mode` (`active_mode: SHADOW_ONLINE`, `shadow_oms.db`, `live_trading_allowed: false`, `broker_paper_write_enabled: false`).
- **Live Quotes & Market Bars**: `GET /api/quotes/live?symbols=NVDA.US,700.HK,9988.HK,AAPL.US` -> `200` (`4` quotes). `GET /api/market-data/bars?symbol=700.HK&market=HK&start_date=2025-12-04&end_date=2026-12-04` -> `200`, `247` bars, `0` weekend dates, range `2025-12-04`..`2026-12-04`, `origin_tag: LICENSED_DATA`. `BADREAL99.US` -> `404`.
- **Custom Strategy DSL API**: `POST /api/custom-strategies` with `eval('1+1')` -> `422`; valid v1 (`0.30` weight) -> `200` (`cs-c3858ba263`), PUT v2 (`0.60`) -> `200`, `GET /versions` -> `2` versions, `POST /duplicate` -> `200` (`cs-ae6961eda8`), `GET /export?version=1` -> `spec_sha256` matched canonical SHA-256 (`409d2a2a8d4f...`), `POST /api/backtests/run` (`custom:cs-c3858ba263@v1`) -> `200` (`final_nav=92010.49`), `POST /api/backtests/compare` -> `3` comparisons; both temporary strategies deleted via `DELETE`.
- **5 Newly Closed Engineering Residuals Verified on Live `8011`**:
  - `POST /api/optimize/params`: `ema_crossover` (`trials_executed=9`, `best_params={'fast': 5, 'slow': 21}`), `ma_macd` (`trials_executed=9`, `best_params={'fast_ma': 5, 'slow_ma': 20}`), `volatility_targeting` (`trials_executed=4`, `best_params={'period': 10}`).
  - `POST /api/backtests/run` on `NVDA.US,700.HK` (`buy_and_hold`): `fx_source="PIT_FX_LAKE"`, `code_commit_sha="5fac954"`, `metrics.calendar_basis="UNION_US_HK_260"`, `metrics.open_positions_count=2`, `metrics.open_positions_mtm_pnl="-29572.73"`, `warnings=["NO_CLOSED_TRADES: 2 open position(s) active (MTM unrealized PnL=-29572.73); closed-trade ratios N/A."]`.
  - `POST /api/risk/evaluate` on `700.HK`: `qty=100 -> 200`, `qty=50 -> 400` (`HK market order quantity must be a multiple of 100`).
- **Simulation Valuation & Ledger**:
  - `GET /api/sim/valuation` -> `200` (`price_basis: LONGBRIDGE_WS_PUSH`, `nav_base: 161940.88`, `unrealized_pnl: -2292.49`).
  - `GET /api/sim/ledger` -> `200`, `invariants.balanced: true`, `tx_groups_checked: 4`, `count: 10`.

### 3.4 Safety & Licensing Boundaries (Check 10)
- **Production (`127.0.0.1:8010/api/status`)**: Untouched (`version: "3.0.0-rc1"`, `mode: "LOCAL_SIMULATION_ONLY"`).
- **Broker Paper Write Gate (`PAPER_RUN_AUTHORIZATION.md`)**: `approved: false`, all numeric limits `0`; Staging `GET /api/mode` confirms `broker_paper_write_enabled: false`, `live_trading_allowed: false`.
- **OpenResty Production Vhost (`/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf`)**: Intentionally untouched (`proxy_pass http://127.0.0.1:8010;` without WebSocket `Upgrade` headers); `BUG-MD-03` remains `OPEN / BLOCKED` awaiting operator cutover approval.
- **AI-Trader License & Clean-Room Isolation**: `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/` has **no `LICENSE` file** (`UNCONFIRMED`), and `git grep -i ai4trade` / `git grep -iE 'ai-trader|ai4trade|copied from ai-trader' -- packages apps` confirmed `0` copied code — only defensive domain blocklist entries in `packages/research_os/src/aqts_research/agent_platform.py` and `scripts/security_audit.py`.
