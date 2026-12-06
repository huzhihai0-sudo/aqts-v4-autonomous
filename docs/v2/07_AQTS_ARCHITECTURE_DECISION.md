# 07 AQTS V2 Core & Multi-Agent Architecture Decision (`13-Repo Synthesis`)

**Decision Date:** `2026-12-05`  
**Status:** `CONFIRMED`  
**Target Platform:** `AQTS V2` (`Python 3.12.16`, US + HK Equities, Longbridge OpenAPI Paper/Read-Only Integration, Local SQLite WAL + DuckDB/Parquet, Clean-Room 7-Module Multi-Agent Research Layer, FastAPI + Zero-CDN Liquid Glass UI)

---

## 1. Decision Question (`CONFIRMED`)

Should AQTS V2 adopt an existing open-source trading, backtesting, or agent framework (`NautilusTrader`, `vn.py`, `LEAN`, `Qlib`, `Backtrader`, `Zipline Reloaded`, `HKUDS/AI-Trader`, or `TauricResearch/TradingAgents`) as its core runtime or agent execution engine, **or** keep and harden AQTS's **Clean-Room 7-Layer Unified Core + Clean-Room 7-Module Multi-Agent Research Layer** written in Python `3.12` + `Decimal` with an isolated Longbridge sidecar while borrowing proven patterns cleanly?

---

## 2. Weighted Candidate Evaluation Scorecard (`PART 4 Exact Weights`, `CONFIRMED`)

Scoring scale: **`1` (unusable/critical blocker) to `10` (best-in-class native fit)**, evaluated strictly against verified evidence in [`02_OPEN_SOURCE_CATALOG.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/02_OPEN_SOURCE_CATALOG.md), [`03_REPOSITORY_ARCHITECTURE_COMPARISON.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/03_REPOSITORY_ARCHITECTURE_COMPARISON.md), [`04_LICENSE_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/04_LICENSE_AUDIT.md), [`08_LONGBRIDGE_MARKET_DATA_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/08_LONGBRIDGE_MARKET_DATA_AUDIT.md), and [`18_MULTI_AGENT_RESEARCH_AND_AGENT_NATIVE_PLATFORM_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/18_MULTI_AGENT_RESEARCH_AND_AGENT_NATIVE_PLATFORM_AUDIT.md).

| Candidate Framework | Longbridge适配可行性 (`25%`) | 回测正确性 (`20%`) | 订单及账户一致性 (`20%`) | 美股与港股支持 (`15%`) | 维护和测试质量 (`10%`) | 部署及许可证成本 (`10%`) | **Weighted Score (`/ 10.0`)** | Verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`AQTS V2 Clean-Room 7-Layer Core` (Target)** | **`9.5`** *(native Py3.12 + isolated `longbridge==5.6.1` sidecar, `MIT OR Apache-2.0`)* | **`9.0`** *(after Wave 3 fixes: `Decimal`, PIT `ZoneInfo`, MTM NAV, volume/slippage, MBB + lookahead gate)* | **`9.5`** *(after Wave 3: double-entry SQLite ledger, `frozen_cash`, `ClientOrderTracker` sync, mode-isolated DBs)* | **`9.5`** *(native US/HK `ZoneInfo`, HK lunch break, `static_info().lot_size`, HK stamp duty & US SEC/TAF, USD/HKD `PitFxRateTable`)* | **`8.5`** *(strict `mypy`, `ruff`, `pytest` unit + integration + reconciliation invariants)* | **`9.5`** *(pure Python 3.12, zero GPL/LGPL/AGPL contagion once `backtesting` removed, `systemd` + `7.7 GiB` RAM fit)* | **`9.28`** | **ADOPTED** |
| **`NautilusTrader`** (`LGPL-3.0-only`) | `4.5` *(no Longbridge adapter; `2–4w` Py or `4–8w` Rust; v2 requires `Python >=3.13`)* | `9.5` *(fixed-point Rust, L1/L2/L3 `SimulatedExchange`, latency min-heap)* | `9.5` *(gold-standard `Reconciliation`, `RiskEngine`, `Cache`, `StrategyCore` parity)* | `6.5` *(multi-currency & ticks supported, but no built-in HKEX board-lot/stamp-duty/calendar)* | `10.0` *(`36,635` Rust tests, `cargo-deny`, daily commits)* | `3.5` *(`LGPL-3.0-only`, Rust `1.100.1`/PyO3 build, forces Py3.13 upgrade)* | **`7.20`** | Pattern reference only |
| **`LEAN`** (`Apache-2.0`) | `3.5` *(requires C# `IBrokerage` `.NET 10` adapter `4–6w`)* | `9.0` *(`BacktestingTransactionHandler`, corporate actions, split/dividend factors)* | `8.5` *(`Security` + `CashBook` + `IBrokerage` parity)* | `8.5` *(`market-hours-database.json`, `SymbolProperties`, multi-currency)* | `9.5` *(`859` test files, daily commits)* | `3.0` *(`.NET 10` + CPython `3.11` `pythonnet`, heavy Docker/memory footprint on `7.7 GiB` host)* | **`6.85`** | Pattern / Framework model reference |
| **`vn.py` (`4.5.0`)** (`MIT`) | `6.5` *(Python `BaseGateway` `1–2w`, but `float` prices & naive TZ)* | `5.0` *(core repo lacks `vnpy_ctabacktester`; `vnpy.alpha` uses `float`/Polars)* | `5.5` *(`OmsEngine` is in-memory only; `OffsetConverter` is China-futures-centric)* | `4.5` *(basic `Exchange.SEHK`/`NASDAQ`, no HKEX stamp duty/US SEC rules)* | `7.5` *(`ruff`/`mypy`/`pytest`, `14` test files; `pickle` RCE in `vnpy.rpc`)* | `6.0` *(`MIT` permissive, but core pulls `PySide6` GUI + `TA-Lib` C lib)* | **`5.83`** | Pattern reference only |
| **`Zipline Reloaded`** (`Apache-2.0`) | `1.5` *(backtest-only; no live `ExecutionClient` or quote stream)* | `8.0` *(strong PIT `Pipeline` + `AssetExists` + dividends, but `float64` ledger)* | `4.0` *(backtest `SimulationBlotter` only; no live OMS/broker sync)* | `5.0` *(`exchange-calendars` supports XHKG/XNYS, but single-currency & no HK lots)* | `8.0` *(`88` test files, active Dec 2026)* | `5.0` *(`Apache-2.0`, but Cython + `bcolz` + `HDF5` build + `exec`/`pickle` CLI)* | **`4.88`** | Pattern reference (`Pipeline`, dividends) |
| **`Qlib`** (`MIT`) | `1.5` *(offline ML research only; zero broker gateway or live streaming)* | `6.5` *(strong `DataHandlerLP` PIT split, but `float64` & simplified bar executor)* | `2.0` *(no live OMS, no double-entry cash/position ledger)* | `4.5` *(US/CN calendars, lacks HKEX board-lot/stamp-duty/FX ledger)* | `7.5` *(`50` test files, recent `trusted=False` security fixes)* | `5.0` *(`MIT`, but pulls `PyTorch`/`MLflow`/`Redis`/`MongoDB`/`dill`)* | **`4.13`** | Pattern reference (`DataHandlerLP`, `Alpha158`, `ShrinkCov`) |
| **`Backtrader`** (`GPL-3.0-or-later`) | `1.0` *(crashes on Py3.12; defunct `ibpy2` stores; no Longbridge)* | `5.5` *(float accounting, bar-level assumptions, decent slippage concept)* | `3.0` *(no persistent SQLite OMS or broker reconciliation)* | `2.5` *(single-currency cash, no HKEX lot/lunch/stamp rules)* | `2.0` *(unmaintained since `2023-04-19`, broken on Py3.12)* | `1.5` *(`GPL-3.0+` copyleft `BLOCKED` + broken runtime)* | **`2.63`** | **`BLOCKED`** |
| **`TradingAgents` (`v1.0.1`)** (`Apache-2.0`) | `1.0` *(advisory CLI only; zero broker gateway; `18/19` tools coupled to `api.tauric.ai`)* | `2.5` *(no backtest engine; `9` Tauric endpoints drop `known_at`/`date` causing PIT leaks; `float64` TS compute)* | `1.0` *(explicitly places zero trades; no ledger, OMS, or pre-trade risk gate)* | `3.0` *(US-centric `api.tauric.ai`/`yahoo-finance2`; zero HKEX board-lot, stamp-duty, or USD/HKD ledger)* | `4.5` *(active Nov 2026 TS rewrite, **but `0` unit test files** on `main`)* | `5.5` *(`Apache-2.0` permissive, **but** requires `Node >=22` / `Bun 1.4.5` TS stack)* | **`2.30`** | Pattern reference (`EvidenceStore`, `settle`) |
| **`HKUDS/AI-Trader`** (`UNCONFIRMED`) | `1.0` *(zero Longbridge support; mandatory Hyperliquid/Polymarket/AlphaVantage quote override; `ai4trade.ai` hardcoded in skills)* | `1.5` *(zero historical backtester or PIT clock; social paper arena only)* | `2.5` *(`float` cash/positions, zero trade idempotency, `1:1` copytrade `leader_id` collision, points TOCTOU race)* | `2.0` *(`HK` & `a-stock` rejected by `validate_market`; US hours check lacks holiday calendar)* | `5.0` *(`21` server test files, but stale OpenAPI/unimplemented marketplace routes)* | `1.0` *(`LICENSE_STATUS = UNCONFIRMED` — `LICENSE` deleted in `676233a4`, legally **`BLOCKED`**)* | **`1.85`** | **`BLOCKED`** (`UNCONFIRMED` license) |

---

## 3. Architectural Decision Rationale (`CONFIRMED`)

### 3.1 Why Direct Embedding of External OSS Frameworks (`13` Audited Repos) Is Rejected
1. **License & Supply-Chain Integrity (`04_LICENSE_AUDIT.md`)**:
   - `HKUDS/AI-Trader` has **`LICENSE_STATUS = UNCONFIRMED`** (`LICENSE` deleted in commit `676233a4` on `2026-03-11`) and is strictly **`BLOCKED`** for code copying or distribution.
   - `Backtrader` (`GPL-3.0+`), `Freqtrade` (`GPL-3.0`), and `Qbot` (`Mixed GPL-3.0 / CC-BY-NC-SA-4.0`) impose viral copyleft or non-commercial restrictions (`BLOCKED`).
   - `NautilusTrader` (`LGPL-3.0-only`) blocks copying code into AQTS's core and introduces LGPL relinkability/packaging constraints.
   - `AQTS V2` already eliminated V1's `AGPL-3.0` defect (`backtesting==0.6.6` removed and replaced by clean-room `independent_verifier.py`, `CONFIRMED`).
2. **Runtime, PIT & Host Footprint Constraints (`01_SERVER_ENVIRONMENT_AUDIT.md`, `18_MULTI_AGENT_RESEARCH_AND_AGENT_NATIVE_PLATFORM_AUDIT.md`)**:
   - The production host `vmi3751817` runs **Python `3.12.16`** with **`7.7 GiB` RAM and `0 B` swap**.
   - `NautilusTrader` v2 `develop` requires `Python >=3.13,<3.16` plus Rust `1.100.1`; `LEAN` requires `.NET 10` + CPython `3.11`; `TradingAgents` `v1.0.1` is a complete **TypeScript/Node/Bun** rewrite with `0` unit tests and `9` non-PIT `known_at` omissions; `vn.py` pulls `PySide6`/`TA-Lib`; `Qlib` pulls `MLflow`/`Redis`/`MongoDB`/`PyTorch`; `Zipline` requires `bcolz`/`HDF5`/Cython; `Backtrader` crashes on Python `3.12`.
3. **Zero Out-of-the-Box Longbridge Support & `Decimal` Invariant**:
   - **Zero of 13 researched repositories** implement Longbridge OpenAPI (`longbridge==5.6.1`), handle Longbridge's naive OS-local (`CET`) timestamp quirk (`BUG-MD-04`), or integrate `static_info().lot_size` (`BUG-MD-01`).
   - Only `NautilusTrader` and `LEAN` match AQTS's exact financial precision invariant (`Decimal` vs IEEE-754 `float64`), and both require cross-language runtimes (Rust/C#).

### 3.2 Target Architecture: Clean-Room 7-Layer Unified Core + Multi-Agent Research Layer + Isolated Longbridge Sidecar (`CONFIRMED`)

AQTS V2 preserves and hardens its pure Python `3.12` + `Decimal` architecture into **7 strictly decoupled layers**, expanding **Layer 5 (`research_os`)** with a **7-Module Clean-Room Multi-Agent Research Layer** (`AgentRegistry`, `ResearchOrchestrator`, `ResearchMemory` & `CheckpointStore`, `SignalRegistry`, `ExperimentRegistry`, `SourceEvidenceStore`, `AgentAuditLog`) and a **9-Stage Air-Gapped Research-to-Approval Flow**, backed by the **isolated Longbridge Sidecar**:

```text
+-----------------------------------------------------------------------------------+
| Layer 7: Presentation & API Boundary (apps/api, apps/web)                         |
|   FastAPI (127.0.0.1:8010) + /api/agents/* + WS /ws/quotes + Liquid Glass UI      |
+-----------------------------------------------------------------------------------+
| Layer 6: Runtime Mode & Platform Ops (packages/core/runtime_mode.py, platform_ops)|
|   Strict Isolation: OFFLINE_REPLAY | SHADOW_ONLINE | BROKER_PAPER (separate DBs)  |
|   Outbound DLP & Cloud Quarantine (blocks ai4trade.ai & credential/account leaks) |
+-----------------------------------------------------------------------------------+
| Layer 5: Research OS, Alpha Factory & Multi-Agent Research Layer (research_os)    |
|   7 Clean-Room Agent Modules (SQLite WAL): AgentRegistry (HMAC-SHA256 + Tool ACL),|
|   ResearchOrchestrator (9-stage PIT pipeline + Bull/Bear debate), SourceEvidence  |
|   (PIT <= as_of_utc + SHA-256 citations), ResearchMemory & Checkpoints,           |
|   SignalRegistry (TTL + idempotency + risk-capped local copy-sizing),             |
|   ExperimentRegistry (zero-survivorship), AgentAuditLog                           |
|   + Factor Eval (Qlib/Alphalens/Zipline) -> Emits TradeProposal (PENDING_APPROVAL)|
|     & frozen ResearchIntent ONLY (zero broker credentials or direct OMS writes)   |
+-----------------------------------------------------------------------------------+
| Layer 4: Portfolio, Human Approval & Governance Risk Gate (portfolio, risk_os)    |
|   Explicit Human Review Gate (review_and_route_proposal) + ShrinkCov/RiskParity   |
|   (Qlib/LEAN) + IndependentRiskEngine & TradingState Active/Halted/Reducing       |
+-----------------------------------------------------------------------------------+
| Layer 3: Unified OMS & Double-Entry Ledger (packages/trading_os, portfolio)       |
|   ClientOrderTracker 3-tier reconciliation (Hummingbot/Nautilus), frozen_cash/qty |
|   (vnpy), balanced debit==credit SQLite WAL ledger, Ex/Pay-date divs (Zipline)    |
+-----------------------------------------------------------------------------------+
| Layer 2: Deterministic Backtest & Simulation Lab (packages/backtest_engine)       |
|   EventDrivenBacktestEngine (Decimal), VersionedCostModel (US SEC/TAF, HK Stamp), |
|   Volume/Slippage Clamping (Backtrader), Lookahead Bias Gate (Freqtrade),         |
|   Clean-room Decimal independent_verifier.py (AGPL backtesting==0.6.6 REMOVED)    |
+-----------------------------------------------------------------------------------+
| Layer 1: Market Data Lake & Isolated Longbridge Sidecar (packages/data_engine,    |
|          packages/broker_adapters, aqts_paper_probe_venv)                         |
|   Parquet + DuckDB (SHA-256 dataset manifest), UTC/ZoneInfo normalization         |
|   (fixes BUG-MD-04), static_info().lot_size, AsyncThrottler (Hummingbot),         |
|   BarGenerator (vnpy), Read-Only QuoteContext/Paper Sync via Loopback Sidecar     |
+-----------------------------------------------------------------------------------+
```

### 3.3 Why the Isolated Longbridge Sidecar Boundary Is Mandatory (`CONFIRMED`)
1. **Dependency & Failure-Domain Isolation**: `longbridge==5.6.1` wraps a Rust native extension with background WebSocket/HTTP threads and **no `.close()` method** (`08_LONGBRIDGE_MARKET_DATA_AUDIT.md`). Running it inside an isolated loopback sidecar process (with explicit `AsyncThrottler` rate-limiting, credential scrubbing after init, and automatic reconnect) prevents native SDK panics or reconnect loops from destabilizing FastAPI or SQLite OMS state.
2. **Strict Mode & Live-Safety Enforcement (`RuntimeMode`)**: In `OFFLINE_REPLAY`, the sidecar is never contacted; in `SHADOW_ONLINE`, only read-only `QuoteContext` + `PaperAccountProof` sync run; `BROKER_PAPER` remains gated behind `PaperRunAuthorization` (`enabled=0` by default) and `TradeContext` stays disabled until explicitly authorized.
3. **Zero Synthetic Silent Fallback (`BUG-MD-01` Elimination)**: Missing Parquet data (e.g., `9988.HK`) triggers explicit sidecar/lake backfill or returns structured `404/503` unavailability — never `math.sin()` synthetic bars.

---

## 4. Clean-Room Pattern Adoption Roadmap (`CONFIRMED`)

| Priority | Pattern Adopted (Clean-Room Python 3.12 + `Decimal`) | Source Inspiration (License) | Target Wave 3 Worktree |
|---:|---|---|---|
| **P0** | UTC `ZoneInfo` candlestick normalization + trading-calendar enforcement (`is_trading_day`) + `static_info().lot_size` + `BarGenerator` | `vnpy` (`MIT`) + Longbridge Audit | `eng-market-data` |
| **P0** | Remove `backtesting==0.6.6` (`AGPL-3.0`); add permissive clean-room vectorized cross-verifier + MTM NAV + volume/slippage clamping + Lookahead Bias Gate | `backtrader` (`GPL` concept) + `freqtrade` (`GPL` concept) + `jesse` (`MIT`) | `eng-backtest-lab` |
| **P0** | Balanced `debit==credit` ledger, `frozen_cash`/`frozen_qty`, `ClientOrderTracker` 3-tier sync, `TradingState` (`Active`/`Halted`/`Reducing`), mode-separated SQLite DBs | `nautilus_trader` (`LGPL` concept) + `hummingbot` (`Apache-2.0`) + `vnpy` (`MIT`) | `eng-ledger-oms-modes` |
| **P1** | `DataHandlerLP` + `Alpha158` + `Pipeline` DAG + `Alphalens` Rank IC/Quantile Eval + `ShrinkCov` + `Black-Litterman`/Target Risk Overlay | `qlib` (`MIT`) + `alphalens` (`Apache-2.0`) + `zipline-reloaded` (`Apache-2.0`) + `Lean` (`Apache-2.0`) | Wave 4+ Research OS Expansion |
| **P1 (Wave S2)** | 7-Module Multi-Agent Research Layer (`AgentRegistry`, `ResearchOrchestrator` 9-stage flow, `SourceEvidenceStore` `[eN]` PIT citations, `ResearchMemory` & `CheckpointStore`, `SignalRegistry` risk-capped copy-sizing, `ExperimentRegistry`, `AgentAuditLog`) + `ai4trade.ai` DLP block | `TauricResearch/TradingAgents` (`Apache-2.0` clean-room patterns) + `HKUDS/AI-Trader` (`UNCONFIRMED` / `BLOCKED` — zero code copied; negative security invariants only) | `eng-agent-platform` (`v2/wt-agent-platform`) |
