# Reusable Components: `TauricResearch/TradingAgents` (`main` @ `121265d`)

> **Scope & Runtime Constraint**: On `main` (`v1.0.1`, SHA `121265d18d467ac717f7af99cb0d669c15d2e73c`), `TradingAgents` is a **pure TypeScript/ESM** research CLI (`Node >=22` / `Bun 1.4.5`, `Apache-2.0`, no `NOTICE` file). Because AQTS is **Python 3.12** with strict `Decimal` ledger accounting and fail-closed PIT/FX controls, **zero code can be imported directly** (`BLOCKED` as a runtime dependency). All reusable items below require **clean-room Python porting** or **architectural pattern adoption**.

---

## 1. Component Extraction Matrix

| Component | Source Path (`main` @ `121265d`) | Symbols | Purpose | License & Status | AQTS Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Evidence Store & `[eN]` Citation Pipeline** | `src/tools/evidence-store.ts#L20-L243`, `src/contracts/citations.ts#L11-L85`, `src/tools/references.ts#L1-L203` | `EvidenceStore`, `EvidenceRecord`, `citedIds`, `numberCitations`, `sourceLine`, `resolveReferences` | Immutable per-turn tool-result ledger (`e1`, `e2`, ...) shared across orchestrator & sub-agents; JSON-path referencing (`e7.closes[-20:]`) before schema validation; inline `[eN]` -> `[N]` bibliography rendering | `Apache-2.0` (`CONFIRMED`) | **`PORT_PATTERN`** (Clean-room Python for `aqts_research`) |
| **Post-Decision Settlement & Lesson Loop** | `src/engine/memory.ts#L45-L360`, `src/engine/settlement.ts#L13-L127` | `Memory`, `settle`, `closesRange`, `OBSERVATION_SESSIONS=5`, `BENCHMARK="SPY"` | Records structured research ratings (`effective`, `decidedAt`) and settles excess return vs benchmark strictly after `closeOf > decidedAt` using `revision === "final"` closes, generating LLM post-mortems gated by `recorded <= today` | `Apache-2.0` (`CONFIRMED`) | **`PORT_PATTERN`** (Clean-room Python for `aqts_research`) |
| **Specialist Context Isolation & Budgeted Delegation** | `src/engine/delegation.ts#L157-L250`, `src/agents/loop.ts#L121-L347`, `src/agents/budget.ts#L76-L115` | `run_agent`, `runAgent`, `elideOldest`, `fitToWindow`, `cacheKeyOf` | Sub-agents start in isolated context with filtered tool registries and shared `turnDataCalls` semaphore; oldest verbose tool outputs auto-elide to `[eN]` pointers without losing referenceability | `Apache-2.0` (`CONFIRMED`) | **`PORT_PATTERN`** (Clean-room Python for future AI research layer) |
| **Ledoit-Wolf Shrinkage & Capped-Simplex Optimizer** | `src/compute/optimize.ts#L37-L106`, `#L324-L597` | `ledoitWolf`, `projectCapped`, `meanVariance`, `maxSharpe`, `frontier`, `riskParity`, `optimizeOf` | Analytical Ledoit-Wolf shrinkage toward scaled identity (`scikit-learn` formula) + exact piecewise-linear Euclidean projection onto capped simplex (`Wang & Lu 2015`) + long-only MV / Max-Sharpe / Risk-Parity | `Apache-2.0` (`CONFIRMED`, `NOT_TESTED` in repo) | **`PORT_MATH` (Secondary)** (Compare against `qlib` / `scipy`; note `float64`) |
| **Deterministic Portfolio Risk & Drawdown Metrics** | `src/compute/risk.ts#L82-L347`, `src/compute/portfolio.ts#L37-L130` | `riskOf`, `relativeOf`, `sharedReturns`, `covariance`, `varianceShares` | Windowed returns, 20d/full vol, drawdown depth + recovery date tracking, 95% historical VaR & Expected Shortfall, Sharpe, Sortino, Calmar, OLS beta + SE, Jensen alpha, tracking error, IR, split-like drop warning (`<-45%`) | `Apache-2.0` (`CONFIRMED`, `NOT_TESTED` in repo) | **`SKIP` / `REFERENCE`** (`aqts_backtest.performance` + `Lean` + `alphalens` already cover Python side) |
| **Deterministic DCF & WACC Calculator** | `src/compute/valuation.ts#L30-L187`, `src/tools/valuation.ts#L145-L260` | `waccOf`, `dcfOf`, `dcfTool` | CAPM WACC, multi-stage FCF projection, mid-year/year-end discounting, perpetuity terminal value + terminal-share warning (`>75%`), 2D WACC × terminal-growth sensitivity grid | `Apache-2.0` (`CONFIRMED`, `NOT_TESTED` in repo) | **`PORT_OPTIONAL`** (Only if AQTS adds fundamental valuation tools) |
| **Safe Arithmetic Expression Evaluator (`calc`)** | `src/compute/expression.ts#L1-L374`, `src/tools/calc.ts#L12-L55` | `evaluate`, `calcTool` | Sandboxed arithmetic/array/slice parser (`abs`, `sqrt`, `ln`, `log`, `exp`, `stdev`, `var`, `median`, `percentile`, `skew`, `kurt`, `pct_change`, `closes[-20:]`) preventing LLM mental-math hallucinations | `Apache-2.0` (`CONFIRMED`, `NOT_TESTED` in repo) | **`REFERENCE`** (Good guardrail if AQTS adds LLM research agents) |
| **LLM Resilience & Stall/Token Recovery Policy** | `src/agents/recovery.ts#L44-L125`, `src/contracts/limits.ts#L35-L50` | `recover`, `underPolicy`, `complete` | Pure state machine separating retryable backoff, empty/truncated-output regeneration, context-overflow compaction, `stallMs`, and `finalGraceMs` graceful wrap-up | `Apache-2.0` (`CONFIRMED`) | **`PORT_PATTERN`** |
| **Data Router & Tauric/Yahoo/Polymarket Clients** | `src/data/tauric/*`, `src/data/yahoo/provider.ts`, `src/data/polymarket/*`, `src/data/router.ts` | `tauricProvider`, `yahooProvider`, `polymarketProvider`, `route` | TypeScript HTTP adapters to `api.tauric.ai`, `yahoo-finance2`, and `gamma-api.polymarket.com` | `Apache-2.0` (`CONFIRMED`) | **`SKIP` (PIT Gaps)** — Omits `known_at` on 9 endpoints; Yahoo has retroactive `adjclose`; AQTS uses Longbridge + Parquet lake |
| **Ink/React Terminal UI & PDF Reporter** | `src/cli/*.tsx`, `src/cli/report/pdf.ts`, `src/headless/run.ts` | `ChatApp`, `runHeadless`, `pdf.ts` | Terminal React UI + headless JSONL runner + PDFKit report generator | `Apache-2.0` + OFL fonts (`CONFIRMED`) | **`SKIP`** — AQTS has FastAPI + Web UI (`apps/web/`) |

---

## 2. Detailed Comparison vs AQTS & Integration Analysis

### 2.1 Diff vs Current AQTS (`packages/research_os`, `packages/portfolio`, `packages/data_engine`, `packages/backtest_engine`)
- **Language & Execution Boundary**:
  - AQTS is Python 3.12 with `Decimal` accounting (`aqts_core`, `aqts_portfolio`, `aqts_backtest`, `aqts_trading`) and a strict `ResearchIntent` boundary separating `research_os` from `trading_os`.
  - TradingAgents `main` (`v1.0.1`) is TypeScript/Node/Bun, purely advisory (`README.md#L118-L119`), and has **no** OMS/order/account ledger. Attempting to wrap TradingAgents via subprocess/CLI would introduce Node/Bun runtime overhead and non-PIT external API calls (`api.tauric.ai`, `yahoo-finance2`).
- **Point-in-Time (PIT) Discipline Comparison**:
  - AQTS requires strict PIT integrity across backtests and live paper/prod trading.
  - TradingAgents `main` has **partial PIT awareness** (`Memory.recallText` `recorded <= today`, `settle()` `closeOf > decidedAt` & `revision === "final"`, `screenTool` `knownAt`, `priceHistoryTool` `earlierDate(end, today)`), **but fails PIT safety overall** because:
    1. `EngineSettings.today` (`src/engine/factory.ts#L48`) is not exposed in CLI/config (`src/cli/args.ts`, `src/config/settings.ts`).
    2. `TauricClient`/`tauricProvider` omit `known_at`/`date` on 9 Tauric OpenAPI endpoints that support it (`statements`, `filings`, `filing_section`, `insider-transactions`, `macro_series` observations, `thesis`, `themes`, `digest`, `yield-curve`).
    3. `quote`, `profile`, `estimates`, `corporate_actions`, `technicals`, `markets`, and Yahoo `adjclose` have **no PIT isolation**.
  - Therefore, **never** feed TradingAgents data providers into AQTS backtest or trading pipelines.
- **Portfolio Optimization (`src/compute/optimize.ts` vs `packages/portfolio`)**:
  - `aqts_portfolio/optimizer.py` already implements `RISK_PARITY` and `MIN_VARIANCE` with `Decimal` caps. TradingAgents' `ledoitWolf` (`src/compute/optimize.ts#L37-L71`) + `projectCapped` (`#L79-L104`) is a clean, dependency-free (~70 LOC) reference, though `qlib`'s `ShrinkCovEstimator` (`qlib/model/riskmodel/shrink.py`) and `scikit-learn`'s `LedoitWolf` are Python-native and already battle-tested with unit tests (unlike TradingAgents `main`, which ships **0 unit tests**).

### 2.2 High-Value Architectural Patterns for `aqts_research`
1. **Evidence Store + `[eN]` Reference Substitution (`src/tools/evidence-store.ts`, `src/tools/references.ts`, `src/contracts/citations.ts`)**:
   - If AQTS adds LLM-assisted research orchestration on top of `aqts_data.parquet_lake` / Longbridge research snapshots, adopting the `EvidenceStore` pattern ensures:
     - Raw market/fundamental arrays stay out of LLM output tokens; downstream compute tools receive exact numeric arrays via `{"ref": "e7", "path": "closes"}` resolved server-side prior to schema validation.
     - Every numeric claim in a research memo must cite `[eN]`, automatically numbered into a verifiable bibliography with `source` and `as_of` timestamps.
2. **Post-Decision Settlement Loop (`src/engine/memory.ts`, `src/engine/settlement.ts`)**:
   - Clean pattern for tracking research-signal accuracy independently of execution fills: stage thesis + rating + `decidedAt`, wait `N` finalized market closes strictly after `decidedAt`, compute raw & benchmark-excess alpha, and persist lessons with `recorded <= as_of_date` filtering to avoid hindsight leakage.
3. **Markdown Agent & Skill Specifications (`specs/agents/*.md`, `specs/skills/*/SKILL.md`)**:
   - `specs/skills/*/SKILL.md` provides clear, Apache-2.0 analytical checklists (`dcf-valuation`, `earnings-review`, `filing-review`, `risk-assessment`, `thesis-review`) usable as prompt templates if AQTS introduces an AI research copilot, provided all underlying data tools enforce AQTS's strict `as_of_date` PIT contract.

### 2.3 Verification & Test Method
- **CRITICAL**: Because `TradingAgents` `main` (`v1.0.1`) ships **zero unit tests** (`test_files: []`, only `scripts/smoke.sh` stubbing HTTP chat completions), **any** formula or pattern ported from `src/compute/*.ts` or `src/engine/settlement.ts` into Python **must** be independently verified with fresh `pytest` unit tests against known analytical references (`numpy`/`scipy`/`sklearn.covariance.LedoitWolf`, exact `Decimal` hand-calculated DCF/settlement fixtures, and PIT boundary tests).

### 2.4 License & Attribution Compliance
- **License**: `Apache-2.0` (`LICENSE#L1-L201`, Copyright 2026 Tauric Research). No `NOTICE` file exists (`notice_files: []`).
- **Compliance**: Permissive for clean-room porting or adaptation; any adapted code/docs must retain `Apache-2.0` attribution and change notices per Section 4(a)-(c) of `LICENSE`. Do **not** bundle `src/cli/report/fonts.generated.json` unless retaining SIL OFL-1.1 notices (`licenses/OFL-*.txt`).

### 2.5 Adoption Recommendation Summary
- **Runtime / Data Providers / UI**: **`SKIP`** (`Node/Bun` stack mismatch, non-PIT data gaps, zero shipped unit tests).
- **`EvidenceStore` + `[eN]` Citations + `Memory`/`settle` Pattern + LLM Recovery Policy**: **`PORT_PATTERN`** (clean-room Python into `aqts_research`, ~2–4 person-days per pattern, enforcing AQTS `as_of_date` PIT invariants).
- **`src/compute/` Math (`ledoitWolf`, `projectCapped`, `dcfOf`)**: **`REFERENCE` / `PORT_OPTIONAL`** (only port if not already covered by `aqts_portfolio` / `scipy` / `qlib` extraction, and back with full `pytest` + `Decimal` boundary tests).
