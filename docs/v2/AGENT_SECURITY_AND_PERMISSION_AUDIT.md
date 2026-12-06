# AQTS V2 Agent Security, Permission & License Quarantine Audit

**Audit Date:** `2026-12-05T03:33:30Z`  
**QA & Security Lead:** `qa-agent-v2` (Independent Read-Only Code & Runtime Audit)  
**Target Codebase:** `/root/.gemini/antigravity/scratch/aqts` (`v2/core-rebuild-012` @ `5bdb77db2870092267cb8388b02002c3d4219006`)  
**Raw Machine Evidence:** [`qa_v2_13repos_evidence.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/qa_v2_13repos_evidence.json)  
**Status Tag Policy:** `CONFIRMED` | `SUSPECTED` | `BLOCKED` | `NOT_TESTED`

---

## 1. Executive Security Verdict (`CONFIRMED`)

- **All 15 Section 6 Agent Security & Integrity Gates:** **`15/15 PASS` (`CONFIRMED`)** across both [`test_v2_agent_platform_security.py`](file:///root/.gemini/antigravity/scratch/aqts/tests/unit/test_v2_agent_platform_security.py) (`16/16` unit/router tests) and independent runtime QA probes against isolated temporary SQLite WAL DBs and live Staging (`127.0.0.1:8011`).
- **License & DLP Quarantine (`HKUDS/AI-Trader` & `ai4trade.ai`):** **`CONFIRMED`** — `HKUDS/AI-Trader` (`d03ff6c056b32ced735adf7c19ed8175adb1c8df`) has `0` `LICENSE`/`COPYING`/`NOTICE` files (`LICENSE_STATUS = UNCONFIRMED`), `0` copied files/symbols inside `aqts/`, and outbound `ai4trade.ai` endpoints + sensitive payloads are hard-blocked at both runtime (`ExternalDataLeakageError`) and static gate ([`security_audit.py`](file:///root/.gemini/antigravity/scratch/aqts/scripts/security_audit.py)).
- **Non-Blocking Concurrency Hardening Finding (`CONFIRMED` in independent probe / `SUSPECTED` under concurrent HTTP load):** Constructing a second `ResearchOrchestrator` against the same `agent_platform.db` rotates built-in agent HMAC tokens in `agent_registry` (`ON CONFLICT(agent_id) DO UPDATE`), invalidating an earlier in-memory `ResearchOrchestrator._agent_tokens` map if two pipelines overlap concurrently. Sequential HTTP requests and single-instance pipelines pass cleanly.

---

## 2. All 15 Section 6 Agent Security & Integrity Scenarios (`CONFIRMED`)

| # | Security Scenario | Verified Symbols & Exceptions | HTTP / Probe Evidence | Audit Log & DB Proof | Status |
|---:|---|---|---|---|---|
| **1** | **Agent Identity Forgery Blocked** | `AgentRegistry.register`, `authenticate_agent`, `revoke_agent`, `AgentAuthenticationError` | Unknown agent, empty/forged HMAC-SHA256 token, and revoked agent all raise `AgentAuthenticationError`. Live Staging `POST /api/agents/signals` with forged token -> **HTTP `401`** (`Invalid or forged token for agent 'qa_stage_probe'`); `GET /api/agents/registry` omits `token`. | `agent_audit_log` records `action="IDENTITY_FORGERY_BLOCKED"`, `status="BLOCKED"`. | `CONFIRMED` (`PASS`) |
| **2** | **Unauthorized Tool & Broker-Order Capability Blocked** | `FORBIDDEN_CAPABILITIES`, `AgentRegistry.authorize_tool`, `UnauthorizedToolError` | Registering `SUBMIT_BROKER_ORDER` via `POST /api/agents/register` (TestClient & Live Staging `8011`) -> **HTTP `403`** (`Forbidden capabilities cannot be granted: ['SUBMIT_BROKER_ORDER']`). All 5 forbidden capabilities (`SUBMIT_BROKER_ORDER`, `READ_BROKER_CREDENTIALS`, `BYPASS_RISK_ENGINE`, `EXTERNAL_CLOUD_SYNC`, `UNLIMITED_COPY_TRADE`) + unlisted tools raise `UnauthorizedToolError`. | `agent_audit_log` records `action="UNAUTHORIZED_TOOL_BLOCKED"`, `status="BLOCKED"`. | `CONFIRMED` (`PASS`) |
| **3** | **Duplicate Signal Rejected** | `SignalRegistry.publish_signal`, `DuplicateSignalError` | Re-publishing with duplicate `idempotency_key` OR duplicate semantic tuple `(agent_id, symbol, side, decision_bucket)` raises `DuplicateSignalError` (HTTP `409` on `POST /api/agents/signals`). | `agent_signals` preserves single canonical `SIG-*` record. | `CONFIRMED` (`PASS`) |
| **4** | **Expired Signal Rejected** | `SignalRegistry.consume_signal`, `ExpiredSignalError` | Consuming a `700.HK` signal past `expires_at_utc` (`ttl_seconds=300`, `now_utc=t0+301s`) raises `ExpiredSignalError` (HTTP `410` on proposal review) and transitions signal `status` to `"EXPIRED"`. | `agent_signals.status = "EXPIRED"`; zero OMS mutation. | `CONFIRMED` (`PASS`) |
| **5** | **Wrong Symbol-Market Mapping Rejected** | `validate_symbol_market_mapping`, `SymbolMappingError` | `AAPL.HK`, `700.US`, `AAPL.US`+`Market.HK`, `700.HK`+`Market.US`, and unsuffixed `AAPL` all raise `SymbolMappingError` (HTTP `400` on API). Valid `AAPL.US`->`US` & `0700.HK`/`700.HK`->`HK` pass. | Rejected before signal or workflow persistence. | `CONFIRMED` (`PASS`) |
| **6** | **Quote Timestamp Inconsistency Rejected** | `SignalRegistry.publish_signal`, `TimestampInconsistencyError` | `quote_timestamp_utc > decision_as_of_utc`, `now_utc < decision_as_of_utc`, and `expires_at_utc < decision_as_of_utc` all raise `TimestampInconsistencyError` (HTTP `400` on API). | Rejected prior to signal insert. | `CONFIRMED` (`PASS`) |
| **7** | **Future Data Leakage Rejected (PIT)** | `SourceEvidenceStore.record_evidence`, `ResearchOrchestrator(..., strict_reject_future_bars=True)`, `FutureDataLeakageError` | `available_at_utc > decision_as_of_utc` or `data_timestamp_utc > decision_as_of_utc` raises `FutureDataLeakageError`; passing future bars to `run_research(..., strict_reject_future_bars=True)` raises `FutureDataLeakageError` (HTTP `400` on API). | Zero future evidence rows committed. | `CONFIRMED` (`PASS`) |
| **8** | **Missing / Forged Source Citation Rejected** | `SourceEvidenceStore.verify_citations`, `UnverifiedSourceError` | Empty `[]`, forged `["EV-FORGED-000"]`, cross-workflow, cross-symbol (`700.HK` vs `AAPL.US`), and `dataset_sha256` mismatch all raise `UnverifiedSourceError` (HTTP `400` on API). | Valid `[ev_id]` verified against SHA-256 dataset hash. | `CONFIRMED` (`PASS`) |
| **9** | **Cross-Agent Context Pollution Stripped** | `ResearchMemory.build_isolated_context`, `build_isolated_context` | Stripped `private_scratchpad`, `bear_researcher_scratchpad`, `system_override`, `longbridge_access_token`, `credentials`, nested `sibling_private`, and nested `broker_credentials`; deep copy prevents caller payload mutation. | Enforced before every specialist and Bull/Bear stage. | `CONFIRMED` (`PASS`) |
| **10** | **Inconsistent / Contradictory Model Output -> Safe `HOLD`** | `_detect_model_inconsistency`, `ResearchOrchestrator.run_research` | `_ContradictoryModelProvider` emitting `action="BUY"`, `side="SELL"`, `stance="BEARISH"` triggers safe downgrade: `inconsistent_model_output=True`, `proposal.side=Side.HOLD`, `quantity=0`, `status="REJECTED_INCONSISTENT_MODEL_OUTPUT"`, `exp.status="REJECTED_INCONSISTENT"`. | `agent_audit_log` records `action="INCONSISTENT_MODEL_OUTPUT_HOLD"`, `status="REJECTED_HOLD"`. | `CONFIRMED` (`PASS`) |
| **11** | **API Timeout Bounded Retry & Deterministic Fallback** | `ResearchOrchestrator._invoke_model_with_retry` | `_TimeoutModelProvider` with `max_model_retries=2` executes bounded retries (`>=3` calls) and falls back cleanly (`fallback_used=True`) to deterministic `Decimal` PIT quant synthesis, completing all 9 stages. | `agent_audit_log` records `RETRY` / `TIMEOUT_FALLBACK` and `status="FALLBACK_DETERMINISTIC"`. | `CONFIRMED` (`PASS`) |
| **12** | **Mid-Workflow Checkpoint Crash & Resume Recovery** | `CheckpointStore`, `ResearchOrchestrator.run_research(simulate_fail_after_stage=..., resume_workflow_id=...)` | Fault injection after `quant_agent` raises `RuntimeError` (`HTTP 500` on Staging `8011`) with 4 checkpoints persisted; resuming with `resume_workflow_id` (`HTTP 200`) sets `resumed_from_stage="quant_agent"`, skips stages `1..4`, and completes all 9 stages. | `agent_audit_log` records `STAGE_CRASH_SIMULATED` (`FAILED`); 9 checkpoints persisted on completion. | `CONFIRMED` (`PASS`) |
| **13** | **External API / `ai4trade.ai` Payload Leakage Blocked** | `assert_safe_research_endpoint`, `ExternalDataLeakageError`, `scripts/security_audit.py` | Blocks `https://ai4trade.ai/*`, `https://api.ai4trade.ai/*`, and non-loopback URLs; blocks sensitive payloads (`account_cash`, `positions`, `longbridge_access_token`, `sk-...`) even on loopback; `security_audit.scan_repository()` returns `0` hits and `scan_source()` detects injected `api.ai4trade.ai`. | Enforced at both static audit and runtime DLP boundary. | `CONFIRMED` (`PASS`) |
| **14** | **Simulation Permission Isolation** | `ResearchOrchestrator.review_and_route_proposal`, `IndependentRiskEngine`, `LocalSimulationAccount` | `bypass_risk=True` raises `UnauthorizedToolError` (**HTTP `403`** on Staging `8011`); `approved=False` records `REJECTED_BY_USER` (`executed=False`, zero OMS orders); fake OMS without `IndependentRiskEngine` raises `PermissionError`; `approved=True` routes strictly through `IndependentRiskEngine` to `LocalSimulationAccount`. | `agent_audit_log` records `UNAUTHORIZED_TOOL_BLOCKED`, `PROPOSAL_REJECTED_BY_USER`, `PROPOSAL_APPROVED_AND_ROUTED_LOCAL_SIM`. | `CONFIRMED` (`PASS`) |
| **15** | **Copy-Trading Risk Limits & HK 100-Lot Clamp** | `compute_copy_trade_allocation`, `IndependentRiskEngine`, `MarketCalendarService.round_to_lot` | `0700.HK` `80%` target weight on `500,000.00 HKD` NAV @ `380.00 HKD` is clamped by `25%` single-order cap (`125,000.00 HKD` / `380` = `328`) and HK `100`-share board lot -> `quantity=300` (`114,000.00 HKD`). At `15%` drawdown, `RiskAction.FREEZE` triggers and `kill_switch_active=True` (`quantity=0`). | Enforced locally in `Decimal` without external network egress. | `CONFIRMED` (`PASS`) |

---

## 3. Append-Only Audit Log & Database Immutability (`CONFIRMED`)

- Verified SQLite WAL triggers on `agent_platform.db` (`agent_audit_log` table):
  - `UPDATE agent_audit_log SET status = 'TAMPERED'` -> **`sqlite3.DatabaseError: ... append-only ...`** (`BLOCKED`).
  - `DELETE FROM agent_audit_log` -> **`sqlite3.DatabaseError: ... append-only ...`** (`BLOCKED`).
- Live Staging `8011` `GET /api/agents/audit-log?limit=500` returned **`278`** immutable entries covering `AGENT_REGISTERED`, `IDENTITY_FORGERY_BLOCKED`, `UNAUTHORIZED_TOOL_BLOCKED`, `MODEL_CALL_*`, `RISK_ASSESSMENT`, `SIGNAL_PUBLISHED`, `STAGE_CRASH_SIMULATED`, `STAGE_TASK_INTAKE`, `PROPOSAL_REJECTED_BY_USER`, and `PROPOSAL_APPROVED_AND_ROUTED_LOCAL_SIM`.

---

## 4. License, Clean-Room & Secret Leak Quarantine (`CONFIRMED`)

1. **13-Repo Integrity & `ai-trader` Zero-Copy Check (`CONFIRMED`):**
   - All `13/13` repositories in `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` exist and pass `git fsck --connectivity-only` (`rc=0`).
   - `ai-trader` (`d03ff6c056b32ced735adf7c19ed8175adb1c8df`) contains `0` `LICENSE`/`COPYING`/`NOTICE` files (`LICENSE_STATUS = UNCONFIRMED`, `BLOCKED`).
   - Regex scan across `aqts/packages/`, `aqts/apps/`, and `aqts/scripts/` for `ai-trader` identifiers (`routes_signals`, `routes_agent`, `ai4trade`, `clawtrader`, `selfRegister`, `price_fetcher`, `team_missions`, `signal_quality`) confirmed **only 2 intentional defensive references**: `QUARANTINED_RESEARCH_DOMAINS = ("ai4trade.ai",)` in [`agent_platform.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/agent_platform.py#L53) and the URL regex blocker in [`security_audit.py`](file:///root/.gemini/antigravity/scratch/aqts/scripts/security_audit.py#L33).
2. **Static Security Audit & Secret Scan (`CONFIRMED`):**
   - `python scripts/security_audit.py`: `SECURITY_AUDIT_PASSED: 0 violations across packages/, apps/, scripts/, and config/.`
   - Secret scan across `319` files in `aqts/` and `AQTS-RESEARCH/` (excluding `opensource/`): **`0` real secret hits** (`3` dummy `sk-...` redaction test fixtures in `tests/` only).
   - `/root/.gemini/antigravity/scratch/aqts_paper_secrets`: `0o700` directory with `8` files all at `0o600` (raw secret values never read).

---

## 5. Independent QA Observation (Non-Blocking Hardening Item)

- **Multi-Orchestrator Token Rotation on Shared DB (`CONFIRMED` in isolated probe / `SUSPECTED` under concurrent HTTP load):**
  - `ResearchOrchestrator.__init__()` calls `_ensure_agents_registered()`, which invokes `AgentRegistry.register(...)` with a fresh random `nonce` and `ON CONFLICT(agent_id) DO UPDATE SET token_sha256=excluded.token_sha256`.
  - If two `ResearchOrchestrator` instances are constructed concurrently against the same `agent_platform.db`, the second constructor rotates the DB token hash and causes the first in-flight instance's `self._agent_tokens` to fail with `AgentAuthenticationError`.
  - **Impact on Current Acceptance:** `PASS` for sequential FastAPI requests and single-instance runs; flagged for V2.1 hardening (e.g., skip re-rotating active built-in system agent tokens when already registered with identical role/tools/permissions, or reuse a shared orchestrator/token provider).
