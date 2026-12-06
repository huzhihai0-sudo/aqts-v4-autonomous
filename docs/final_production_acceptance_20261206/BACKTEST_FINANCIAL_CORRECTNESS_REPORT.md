# AQTS — Backtest Financial Correctness Report (`BACKTEST_FINANCIAL_CORRECTNESS_REPORT.md`)

- **Verified At (UTC):** `2026-12-06T04:16Z`
- **Production Code Baseline:** `/opt/aqts/repo` (`9d5a30357d01badbcb59217b513fd17064160eeb`, `v4.1.1-phase2-hardened`)
- **Raw Machine Evidence:** [phase4_backtest_correctness.json](file:///opt/aqts-research/final_production_acceptance_20261206/evidence/phase4_backtest_correctness.json)

## 1. Historical Quantitative Defects Re-Verification Matrix

| Defect / Risk Area | Current Mechanism in Live Code (`/opt/aqts/repo`) | Observed Verification Evidence | Verdict |
|---|---|---|---|
| **Open Volume Uses Same-Day Future Volume** | [event_engine.py](file:///opt/aqts/repo/packages/backtest_engine/src/aqts_backtest/event_engine.py#L413) (`_resolve_pit_opening_volume_cap`) uses **prior trading day's** volume × `max_volume_participation` (`0.10`), explicitly disclosed as an opening liquidity proxy rather than real opening auction volume | Confirmed in source & `BT-ACC-XMKT-01` run (`volume_participation=0.10`); zero same-day future close volume lookahead | `PASS` |
| **HK Morning Uses Later Same-Day US Sell Proceeds** | [event_engine.py](file:///opt/aqts/repo/packages/backtest_engine/src/aqts_backtest/event_engine.py#L332-L337) builds `timeline` per `(cur_date, sorted(open_times_by_date[cur_date]))`, processing HK `01:30Z` batches strictly before US `14:30Z` batches | Confirmed on real `NVDA.US` (482 bars) + `700.HK` (365 bars) cross-market run (`BT-ACC-XMKT-01`) | `PASS` |
| **PIT FX Availability Time Leak** | [multi_currency_ledger.py](file:///opt/aqts/repo/packages/portfolio/src/aqts_portfolio/multi_currency_ledger.py#L80-L117) filters `q.available_at_utc <= as_of_utc`; `usdhkd_pit.json` encodes conservative `15:15:00+00:00` ECB release basis | Query at `2024-12-20T15:14Z` (1 min prior to first ECB record) raises `MissingFxRateError` (`PASS`) | `PASS` |
| **PIT FX Staleness Protection Missing** | `PitFxRateTable(..., max_staleness=timedelta(hours=168), reject_unverified=True)` enforces strict 7-day ceiling and rejects `PIT_UNVERIFIED` quotes | Query at `2026-12-12T16:00Z` (>7d after `2026-12-04T15:15Z`) raises `StaleFxRateError` (`PASS`); valid query returns `ECB_EUROFXREF_HIST` `0.127652` | `PASS` |
| **Unknown HK Board Lot Defaults to 100 (`BUG-003`)** | [hk_board_lots.py](file:///opt/aqts/repo/packages/data_engine/src/aqts_data/hk_board_lots.py#L110-L116) (`resolve_hk_board_lot`) returns `lot_size=100, source="FALLBACK_DEFAULT_100"`, and [event_engine.py](file:///opt/aqts/repo/packages/backtest_engine/src/aqts_backtest/event_engine.py#L405) defaults `self._lot_sizes.get(sym, 100 if HK else 1)` | Live test `resolve_hk_board_lot("UNKNOWN999.HK")` returned `lot_size=100, source="FALLBACK_DEFAULT_100"` instead of rejecting unknown HK symbols | **`FAIL` (`BUG-003`, P2)** |

## 2. Deterministic POC & Independent Clean-Room Cross-Validation

| Verification Suite | Scope & Inputs | Observed Result | Ledger Error | Status |
|---|---|---|---|---|
| `scripts/verify_poc_fixture.py` (`BT-POC-001`) | Deterministic 6-bar fixture, `T_CLOSE_TO_NEXT_OPEN`, `initial_cash=10000.00` | `final_nav=9721.70`, `trade_count=2` | **`0.00`** | `PASS` |
| `run_sma_cross_validation` (`SMA 5/12`) | 45 deterministic bars, `CostMode.ZERO`, `initial_cash=100000.00` | AQTS `96751.40` == Independent `96751.40` (`trades=5`, `nav_diff_pct=0.0000%`, `independent_ledger_passed=True`) | **`0.00`** | `PASS` |
| `run_multi_scenario_cross_validation` | `US_BASE_SMA`, `US_BASE_RSI`, `US_BASE_DONCHIAN`, `HK_HKD_BASE_SMA` (`CostMode.BASE`) | **4 / 4 scenarios `passed=True`** (`orders=6, 13, 9, 6`) | **`0.00`** | `PASS` |
| Real Parquet Cross-Market Run (`BT-ACC-XMKT-01`) | Live `NVDA.US` (`482` bars) + `700.HK` (`365` bars) `2025-01-02..2026-12-03`, `CostMode.BASE`, `max_vol_participation=0.10`, `50,000 USD + 390,000 HKD`, 499 ECB PIT FX | `initial_capital=100215.62 USD` -> `final_nav=98652.67 USD` (`-1.5596%`), `NVDA.US` filled `340 @ 139.5196` (fee `1.70 USD`), `700.HK` filled `1000 @ 372.1840` (fee `538.74 HKD`), `total_trading_cost=156.70 USD` | **`0.00`** | `PASS` |
| 2-for-1 Corporate Action Split (`BT-CA-01`) | `100 -> 100 -> 50` post-2-for-1 split on ex-date | `final_nav=10000.00`, `price_basis=PIT_CA_ADJUSTED_RESEARCH_RAW_FILL` (no phantom -50% drop) | `0.00` | `PASS` |

## 3. Metrics Formula & Annualization Audit (`BT-ACC-XMKT-01`)

AQTS [performance.py](file:///opt/aqts/repo/packages/backtest_engine/src/aqts_backtest/performance.py) uses sample std (`N - 1`) for both Sharpe and Sortino (unified in `BUG-BT-09`) and `annualization_factor=260` (`UNION_US_HK_260`) for cross-market US+HK portfolios (`252` for single-market US/HK). Independent Python recalculation over `out_xmkt.daily_snapshots`:

| Metric | AQTS Computed | Independent Python Formula | Diff | Formula Notes | Status |
|---|---:|---:|---:|---|---|
| `sharpe_ratio` | `0.1221` | `0.1221` | `0.0000` | `(mean(r) / std_s(r)) * sqrt(260)` (`rf=0`) | `PASS` |
| `sortino_ratio` | `0.1836` | `0.1836` | `0.0000` | `(mean(r) / sqrt(sum(min(0,r)^2)/(N-1))) * sqrt(260)` | `PASS` |
| `max_drawdown_pct` | `-41.8517` | `-41.8517` | `0.0000` | Peak-to-trough percentage across daily base-currency NAVs | `PASS` |
| `calmar_ratio` | `-0.0198` | `-0.0198` | `0.0000` | `CAGR_260 / abs(max_dd)` | `PASS` |

## 4. Independent Engine Cross-Check (Backtrader & NautilusTrader)

| Engine | Strategy | Bars / Initial Cash | Final NAV | Trades | Diff vs AQTS & Explanation | Status |
|---|---|---|---:|---:|---|---|
| **AQTS Native** vs **Backtrader (`1.9.78.123`)** | `buy_and_hold` | 45 syn bars / `100,000` | AQTS `117,519.20` vs BT `117,716.65` | `1` vs `1` | `nav_diff = -197.45`: identical signal & T+1 open fill (`97.25`), diff purely from share-sizing rounding (`985` shares AQTS under `0.95` cap vs `986` Backtrader) | `PASS` |
| **AQTS Native** vs **Backtrader (`1.9.78.123`)** | `sma_crossover` | 45 syn bars / `100,000` | AQTS `96,751.40` vs BT `96,719.00` | `5` vs `5` | `nav_diff = +32.40`: identical 5 signals/fills, slight cash/lot sizing rounding diff (`0.032%`) | `PASS` |
| **NautilusSubprocessAdapter (`BUG-001`)** | `buy_and_hold` | 45 syn bars / `100,000` | AQTS `117,519.20` vs NautAdapter `100,000.00` | `1` vs **`0`** | `_NAUTILUS_WORKER` in `adapter_gateway.py` ingests bars but registers no `Strategy` (`trades_count=0`) | **`FAIL` (`BUG-001`, P2)** |
| **Standalone NautilusTrader (`1.231.0`)** | Custom `BuyOnce` `Strategy` (`qty=976`) | Identical 45 syn bars | Cash `6108.80` + Pos -> `est_final_nav=118,544.00` | `1` (`orders=1`, `positions=1`) | Confirms Nautilus `BacktestEngine` matches expected execution when an actual `Strategy` is registered | `PASS` (referee script) |
