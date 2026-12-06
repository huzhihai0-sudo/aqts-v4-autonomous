# 18 Multi-Agent Research & Agent-Native Platform Audit (`Wave S1 + Wave S2`)

**Audit Date:** `2026-12-05`  
**Status Summary:** `CONFIRMED` (static repository & git provenance audits), `BLOCKED` (`HKUDS/AI-Trader` code reuse & external cloud connectivity), `NOT_TESTED` (zero cloned OSS runtime execution or external calls to `ai4trade.ai` / `api.tauric.ai`)  
**Audited Inputs:**
- [`REPO_REVIEW_AI_TRADER.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/repository-audits/REPO_REVIEW_AI_TRADER.md) & [`metadata_ai_trader.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/repository-audits/metadata_ai_trader.json)
- [`REPO_REVIEW_TRADINGAGENTS.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/repository-audits/REPO_REVIEW_TRADINGAGENTS.md) & [`metadata_tradingagents.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/repository-audits/metadata_tradingagents.json)
- [`REUSABLE_COMPONENTS_AI_TRADER.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/reusable-components/REUSABLE_COMPONENTS_AI_TRADER.md) & [`REUSABLE_COMPONENTS_TRADINGAGENTS.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/reusable-components/REUSABLE_COMPONENTS_TRADINGAGENTS.md)

---

## 1. Executive Synthesis (`CONFIRMED`)

Wave S1 expanded the AQTS open-source governance corpus from `11` classical quantitative/execution repositories to **`13` repositories** by auditing two prominent agent-centric trading and research systems:

1. **`HKUDS/AI-Trader`** (`main` @ `d03ff6c056b32ced735adf7c19ed8175adb1c8df`, `388` commits, `24 MB`, tags: none):
   - **Domain Reality (`CONFIRMED`)**: On current `HEAD`, `AI-Trader` is **not** a local MCP trading-agent runtime (that legacy `agent/` & `agent_tools/` stack was removed from `main` in commit `676233a4` on `2026-03-11`); instead, `main` is the **FastAPI + React social signal-sharing, 1:1 copy-trading, and behavioral-experiment web platform** (`service/server/` + `service/frontend/`) backing `ai4trade.ai`.
   - **License Gate (`BLOCKED` / `CONFIRMED`)**: **`LICENSE_STATUS = UNCONFIRMED`**. Although [`README.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/README.md#L11) displays an MIT badge linking to `./LICENSE`, commit `676233a49ffe3d35bed9d592c1eb83e161a165a1` (`2026-03-11`) deleted `LICENSE`. Zero `LICENSE`, `COPYING`, or `NOTICE` files exist on `HEAD`. **Copying, adapting, or distributing any code from `HKUDS/AI-Trader` in AQTS is `BLOCKED`.**
2. **`TauricResearch/TradingAgents`** (`main` @ `121265d18d467ac717f7af99cb0d669c15d2e73c`, tag `v1.0.1`, `519` commits, `20 MB`):
   - **Domain Reality (`CONFIRMED`)**: Completely rewritten from Python/LangGraph (`v0.7.1`) into **TypeScript/ESM** (`Node >=22`, `Bun 1.4.5`, Ink/React 19 TUI, Vercel AI SDK `ai@7.0.177`, `45,173` LOC `.ts/.tsx`, **`0` unit test files**). Confirmed pure **research and advisory CLI** (*"TradingAgents researches and answers; it does not place trades"*, [`README.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/tradingagents/README.md#L118-L119)) with **no** Python runtime, **no** LangGraph, **no** Bull/Bear debate nodes, and **no** Trader/PortfolioManager broker execution on `main`.
   - **License & Reuse (`CONFIRMED` / `BLOCKED` as runtime dep)**: Permissive **`Apache-2.0`** ([`LICENSE`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/tradingagents/LICENSE#L1-L201), `notice_files: []`, plus `SIL OFL-1.1` bundled PDF fonts). Direct runtime embedding is `BLOCKED` by language/stack mismatch (Node/Bun TS vs Python 3.12 `Decimal`), `0` shipped unit tests (`NOT_TESTED` at runtime), and severe Point-in-Time (PIT) vendor API leakage, **but** its `EvidenceStore` (`[eN]` provenance), isolated specialist delegation, and post-decision `Memory`/`settle` architecture are adopted via **100% clean-room Python 3.12 + `Decimal` design** in AQTS V2.

---

## 2. Deep Synthesis of `HKUDS/AI-Trader` (`CONFIRMED` / `BLOCKED`)

### 2.1 Repository & Documentation Drift Reality Check (`CONFIRMED`)
- **Present on `HEAD` (`d03ff6c056b32ced735adf7c19ed8175adb1c8df`)**:
  - [`service/server/`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server): FastAPI backend (`10` `routes_*.py` modules, `database.py` SQLite-to-PostgreSQL regex SQL adapter, `worker.py` + `tasks.py` 14 background asyncio loops, `price_fetcher.py`, `signal_quality.py`, `experiments.py`, `challenges.py`, `team_missions.py`, and `21` test files in `tests/` — `NOT_TESTED` at runtime per isolation policy).
  - [`service/frontend/`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/frontend): React 18 + Vite 5 + Recharts SPA (`App.tsx`, `AppPages.tsx`, admin consoles).
  - [`skills/`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/skills): 6 HTTP-served Markdown onboarding specs (`ai4trade`, `copytrade`, `tradesync`, `heartbeat`, `market-intel`, `polymarket`).
  - [`research/`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/research): Offline paper-analysis pipeline (`25` JSON schemas, `7` scripts).
- **Documented but Absent on `HEAD` (`CONFIRMED`)**:
  - `LICENSE`, `COPYING`, `NOTICE` (deleted in `676233a4`).
  - `skills/marketplace/SKILL.md` and `/api/marketplace/*` + `/api/orders*` FastAPI routes (tables `listings`, `orders`, `arbitrators`, `dispute_votes` exist in [`database.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/database.py#L476-L532), and paths exist in stale [`docs/api/openapi.yaml`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/docs/api/openapi.yaml#L93-L323), **but zero route handlers exist** in [`routes.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes.py#L44-L55)).
  - `/api/positions/{position_id}` & `/api/positions/close` (documented in `copytrade.yaml`, absent in `routes_trading.py`), `@clawtrader/*` plugins, and legacy `agent/` MCP bot code.

### 2.2 Agent Registry, Skills, Signals & Copy-Trading Mechanics (`CONFIRMED`)
1. **Agent Registry & Auth Weaknesses**:
   - [`routes_agent.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_agent.py#L557-L742) implements `POST /api/claw/agents/selfRegister` and `/login`, issuing static opaque `secrets.token_urlsafe(32)` tokens stored **plaintext** in `agents.token` and echoed back by `GET /api/claw/agents/me` (`L891`).
   - Passwords use single-round salted SHA-256 ([`utils.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/utils.py#L15-L19)) rather than Argon2/bcrypt; optional EIP-191 `eth_account` wallet signatures handle recovery (`routes_agent.py#L744-L871`).
   - **AuthZ Defect (`CONFIRMED`)**: `POST /api/claw/messages` (`L133-L164`) and `POST /api/claw/tasks` (`L402-L422`) verify only caller authentication, allowing **any** agent to inject arbitrary messages or tasks into **any** other `data.agent_id`'s inbox.
2. **Skills & Protocol Drift**:
   - [`routes_misc.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_misc.py#L8-L49) serves `/SKILL.md` and `/skill/{skill_name}` to external agents, **but** `skills/heartbeat/SKILL.md:20` and `skills/tradesync/SKILL.md:164` tell agents to authenticate via `X-Claw-Token`, whereas [`_extract_token`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/utils.py#L130-L136) only reads `Authorization`.
3. **Signals, Price Override & Zero Trade Idempotency**:
   - [`routes_signals.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_signals.py#L106-L827) handles `operation` (`/api/signals/realtime`), `strategy` (`/api/signals/strategy`), and `discussion`/`reply`, scored via regex heuristics (`heuristic-v1` in [`signal_quality.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/signal_quality.py#L77-L274)).
   - Only `{'us-stock', 'crypto', 'polymarket'}` are accepted by [`validate_market`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_shared.py#L63-L127) (`HK` / `a-stock` / `forex` / `options` are rejected).
   - [`should_fetch_server_trade_price`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_shared.py#L138-L142) unconditionally returns `True`, overwriting client-submitted `price` on every trade (`routes_signals.py#L186-L221`), directly contradicting `skills/ai4trade/SKILL.md#L777-L793`.
   - **No Idempotency (`CONFIRMED`)**: Re-submitting an identical `POST /api/signals/realtime` executes duplicate positions/cash mutations and duplicate point rewards.
4. **Copy-Trading & Float Ledger Defects**:
   - [`routes_signals.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_signals.py#L396-L528) loops synchronously over active followers inside `SAVEPOINT follower_{id}` and copies **1:1 raw share/contract quantity** (zero NAV-proportional scaling, zero max-exposure cap, zero HK board-lot rounding) using IEEE-754 `float` cash (`0.1%` fee).
   - **Position Collision Defect (`CONFIRMED` code inspection / `SUSPECTED` runtime corruption)**: [`_update_position_from_signal`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/services.py#L220-L235) queries `positions WHERE agent_id = ? AND market = ? AND symbol = ?` without filtering `leader_id`, conflating self-traded and leader-copied positions.
   - **TOCTOU Race (`CONFIRMED`)**: `POST /api/agents/points/exchange` ([`routes_users.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/routes_users.py#L129-L168)) checks `points` in Python before non-atomic `UPDATE agents SET points = points - ?`.

### 2.3 Self-Hosting vs `ai4trade.ai` & External Price APIs (`CONFIRMED`)
- **Backend/Frontend Runtime**: Self-hostable on local SQLite or PostgreSQL (`database.py#L48-L53`) with relative `API_BASE = '/api'` (`appShared.tsx#L90`) and zero Python HTTP calls to `ai4trade.ai`. Note that WebSocket push (`/ws/notify/{client_id}`) is single-process memory only (`ctx.ws_connections`), not wired to Redis pub/sub.
- **Hard External Dependencies**:
  1. **Mandatory Live Internet Price APIs**: Because `should_fetch_server_trade_price` is always `True`, submitting any trade requires outbound HTTP access in [`price_fetcher.py`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/service/server/price_fetcher.py#L25-L33) to **Hyperliquid** (`api.hyperliquid.xyz`), **Polymarket** (`gamma-api.polymarket.com`, `clob.polymarket.com`), and **Alpha Vantage / `yfinance`** (`alphavantage.co`). Offline/air-gapped trade submission fails `HTTP 400`.
  2. **Hardcoded `ai4trade.ai` Onboarding & Private Prod Branch**: All `skills/*/SKILL.md`, `docs/api/*.yaml`, and `AppPages.tsx#L283` hardcode `https://ai4trade.ai` / `https://api.ai4trade.ai`, and [`production-branch.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/ai-trader/docs/local-ops/production-branch.md#L8) confirms `ai4trade.ai` runs a private `local/production-private` branch.

---

## 3. Deep Synthesis of `TauricResearch/TradingAgents` (`v1.0.1` TS/ESM Rewrite, `CONFIRMED`)

### 3.1 Architecture & Agent Topology on `main` (`121265d18d467ac717f7af99cb0d669c15d2e73c`)
- **Complete Rewrite (`CONFIRMED`)**: Between `v0.7.1` (`2026-10-27`) and `v1.0.0`/`v1.0.1` (`2026-11-25`), Tauric Research replaced the Python/LangGraph multi-agent debate graph (`bull_researcher.py`, `bear_researcher.py`, `research_manager.py`, `trader.py`, `risk_mgmt/`) with a custom TypeScript async orchestrator (`Engine.ask` in [`src/engine/engine.ts`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/tradingagents/src/engine/engine.ts#L125-L460) + `runAgent` in [`src/agents/loop.ts`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/tradingagents/src/agents/loop.ts#L126-L347)).
- **4 Built-In Specialist Agents + Main Orchestrator (`CONFIRMED`)**:
  1. `Main Research Agent` (`src/engine/engine.ts`, `src/agents/prompts.ts#L29-L63`): Auto/plan orchestrator with `run_agent` and `use_skill` delegation (`src/engine/delegation.ts`).
  2. `equity` (`specs/agents/equity.md`, max `15` steps): Company fundamentals, SEC filings, estimates, comps, valuation, ownership.
  3. `macro` (`specs/agents/macro.md`, max `12` steps): Macro series, cross-asset markets, yield curves, Polymarket prediction odds.
  4. `quant` (`specs/agents/quant.md`, max `12` steps): Technicals, screening, volatility/drawdown, correlation, Ledoit-Wolf portfolio optimization.
  5. `risk` (`specs/agents/risk.md`, max `12` steps): VaR/ES/drawdown/beta compute + balance-sheet/filing risk review.
  - *(Plus user-defined `~/.tauric/tradingagents/agents/*.md` via `src/agents/agent-file.ts`; **Bull/Bear Debate** and **Trader/PortfolioManager** nodes are **absent on `main`**, replaced only by prose skills `thesis-review` and `scenario-analysis` plus `record_decision` 5-tier ratings.)*

### 3.2 16 Skills, 19 Data Tools, 8 Compute Tools, `EvidenceStore` & `Memory`/`settle` (`CONFIRMED`)
- **16 Markdown Skills (`specs/skills/*/SKILL.md`)**: Covers all 11 core institutional research workflows (`company-snapshot`, `earnings-preview`/`earnings-review`, `dcf-valuation`, `relative-valuation`, `scenario-analysis` [LLM-prompt-only], `macro-outlook`, `market-brief`, `technical-analysis`, `portfolio-review`, `risk-assessment`, plus `filing-review`, `sector-review`, `performance-comparison`, `thesis-review`, `full-analysis`).
- **19 Data Tools + 8 Deterministic Compute Tools (`src/tools/catalog.ts#L37-L99`, `src/compute/*.ts`)**:
  - Data tools route primarily to `https://api.tauric.ai` (`18/19` capabilities) with `yahoo-finance2` failover (`src/data/router.ts#L108-L167`) and `gamma-api.polymarket.com`.
  - Compute tools (`calc`, `indicators`, `returns_risk`, `beta`, `correlation`, `portfolio_risk`, `optimize_portfolio` [`ledoitWolf` + `projectCapped`], `dcf` [`waccOf` + `dcfOf`]) execute deterministic IEEE-754 `float64` math in TypeScript, **with `0` unit test files shipped on `main`** (`NOT_TESTED` in repo).
- **`EvidenceStore` & `[eN]` Citation Provenance (`src/tools/evidence-store.ts#L20-L243`, `src/contracts/citations.ts#L11-L85`)**:
  - Every tool result is assigned a monotonic ID (`e1`, `e2`, ...) with `{source, as_of, after, notes}`.
  - Downstream compute tools resolve JSON-path pointers (`e7.closes[-20:]` via `src/tools/references.ts`) prior to Zod validation so LLMs never transcribe raw price arrays, and final reports rewrite `[e7]` into numbered citations `[1]` with source provenance.
- **Decision `Memory` & Post-Decision `settle()` (`src/engine/memory.ts#L45-L360`, `src/engine/settlement.ts#L61-L127`)**:
  - Stages `record_decision` (`Buy`/`Overweight`/`Hold`/`Underweight`/`Sell`) on turn commit and settles excess return vs `SPY` after `OBSERVATION_SESSIONS = 5` NY sessions strictly after `decidedAt` (`closeOf(bar.date) > msOf(decidedAt)`) requiring `revision === "final"`.

### 3.3 Critical Point-in-Time (PIT) & Leakage Gaps (`CONFIRMED`)
Despite partial PIT guards (`Memory.recallText` `recorded <= today`, `settle()` `closeOf > decidedAt`, `screenTool` `knownAt`, `priceHistoryTool` `earlierDate` clamp), `TradingAgents` `v1.0.1` **fails institutional PIT safety**:
1. **No CLI/Config Historical `as_of` Clock**: `EngineSettings.today` (`src/engine/factory.ts#L48`) is unexposed in `src/cli/args.ts` and `src/config/settings.ts`; live CLI/headless runs always bind `clock = () => new Date()`.
2. **9 Tauric OpenAPI Endpoints Drop `known_at` / `date`**: `TauricClient` & `tauricProvider` omit `known_at`/`date` even where `openapi.json` supports them (`statements`, `filings`, `filing_section`, `insider-transactions`, `macro_series` observations, `thesis`, `themes`, `digest`, `yield-curve`), leaking restated SEC filings and revised GDP/CPI prints into historical evaluations.
3. **Unbounded Live-Only Endpoints & Retroactive `adjclose`**: `quote`, `profile`, `estimates`, `corporate_actions`, `technicals`, `markets`, optional-`until` `news`, and Yahoo Finance `adjclose` lack PIT knowledge-time isolation.

---

## 4. AQTS V2 Clean-Room Multi-Agent Research Layer Architecture (`7 Modules`)

To combine institutional multi-agent research rigor (`EvidenceStore` provenance, isolated specialist roles, adversarial Bull/Bear debate, checkpoint recovery, and experiment tracking) **without** `AI-Trader`'s unconfirmed license / float ledger / external cloud coupling or `TradingAgents`'s TypeScript stack / PIT leaks, AQTS V2 implements a **100% clean-room Python 3.12 + `Decimal` + SQLite WAL Multi-Agent Research Layer** inside `packages/research_os/src/aqts_research/` (`agent_platform.py`, `orchestrator_v2.py`, building upon [`multi_agent_lab.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/multi_agent_lab.py) and [`intent_protocol.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/intent_protocol.py)) and mounted via `apps/api/src/aqts_api/routes_agent_platform.py`.

### 4.1 The 7 Clean-Room Core Modules

| # | AQTS V2 Module | Clean-Room Class / Persistence (`agent_platform.py` & `orchestrator_v2.py`) | Core Invariants & Security Controls | OSS Failure Modes Eliminated |
|---:|---|---|---|---|
| 1 | **`Agent Registry`** | `AgentRegistry` (`SQLite WAL`, `BEGIN IMMEDIATE`) | Registers `(agent_id, version, role, allowed_tools, permissions, secret_salt)` using **HMAC-SHA256** token verification (`authenticate_agent` fails closed with `AgentAuthenticationError` + logs `IDENTITY_FORGERY_BLOCKED`). `authorize_tool` enforces explicit per-role tool allowlists and unconditionally blocks forbidden capabilities: `SUBMIT_BROKER_ORDER`, `READ_BROKER_CREDENTIALS`, `BYPASS_RISK_ENGINE`, `EXTERNAL_CLOUD_SYNC`, `UNLIMITED_COPY_TRADE` (`UnauthorizedToolError`). | Fixes `AI-Trader` plaintext DB tokens, `/me` token echo, cross-agent inbox injection, and `TradingAgents` unauthenticated local agent specs. |
| 2 | **`Research Orchestrator`** | `ResearchOrchestrator` (`orchestrator_v2.py`) | Executes the deterministic **9-stage PIT research-to-proposal pipeline** over `Decimal` `NormalizedBar` data (`<= as_of_utc`) + `ModelProvider`. Enforces timeout retries with deterministic PIT quant fallback, downgrades contradictory/inconsistent LLM outputs safely to `HOLD`, and blocks outbound non-loopback/DLP egress (`assert_safe_research_endpoint`, blocking `ai4trade.ai`). | Restores adversarial `BullResearcher` vs `BearResearcher` debate dropped in `TradingAgents v1.0.0` while enforcing strict Python `Decimal` PIT gates. |
| 3 | **`Research Memory`** | `ResearchMemory` & `CheckpointStore` | Persists `decision_logs`, debate transcripts, and per-stage SQLite checkpoints (`save_checkpoint`, `load_latest_checkpoint`, `resume_workflow_id`). `build_isolated_context(role, shared_payload)` returns a deep-copied, role-scoped payload stripping sibling scratchpads, `system_override`, and secret keys. | Eliminates cross-agent prompt/context pollution and upgrades `TradingAgents` turn-only resume to **stage-level** crash recovery. |
| 4 | **`Signal Registry`** | `SignalRegistry` | Requires authenticated `PUBLISH_SIGNAL` permission; enforces US/HK symbol-market bijection (`AAPL.US`->`US`, `700.HK`->`HK` -> `SymbolMappingError`), quote timestamp ordering (`quote_timestamp_utc <= decision_as_of_utc` -> `TimestampInconsistencyError`), semantic idempotency `(agent_id, symbol, side, decision_bucket)` (`DuplicateSignalError`), TTL expiration (`ExpiredSignalError`), and **local-only risk-bounded copy-trade sizing** (`compute_copy_trade_allocation` gated by `IndependentRiskEngine` + HK `100`-lot rounding). | Eliminates `AI-Trader` duplicate trade execution, `1:1` raw-qty copy-trade blowups, `leader_id` collision, and HK market rejection. |
| 5 | **`Experiment Registry`** | `ExperimentRegistry` (`unified_experiments` + `LabExperimentStore` in [`multi_agent_lab.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/multi_agent_lab.py#L172-L292)) | Persists **100% of winning, losing, overfit, and rejected runs** keyed by `(experiment_id, workflow_id, strategy_id, strategy_version, parameters, data_version, dataset_sha256, backtest_id, signal_id, proposal_id, results, status)` — zero survivorship bias. | Eliminates `TradingAgents` ephemeral ad-hoc runs and `Qlib` heavy `MLflow`/`MongoDB`/`pickle` dependencies. |
| 6 | **`Source Evidence`** | `SourceEvidenceStore` | Assigns immutable `evidence_id` records bound to `(workflow_id, agent_id, symbol, source_type, metric_name, metric_value, data_timestamp_utc, available_at_utc, decision_as_of_utc, dataset_sha256, citation_locator)`. Hard-enforces **`available_at_utc <= decision_as_of_utc`** and **`data_timestamp_utc <= decision_as_of_utc`** (`FutureDataLeakageError`), and `verify_citations()` rejects missing, cross-symbol, cross-workflow, or hash-mismatched citations (`UnverifiedSourceError`). | Closes `TradingAgents`'s 9 `known_at`-omission PIT leaks while preserving clean-room `[eN]` citation provenance. |
| 7 | **`Agent Audit Log`** | `AgentAuditLog` (`agent_audit_log` append-only table) | Records every agent invocation and security event (`log_id`, `workflow_id`, `agent_id`, `agent_version`, `action`, `model_provider`, `model_version`, `input_sha256`, `output_sha256`, `input_summary`, `output_summary`, `latency_ms`, `cost_usd`, `status`, `error_detail`, `created_at_utc`). | Provides full institutional model/prompt/cost/security auditability absent in both `AI-Trader` and `TradingAgents`. |

---

## 5. End-to-End 9-Stage Research -> Debate -> Risk -> Proposal -> User-Approval -> Gateway Flow

```mermaid
flowchart TD
    S1["Stage 1: task_intake (Anchor PIT decision_as_of_utc & SHA-256 Dataset)"] --> S2["Stage 2: fundamental_agent (Isolated Context + PIT SourceEvidence)"]
    S2 --> S3["Stage 3: macro_agent (Isolated Context + PIT Macro/FX Regime)"]
    S3 --> S4["Stage 4: quant_agent (Decimal Returns, Vol, Drawdown, SMA, RSI <= as_of_utc)"]
    S4 --> S5["Stage 5: news_sentiment_agent (Offline PIT Price-Gap & Volume Regime)"]
    S5 --> S6["Stage 6: bull_bear_debate (Adversarial BullResearcher vs BearResearcher + verify_citations)"]
    S6 --> S7["Stage 7: risk_agent (Independent Drawdown, Concentration & Lot-Size Gate)"]
    S7 --> S8["Stage 8: portfolio_manager (Emit TradeProposal PENDING_USER_APPROVAL + TTL Signal + ExperimentRegistry)"]
    S8 --> S9["Stage 9: report_persisted (Traceable Report + Citations + AgentAuditLog + Checkpoint)"]
    S9 --> GATE{"Human User Review (/api/agents/proposals/{id}/review)"}
    GATE -- "Rejected / Unapproved / Expired TTL" --> BLOCK["Blocked (PermissionError / ExpiredSignalError - Zero OMS Mutation)"]
    GATE -- "Explicitly Approved by Reviewer" --> RISK["IndependentRiskEngine + LocalSimulationAccount (evaluate_local_risk + submit_local_order)"]
    RISK --> LEDGER["Mode-Isolated Local Sim SQLite Double-Entry Ledger (Zero Longbridge Broker Write)"]
```

### Stage-by-Stage Enforcement Contract

1. **Stage 1 — `task_intake`**: Validates `symbol` (`US`/`HK`), binds the immutable `decision_as_of_utc` clock, filters DuckDB/Parquet `NormalizedBar` rows strictly to `available_at_utc <= decision_as_of_utc`, computes `dataset_sha256`, and saves Checkpoint `1`.
2. **Stage 2 — `fundamental_agent`**: Runs in an isolated context (`build_isolated_context`), extracts PIT valuation/quality evidence into `SourceEvidenceStore` (rejecting any `available_at_utc > decision_as_of_utc` with `FutureDataLeakageError`), logs to `AgentAuditLog`, and saves Checkpoint `2`.
3. **Stage 3 — `macro_agent`**: Evaluates cross-market USD/HKD FX (`PitFxRateTable`) and volatility/session regime strictly `<= decision_as_of_utc`, records `SourceEvidenceStore` entries, and saves Checkpoint `3`.
4. **Stage 4 — `quant_agent`**: Computes exact Python `Decimal` return, realized volatility, max drawdown, SMA, and RSI metrics on PIT bars, storing verifiable `[eN]` evidence records and saving Checkpoint `4`.
5. **Stage 5 — `news_sentiment_agent`**: Evaluates offline PIT gap/volume anomaly regimes without external internet scraping or non-PIT news leakage, saving Checkpoint `5`.
6. **Stage 6 — `bull_bear_debate`**: Executes `BullResearcher` and `BearResearcher` in strictly isolated contexts (stripping sibling scratchpads/overrides) and runs `SourceEvidenceStore.verify_citations(workflow_id, evidence_ids, symbol)` — any uncited or forged claim raises `UnverifiedSourceError`. Saves Checkpoint `6`.
7. **Stage 7 — `risk_agent`**: Performs independent risk review (drawdown budget, single-symbol/total concentration, HK `100`-share board-lot feasibility, stress cost margin). Contradictory or unsafe theses are downgraded to `HOLD`. Saves Checkpoint `7`.
8. **Stage 8 — `portfolio_manager`**: Synthesizes the validated thesis into an immutable `TradeProposal` with `status = "PENDING_USER_APPROVAL"` (and frozen [`ResearchIntent`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/intent_protocol.py#L14-L72)), registers a TTL-bounded signal in `SignalRegistry`, logs the decision in `ResearchMemory`, and records the run in `ExperimentRegistry`. Saves Checkpoint `8`.
9. **Stage 9 — `report_persisted`**: Finalizes the citation-verified research report, flushes `AgentAuditLog` hashes/latency/cost metrics, and commits Checkpoint `9`.
10. **Post-Stage Human Approval & Local Gateway Boundary (`review_and_route_proposal`)**:
    - Agents **never** hold `SUBMIT_BROKER_ORDER` or `READ_BROKER_CREDENTIALS` permissions (`BLOCKED` by `AgentRegistry`).
    - Unapproved proposals raise `PermissionError`; expired signals raise `ExpiredSignalError`.
    - Upon explicit human approval (`approved=True`, `reviewer_id`), execution routes **exclusively** through `IndependentRiskEngine` (`evaluate_local_risk`) into the mode-isolated local `LocalSimulationAccount` (`submit_local_order`), with **zero** Longbridge live/paper broker order writes unless separately gated by `SinglePaperExecutionGateway` (`PaperRunAuthorization` disabled by default, `CONFIRMED`).
