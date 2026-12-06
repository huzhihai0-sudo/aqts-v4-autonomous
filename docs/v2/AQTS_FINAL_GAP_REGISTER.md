# AQTS V2 — Final Gap & Blocker Register (Production Cutover Update)

**Audit Date:** `2026-12-05`  
**Code Baseline:** `v2/core-rebuild-012` @ `5fac954` (+ Wave 6B acceptance & Production Cutover docs, tagged `snapshot-014-v2-prod-cutover`)  
**Target Environment:** Production (`127.0.0.1:8010`, `SHADOW_ONLINE`, systemd `aqts-web.service`) + Read-Only Quote Sidecar (`127.0.0.1:8012`, systemd `aqts-quote-sidecar.service`) + OpenResty (`https://aqts.quoriva.eu.cc`); temporary Staging (`8011`) retired cleanly.  
**Policy:** Every open, blocked, or deferred item is disclosed explicitly without masking.

---

## 1. Critical Governance & Operational Blockers / Cutover Resolutions

| Gap ID | Category | Current Status | Exact Description & Evidence | Resolution / What Unblocks It |
|---|---|---|---|---|
| **`GAP-W6-01`** | **Production Service Cutover (`8010`)** | **`CLOSED` (`2026-12-05`)** | Following explicit user approval, pre-cutover backup was created and SHA-256 verified (`/root/.gemini/antigravity/scratch/aqts_backups/pre_cutover_20261205/`), `aqts-quote-sidecar.service` (`127.0.0.1:8012`, `CONNECTED`, `read_only: true`) was installed, and `aqts-web.service` (`127.0.0.1:8010`) was upgraded to V2 `3.2.0-v2-staging` (`SHADOW_ONLINE`). Temporary Staging (`8011`) was retired after verification. | Resolved & verified on Production `127.0.0.1:8010`. |
| **`GAP-W6-02`** | **`BUG-MD-03` OpenResty WebSocket Upgrade** | **`CLOSED` (`2026-12-05`)** | Added dedicated `location /ws/` block (`proxy_http_version 1.1`, `Upgrade $http_upgrade`, `Connection "upgrade"`, `proxy_read_timeout 3600s`) to `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf`, validated with `openresty -t`, and reloaded `1Panel-openresty-LsrP`. Verified direct `ws://127.0.0.1:8010/ws/quotes` snapshot + external `https://aqts.quoriva.eu.cc/ws/quotes` HTTP/1.1 upgrade route (`HTTP/1.1 401` behind Basic Auth). | Resolved (`19 / 19` registered bugs now closed). |
| **`GAP-W6-03`** | **Production DB Schema V3 Migration & Lake Sync** | **`CLOSED` (`2026-12-05`)** | Synced TZ-cleaned `152`-symbol `parquet_lake` (`286` files, `0` corrupted, `0` HK weekend bars) + `fx/usdhkd_pit.json` into `/root/.gemini/antigravity/scratch/aqts_runtime_state/`, preserved production `aqts_state.db` (`6` saved experiments, upserted `9988.HK` -> `152` watchlist symbols), and initialized Schema V3 `modes/shadow_online/shadow_oms.db` (`balanced: true`). | Resolved & verified via `/api/diagnostics` & `/api/sim/ledger`. |
| **`GAP-W6-04`** | **Longbridge `BROKER_PAPER` Simulated Order Writes** | **`BLOCKED` / `FROZEN`** | `PAPER_RUN_AUTHORIZATION.md` has `approved: false`; Staging `GET /api/mode` confirms `broker_paper_write_enabled: false`, `live_trading_allowed: false`, and Sidecar `8012` has `trade_context_enabled: false`. Live trading remains permanently prohibited. | Explicit signed user batch authorization (`PAPER_RUN_AUTHORIZATION.md`) with per-order/daily limits for any future Longbridge paper write batch. |
| **`GAP-W6-05`** | **Official Antigravity `/browser` Agent Interactive E2E** | **`BLOCKED` (Environment)** | Official `browser` subagent failed in `mcp_chrome_devtools_list_pages` (`ENOENT: /root/.config/google-chrome/DevToolsActivePort`). Headless Linux host has `google-chrome` `158.0.8127.88` installed without an active remote-debugging desktop Chrome session. Zero interactive Browser Agent screenshots captured ([`AQTS_BROWSER_E2E_REPORT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AQTS_BROWSER_E2E_REPORT.md)). | Launch Chrome with `chrome://inspect/#remote-debugging` enabled (`DevToolsActivePort` active) or inspect via controlled `ssh -N -L 8011:127.0.0.1:8011`, then re-run `/browser`. |

---

## 2. Engineering Residual Closure Record (`Wave 6B @ 5fac954`)

All **5 previously open engineering residuals** identified during initial Wave 6 QA were remediated and verified in [`5fac954`](file:///root/.gemini/antigravity/scratch/aqts/tests/unit/test_v2_wave6_residual_closures.py) by `qa-wave6-final`:

- `BUG-MD-01` HK `static_info().lot_size` (`_resolve_lot_size` in `app.py`): **`CLOSED_STAGING_VERIFIED`**
- `BUG-BT-04` All-16-strategy optimization grids (`_PARAM_OPTIMIZE_GRIDS` & `_instantiate_strategy` in `app.py`): **`CLOSED_STAGING_VERIFIED`**
- `BUG-BT-05` US FINRA TAF/CAT line items (`cost_model.py`) & `PIT_FX_LAKE` (`_load_pit_fx_table` in `app.py` + `usdhkd_pit.json`): **`CLOSED_STAGING_VERIFIED`**
- `BUG-BT-07` `code_commit_sha` persistence & `run_multi_scenario_cross_validation()` (`5/5` `CostMode.BASE` scenarios `0.00` diff): **`CLOSED_STAGING_VERIFIED`**
- `BUG-BT-09` Sortino `(N-1)` sample denominator, `UNION_US_HK_260` calendar basis, and `open_positions_count` / `open_positions_mtm_pnl` (`performance.py` & `event_engine.py`): **`CLOSED_STAGING_VERIFIED`**

### Remaining Non-Blocking Operational Note

| Gap ID | Module | Severity | Status | Exact Technical Note |
|---|---|---|---|---|
| **`GAP-ENG-06`** | **Concurrent `ResearchOrchestrator` Init** (`orchestrator_v2.py`) | **P2** | **`NON_BLOCKING_RESIDUAL`** | `ResearchOrchestrator.__init__` re-registers built-in agents via `ON CONFLICT(agent_id) DO UPDATE`, rotating HMAC hashes. Safe under Staging's single-process serialized execution (`mutation_lock`); future multi-worker deployment should initialize built-in agents idempotently only if absent or share a keystore. |

---

## 3. Legal & Interactive UI Quarantine Items

| Gap ID | Scope | Status | Constraint |
|---|---|---|---|
| **`GAP-LIC-01`** | **`HKUDS/AI-Trader`** (`d03ff6c0`) | **`LICENSE_STATUS = UNCONFIRMED` (`BLOCKED`)** | Root `LICENSE` deleted in upstream commit `676233a4`; zero license/notice files on `HEAD`. Code copying and distribution into AQTS remain strictly prohibited (`0` copied symbols verified). |
| **`GAP-UI-01`** | **Interactive Screenshots of New Custom Strategy UI** | **`NOT_TESTED_IN_LIVE_BROWSER`** | Backend API CRUD/version/duplicate/export/backtest/compare and static JS syntax (`12/12` `node --check`) are verified, **but** live Browser-Agent click-through of `#cs-builder-card` waits on unblocking `GAP-W6-05`. |
