# AQTS V2 — Wave 6B Final Acceptance & Release Consolidation Report

**Acceptance Date:** `2026-12-05`  
**Git Branch:** `v2/core-rebuild-012`  
**Code Baseline Commit:** `5fac954` *(plus Wave 6B & Production Cutover docs; tagged `snapshot-014-v2-prod-cutover`)*  
**Production Service:** `http://127.0.0.1:8010` (`aqts-web.service`, `3.2.0-v2-staging`, mode `SHADOW_ONLINE`, proxied via `https://aqts.quoriva.eu.cc`)  
**Quote Sidecar:** `http://127.0.0.1:8012` (`aqts-quote-sidecar.service`, read-only Longbridge `QuoteContext`, `trade_context_enabled: false`)  
**Staging Service:** `127.0.0.1:8011` *(cleanly retired after Production Cutover verification)*  
**Release Artifacts Directory:** `/root/.gemini/antigravity/scratch/aqts_recovery/release_014_prod_cutover/`  
**Previous Wave 6B Receipt:** [`SNAPSHOT_RECEIPT_013.json`](file:///root/.gemini/antigravity/scratch/aqts_recovery/release_013_wave6/SNAPSHOT_RECEIPT_013.json)
**Current Cutover Receipt:** [`SNAPSHOT_RECEIPT_014.json`](file:///root/.gemini/antigravity/scratch/aqts_recovery/release_014_prod_cutover/SNAPSHOT_RECEIPT_014.json)

---

## 1. Baseline Reconciliation (`9666800` -> `ea57bde` -> `5fac954`)

Wave 6 started from an expected baseline of `9666800` (`snapshot-012-v2-staging`). Branch `v2/core-rebuild-012` had already cleanly reached `b5fccce` (`snapshot-013-v2-13repos`) completing the 13-repo expansion and Agent Platform. Wave 6 then closed all functional & engineering gaps cleanly on Staging without touching Production:

| Commit | Tag | Scope Summary |
|---|---|---|
| `9666800` | `snapshot-012-v2-staging` | AQTS V2 11-repo core rebuild (`QuoteContext` sidecar, market-data TZ fix, backtest overhaul, Schema V3 double-entry OMS, 3-mode isolation, initial Staging deployment) |
| `0209192`..`b5fccce` | `snapshot-013-v2-13repos` | Wave S1–S3 13-repo expansion (`AI-Trader` `UNCONFIRMED`, `TradingAgents` `Apache-2.0` clean-room Python patterns, 7-module Agent Platform, 9-stage orchestrator, `16` security QA tests) |
| **`ea57bde`** | *(Wave 6 W6-2)* | **Safe Declarative Custom Strategy DSL MVP** (`dsl_strategy.py`, SQLite versioning in `local_store.py`, `/api/custom-strategies/*` API, backtest/compare integration, offline-safe UI editor, `test_v2_custom_strategy_dsl.py`) |
| `366b7a5` | *(Wave 6A)* | Initial Wave 6 QA reports (`13/19` closed, uncovering `5` remaining non-cutover engineering items) |
| **`5fac954`** | *(Wave 6B)* | **Closed all 5 remaining non-cutover engineering items** (`BUG-MD-01` HK dynamic `lot_size`, `BUG-BT-04` 16-strategy optimization grids, `BUG-BT-05` FINRA TAF/CAT & `PIT_FX_LAKE`, `BUG-BT-07` `code_commit_sha` & 5-scenario `CostMode.BASE` cross-validation, `BUG-BT-09` Sortino `(N-1)` + `UNION_US_HK_260` + open-position MTM) |
| `fdf5a9f` | `snapshot-013-v2-wave6` | Finalized Wave 6B acceptance & QA reports (`18/19` closed) + Snapshot 013 packaging & Google Drive sync |
| *Prod Cutover* | `snapshot-014-v2-prod-cutover` | **Production Cutover Completed (`2026-12-05`):** `aqts-web.service` (`8010`, `SHADOW_ONLINE`), `aqts-quote-sidecar.service` (`8012`), OpenResty `/ws/` Upgrade reloaded (`BUG-MD-03` closed -> **`19/19` closed**), Staging (`8011`) retired |

---

## 2. Independent Verification Verdict (`qa-wave6-final` @ `5fac954`)

Full report: [`AQTS_INDEPENDENT_QA_REPORT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_INDEPENDENT_QA_REPORT.md)  
Raw logs: `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/wave6_qa_final_logs/01_pytest.log` .. `10_safety_boundaries.log`

| Verification Gate | Exit Code | Observed Output |
|---|:---:|---|
| **`pytest -v` (Full Suite)** | `0` | **`252 passed`**, `0 failed` (`29.57s`, incl. `5/5` Wave 6B residual tests) |
| **`ruff check` & `ruff format --check`** | `0` | `All checks passed!`, `113 files already formatted` |
| **`mypy packages apps` (`strict`)** | `0` | `Success: no issues found in 66 source files` |
| **`scripts/security_audit.py` + Secret Scan** | `0` | `SECURITY_AUDIT_PASSED: 0 violations`; `0` leaked secrets; `0` `AI-Trader` code copied |
| **`pip-audit` (Isolated `/tmp` venv)** | `0` | `No known vulnerabilities found` (both `requirements-v2.0.lock` & `aqts_venv_py312` freeze) |
| **`scripts/verify_poc_fixture.py`** | `0` | `BT-POC-001`, `final_cash=9721.70`, `final_nav=9721.70`, `max_accounting_error=0.00`, `trade_count=2` |
| **`scripts/run_offline_autonomy_suite.py`** | `0` | `PASS`; `27/27` scenarios, `60/60` soak cycles per repeat, `60/60` privilege escalations blocked |
| **Ledger Conservation, Concurrency & Math** | `0` | `8` `tx_group_id` groups balanced (`sum_debit=321498.72 == sum_credit=321498.72`), `usd_frozen=0.00`; `12`-thread idempotency `1` fill / `11` rejected (`1001.70`); oversell & `$1` vs `$348` `RISK_REJECTED`; 3-mode DBs & `LIVE` refused; TAF/CAT `$8.30`/`$3.50`, `5`-scenario cross-val (`0.00` diff), Sortino `-10.6489` (`N-1`) verified |
| **Live Staging API (`8011` + `8012`)** | `0` | Sidecar `CONNECTED` (`read_only=true`); `700.HK` `247` bars (`0` weekends, `2026-12-04` present); `BADREAL99.US` -> `404`; DSL CRUD/`422`/export SHA-256/backtest/compare passed; `/api/optimize/params` (`ema_crossover=9`, `ma_macd=9`, `volatility_targeting=4`); `NVDA.US,700.HK` backtest (`fx_source=PIT_FX_LAKE`, `code_commit_sha=5fac954`, `calendar_basis=UNION_US_HK_260`, `open_positions_count=2`, `open_positions_mtm_pnl=-29572.73`); MTM `unrealized_pnl=-2292.49`; `/api/sim/ledger` `balanced=True` |
| **Production & Paper Write Safety** | `0` | Prod `8010` untouched (`3.0.0-rc1`); `PAPER_RUN_AUTHORIZATION.md` `approved: false`; OpenResty untouched (`BUG-MD-03` `OPEN / BLOCKED`) |

---

## 3. Specialized Audit Outcomes (Wave 6B Scope)

1. **Official Antigravity Browser Agent E2E ([`AQTS_BROWSER_E2E_REPORT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_BROWSER_E2E_REPORT.md)):** **`BLOCKED`** — Chrome DevTools MCP failed with `ENOENT: /root/.config/google-chrome/DevToolsActivePort` (re-verified at `5fac954`: file still absent on headless server). Headless scripts were intentionally **not** substituted.
2. **Custom Strategy Builder ([`AQTS_STRATEGY_BUILDER_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_STRATEGY_BUILDER_AUDIT.md)):** All `14` capabilities delivered via Safe Declarative JSON DSL (`ZERO` `eval`/`exec`/Python code execution) and verified via `pytest` + live Staging `8011` API; interactive `/browser` UI verification awaits Browser Agent unblock.
3. **19-Bug Closure Matrix ([`AQTS_19_BUG_CLOSURE_MATRIX.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_19_BUG_CLOSURE_MATRIX.md)):** **`19 / 19` CLOSED** (`18` `CLOSED_STAGING_VERIFIED` deployed to Production `127.0.0.1:8010` + `1` `CLOSED_PRODUCTION_VERIFIED` for `BUG-MD-03` OpenResty `/ws/` Upgrade), `0` `PARTIALLY_CLOSED`, `0` `OPEN / BLOCKED`, `0` `OPEN / NOT_REMEDIATED`.
4. **13-Repository Open-Source Audit ([`AQTS_13_REPOSITORY_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_13_REPOSITORY_AUDIT.md)):** `13/13` clones verified; `ai-trader` quarantined (`UNCONFIRMED`, `0` copied code); `tradingagents` (`Apache-2.0`) clean-room Python/`Decimal` patterns adopted; `0` AGPL/GPL packages in runtime.
5. **Final Gap Register ([`AQTS_FINAL_GAP_REGISTER.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_FINAL_GAP_REGISTER.md)):** `GAP-W6-01..03` now **`CLOSED`** (`2026-12-05`); remaining intentional freeze/environment items (`GAP-W6-04` paper write freeze, `GAP-W6-05` desktop Chrome remote debugging, `GAP-LIC-01` `AI-Trader` quarantine) explicitly disclosed.

---

## 4. Trading Safety Boundaries & Cutover Status

- `OFFLINE_REPLAY`: Full deterministic offline simulation & ledger testing permitted.
- `SHADOW_ONLINE` (active Production `127.0.0.1:8010` + `https://aqts.quoriva.eu.cc`): Read-only Longbridge quotes (`aqts-quote-sidecar.service` on `127.0.0.1:8012`) + local SQLite double-entry simulation (`modes/shadow_online/shadow_oms.db`), HTTP Basic Auth enforced.
- `BROKER_PAPER`: External broker write API strictly frozen (`approved: false`, `broker_paper_write_enabled: false`, `trade_context_enabled: false`).
- `LIVE` / `REAL`: Permanently blocked (`ModeIsolationError` / HTTP `403`).
- **Completed Operator Approvals (`2026-12-05`):** Items 1–3 (Production Cutover `8010` + `8012`, OpenResty `/ws/` `BUG-MD-03` patch & reload, Schema V3 + `152`-symbol lake sync) executed and verified; pre-cutover backup archived at `/root/.gemini/antigravity/scratch/aqts_backups/pre_cutover_20261205/`.
- **Optional Future Authorizations:** Longbridge `BROKER_PAPER` bounded test batch (`PAPER_RUN_AUTHORIZATION.md`), or desktop Chrome remote-debugging (`ssh -N -L 8010:127.0.0.1:8010`) for Official `/browser` interactive screenshots.
