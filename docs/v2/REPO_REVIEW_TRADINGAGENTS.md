# Repository Review: `TauricResearch/TradingAgents` (`main` @ `121265d`)

- **Audit Target**: `https://github.com/tauricresearch/tradingagents` (cloned with full Git history, 519 commits, `git fsck --connectivity-only` exit `0`)
- **Branch / Tag / Commit**: `main` / `v1.0.1` / `121265d18d467ac717f7af99cb0d669c15d2e73c` (`2026-11-25T06:36:19Z`)
- **License**: `Apache-2.0` (`LICENSE#L1-L201`, `package.json#L6`). No `NOTICE` file exists anywhere on `HEAD` (`notice_files: []`). Bundled PDF fonts carry SIL OFL-1.1 (`licenses/OFL-EncodeSansExpanded.txt`, `licenses/OFL-JetBrainsMono.txt`).
- **Execution Verdict**: **[CONFIRMED]** Pure **research and advisory CLI/headless agent framework** (`README.md#L118-L119`: *"TradingAgents researches and answers; it does not place trades."*). Zero broker connectivity, OMS, order routing, or execution logic exists anywhere on `main`.

---

## 1. Critical Architectural Finding: Complete `v1.0.x` TypeScript Rewrite (`CONFIRMED`)

Audit of actual `HEAD` (`121265d`) reveals a **complete rewrite** between `v0.7.1` (commit `c454491`, 2026-10-27) and `v1.0.0` (`da95d50`, 2026-11-24) -> `v1.0.1` (`121265d`, 2026-11-25):

- **Legacy `v0.7.1` (Python/LangGraph — NOT on `main`)**: Had `tradingagents/graph/trading_graph.py`, LangGraph state machine (`setup.py`, `conditional_logic.py`, `checkpointer.py`), `analysts/` (`market`, `sentiment`, `news`, `fundamentals`), `researchers/` (`bull_researcher.py`, `bear_researcher.py`), `managers/` (`research_manager.py`, `portfolio_manager.py`), `trader/trader.py`, `risk_mgmt/` (`aggressive`, `conservative`, `neutral` debators), `pyproject.toml`, `requirements.txt`, `Dockerfile`, and `tests/`.
- **Current `main` (`v1.0.1`, TypeScript/ESM)**: Written from scratch in **TypeScript** (`"type": "module"`, Node `>=22`, Bun `1.4.5` single-binary compiler, Ink `8.0.0` / React `19.3.1` TUI, Vercel AI SDK `ai@7.0.177`, `zod@4.6.7`, `yahoo-finance2@4.0.6`, `pdfkit@0.20.2`) across `234` tracked files (`45,173` lines of `.ts`/`.tsx`). **There is NO Python runtime, NO LangGraph, NO Bull/Bear debate nodes, and NO Trader/Portfolio Manager execution nodes on `main`** (the sole `.py` file is `.github/site/build.py` for docs site generation).

---

## 2. Agent Roles Audit (`main` vs Expected Roles)

| Expected Role | Status on `main` (`v1.0.1`) | Exact Files & Symbols | Notes |
| :--- | :--- | :--- | :--- |
| **Main Research Agent** | **`CONFIRMED`** | `src/engine/engine.ts#L125-L460` (`Engine.ask`), `src/agents/loop.ts#L126-L347` (`runAgent`), `src/agents/prompts.ts#L29-L63` (`mainPrompt`), `src/engine/factory.ts#L155-L255` (`createEngine`) | Central orchestrator loop with auto/plan modes, direct data + compute tools, memory tools, and `run_agent`/`use_skill` delegation. |
| **Equity Research Agent** | **`CONFIRMED`** | `specs/agents/equity.md` -> compiled in `src/agents/builtin.generated.ts` (`name: "equity"`, `label: "Equity Research"`, `steps: 15`) | Tools: `quote`, `profile`, `estimates`, `comps`, `statements`, `filings`, `filing_section`, `ownership`, `corporate_actions`, `screen`, `news`, `article`, `tauric_view` + all 8 compute tools + `evidence`. |
| **Macro Strategy Agent** | **`CONFIRMED`** | `specs/agents/macro.md` -> `src/agents/builtin.generated.ts` (`name: "macro"`, `label: "Macro Strategy"`, `steps: 12`) | Tools: `macro_series`, `markets`, `prediction_markets`, `quote`, `price_history`, `news`, `article` + compute tools + `evidence`. |
| **Quant Research Agent** | **`CONFIRMED`** | `specs/agents/quant.md` -> `src/agents/builtin.generated.ts` (`name: "quant"`, `label: "Quant Research"`, `steps: 12`) | Tools: `quote`, `price_history`, `technicals`, `screen`, `news`, `ownership` + compute tools (`returns_risk`, `beta`, `correlation`, `indicators`, `portfolio_risk`, `optimize_portfolio`, `calc`) + `evidence`. |
| **Risk Analysis Agent** | **`CONFIRMED`** | `specs/agents/risk.md` -> `src/agents/builtin.generated.ts` (`name: "risk"`, `label: "Risk Analysis"`, `steps: 12`) | Tools: `quote`, `price_history`, `statements`, `estimates`, `filings`, `filing_section`, `news` + compute tools + `evidence`. |
| **User-Defined Custom Agents** | **`CONFIRMED`** | `src/agents/agent-file.ts#L12-L80`, `src/agents/catalog.ts#L45-L190` (`loadCatalog`) | Loaded from `~/.tauric/tradingagents/agents/*.md` with strict YAML-frontmatter grammar (`name`, `label`, `description`, `tier`, `tools`, `skills`, `steps`). |
| **Bull / Bear Researcher Debate** | **`NOT PRESENT` (Removed in `v1.0.0`)** | Absent on `main` (last existed in `v0.7.1:tradingagents/agents/researchers/{bull,bear}_researcher.py`) | Partially replaced by `specs/skills/thesis-review/SKILL.md` (prompt instructs delegating a devil's-advocate brief to one specialist) and `scenario-analysis` (`bull`/`base`/`bear` prose). |
| **Research / Portfolio Manager / Trader / Risk Debators** | **`NOT PRESENT` (Removed in `v1.0.0`)** | Absent on `main` (last existed in `v0.7.1:tradingagents/agents/{managers,trader,risk_mgmt}/`) | Replaced by `Main Research Agent` synthesizing specialist reports + `record_decision` rating (`Buy`/`Overweight`/`Hold`/`Underweight`/`Sell`). |

---

## 3. Research Skills Audit (11 Target Skills + 5 Extra Built-in Skills)

All skills live as Agent-Skills-standard Markdown files under `specs/skills/<name>/SKILL.md` (16 built-in skills total; loaded via `use_skill` in `src/engine/delegation.ts`). Below is the verification of **deterministic tool backing vs LLM-prompt-only methodology**:

| # | Target Skill | Status on `main` | Implementation Evidence (`specs/skills/` + `src/tools/` + `src/compute/`) |
| :--- | :--- | :--- | :--- |
| 1 | **Company Research** | **`CONFIRMED` (Data-tool backed)** | `specs/skills/company-snapshot/SKILL.md`, `full-analysis/SKILL.md`, `filing-review/SKILL.md`; backed by `profile`, `statements`, `filings`, `filing_section`, `ownership`, `corporate_actions`, `news`, `estimates`, `calc`. |
| 2 | **Financial Statement Analysis** | **`CONFIRMED` (Partial / Cross-skill, tool-backed)** | No standalone `financial-statement-analysis` skill directory; covered via `statementsTool` (`src/tools/statements.ts#L59-L120`), `screenTool` (`src/tools/screen.ts`, `src/compute/screen.ts`), and `calcTool` (`src/tools/calc.ts`, `src/compute/expression.ts`) inside `earnings-review`, `dcf-valuation`, `relative-valuation`, `sector-review`. |
| 3 | **Earnings Analysis** | **`CONFIRMED` (Data-tool backed, with consensus gap)** | `specs/skills/earnings-preview/SKILL.md` and `specs/skills/earnings-review/SKILL.md` using `filings`, `statements`, `estimates`, `filing_section`, `news`, `calc`. **Caveat (`earnings-review/SKILL.md`)**: No pre-report historical consensus database; beat/miss relies on `news`. |
| 4 | **DCF Valuation** | **`CONFIRMED` (Deterministic compute engine + LLM assumptions)** | `specs/skills/dcf-valuation/SKILL.md` backed by `dcfTool` (`src/tools/valuation.ts#L145-L260`) -> `waccOf` & `dcfOf` (`src/compute/valuation.ts#L30-L187`: CAPM WACC, multi-stage FCF growth, mid-year/year-end discounting, perpetuity TV, sensitivity grid). Growth rates, ERP, tax rate, and terminal growth remain LLM/user inputs. |
| 5 | **Relative Valuation** | **`CONFIRMED` (Data-tool backed, LLM peer selection)** | `specs/skills/relative-valuation/SKILL.md` backed by `compsTool` (`src/tools/valuation.ts`), `screenTool` (`src/tools/screen.ts`, `src/compute/screen.ts`), `profile`, `estimates`. Peer selection and multiple choice are LLM-driven. |
| 6 | **Scenario Analysis** | **`CONFIRMED` (LLM-Prompt-Only)** | `specs/skills/scenario-analysis/SKILL.md`: pure Markdown methodology guiding bull/base/bear driver narratives and calling `dcf`/`comps`/specialists. **No** dedicated Monte Carlo, scenario tree, or sensitivity-table compute tool beyond DCF's 2D WACC/g grid. |
| 7 | **Macro Outlook** | **`CONFIRMED` (Data-tool backed)** | `specs/skills/macro-outlook/SKILL.md` backed by `macroSeriesTool` (`src/tools/macro.ts#L80-L170`), `marketsTool` (`src/tools/markets.ts`, `src/data/tauric/markets.ts`), `predictionMarketsTool` (`src/tools/prediction-markets.ts`), `price_history`, `news`. |
| 8 | **Market Brief** | **`CONFIRMED` (Data-tool backed)** | `specs/skills/market-brief/SKILL.md` backed by `marketsTool` (22 views: `equity_summary`, `sectors`, `gainers`, `losers`, `volatility`, `yield_curve`, `credit_spreads`, `cross_asset`, etc.), `news`, `tauric_view` (`market_digest`, `themes`), `quote`, `price_history`. |
| 9 | **Technical Analysis** | **`CONFIRMED` (Deterministic compute engine + provider technicals)** | `specs/skills/technical-analysis/SKILL.md` backed by `indicatorsTool` (`src/tools/indicators.ts`) -> `src/compute/indicators.ts` (698 lines: SMA, EMA, RSI, MACD, Bollinger Bands, ATR, Stochastics, ADX, OBV, VWAP, crossover dating), `technicalsTool` (`src/tools/technicals.ts`), `returns_risk`, `calc`. |
| 10 | **Portfolio Review** | **`CONFIRMED` (Deterministic compute engine)** | `specs/skills/portfolio-review/SKILL.md` backed by `portfolioRiskTool` (`src/tools/portfolio.ts`, `src/compute/portfolio.ts#L37-L90`), `optimizePortfolioTool` (`src/tools/optimize.ts`, `src/compute/optimize.ts#L37-L597`: `ledoitWolf` shrinkage, `projectCapped` simplex projection, `meanVariance`, `maxSharpe`, `frontier`, `riskParity`), `correlationTool` (`src/compute/correlation.ts`), `riskOf`/`relativeOf`. |
| 11 | **Risk Assessment** | **`CONFIRMED` (Deterministic compute engine + filings/news)** | `specs/skills/risk-assessment/SKILL.md` backed by `returnsRiskTool` & `betaTool` (`src/tools/risk.ts`, `src/compute/risk.ts#L82-L170`: 20d/full volatility, drawdown & recovery, 95% historical VaR & ES, Sharpe, Sortino, Calmar, OLS beta + SE, Jensen alpha, tracking error, IR) + `statements`/`filings`/`estimates`/`news`. |

*(Additional 5 built-in skills on `main`: `sector-review`, `performance-comparison`, `thesis-review`, `filing-review`, `full-analysis`.)*

---

## 4. Engineering Capabilities Audit (12 Capabilities)

| # | Capability | Status | Evidence (`file:line` & implementation details) |
| :--- | :--- | :--- | :--- |
| 1 | **Multi-agent orchestration** | **`CONFIRMED`** | Custom TS async loop `Engine.ask` (`src/engine/engine.ts#L189-L460`) + `runAgent` (`src/agents/loop.ts#L126-L347`) + `Delegation` (`src/engine/delegation.ts`). **No LangGraph.** Supports `auto` and `plan` modes (`update_plan`, `ask_user`). |
| 2 | **Specialist context isolation** | **`CONFIRMED`** | Each `run_agent` invocation constructs a fresh `AgentSpec` (`src/engine/delegation.ts#L204-L222`), isolated `messages` array, filtered `ToolRegistry` (only `agentFile.tools` + compute/evidence core tools), and distinct prompt-cache key `cacheKeyOf(session, agent)` (`src/agents/loop.ts#L121-L125`). |
| 3 | **Agent handoffs** | **`CONFIRMED`** | `run_agent` (`src/engine/delegation.ts#L157-L250`) accepts `agent`, `title`, `brief` (max 4,000 chars), and `evidence: ["e12"]` (max 8 prior `EvidenceRecord` IDs injected via `briefWith`). Returns structured `REPORT` (`agent`, `status`, `report`) recorded in `EvidenceStore`. |
| 4 | **Data & calculation tool calls** | **`CONFIRMED`** | 19 data tools + 8 compute tools (`src/tools/catalog.ts#L37-L99`), Zod input/output schemas, `eN.path[idx]` reference resolution before validation (`src/tools/references.ts`, `src/tools/registry.ts#L141`), bounded concurrency (`CALLS.atOnce=4`, `CALLS.perStep=16`, `CALLS.turnDataCalls=6` in `src/contracts/limits.ts#L53-L58`). |
| 5 | **Source citations & provenance** | **`CONFIRMED`** | `EvidenceStore` (`src/tools/evidence-store.ts#L20-L210`) assigns sequential IDs (`e1`, `e2`, ...) across main + sub-agents with `Provenance` (`source`, `as_of`, `after`, `notes`, `syncs`). `citedIds`, `numberCitations`, `sourceLine` (`src/contracts/citations.ts#L14-L85`) renumber inline `[e7]` -> `[1]` and emit bibliography. |
| 6 | **Multi-model provider management** | **`CONFIRMED`** | `src/models/providers.ts`, `hosted.ts`, `catalog.ts`, `ai-sdk.ts`, `chatgpt.ts`, `chatgpt-auth.ts`, `scrub.ts`. Supports Tauric AI, OpenAI, Anthropic, Google Gemini, DeepSeek (persists reasoning replay), OpenRouter, ChatGPT OAuth subscription, and OpenAI-compatible servers. Secret scrubbing prevents key leakage in errors (`src/models/scrub.ts`). |
| 7 | **Local LLM support** | **`CONFIRMED`** | `openAICompatibleClient` & `serverContextWindow` (`src/models/openai-compatible.ts#L35-L80`, `docs/models.md#L36-L71`): connects to Ollama, vLLM, LM Studio via `baseURL` (`TRADINGAGENTS_BASE_URL`), auto-probes `/models` context window, supports `thinking: "chat-template"` (`enable_thinking` toggle) and per-mode sampling. |
| 8 | **Research history** | **`CONFIRMED`** | Append-only JSONL session logs (`~/.tauric/tradingagents/sessions/<uuidv7>.jsonl`) via `Session` (`src/engine/session.ts#L117-L530`) and `LogWriter` (`src/store/log.ts#L71-L135`), input history (`history.jsonl`), optional cloud sync (`src/engine/sync.ts`, `restore.ts`), Markdown (`src/cli/transcript-export.ts`) & PDF export (`src/cli/report/pdf.ts`). |
| 9 | **Decision Log** | **`CONFIRMED`** | `Memory` (`src/engine/memory.ts#L45-L360`) + `settle` (`src/engine/settlement.ts#L61-L127`): `record_decision` stages `{instrument, rating (5-tier), horizon, thesis, effective, decidedAt}` committed on turn completion (`memory/`), auto-settled after `OBSERVATION_SESSIONS=5` NY trading sessions vs `SPY` benchmark using `revision === "final"` closes, generating LLM post-mortem lessons. |
| 10 | **Checkpoint & task resume** | **`CONFIRMED` (Turn-level)** | `Session` restores committed turns, `Engine.state()`, and `EvidenceStore` (`restoreEvidence` in `src/tools/evidence-store.ts#L210`), with advisory file locking (`src/store/lock.ts`), `--continue` / `--resume <id>`, auto-elision (`elideOldest` / `fitToWindow` in `src/agents/budget.ts#L76-L115`) and LLM turn compaction (`src/engine/compaction.ts`). Mid-turn interrupted runs do **not** resume mid-step; only committed turns restore. |
| 11 | **CLI & automation** | **`CONFIRMED`** | Ink/React TUI (`src/cli/main.tsx`, `ChatApp.tsx`) + headless `tradingagents -p "..."` (`src/headless/run.ts#L27-L118`) with `--json` NDJSON event streaming, `--limit` caps, `sessions`/`key`/`sync`/`login`/`update` subcommands (`src/cli/subcommands.ts`), exit codes `0/1/2/3/130`. |
| 12 | **Cost / latency / retry handling** | **`CONFIRMED`** | Model recovery (`src/agents/recovery.ts#L44-L125`: `recover`/`underPolicy` with `retryMs=[1000,2000]`, cut-output regeneration up to ceiling, auto-compaction on context overflow), `stallMs=600_000`, token/time/step caps with `finalGraceMs=120_000` (`src/contracts/limits.ts#L35-L50`), HTTP timeout `AbortSignal.timeout` + `Retry-After` parsing (`src/data/tauric/transport.ts#L57-L168`), and Tauric->Yahoo capability failover (`src/data/router.ts#L108-L167`). |

---

## 5. CRITICAL AUDIT: Point-in-Time (PIT) Data Handling & Leakage Risks

### 5.1 What IS PIT-Aware on `main` (`CONFIRMED`)
1. **Cross-Session Memory & Settlement**:
   - `Memory.recallText` (`src/engine/memory.ts#L105,#L226`) filters notes/decisions/lessons by `recorded <= cutoff` (`dayOf(clock())`), and `observe` checks `decision.effective < today` (`#L276`).
   - `settle()` (`src/engine/settlement.ts#L67-L98`) enforces `closeOf(bar.date) > msOf(decidedAt)` (entering on the first close strictly *after* decision timestamp) and requires `bar.final === true` (`revision === "final"`).
2. **Sector Screen (`screenTool`)**:
   - `src/tools/screen.ts#L57` explicitly passes `knownAt: clock().toISOString()` to `tauricProvider.crossSections.financials` (`src/data/tauric/provider.ts#L398-L418`), anchoring both the target fiscal year and prior-year comparison to the same knowledge instant.
3. **Price History End-Date Clamping (`priceHistoryTool`)**:
   - `src/tools/price-history.ts#L120` clamps `const to = earlierDate(end?.slice(0, 10), dayOf(clock())) as string;`, preventing queries past `clock()`.

### 5.2 Critical PIT Gaps & Future Data Leakage Risks (`CONFIRMED`)
1. **No User-Facing Historical Clock (`as_of_date` / `trade_date`)**:
   - `EngineSettings.today?: Date` (`src/engine/factory.ts#L48,#L160`) exists **only** as an internal/test dependency injection hook. Neither `src/cli/args.ts` nor `src/config/settings.ts` exposes `--as-of`, `--trade-date`, or `TODAY` env/config — live CLI/headless runs always bind `clock = () => new Date()`.
2. **9 Tauric OpenAPI Endpoints Support `known_at` / `date`, but `TauricClient` & `tauricProvider` DROP Them**:
   Inspection of `src/data/tauric/openapi.json` vs `src/data/tauric/client.ts` & `src/data/tauric/provider.ts` confirms the following endpoints accept `known_at` or `date` on the server, **yet TradingAgents never sends them**:
   - `GET /v1/securities/{symbol}/financials` (`known_at` omitted in `src/tools/statements.ts#L78-L83` & `provider.ts#L167-L179`) -> **Restated/later SEC filings leak into historical queries.**
   - `GET /v1/securities/{symbol}/filings` (`known_at` omitted in `src/tools/filings.ts#L68-L73` & `provider.ts#L182-L198`) -> **Post-`clock()` filings leak.**
   - `GET /v1/securities/{symbol}/filings/{accession}/sections/{section}` (`known_at` omitted in `src/tools/filings.ts#L154-L164` & `provider.ts#L200-L206`).
   - `GET /v1/securities/{symbol}/insider-transactions` (`known_at` omitted in `src/tools/company.ts#L325-L335`).
   - `GET /v1/series/{key}/observations` (`known_at` omitted in `src/tools/macro.ts#L144-L149` & `provider.ts#L501-L502`) -> **Revised macro prints (GDP/CPI/payrolls) leak despite prompt warning about revisions (`specs/agents/macro.md`).**
   - `GET /v1/securities/{symbol}/thesis` (`known_at` omitted in `client.ts#L164-L166` & `src/tools/tauric-view.ts#L67`).
   - `GET /v1/themes` (`known_at` omitted in `client.ts#L168-L170`).
   - `GET /v1/digests/market`, `GET /v1/securities/{symbol}/digest`, `GET /v1/markets/rates/yield-curve` (`date` omitted in `client.ts#L156-L162` & `src/data/tauric/markets.ts#L26`).
3. **Unbounded Live-Only Endpoints (Zero PIT Support Even in OpenAPI)**:
   - `quote` (`/v1/securities/{symbol}/quote`), `profile` (`/profile`), `estimates` (`/analyst`, `/calendar`), `corporate_actions` (`/corporate-actions`), `technicals` (`/technicals`), `tauric_view(research)` (`/research`), and `markets` snapshots (`equity/summary`, `sectors`, `movers`, `credit/spreads`, `macro/snapshot`) have **no** `known_at`/`date` parameter in `openapi.json` and always return current live state.
   - `news` (`src/tools/news.ts`) makes `until` optional (no automatic clamp to `clock()`), and `ownership(view="institutional")` makes `quarter` optional.
4. **Yahoo Finance Provider (`src/data/yahoo/provider.ts#L4-L11`)**:
   - Explicitly documents *"Yahoo has no knowledge time for statements, news or profiles (they are restated in place)"*. `quote()` always hits live Yahoo; `daily()` filters bars `<= window.to`, but Yahoo `adjclose` is **retroactively adjusted** for splits/dividends occurring after a historical `clock()` date.

---

## 6. Test Coverage, Security & AQTS Integration Assessment

- **Test Coverage (`CONFIRMED` Gap)**: **0 unit/integration test files exist on `main`** (`test_dirs: []`, `test_files: []`). CI (`.github/workflows/build.yml`) runs only `tsc`, `biome check`, `bun scripts/compile.ts`, and `scripts/smoke.sh` (a single stubbed-HTTP `-p` smoke check). Math engines (`src/compute/*.ts`) and tools have **no shipped regression suite** on `main` (`NOT_TESTED` locally).
- **Security & Privacy Posture**:
  - `credentials.json` and `chatgpt-auth.json` written with `0600` private permissions (`src/store/private-file.ts`), secrets scrubbed from LLM errors (`src/models/scrub.ts`), prompt-injection boundary in `DATA_NOT_INSTRUCTIONS` (`src/agents/prompts.ts#L18-L19`), no shell execution tool (`docs/usage.md#L147`).
  - **External Data Dependency**: 18 of 19 data capabilities depend on `https://api.tauric.ai` (requiring `TAURIC_API_KEY`) or `https://gamma-api.polymarket.com` + `yahoo-finance2` (`src/data/routes.ts#L12-L28`). Optional session sync uploads transcripts and Tauric payloads to `api.tauric.ai` (`src/engine/sync.ts`).
- **AQTS Fit Verdict**: **Do NOT integrate as a runtime dependency** (Node/Bun TypeScript stack, non-PIT live endpoints, zero unit tests on `main`, and advisory-only scope). **High value as a clean-room reference** under `Apache-2.0` for: (a) deterministic TS math algorithms (`ledoitWolf`, `projectCapped`, `riskOf`, `dcfOf`) ported to Python/`Decimal`, (b) `EvidenceStore` `[eN]` provenance/citation architecture, and (c) `Memory`/`settle` 5-day post-decision settlement & post-mortem loop.
