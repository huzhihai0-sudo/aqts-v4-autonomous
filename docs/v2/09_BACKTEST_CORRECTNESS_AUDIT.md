# 09 Backtest Correctness Audit (Wave 2 — PART 6)

**Audit Date:** `2026-12-04`
**Code Baseline:** `v2/core-rebuild-012` (branched from `1369145e3b682408c23cac62f908a257a31c1e5f`)
**Verification Runtime:** `/root/.gemini/antigravity/scratch/aqts_venv_py312/bin/python` (`Python 3.12.16`, read-only checks)
**Status Tags Used:** `CONFIRMED`, `SUSPECTED`, `BLOCKED`, `NOT_TESTED` (strictly per PART 12).

---

## 1. Executive Summary (`CONFIRMED`)

AQTS V1 has a sound structural foundation in `Decimal` fixed-point arithmetic (`EventDrivenBacktestEngine`, `MultiCurrencyPortfolioLedger`) and strict `available_at_utc` prefix gating for single-symbol daily (`1d`) bars. However, deep code inspection and live read-only Python reproductions confirm **multiple P0 and P1 correctness defects** that invalidate multi-symbol backtests, HK market simulations, corporate-action-adjusted runs, AI research validation on HK symbols, and post-2026 execution:

- **Silent Synthetic Fallback (`BUG-MD-01`)** & **HK `-1 Day` Date Shift (`BUG-MD-04`)** corrupt input market data (`80/400` bars for `700.HK` in production `parquet_lake` sit on weekends/Sundays).
- **Sequential Decaying Cash Allocation (`BUG-BT-01`)** mis-sizes multi-symbol portfolios (`18.95% -> 8.13%` across 5 equal symbols, stranding `33.87%` idle cash).
- **Zero Liquidity / Partial-Fill Model (`BUG-BT-02`)** ignores `bar.volume > 0` depth constraints and restricts execution to daily all-in/all-out long-only signals.
- **Signal vs. Execution Price-Basis Mismatch (`BUG-BT-03`)** mixes `close_adj` and `close_raw`/`high_raw`/`low_raw` across strategies without running PIT corporate-action adjustment inside `EventDrivenBacktestEngine`.
- **Broken/Unregistered Strategies & Ignored Optimizer Grids (`BUG-BT-04`)** cause `400` errors (`ema_crossover`, `bollinger_reversion`, `volatility_target`) and silently evaluate default parameters in `/api/optimize/params`.
- **`2026-12-31` Cost & Calendar Expiry + Static Synthetic FX (`BUG-BT-05`)** causes total system failure on `2027-01-01` (`28` days from audit date) and forces static `7.80` / `0.128205` FX.
- **Hardcoded USD Cash in `AutonomousResearchWorkflow` (`BUG-BT-06`)** causes `.HK` equities to execute **0 trades** and receive **`VALIDATED_FOR_LOCAL_PAPER_ONLY` with `0.00%` return and `0.00%` drawdown**.
- **Missing Dataset Provenance Hash & Limited Cross-Validation (`BUG-BT-07`)** omits `dataset_sha256` / `snapshot_id` from experiment outputs and only cross-validates `SmaCrossoverStrategy` in `CostMode.ZERO`.

---

## 2. PART 6 Risk Matrix & Evidence (`CONFIRMED`)

| Risk Dimension | Implementation Status | Exact Code Evidence | Severity | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Look-ahead Bias (Signal vs Fill)** | Enforces `T-close -> T+1 open` via `pending_signals` and `_assert_pit(bars, as_of_utc)`. | `event_engine.py:190-202,508-524`; `builtins.py:14-18` | Low (for `close_raw` D1) | `CONFIRMED` |
| **Look-ahead Bias (Pre-populated `close_adj`)** | Engine never calls `CorporateActionProcessor.apply_pit_research_adjustment()`; if Parquet rows carry pre-computed backward `close_adj`, `_closes()` leaks future splits/dividends. | `event_engine.py:508-516`; `builtins.py:21-22`; `corporate_actions.py:105-165` | **P1** (`BUG-BT-03`) | `CONFIRMED` |
| **Survivorship Bias** | `SurvivorshipBiasDisclosure` emits warning text, but universe lacks delisted tickers and PIT index constituent membership. | `packages/research_os/src/aqts_research/optimizer.py:203-227` | P2 (Disclosed) | `CONFIRMED` |
| **Data Leakage (IS/OOS & Optimization)** | `run_grid_search` supports single-shot OOS check; however `app.py:1172` splits by raw bar count `0.65` (without purge/embargo gap across overlapping lookback windows) and `app.py:1184` falls back to `{"fast": [5]}`. | `apps/api/src/aqts_api/app.py:1172-1185`; `autonomous_workflow.py:197-198` | **P1** (`BUG-BT-04`) | `CONFIRMED` |
| **Point-in-Time (PIT) & `available_at_utc`** | `DuckDBAnalyticsEngine` and `EventDrivenBacktestEngine` filter `available_at_utc <= as_of_close`. However `ingest_longbridge_to_lake.py:93` marks intraday open bars `is_closed=True` with `available_at_utc = now - 1s`, and `BAR_PUBLICATION_DEADLINE` accepts bars up to next local midnight. | `event_engine.py:35-48`; `ingest_longbridge_to_lake.py:93`; `duckdb_analytics.py:17-43` | **P1** (`BUG-MD-04`) | `CONFIRMED` |
| **Corporate Actions & Splits** | `EventDrivenBacktestEngine` handles `SPLIT`, `REVERSE_SPLIT`, `CASH_DIVIDEND` on `ex_date` via `ledger.apply_split()` / `record_dividend_ex_date()`. Complex actions (`RIGHTS_ISSUE`, `SPIN_OFF`, etc.) fail closed. Cash-in-lieu on fractional splits fails closed. | `event_engine.py:119-120,174-189`; `multi_currency_ledger.py:270-336`; `corporate_actions.py:14-20,72-78` | Medium (Gap if `app.py` omits `corporate_actions=()`) | `CONFIRMED` |
| **Timestamp / Timezone Bugs (`BUG-MD-04`)** | Longbridge SDK returns naive `CET` `datetime` (`00:00 HKT = 17:00 CET prev day`). `fetch_longbridge_raw.py:112` extracts `.strftime("%Y-%m-%d")`, shifting all HK daily bars `-1` day (`80/400` bars of `700.HK` in production `parquet_lake` are Sundays). `quality.py:191-203` never checks `is_trading_day()`. | `aqts_paper_secrets/fetch_longbridge_raw.py:110-112`; `ingest_longbridge_to_lake.py:44-59,119`; `quality.py:191-203` | **P0** (`BUG-MD-04`) | `CONFIRMED` |
| **Intra-bar Fill Policy** | `INTRADAY_STOP_LIMIT_POLICY` enforces `T_CLOSE_TO_NEXT_OPEN` at `bar.open_raw`; no intraday stop/limit or `1m`/`5m`/`1h` bar support (`by_sym_date` keys by `market_date` -> `VERSION_CONFLICT` on intraday). | `event_engine.py:50-53,130-134,575` | **P1** (`BUG-BT-02`) | `CONFIRMED` |
| **Transaction Costs & `2026-12-31` Expiry (`BUG-BT-05`)** | `VersionedCostModel` models US commission (`$0.005/sh`, min `$1.00`), SEC Section 31 (`0.0000206` after `2026-04-04`), HK commission (`0.03%`, min `HK$3`), `HK$15` fixed, `0.10%` ceil stamp duty, SFC/AFRC/HKEX/HKSCC levies. **CRITICAL:** `effective_to=date(2026, 12, 31)` in `cost_model.py` and `market_rules.py` crashes all post-2026 runs; US FINRA TAF & CAT fees are missing. | `cost_model.py:86-131,160-165,208-229`; `market_rules.py:124-149` | **P0** (`BUG-BT-05`) | `CONFIRMED` |
| **Slippage & Spread** | Fixed bps (`5 + 2 = 7 bps` US; `8 + 3 = 11 bps` HK) independent of order size, spread, or bar volume. | `cost_model.py:100-101,129-130,195-199` | **P1** (`BUG-BT-02`) | `CONFIRMED` |
| **FX Rate Handling (Synthetic vs PIT)** | `PitFxRateTable` enforces strict PIT lookup (no 1:1 fallback), **but** `app.py:192-210,938` hardcodes static `_synthetic_fx_table()` (`7.800000` / `0.128205` from `2025-01-01`) for all backtests, and `app.py:917-920` splits US+HK cash 50/50 using `7.80`. | `apps/api/src/aqts_api/app.py:192-210,917-920,938`; `multi_currency_ledger.py:40-71` | **P1** (`BUG-BT-05`) | `CONFIRMED` |
| **Multi-Symbol NAV Sizing (`BUG-BT-01`)** | `EventDrivenBacktestEngine` computes `budget = avail_cash * per_sym_cap` sequentially per symbol using remaining cash after each prior fill. | `event_engine.py:300-308` | **P0** (`BUG-BT-01`) | `CONFIRMED` |
| **Volume / Partial-Fill (`BUG-BT-02`)** | Only checks `bar.volume == 0`; allows filling 100% of desired shares even if `qty > bar.volume`. | `event_engine.py:203,317-364` | **P0** (`BUG-BT-02`) | `CONFIRMED` |
| **Strategy Registry & Param Wiring (`BUG-BT-04`)** | `app.py` references 3 non-existent strategies, drops params for 5 registered strategies, and uses dummy `{"fast": [5]}` grid in `/api/optimize/params`. `MultiTimeframeTrendStrategy` uses `c[::5]`. | `app.py:274-307,1177-1185`; `autonomous_workflow.py:66-92`; `advanced_strategies.py:178` | **P1** (`BUG-BT-04`) | `CONFIRMED` |
| **HK Currency in AI Research (`BUG-BT-06`)** | `AutonomousResearchWorkflow.run_cycle` hardcodes `{Currency.USD: Decimal("100000.00")}`. `.HK` runs never trade and falsely pass gates. | `autonomous_workflow.py:242-244` | **P0** (`BUG-BT-06`) | `CONFIRMED` |
| **Dataset SHA-256 & Cross-Validator (`BUG-BT-07`)** | No `dataset_sha256` / `snapshot_id` recorded on experiments; `cross_validation.py` only covers single-USD `sma_crossover` in `CostMode.ZERO`. | `event_engine.py:75-88`; `app.py:989-1085`; `cross_validation.py:38-131` | **P1** (`BUG-BT-07`) | `CONFIRMED` |

---

## 3. Detailed Failure Findings & Confirmed Python Reproductions

### 3.1 `BUG-BT-01` — Multi-Symbol Sequential Decaying Cash Allocation (`CONFIRMED`, P0)

- **Location:** `packages/backtest_engine/src/aqts_backtest/event_engine.py:300-308`
- **Root Cause:**
  ```python
  avail_cash = ledger.cash[bar.currency]
  n_syms = max(1, len(bars_by_symbol))
  per_sym_cap = min(
      self._max_pos_weight,
      (Decimal("0.95") / Decimal(n_syms)).quantize(Decimal("0.01")),
  )
  budget = (avail_cash * per_sym_cap).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
  ```
  Inside the `for sym, sig in ordered_pending:` loop, `ledger.apply_fill()` immediately deducts cash from `ledger.cash[bar.currency]`. Consequently, symbol $k$ receives `per_sym_cap` of *remaining* cash rather than total portfolio NAV (or pre-loop cash), causing geometric decay $(1 - w)^k$. Additionally:
  1. `Decimal("0.95")` is hardcoded instead of `self._max_pos_weight` (for 100 symbols, `0.95 / 100 = 0.0095` rounds to `0.01`, totaling `1.00 > 0.95`; for 200 symbols, `0.00` rejects all orders).
  2. In multi-currency (USD + HKD) backtests, `avail_cash = ledger.cash[bar.currency]` ignores total portfolio NAV in `base_currency`.
- **Reproduced Proof (`Python 3.12`):** Running `buy_and_hold` across 5 equal US symbols (`SYM1.US`..`SYM5.US`) with `$100,000.00` initial cash yielded:
  - `SYM1.US`: `191` shares = `$18,947.20` (`18.95%`)
  - `SYM2.US`: `155` shares = `$15,376.00` (`15.38%`)
  - `SYM3.US`: `125` shares = `$12,400.00` (`12.40%`)
  - `SYM4.US`: `102` shares = `$10,118.40` (`10.12%`)
  - `SYM5.US`: `82` shares = `$8,134.40` (`8.13%`)
  - Final `cash_ratio = 0.338704` (`33.87%` stranded cash instead of `5.00%`).

### 3.2 `BUG-BT-02` — Missing Volume / ADV Participation & Partial-Fill Mechanics (`CONFIRMED`, P0)

- **Location:** `packages/backtest_engine/src/aqts_backtest/event_engine.py:130-134,203,230-431`
- **Root Cause:**
  1. Line `203` only checks `bar.volume == 0`. Any positive integer volume (`bar.volume == 1`) permits filling unlimited quantity (`qty = 10,000`), inflating backtest capacity on illiquid HK/US names.
  2. No partial-fill carry-over exists (`SimulatedOrderRecord` has no `requested_qty` vs `filled_qty`, only `FILLED`, `REJECTED_*`, `SKIPPED_*`).
  3. Line `131-134` maps `by_sym_date[sym] = {b.market_date: b for b in ordered}` and raises `VERSION_CONFLICT` if two bars share a `market_date`, making `1m`/`5m`/`15m`/`1h` backtesting impossible.
  4. Lines `230-299` & `452-470` enforce binary full-position entry/exit (`held_qty == 0` -> buy once, `held_qty > 0` -> sell 100%), preventing target-weight rebalancing.

### 3.3 `BUG-BT-03` — Price-Basis Mismatch (`close_adj` vs `close_raw`/`high_raw`/`low_raw`) (`CONFIRMED`, P1)

- **Location:** `packages/strategy_engine/src/aqts_strategy/builtins.py:21-22,294-296`; `packages/strategy_engine/src/aqts_strategy/advanced_strategies.py:297-300`; `packages/backtest_engine/src/aqts_backtest/event_engine.py:234,312,501,516`
- **Root Cause:**
  - `_closes(bars)` (`builtins.py:22`) uses `b.close_adj if b.close_adj is not None else b.close_raw`.
  - `DonchianBreakoutStrategy` (`builtins.py:294-296`) passes `bars[:-1]` to `donchian_channel()` (which reads `high_raw`, `low_raw` in `indicators.py:284-285`) and compares `cur_c = bars[-1].close_raw` — **always unadjusted**, even if `close_adj` is populated.
  - `PairsTradingResearchStrategy` (`advanced_strategies.py:297-300`) reads `bar.close_raw` directly and converts ratio to `float()`.
  - `EventDrivenBacktestEngine` (`event_engine.py:516`) passes raw prefix bars directly to `strategy.generate_signals()` without calling `CorporateActionProcessor.apply_pit_research_adjustment(prefix, actions, as_of_close)`. Thus:
    - If `close_adj` is `None` (current Longbridge ingest default), strategies run indicators across unadjusted splits, triggering spurious signals on ex-dates.
    - If `close_adj` were pre-stored on Parquet rows, `_closes()` would use future-adjusted prices (look-ahead bias).

### 3.4 `BUG-BT-04` — Broken/Unregistered Strategies, Ignored Parameters & Weekly Resampling Bug (`CONFIRMED`, P1)

- **Locations & Reproduced Proof (`Python 3.12`):**
  1. **Unregistered strategies in `app.py:281-306`:** `_instantiate_strategy` handles `"ema_crossover"`, `"bollinger_reversion"`, and `"volatility_target"`, none of which exist in `build_default_registry()` (`builtins.py:384-409`). Calling `POST /api/backtests/run` with `strategy_id="ema_crossover"` returned **`400 {"detail": "Unknown strategy_id: ema_crossover"}`**.
  2. **Dropped parameters in `app.py:274-307`:** Registered strategies `etf_rotation`, `risk_adjusted_momentum`, `volatility_targeting`, `market_regime_filter`, and `pairs_trading_zscore` fall through to `return cls()` (`app.py:307`), silently discarding user `req.params`.
  3. **Broken optimizer grid in `app.py:1177-1185`:** `POST /api/optimize/params` only defines grids for `sma_crossover`, `rsi_mean_reversion`, `donchian_breakout`; all other 10 strategies (e.g., `ma_macd`) fall into `grid = {"fast": [5]}` and return `best_params: {'fast': 5}` (`trials_executed: 1`) while running default `(10, 30)`!
  4. **Ignored parameters in `autonomous_workflow.py:66-93`:** `instantiate_safe_proposal()` drops `params` for `volatility_targeting`, `market_regime_filter`, `pairs_trading_zscore` (confirmed in Python: passing `{"period": 10}` to `volatility_targeting` returned `params={'period': 20, ...}`).
  5. **Stale weekly resampling in `advanced_strategies.py:178`:** `MultiTimeframeTrendStrategy` computes `weekly_c = c[::5]`, anchoring to bar `0` rather than the trailing bar (`c[-1]`), leaving `weekly_c[-1]` stale by up to 4 trading days.

### 3.5 `BUG-BT-05` — `2026-12-31` Cost/Calendar Expiry, Missing US Regulatory Fees & Static FX (`CONFIRMED`, P0)

- **Locations:**
  - `packages/backtest_engine/src/aqts_backtest/cost_model.py:86-131,160-165`
  - `packages/data_engine/src/aqts_data/market_rules.py:123-152`
  - `apps/api/src/aqts_api/app.py:192-210,917-920,938`
- **Reproduced Proof (`Python 3.12`):**
  - `VersionedCostModel(CostMode.BASE).calculate(Market.US, Side.BUY, Decimal("100"), 10, date(2027, 1, 4))` raised:
    `ValueError: Cost rule US-COST-2025-2026-ASSUMPTION-v1 not valid for 2027-01-04 (PENDING)`
  - `MarketCalendarService().is_trading_day(Market.US, date(2027, 1, 4))` raised:
    `ValueError: No verified rule version for US on 2027-01-04 (historical PENDING)`
  - With audit date `2026-12-04`, **all backtests, data imports, and cost calculations will crash starting `2027-01-01`**.
  - Additionally, `US_BASE_2025_2026` sets `exchange_fee_rate=0` (omitting FINRA TAF `$0.000166/share` sell fee and CAT fee), and `app.py:938` forces static `_synthetic_fx_table()` (`7.800000` / `0.128205`) rather than PIT FX quotes.

### 3.6 `BUG-BT-06` — Hardcoded USD Cash Causes Zero-Trade False Validation on `.HK` (`CONFIRMED`, P0)

- **Location:** `packages/research_os/src/aqts_research/autonomous_workflow.py:242-244`
- **Root Cause:**
  `is_r = eng_base.run({symbol: is_bars}, strat, {Currency.USD: Decimal("100000.00")})` hardcodes `Currency.USD` cash and default `base_currency=Currency.USD` regardless of symbol currency.
- **Reproduced Proof (`Python 3.12`):**
  Running `AutonomousResearchWorkflow(MockModelProvider()).run_cycle("WF-HK-TEST", "0700.HK", hk_bars, ...)` returned:
  - `verdict = "VALIDATED_FOR_LOCAL_PAPER_ONLY"`
  - `selected_strategy_id = "etf_rotation"`
  - `is_return_pct = Decimal("0.0000")`, `oos_return_pct = Decimal("0.0000")`, `stress_2x_return_pct = Decimal("0.0000")`, `oos_max_drawdown_pct = Decimal("0.0000")`
  Because `ledger.cash[Currency.HKD] == 0.00`, every `BUY` order is rejected (`REJECTED_LOT`), 0 trades occur, and the 0% return/0% drawdown vacuously passes `min_oos_return_pct >= 0.00` and `stress_2x >= -2.00`!

### 3.7 `BUG-BT-07` — Missing Dataset SHA-256 Provenance & Limited Cross-Validator (`CONFIRMED`, P1)

- **Locations:** `packages/backtest_engine/src/aqts_backtest/event_engine.py:75-88`; `apps/api/src/aqts_api/app.py:989-1085`; `packages/backtest_engine/src/aqts_backtest/cross_validation.py:38-131`
- **Root Cause:**
  1. `EventBacktestOutput` and `LocalStateStore.save_experiment` do not record `dataset_sha256`, `snapshot_id`, `cost_rule_version`, or `git_commit_sha`, breaking reproducibility audits even though `ParquetDataLake.create_snapshot()` and `DataLineage.snapshot_sha256` exist.
  2. `cross_validation.py` only tests `SmaCrossoverStrategy` in `CostMode.ZERO` on a single USD symbol (`run_sma_cross_validation`). It does not verify `CostMode.BASE`, HKD/multi-currency, corporate actions, or the other 12 strategies against an independent reference engine.

### 3.8 Additional Backtest Defects Discovered (`CONFIRMED`)

- **`BUG-BT-08` (Benchmark Currency & Date Alignment Mismatch):**
  - `event_engine.py:546-559` builds `bench_series` from raw `close_raw` without converting benchmark currency to `base_currency`.
  - `performance.py:206-212` computes `bench_ret` using `benchmark_nav_series[-1] / benchmark_nav_series[0] - 1` without checking whether `benchmark_nav_series` aligns with `daily_snapshots[0].market_date` (if the benchmark starts mid-window, `excess_return_pct` compares mismatched horizons).
  - `app.py:976-985` computes `bench_navs` using `bench_bars[0].close_raw` (ignoring `start_date` gaps vs portfolio start).
- **`BUG-BT-09` (Performance Metric Statistical Inconsistencies):**
  - `performance.py:133` uses sample variance (`N - 1`) for Sharpe volatility, while `performance.py:145` uses population denominator (`N`) for Sortino downside deviation.
  - `performance.py:124,137` uses `annualization_factor = 252` unconditionally even when US+HK union calendars produce `~260+` observation days/year.
  - `performance.py:158-185` computes `win_rate_pct`, `avg_win`, `profit_factor` solely on `closed_trades`, ignoring unrealized open positions at backtest end (e.g., `buy_and_hold` always reports `closed_trades_count=0`, `win_rate=N/A`).
