# 15 AQTS V2 Security, Isolation & License Compliance Audit

**Audit Date:** `2026-12-05T03:33:30Z` *(Updated for Wave S1–S3 13-Repo & Multi-Agent Expansion)*  
**Auditor:** `qa-agent-v2` (Wave S3 Independent Security & Compliance Gate)  
**Companion Agent Audit:** [`AGENT_SECURITY_AND_PERMISSION_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/AGENT_SECURITY_AND_PERMISSION_AUDIT.md)  
**Status Tag Policy:** `CONFIRMED` | `SUSPECTED` | `BLOCKED` | `NOT_TESTED`

---

## 1. Secret Management & Leak Scan (`CONFIRMED`)

1. **Secrets Directory Permissions (`CONFIRMED`, raw secret values NEVER read or printed):**
   - Directory `/root/.gemini/antigravity/scratch/aqts_paper_secrets`: `drwx------` (`0700`, `root:root`).
   - All `8` contained files (`longbridge_paper.env`, `web_basic_auth.txt`, `audit_longbridge_quotes.py`, `fetch_longbridge_raw.py`, `fix_fetch_tz.py`, `ingest_longbridge_to_lake.py`, `quote_feed_sidecar.py`, `shadow_readonly_probe.py`): `-rw-------` (`0600`, `root:root`).
2. **Repository & Research Secret Leak Scan (`CONFIRMED`):**
   - Scanned **`319`** text/source/doc files across `/root/.gemini/antigravity/scratch/aqts/` and `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/` (excluding read-only `opensource/`) for API key prefixes (`sk-`, `ghp_`, `tvly-`, `fc-`, `gt_live_`, Longbridge app/secret/token prefixes, and PEM private key headers).
   - **Real secret hits:** **`0`**.
   - **False-positive synthetic test fixtures (`3` hits, verified safe):**
     - `tests/integration/test_p0_fixes_regression.py:135`: dummy redaction test fixture (`sk-...`) asserting `***REDACTED***`.
     - `tests/integration/test_v20_ai_research.py:29`: dummy redaction test fixture (`sk-...`) asserting `***REDACTED***`.
     - `tests/unit/test_v2_agent_platform_security.py:510,637`: dummy `sk-...` strings asserting context stripping and DLP rejection (`ExternalDataLeakageError`).
3. **Static Code Security Audit (`CONFIRMED`):**
   - `python scripts/security_audit.py`: **`SECURITY_AUDIT_PASSED: 0 violations across packages/, apps/, scripts/, and config/.`** (now also enforces `ai4trade.ai` URL blocking via `FORBIDDEN_DOMAIN_URL_PATTERNS`).
   - Zero `longbridge` / `longport` / `TradeContext` imports anywhere inside `packages/`, `apps/`, `scripts/`, or `aqts_venv_py312`.

---

## 2. Broker Execution & Read-Only Sidecar Isolation (`CONFIRMED`)

1. **Read-Only Quote Sidecar (`127.0.0.1:8012`, `quote_feed_sidecar.py`) (`CONFIRMED`):**
   - Bound strictly to `127.0.0.1:8012` (never publicly exposed).
   - `GET /v1/health` verified: `read_only: true`, `trade_context_enabled: false`, `papertrading: true`.
   - Uses `QuoteContext` only; `TradeContext` is never instantiated.
2. **Broker Execution Fail-Closed Gate (`SinglePaperExecutionGateway`) (`CONFIRMED`):**
   - Verified via negative tests:
     - `PaperRunAuthorization(approved=False)` raises `BrokerAuthorizationError("PaperRunAuthorization is NOT approved (safe default is disabled).")` before touching transport.
     - `active_mode=RuntimeMode.SHADOW_ONLINE` raises `ModeIsolationError("SinglePaperExecutionGateway requires BROKER_PAPER mode, got SHADOW_ONLINE.")` even when `approved=True`.
   - Production & Staging `/api/health` both verify `broker_live_trading_enabled: false` and `bind_policy: "127.0.0.1_ONLY"`.

---

## 3. Runtime Mode Physical Isolation (`BUG-MODE-01` Remediated) (`CONFIRMED`)

1. **3-Mode Physical Separation (`CONFIRMED`):**
   - Staging `/api/mode` confirms `allowed_modes: ["OFFLINE_REPLAY", "SHADOW_ONLINE", "BROKER_PAPER"]`, `live_trading_allowed: false`, `broker_paper_write_enabled: false`.
   - Each mode uses physically separated roots under `<AQTS_STATE_DIR>/modes/{offline_replay,shadow_online,broker_paper}/` (`shadow_oms.db`, `shadow_state.db`, etc.).
2. **Forbidden Mode Rejection (`CONFIRMED`):**
   - `POST /api/mode` with `{"mode": "LIVE"}` returns **HTTP `403`** (`ModeIsolationError`).
3. **Offline Network Egress Isolation (`CONFIRMED`):**
   - Switching Staging to `OFFLINE_REPLAY` causes `GET /api/quotes/live` to return `status: "OFFLINE_DISABLED"` and `POST /api/quotes/subscribe` to return **HTTP `403`**.
   - `run_offline_autonomy_suite.py` verified `external_network_requests_attempted: 6`, `external_network_requests_allowed: 0`.

---

## 4. Open-Source & Dependency License Compliance (`CONFIRMED`)

1. **AGPL-3.0 Dependency Removal (`CONFIRMED`):**
   - V1 `backtesting==0.6.6` (`AGPL-3.0-or-later`) has been **completely removed** from `pyproject.toml`, `requirements-v0.1.lock`, `requirements-v2.0.lock`, and uninstalled from `/root/.gemini/antigravity/scratch/aqts_venv_py312`.
   - Verified `import backtesting` raises `ModuleNotFoundError` and `pip list` shows zero `backtesting` packages.
   - `cross_validation.py` now uses the clean-room native `Decimal` `independent_verifier.py`.
2. **GPL/LGPL/UNCONFIRMED OSS Clean-Room Boundary (`CONFIRMED`):**
   - `HKUDS/AI-Trader` (`ai-trader`, `d03ff6c056b32ced735adf7c19ed8175adb1c8df`, **`LICENSE_STATUS = UNCONFIRMED`** — `LICENSE` deleted in `676233a4`), `backtrader` (`GPL-3.0-or-later`), `freqtrade` (`GPL-3.0-only`), `Qbot` (mixed `GPL-3.0` + `CC-BY-NC-SA-4.0` + `27` binaries), and `nautilus_trader` (`LGPL-3.0-only`) remain strictly quarantined in `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` (`REFERENCE_ONLY` / `BLOCKED` for core copy). Zero files or `PYTHONPATH` entries link any of the 13 repos into `aqts/`.
   - `TauricResearch/TradingAgents` (`tradingagents`, `121265d18d467ac717f7af99cb0d669c15d2e73c`, `Apache-2.0`) is adopted solely via clean-room Python 3.12 + `Decimal` architecture (`EvidenceStore`, specialist isolation, `Memory` settlement) with zero TS/OFL font assets bundled.
3. **Runtime Dependency License Posture (`CONFIRMED`):**
   - `requirements-v2.0.lock` (`46` entries, including `websockets==17.4` `BSD-3-Clause`) contains **0 `GPL` / `AGPL` / `LGPL` packages**.
   - Sidecar venv (`aqts_paper_probe_venv`) uses `longbridge==5.6.1` (`MIT OR Apache-2.0`).

---

## 5. Transport & Reverse Proxy Security (`CONFIRMED` / `BLOCKED` pending cutover)

1. **External Basic Auth & TLS (`CONFIRMED`):**
   - `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` enforces HTTPS (`TLSv1.2`/`TLSv1.3`), HTTP->HTTPS `301`, `auth_basic`, `X-Frame-Options "DENY"`, `X-Content-Type-Options "nosniff"`, `Strict-Transport-Security`, and `Referrer-Policy "no-referrer"`.
2. **Pending Cutover Item — OpenResty WebSocket Upgrade (`BUG-MD-03`) (`BLOCKED` until user-approved cutover):**
   - Production `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` currently lacks `proxy_set_header Upgrade $http_upgrade;` and `proxy_set_header Connection "upgrade";`.
   - Intentionally NOT modified during Wave 5 QA so production `127.0.0.1:8010` stays untouched; exact diff provided in [`16_DEPLOYMENT_AND_ROLLBACK.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/16_DEPLOYMENT_AND_ROLLBACK.md).
3. **External `wss://aqts.quoriva.eu.cc/ws/quotes` (`NOT_TESTED`):**
   - Deferred to post-cutover verification after user approves proxy patch & reload (local `ws://127.0.0.1:8011/ws/quotes` is `CONFIRMED` `PASS`).
4. **No Research Leakage (`CONFIRMED`):**
   - `/root/.gemini/antigravity/scratch/AQTS-RESEARCH` is outside `/opt/1panel/www/sites/aqts.quoriva.eu.cc` and is never served by FastAPI or OpenResty.

---

## 6. Clean-Room Multi-Agent Platform Security & DLP Boundary (`CONFIRMED`)

- **15/15 Agent Security Gates (`AGENT_SECURITY_AND_PERMISSION_AUDIT.md`):** HMAC-SHA256 `AgentRegistry` (`IDENTITY_FORGERY_BLOCKED`), `FORBIDDEN_CAPABILITIES` (`SUBMIT_BROKER_ORDER`, `READ_BROKER_CREDENTIALS`, `BYPASS_RISK_ENGINE`, `EXTERNAL_CLOUD_SYNC`, `UNLIMITED_COPY_TRADE` -> `403` / `UnauthorizedToolError`), duplicate/expired signal blocking, US/HK symbol-market bijection, causal quote timestamp ordering, strict PIT `FutureDataLeakageError` & `UnverifiedSourceError`, `build_isolated_context` stripping, contradictory model -> `HOLD`, bounded timeout fallback, checkpoint resume, `ai4trade.ai` + payload DLP (`ExternalDataLeakageError`), `review_and_route_proposal` human-approval + `IndependentRiskEngine` gate, HK `100`-share lot clamping, and SQLite append-only `agent_audit_log` `UPDATE`/`DELETE` triggers all verified `CONFIRMED`.
- **Non-Blocking Concurrency Observation (`CONFIRMED` in unit probe / `SUSPECTED` under concurrent HTTP load):** Re-instantiating `ResearchOrchestrator` against the same `agent_platform.db` rotates built-in agent HMAC hashes via `ON CONFLICT(agent_id) DO UPDATE`, which can invalidate an overlapping instance's cached tokens; tracked for V2.1 hardening.
