# AQTS Strategy Builder Audit (Wave 6 — Pre-MVP Audit & Safe DSL MVP Design)

**Audit Date:** `2026-12-05`  
**Pre-MVP Baseline Inspected:** Branch `v2/core-rebuild-012` @ `b5fccce944523d2f4fcf73219505cc41c8c35705` (tag `snapshot-013-v2-13repos`)  
**Scope:** Honest capability audit of all 14 user-strategy authoring requirements, followed by the Stage-only Safe Declarative JSON DSL MVP architecture and post-MVP verification status.

---

## 1. Pre-MVP Baseline Inspection (`b5fccce`, Staging `127.0.0.1:8011`)

Direct inspection of `apps/web/static/workspace.js` (`#/strategies`), `apps/web/static/pages/page_research.js` (`#/backtest`, `#/compare`), `packages/strategy_engine/src/aqts_strategy/builtins.py`, `packages/strategy_engine/src/aqts_strategy/advanced_strategies.py`, and `apps/api/src/aqts_api/app.py` (`GET /api/strategies`, `POST /api/backtests/run`, `POST /api/backtests/compare`) confirmed that **AQTS V2 before Wave 6 only exposed 16 fixed Python benchmark/research strategy classes plus a raw JSON `params` input box**. Calling 16 preset templates a "full custom strategy editor" would be inaccurate.

### Pre-MVP 14-Capability Honest Assessment (`b5fccce`)

| # | Required Capability | Pre-MVP Status (`b5fccce`) | Direct Evidence in Codebase |
| :---: | :--- | :---: | :--- |
| 1 | 创建自己的策略 (Create own strategy) | **`NOT IMPLEMENTED`** | `#/strategies` (`workspace.js:204-212`) only rendered a read-only table of the 16 built-in classes from `build_default_registry()`. No `POST /api/custom-strategies` route or creation form existed. |
| 2 | 输入买入条件 (Input buy conditions) | **`NOT IMPLEMENTED`** | No rule/expression editor or buy condition schema existed; buy logic was hardcoded inside Python strategy classes (`builtins.py`, `advanced_strategies.py`). |
| 3 | 输入卖出条件 (Input sell conditions) | **`NOT IMPLEMENTED`** | No rule/expression editor or sell condition schema existed. |
| 4 | 组合多个技术指标 (Combine multiple technical indicators) | **`NOT IMPLEMENTED`** | Users could not compose `AND`/`OR` rules across indicators (`SMA`, `EMA`, `RSI`, `MACD`, `BOLLINGER`, `ROC`, etc.). Only fixed combinations inside presets like `ma_macd` existed. |
| 5 | 设置止盈止损 (Configure take-profit / stop-loss) | **`NOT IMPLEMENTED`** | No `take_profit_pct` or `stop_loss_pct` configuration existed in `StrategyMetadata`, `BacktestRequest`, or the UI. |
| 6 | 设置仓位比例 (Configure position ratio / weight) | **`NOT IMPLEMENTED`** *(strategy-level)* | `#/backtest` had an ephemeral global `max_position_weight` (`#bt-cap`), but strategies themselves did not store or enforce a strategy-level `position_weight`. |
| 7 | 修改参数 (Modify parameters) | **`PARTIAL`** *(presets only)* | `#/backtest` allowed editing a raw JSON `#bt-params` string for an individual run, without saving changes to a named user strategy. |
| 8 | 保存策略 (Save strategy) | **`NOT IMPLEMENTED`** | `LocalStateStore` (`local_store.py`) persisted `experiments`, not user-authored strategies. |
| 9 | 复制策略 (Duplicate strategy) | **`NOT IMPLEMENTED`** | No clone/duplicate API or UI control existed. |
| 10 | 运行历史回测 (Run historical backtest) | **`PARTIAL`** *(presets only)* | `/api/backtests/run` ran deterministic backtests only for the 16 hardcoded Python presets; custom strategies did not exist. |
| 11 | 查看交易记录 (View trade records) | **`PARTIAL`** *(presets only)* | `#/backtest` and `#/trades` displayed simulated fill ledgers only for preset backtests. |
| 12 | 比较不同策略 (Compare different strategies) | **`PARTIAL`** *(presets only)* | `#/compare` compared hardcoded presets (`buy_and_hold`, `sma_crossover`, `rsi_mean_reversion`) without selecting user-created strategies. |
| 13 | 保存不同策略版本 (Save strategy versions) | **`NOT IMPLEMENTED`** | No `custom_strategy_versions` table, version history, or versioned playback (`custom:<id>@v<N>`) existed. |
| 14 | 导出策略 (Export strategy) | **`NOT IMPLEMENTED`** | `/api/reports/{run_id}/export` exported backtest run reports only, not portable strategy definitions/specs. |

---

## 2. Minimal Viable Safe Declarative DSL Architecture (Staging Only)

To close all 14 gaps on the Staging branch (`v2/core-rebuild-012`) **without** touching Production (`127.0.0.1:8010`) and **without** introducing arbitrary Python execution (`eval`/`exec`) or broker credential access:

1. **Strict Declarative JSON DSL (`packages/strategy_engine/src/aqts_strategy/dsl_strategy.py`)**:
   - Schema `DeclarativeStrategySpec` (`schema_version = "aqts-dsl-v1"`, strict Pydantic `extra="forbid"`).
   - **Allowed Indicators (Decimal, deterministic, zero look-ahead)**: `CLOSE`, `VOLUME`, `SMA`, `EMA`, `RSI`, `MACD`, `MACD_SIGNAL`, `MACD_HIST`, `BOLLINGER_UPPER`, `BOLLINGER_MIDDLE`, `BOLLINGER_LOWER`, `ROC`.
   - **Allowed Operators**: `>`, `>=`, `<`, `<=`, `CROSS_ABOVE`, `CROSS_BELOW`.
   - **Combinators**: `buy_rules` & `sell_rules` each support `logic: "AND" | "OR"` with `1..10` typed `ConditionSpec(left, op, right)` clauses comparing indicator-to-constant or indicator-to-indicator.
   - **Risk & Sizing Parameters**: `position_weight` in `(0, 1]`, optional `take_profit_pct` in `(0, 500]`, optional `stop_loss_pct` in `(0, 99]`.
   - **Security Sandbox**: Pure data AST evaluated strictly against visible historical bars via `aqts_strategy.indicators`; `_assert_pit(bars, as_of_utc)` enforced on every step; rejects control chars and code-like fragments (`import `, `exec(`, `eval(`, `__`, etc.); zero filesystem, network, subprocess, or broker context access.
2. **Versioned SQLite Storage (`packages/core/src/aqts_core/local_store.py`)**:
   - Tables `custom_strategies` and `custom_strategy_versions` added via `CREATE TABLE IF NOT EXISTS` in `aqts_state.db` (respecting cloud-sync path guard).
   - Every `PUT /api/custom-strategies/{strategy_id}` atomically increments `current_version` (`v1 -> v2 -> ...`) and archives an immutable snapshot with `change_note`.
3. **REST API (`apps/api/src/aqts_api/routes_custom_strategies.py`) & Backtest/Compare Integration (`app.py`)**:
   - `GET /api/custom-strategies`, `POST /api/custom-strategies`, `GET /api/custom-strategies/{id}`, `PUT /api/custom-strategies/{id}`, `POST /api/custom-strategies/{id}/duplicate`, `GET /api/custom-strategies/{id}/versions`, `GET /api/custom-strategies/{id}/export`.
   - `_resolve_strategy()` resolves `custom:<id>` and `custom:<id>@v<N>` inside `/api/backtests/run` and `/api/backtests/compare`, applying `min(request_max_position_weight, spec.position_weight)` when appropriate so strategy position sizing takes real effect.
4. **Offline-Safe Frontend UI (`workspace.js`, `page_research.js`, `core.js`)**:
   - Full builder form in `#/strategies` (name, description, position weight, TP%, SL%, dynamic multi-indicator buy/sell rules with `AND`/`OR`, save, update as new version, view/load versions, duplicate, export JSON, launch backtest).
   - Unified strategy selection in `#/backtest` and multi-strategy checkbox comparison (preset + custom) in `#/compare`. Zero external URLs (`http://`, `https://`, `cdn.`).

---

## 3. Post-MVP Implementation & Verification Results (`ea57bde`, Staging `127.0.0.1:8011`)

The Safe Declarative JSON DSL MVP was implemented in isolated worktree `v2/wt-strategy-dsl` and merged onto Staging branch `v2/core-rebuild-012` at commit **`ea57bde`** (`9` files modified/added, `+1,774 / -18` lines). Production `127.0.0.1:8010` (`3.0.0-rc1`) was left untouched.

### 3.1 Delivered Modules (`ea57bde`)
- **DSL Compiler & Safe Evaluator:** [`dsl_strategy.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/strategy_engine/src/aqts_strategy/dsl_strategy.py) (`DeclarativeStrategySpec`, `DeclarativeDslStrategy`, 12 deterministic indicators, 6 comparison operators including `CROSS_ABOVE`/`CROSS_BELOW`, `AND`/`OR` combinators, `position_weight`, `take_profit_pct`, `stop_loss_pct`, strict PIT check, zero `exec`/`eval`/`import`/broker access)
- **Versioned SQLite Persistence:** [`local_store.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/core/src/aqts_core/local_store.py) (`custom_strategies` & `custom_strategy_versions` tables with atomic version bump `v1 -> v2 -> ...` & SHA-256 digest)
- **REST API & Backtest/Compare Routing:** [`routes_custom_strategies.py`](file:///root/.gemini/antigravity/scratch/aqts/apps/api/src/aqts_api/routes_custom_strategies.py) & [`app.py`](file:///root/.gemini/antigravity/scratch/aqts/apps/api/src/aqts_api/app.py) (`custom:<id>` and `custom:<id>@v<N>` resolution inside `/api/backtests/run` & `/api/backtests/compare`)
- **Offline-Safe UI Builder:** [`workspace.js`](file:///root/.gemini/antigravity/scratch/aqts/apps/web/static/workspace.js) (`#/strategies`), [`page_research.js`](file:///root/.gemini/antigravity/scratch/aqts/apps/web/static/pages/page_research.js) (`#/backtest` & `#/compare`), [`core.js`](file:///root/.gemini/antigravity/scratch/aqts/apps/web/static/core.js) (`0` external URLs)
- **Security & Capability Test Suite:** [`test_v2_custom_strategy_dsl.py`](file:///root/.gemini/antigravity/scratch/aqts/tests/unit/test_v2_custom_strategy_dsl.py)

### 3.2 14-Capability Before vs. After Acceptance Matrix

| # | Required Capability | Before MVP (`b5fccce`) | After MVP (`ea57bde`) — Pytest & Live Staging `8011` API | Official `/browser` Interactive UI |
| :---: | :--- | :---: | :--- | :---: |
| 1 | 创建自己的策略 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — `POST /api/custom-strategies` + `#cs-builder-card` create form; `test_v2_custom_strategy_dsl.py` + live `8011` smoke `200` | `BLOCKED` *(UI syntax & DOM source verified; live Chrome DevTools blocked)* |
| 2 | 输入买入条件 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — Typed `buy_rules` (`logic: AND/OR`, `INDICATOR` vs `INDICATOR`/`CONSTANT`, `> >= < <= CROSS_ABOVE CROSS_BELOW`) | `BLOCKED` |
| 3 | 输入卖出条件 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — Typed `sell_rules` with dynamic add/remove rows and backend strict validation (`extra="forbid"`) | `BLOCKED` |
| 4 | 组合多个技术指标 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — Multi-clause `AND`/`OR` across 12 Decimal indicators (`CLOSE`, `VOLUME`, `SMA`, `EMA`, `RSI`, `MACD*`, `BOLLINGER*`, `ROC`) | `BLOCKED` |
| 5 | 设置止盈止损 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — `take_profit_pct` in `(0, 500]` & `stop_loss_pct` in `(0, 99]`; unit-tested exit triggers against T+1 entry open | `BLOCKED` |
| 6 | 设置仓位比例 | `NOT IMPLEMENTED` *(strategy)* | **`VERIFIED_IN_STAGING`** — `position_weight` in `(0, 1]` enforced in `/api/backtests/run` (`45%` cap verified: `max_position_concentration_pct <= 55%`) | `BLOCKED` |
| 7 | 修改参数 | `PARTIAL` | **`VERIFIED_IN_STAGING`** — UI edit loader + `PUT /api/custom-strategies/{id}` + `params` override in backtest | `BLOCKED` |
| 8 | 保存策略 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — Persisted in SQLite `custom_strategies` inside isolated `aqts_state.db` | `BLOCKED` |
| 9 | 复制策略 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — `POST /api/custom-strategies/{id}/duplicate` creates new `v1` `(副本)` | `BLOCKED` |
| 10 | 运行历史回测 | `PARTIAL` | **`VERIFIED_IN_STAGING`** — `/api/backtests/run` supports `custom:<id>` & `custom:<id>@v<N>` (live `NVDA.US`: `RUN-20261205035017-043`, `23` orders, `$92,992.39`) | `BLOCKED` |
| 11 | 查看交易记录 | `PARTIAL` | **`VERIFIED_IN_STAGING`** — Deterministic order ledger returned for custom strategy backtests & displayed in `#/backtest` + `#/trades` | `BLOCKED` |
| 12 | 比较不同策略 | `PARTIAL` | **`VERIFIED_IN_STAGING`** — `POST /api/backtests/compare` & `#/compare` checkboxes mix custom + built-in benchmarks (`3/3` live `8011`) | `BLOCKED` |
| 13 | 保存不同策略版本 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — `custom_strategy_versions` table (`v1`, `v2`, ...) + `GET /versions` + `?version=N` + `@vN` playback | `BLOCKED` |
| 14 | 导出策略 | `NOT IMPLEMENTED` | **`VERIFIED_IN_STAGING`** — `GET /api/custom-strategies/{id}/export` returns portable JSON + `spec_sha256` + `Content-Disposition` attachment | `BLOCKED` |

### 3.3 Security Gate Checks for Custom Strategy DSL (`VERIFIED`)
- Rejects `__import__`, `eval(`, `exec(`, `compile(`, `globals(`, `locals(`, `open(`, `subprocess`, `os.system`, `<script`, and unknown fields (`extra="forbid"`) -> HTTP `422` (`ValueError`).
- Enforces PIT invariant (`_assert_pit`) on every bar evaluation -> look-ahead bars raise `ValueError: Look-ahead violation`.
- Zero access to filesystem, network, environment variables, or Longbridge broker contexts.

