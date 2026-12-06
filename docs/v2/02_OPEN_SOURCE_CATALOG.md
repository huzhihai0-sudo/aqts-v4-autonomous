# 02 Open-Source Research Catalog (`13 Repositories`)

**Audit Date:** `2026-12-05`  
**Local Research Mirror:** `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` *(strictly isolated from AQTS production runtime & web root)*  
**Integrity Verification (`CONFIRMED`):** All 13 clones are full (non-shallow) git repositories; `git fsck --connectivity-only` exited `0` (`PASS`) on `13/13` repositories.

---

## 1. Complete Repository Inventory (`CONFIRMED`)

| # | Repository | Upstream URL | Branch | HEAD SHA | Latest Tag | Last Commit Date | Disk Size | `git fsck` | SPDX License | `HEAD` Commits (`Total / 2025 / 2026`) |
|---:|---|---|---|---|---|---|---:|:---:|---|---|
| 1 | **`nautilus_trader`** | `https://github.com/nautechsystems/nautilus_trader` | `develop` | `b3cfb5b7fca74937732dd393b5ae716ea74d5188` | `v2.0.0rc10` *(dev `v1.215.0-8672`)* | `2026-12-04T20:58:18+10:00` | `507 MB` | `PASS` | `LGPL-3.0-only` | `22,819 / 4,010 / 5,744` |
| 2 | **`vnpy`** | `https://github.com/vnpy/vnpy` | `master` | `c6e231caf32b7fc97e6459817fff66458cf7e7c4` | `4.5.0` | `2026-10-06T17:38:50+08:00` | `366 MB` | `PASS` | `MIT` | `6,949 / 157 / 73` |
| 3 | **`Lean`** | `https://github.com/QuantConnect/Lean` | `master` | `5871a1d2832b2e604d65060abce3ecd5d9a14c6a` | `18305` | `2026-12-04T12:40:35-03:00` | `875 MB` | `PASS` | `Apache-2.0` | `13,538 / 404 / 493` |
| 4 | **`qlib`** | `https://github.com/microsoft/qlib` | `main` | `54355232463878d2eebb91fe0ee5fa7fa1f5976c` | `v0.9.8` | `2026-10-08T18:15:27+08:00` | `29 MB` | `PASS` | `MIT` | `2,070 / 46 / 18` |
| 5 | **`hummingbot`** | `https://github.com/hummingbot/hummingbot` | `master` | `3351adad0a09f6a57a202219d3e52fe794672421` | `v2.18.0` | `2026-11-18T21:29:45+08:00` | `585 MB` | `PASS` | `Apache-2.0` | `28,234 / 2,144 / 1,701` |
| 6 | **`zipline-reloaded`** | `https://github.com/stefan-jansen/zipline-reloaded` | `main` | `bdf356fa8af4673a87fa9544d5e2040d826b78d8` | `3.2.2` | `2026-12-01T09:01:48-05:00` | `215 MB` | `PASS` | `Apache-2.0` | `6,904 / 24 / 202` |
| 7 | **`alphalens`** | `https://github.com/quantopian/alphalens` | `master` | `77084f1e4c2c0be407e032d444fb19e4be4b0f37` | `v0.4.0` | `2020-04-27T14:40:41-04:00` | `122 MB` | `PASS` | `Apache-2.0` | `522 / 0 / 0` |
| 8 | **`jesse`** | `https://github.com/jesse-ai/jesse` | `master` | `58ff14ff58ba691b0733601f26a9b0e1f4f0e7d8` | `v3.7.4` | `2026-12-03T19:17:43+01:00` | `204 MB` | `PASS` | `MIT` *(+9 native signer bins)* | `3,670 / 463 / 546` |
| 9 | **`freqtrade`** | `https://github.com/freqtrade/freqtrade` | `develop` | `fffb57865e6030b7f5154dbea1f35ac2d2d23b98` | `2026.11` | `2026-12-04T06:50:54+01:00` | `855 MB` | `PASS` | `GPL-3.0-only` | `33,508 / 3,349 / 2,862` |
| 10 | **`backtrader`** | `https://github.com/mementum/backtrader` | `master` | `b853d7c90b6721476eb5a5ea3135224e33db1f14` | `1.9.74.123` | `2023-04-19T16:13:08+02:00` | `31 MB` | `PASS` | `GPL-3.0-or-later` | `2,404 / 0 / 0` |
| 11 | **`Qbot`** | `https://github.com/UFund-Me/Qbot` | `main` | `f0425ae4ae8bd02b79656b8f7039f4cd6874095e` | `qbot-pro_v1.2.1` | `2026-03-11T20:16:11+08:00` | `1,059 MB` | `PASS` | `Mixed (MIT/GPL-3.0/Apache-2.0/CC-BY-NC-SA-4.0)` | `151 / 4 / 4` |
| 12 | **`ai-trader`** (`HKUDS/AI-Trader`) | `https://github.com/HKUDS/AI-Trader` | `main` | `d03ff6c056b32ced735adf7c19ed8175adb1c8df` | `None` *(0 tags)* | `2026-06-11T17:26:01+08:00` | `24 MB` | `PASS` | `UNCONFIRMED` *(`BLOCKED` — `LICENSE` deleted in `676233a4`)* | `388 / 245 / 143` |
| 13 | **`tradingagents`** (`TauricResearch/TradingAgents`) | `https://github.com/tauricresearch/tradingagents` | `main` | `121265d18d467ac717f7af99cb0d669c15d2e73c` | `v1.0.1` | `2026-11-25T06:36:19+00:00` | `20 MB` | `PASS` | `Apache-2.0` *(+2 `SIL OFL-1.1` fonts; 0 `NOTICE`)* | `519 / 56 / 451` |

---

## 2. 12-Dimension Technical Summary Matrix (`CONFIRMED`)

*(Detailed per-repository reviews are stored in `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/repository-audits/REPO_REVIEW_<repo>.md`.)*

| Repository | 1. Core Model | 2. Runtime Stack | 3. Maintenance | 4. Test Suite | 5. Python 3.12 Fit | 6. Security Posture | 7. Data Backend | 8. Longbridge Support | 9. AQTS Integration Cost |
|---|---|---|---|---|---|---|---|---|---|
| **`nautilus_trader`** | Single-thread Rust kernel (`NautilusKernel`) + PyO3 | Rust `1.100.1` + Python `>=3.13,<3.16` | **Tier-1 Active** (`2026-12-04`) | `36,635` Rust tests + `183` Python files | **Incompatible on v2 `develop`** (requires `>=3.13`) | Best-in-class (`cargo-deny`, `osv-scanner`, `gitleaks`) | Arrow/Parquet `DataCatalog` + DataFusion | None (`2–4w` Py / `4–8w` Rust) | **Full: High (`4–8w`)**; Clean-room patterns: `1–2w` |
| **`vnpy`** | Thread/Queue `EventEngine` + `MainEngine` + `vnpy.alpha` | Python `>=3.10` + `PySide6` + `TA-Lib` + `Polars` | **Active** (`2026-10-06`) | `14` `test_*.py` files + `ruff`/`mypy` CI | **Compatible** (heavy GUI deps if full install) | **High risk in `vnpy.rpc`** (`pickle` RCE over ZMQ) + `os.chdir` | Pluggable `BaseDatabase` / `BaseDatafeed` | None (`1–2w` `BaseGateway`) | **Full: Unnecessary**; Clean-room MIT adaptation: `1–2d` |
| **`Lean`** | `.NET 10` C# Engine + `Algorithm.Framework` (Py/C#) | `.NET 10` + `pythonnet 2.0.71` (CPython `3.11`) | **Tier-1 Active** (`2026-12-04`) | `859` test files (`Tests/`, `RegressionTests/`) | **Incompatible runtime** (`.NET 10` + Py `3.11`) | Moderate (embedded `PythonEngine.Eval`, large image) | Lean ZIP/CSV + `market-hours-database.json` | None (`4–6w` C# `IBrokerage`) | **Full: Prohibitive (`6–10w`)**; Framework Py models: `2–4d` |
| **`qlib`** | Layered ML pipeline (`DataHandlerLP` -> `Model` -> `NestedExecutor`) | Python `3.8–3.12` + `PyTorch`/`LightGBM`/`MLflow` | **Active** (`2026-10-08`, security PRs) | `50` `test_*.py` files | **Compatible** (`[rl]` pins `numpy<2`) | Hardened `trusted=False` + `RestrictedUnpickler`; `dill` caution | Binary `.bin` instruments + features | None | **Full: High (`4–6w`)**; Clean-room features/risk: `3–5d` |
| **`hummingbot`** | Cython/C++ `OrderBook` + Async `ExchangePyBase` + `Strategy V2` | Python `>=3.10.12` + Cython/C++ + `SIGALRM` | **Active** (`2026-11-18`) | `557` `test_*.py` files | **Compatible** (needs C++ compiler + Unix) | **External telemetry URL** (`coinalpha.com`), crypto SDK bloat | SQLAlchemy `TradeFill` + exchange WS/REST | None (crypto CCXT/DEX model) | **Full: Unfeasible**; Clean-room `ClientOrderTracker`/`Throttler`: `3–5d` |
| **`zipline-reloaded`** | `MinuteSimulationClock` + `Pipeline` DAG + `Ledger` | Python `3.11–3.14` + Cython + `bcolz` + `HDF5` | **Active** (`2026-12-01`) | `88` `test_*.py` files | **Compatible** (heavy Cython/HDF5 build) | Dynamic `exec`/`eval` in CLI `run_algo.py` + `pickle` cache | `bcolz` bundles + SQLite assets/adjustments | None | **Full: High (`3–4w`)**; Clean-room `Pipeline`/dividends: `4–6d` |
| **`alphalens`** | Stateless `MultiIndex(date, asset)` factor evaluator | Python `2.7–3.8` + `pandas==1.0.1` (archived) | **Archived / Dead** (`2020-04-27`) | `1,914` LOC (`nosetests`) | **Broken on Py3.12 / pandas 3.x** | Low (local compute; outlier `filter_zscore` lookahead warning) | Wide price `DataFrame` + factor `Series` | N/A | Clean-room math extraction into `aqts_research`: **`2–4d`** |
| **`jesse`** | Candle-driven `Strategy` + `jesse-rust` + global `store` | Python + `jesse-rust==1.3.1` + `pandas~=2.3.3` | **Active** (`2026-12-03`) | Unit/strategy pytest suite | **Pin conflict** (`pandas~=2.3.3` vs AQTS `3.1.2`) | 9 prebuilt `.so`/`.dll` signer libs; global `store` | PostgreSQL + Redis + candle drivers | None (crypto + Alpaca) | **Full: Poor fit**; Clean-room Monte Carlo/sizing: `1–2d` |
| **`freqtrade`** | Loop-driven `FreqtradeBot` + DataFrame vector indicators | Python `>=3.12` + `pandas 3.1` + `pyarrow 26` | **Very Active** (`2026-12-04`) | `105` `test_*.py` files | **Exact match** (`Py3.12`, `pandas 3.1`) | Good (credential scrubbing, JWT API) | `ccxt` + Feather/Parquet + SQLite | None (CCXT crypto only) | **Direct: `BLOCKED` (`GPL-3.0`)**; Clean-room patterns: `2–3d` |
| **`backtrader`** | `Cerebro` lines/metaclass vector-event hybrid | Python `3.2–3.7` stdlib | **Unmaintained** (`2023-04-19`) | `82` legacy `test_*.py` | **Broken on Py3.12** (`imp`, `collections.Iterable`) | Legacy unmaintained store deps (`ibpy2`), `imp.load_source` | CSV / `PandasData` / defunct Yahoo/Quandl | None | **Direct: `BLOCKED` (`GPL-3.0+`)**; Clean-room concept: `1–2d` |
| **`Qbot`** | Aggregated wxPython GUI + vendored `xalpha`/`easytrader`/`quantstats` | Python `3.8` (`cp38` wheels, `matplotlib==3.2.2`) | **Minimal / Cosmetic** (`2026-03-11`) | `7` mostly demo scripts | **Broken on Py3.12** (`matplotlib==3.2.2`, Win/macOS) | **Critical**: `27` opaque `.dll`/`.exe`/Go binaries + mixed licenses | `1,005` static A-share CSVs | None | **`BLOCKED` / Do not integrate** |
| **`ai-trader`** (`HKUDS/AI-Trader`) | FastAPI + React social signal-sharing, 1:1 copy-trading & A/B experiment arena (`service/`) | Python (`FastAPI`, `sqlite3`/`psycopg`, `redis`) + React `18` / Vite `5` | **Moderate** (`2026-06-11`, `388` commits) | `21` server `test_*.py` files (`NOT_TESTED` at runtime) | **Compatible** (web app), **incompatible** `float`/non-PIT model | **High risk**: `LICENSE_STATUS=UNCONFIRMED` (`BLOCKED`), plaintext DB tokens, cross-agent inbox injection, hardcoded `ai4trade.ai` in skills | SQLite / PostgreSQL + mandatory live HTTP (`Hyperliquid`, `Polymarket`, `AlphaVantage`/`yfinance`) | None (`HK` market rejected by API) | **`BLOCKED` (`UNCONFIRMED` license)**; spec-only study |
| **`tradingagents`** (`TauricResearch/TradingAgents`) | Async `Engine.ask` + `runAgent` orchestrator + 4 isolated specialists (`equity`, `macro`, `quant`, `risk`) + 16 skills | **TypeScript ESM** (`Node >=22`, `Bun 1.4.5`, Ink/React `19`, Vercel AI SDK `ai@7.0.177`) | **Active** (`2026-11-25`, `v1.0.1` TS rewrite) | **`0` unit test files** on `main` (only `scripts/smoke.sh`, `NOT_TESTED`) | **Incompatible runtime** (pure TypeScript/Node/Bun; Python removed after `v0.7.1`) | Good local secret perms (`0600`) & scrubbing, **but** depends on `api.tauric.ai`, optional transcript upload, & **9 PIT `known_at` leaks** | HTTP `api.tauric.ai` (`18/19` tools) + `yahoo-finance2` + `Polymarket` + JSONL sessions | None (advisory CLI only; zero OMS/broker execution) | **Runtime: `BLOCKED` (TS + PIT gaps)**; Clean-room Python patterns (`EvidenceStore`, `settle`): `2–4d` |

### 2.1 Supplementary Dimensions (`10. License & Notice`, `11. PIT & Numerical Precision`, `12. Reusable Scope`) for Agent Repositories (`#12` & `#13`, `CONFIRMED`)

| Repository | 10. License & Notice Audit | 11. PIT Discipline & Numerical Precision | 12. Reusable Scope in AQTS V2 |
|---|---|---|---|
| **`ai-trader`** (`HKUDS/AI-Trader`) | **`LICENSE_STATUS = UNCONFIRMED` (`BLOCKED`)**: `README.md:11` shows MIT badge, but commit `676233a4` (`2026-03-11`) deleted `LICENSE`; `0` `LICENSE`/`COPYING`/`NOTICE` files on `HEAD`. | **Zero historical PIT**: `should_fetch_server_trade_price` fetches live external quotes on every trade; cash/positions use IEEE-754 `float`; `1:1` raw-qty copytrade has `leader_id` collision (`SUSPECTED` corruption / `CONFIRMED` code bug). | **`BLOCKED` for code copy**; clean-room behavioral lessons only (HTTP `429/5xx` provider cooldown concept & anti-patterns to block in AQTS `AgentRegistry`/`SignalRegistry`). |
| **`tradingagents`** (`TauricResearch/TradingAgents`) | **`Apache-2.0` (`CONFIRMED`)**: root `LICENSE` (`201` lines), `0` `NOTICE` files, plus `SIL OFL-1.1` font licenses (`licenses/OFL-EncodeSansExpanded.txt`, `OFL-JetBrainsMono.txt`). | **Partial PIT (`FAILS` strict backtest PIT)**: `Memory.recallText` (`<= today`), `settle()` (`closeOf > decidedAt`), and `screenTool` (`knownAt`) check dates, **but** CLI lacks `--as-of`, `9` Tauric endpoints omit `known_at`/`date`, and TS compute (`src/compute/*.ts`) uses `float64`. | **Clean-room Python/`Decimal` pattern adoption (`PORT_PATTERN`)**: `SourceEvidenceStore` (`[eN]` provenance), isolated specialist budgets, and post-decision `Memory`/`settle` loop inside `aqts_research`. |

---

## 3. Key Strengths & Limitations per Repository (`CONFIRMED`)

1. **`nautilus_trader`**:
   - *Strengths*: Institutional Rust core, fixed-point `Price`/`Quantity`/`Money`, deterministic startup/runtime reconciliation (`ids.rs` synthetic dedup IDs), pre-trade `RiskEngine` (`TradingState`, throttlers, reservations), shared `BacktestEngine`/`LiveNode` strategy contract.
   - *Limitations*: `LGPL-3.0-only`, v2 requires `Python >=3.13`, heavy Rust/PyO3 build toolchain, zero Longbridge adapter.
2. **`vnpy`**:
   - *Strengths*: Clean MIT `BaseGateway` abstraction, `BarGenerator` tick-to-bar synthesizer, `OmsEngine` frozen-qty tracking, `vnpy.alpha` (Polars/Alpha158).
   - *Limitations*: `float` accounting (`object.py:43-45`), `pickle` RCE in `vnpy.rpc`, global `os.chdir(TRADER_DIR)`, CTA/Risk/Portfolio live in separate external `vnpy_*` packages.
3. **`Lean`**:
   - *Strengths*: Battle-tested `Algorithm.Framework` (Alpha -> Portfolio -> Risk -> Execution), `MarketHoursDatabase` JSON + `SymbolProperties` + `CashBook` multi-currency model, pure-Python portfolio/risk models.
   - *Limitations*: `.NET 10` C# host + CPython `3.11` `pythonnet` boundary; high runtime complexity.
4. **`qlib`**:
   - *Strengths*: Clean train/infer `DataHandlerLP` normalization processors, `Alpha158` factor baseline, `ShrinkCovEstimator`, `Signal -> Execution` decoupling, recent `trusted=False` / `RestrictedUnpickler` security hardening.
   - *Limitations*: Heavy `MLflow`/`Redis`/`MongoDB`/`PyTorch` baggage, `float64` accounting, `.bin` data format, zero live broker connectivity.
5. **`hummingbot`**:
   - *Strengths*: `ClientOrderTracker` 3-tier order reconciliation with `TTLCache` late-fill recovery, weighted `AsyncThrottler`, `Strategy V2` `ExecutorBase` (`TWAPExecutor`).
   - *Limitations*: Crypto-centric (`web3`, `solders`, `aptos-sdk`), Cython/C++ build, external default telemetry (`api.coinalpha.com`).
6. **`zipline-reloaded`**:
   - *Strengths*: Declarative `Pipeline` factor DAG with `AssetExists` survivorship mask, ex-date vs pay-date dividend settlement, rolling 1M/3M/6M/12M risk reports.
   - *Limitations*: `float64` ledger, single-currency/single-calendar engine, `bcolz` + HDF5 + Cython build complexity, CLI `eval`/`exec` + `pickle` caches.
7. **`alphalens`**:
   - *Strengths*: Gold-standard mathematical definitions for Rank IC, quantile spread, turnover, and rank autocorrelation.
   - *Limitations*: Archived since 2020; fails on `pandas 3.x` / `scipy` / `Python 3.12`.
8. **`jesse`**:
   - *Strengths*: Moving Block Bootstrap Monte Carlo candle perturbation (`candle_pipelines`) and `risk_to_qty` sizing helpers.
   - *Limitations*: Process-global `store` singleton, `pandas~=2.3.3` pin conflict, `jesse-rust` + 9 native signer binaries.
9. **`freqtrade`**:
   - *Strengths*: Python `3.12` + `pandas 3.1` stack parity, automated `LookaheadAnalysis`/`RecursiveAnalysis` bias detector, composable `ProtectionManager` circuit-breakers, credential scrubbing.
   - *Limitations*: `GPL-3.0-only`, CCXT crypto-only execution model, `float` accounting.
10. **`backtrader`**:
    - *Strengths*: Clear `BackBroker` slippage clamping (`_slip_up`/`_slip_down`) and multi-timeframe `Replayer` clock concepts.
    - *Limitations*: `GPL-3.0-or-later`, unmaintained since April 2023, crashes on Python 3.12 (`imp`, `collections.Iterable`).
11. **`Qbot`**:
    - *Strengths*: None for AQTS core (demonstrates anti-patterns to avoid).
    - *Limitations*: `BLOCKED` due to mixed `MIT`/`GPL-3.0`/`CC-BY-NC-SA-4.0`, `27` opaque binary artifacts, Python 3.8 rot.
12. **`ai-trader` (`HKUDS/AI-Trader`)**:
    - *Strengths*: Demonstrates real-world multi-agent social/arena failure modes (`server-authoritative price guard`, `429/5xx` provider cooldowns, pull-heartbeat DB inbox, deterministic SHA-bucket experiment assignment); self-hostable core FastAPI + React web stack with zero runtime calls to `ai4trade.ai`.
    - *Limitations*: **`LICENSE_STATUS = UNCONFIRMED` (`BLOCKED` for code copy — `LICENSE` deleted in `676233a4`)**; mandatory third-party internet price APIs (`Hyperliquid`, `Polymarket`, `AlphaVantage`/`yfinance`) block offline trades; `skills/*.md` hardcode `ai4trade.ai`; marketplace/order routes unimplemented on `HEAD`; plaintext DB tokens, cross-agent message/task injection, non-idempotent trades, `float` accounting, and `1:1` raw-quantity copy-trading with `leader_id` position collisions.
13. **`tradingagents` (`TauricResearch/TradingAgents`, `v1.0.1`)**:
    - *Strengths*: Clean `Apache-2.0` license; well-structured `EvidenceStore` (`[eN]` tool-result provenance, JSON-path reference resolution, numbered citations); isolated specialist sub-agents (`equity`, `macro`, `quant`, `risk`) with bounded token/data-call budgets; post-decision `Memory`/`settle` 5-session excess-return post-mortem loop; local Ollama/vLLM/LM Studio OpenAI-compatible support (`0600` credential hygiene + secret scrubbing).
    - *Limitations*: Complete **TypeScript/ESM** (`Node >=22` / `Bun 1.4.5`) rewrite on `main` (zero Python/LangGraph, Bull/Bear debate & Trader/PortfolioManager nodes removed after `v0.7.1`); **`0` unit test files on `main`**; advisory-only CLI with zero OMS/broker execution; **fails strict PIT** (no CLI `--as-of` clock, `9` `api.tauric.ai` endpoints omit `known_at`/`date`, live-only quotes/profiles/estimates, retroactive Yahoo `adjclose`).
