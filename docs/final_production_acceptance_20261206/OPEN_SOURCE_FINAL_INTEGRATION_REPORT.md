# AQTS — Open-Source 13 Repos & 6 Adapters Final Integration Report (`OPEN_SOURCE_FINAL_INTEGRATION_REPORT.md`)

- **Verified At (UTC):** `2026-12-06T04:08Z`
- **Live Production Inventory Endpoint:** `GET http://127.0.0.1:8010/api/v2/adapters` (`6/6` adapters healthy, `ai_trader_quarantined=true`)
- **Raw Machine Manifests:** [OPEN_SOURCE_SOURCE_MANIFEST.json](file:///opt/aqts-research/final_production_acceptance_20261206/OPEN_SOURCE_SOURCE_MANIFEST.json), [phase2_adapters_trace.json](file:///opt/aqts-research/final_production_acceptance_20261206/evidence/phase2_adapters_trace.json)

## 1. Summary Counts (13 Upstream Repositories)

| Metric | Count | Details |
|---|---|---|
| Official Repositories Checked | **13 / 13** | All under `/opt/aqts-research/opensource/` |
| Source Exists (`SOURCE_CLONED`) | **13 / 13** | Non-shallow full git clones verified |
| `git fsck --full --no-dangling` Passed | **13 / 13** | Zero corrupt objects |
| Valid OSI/FSF License Present | **12 / 13** | `ai-trader` has **0 LICENSE files** (deleted upstream in `676233a`) |
| Isolated Runtime Installed (`ISOLATED_INSTALLED`) | **11 / 13** | `Lean` (`BLOCKED`: missing `.NET 10 SDK` + RAM), `ai-trader` (`BLOCKED`: quarantined) |
| Minimal Isolated PoC Passed (`POC_PASSED`) | **11 / 13** | Real subprocess execution verified sequentially |
| AQTS Unified Adapters Implemented (`ADAPTER_IMPLEMENTED`) | **6 / 13** | `backtrader`, `vnpy`, `nautilus_trader`, `zipline-reloaded`, `qlib`, `tradingagents` |
| Production Adapter Health Ready (`/api/v2/adapters`) | **6 / 6** | Zero core-trading write permissions (`core_trading_write_allowed=false`) |
| Core Trading Path Direct Import | **0 / 13** | All 6 isolated in subprocesses under `/opt/aqts/isolated_envs/` |

## 2. 13-Project Matrix (Observed Values)

| # | Project | Source SHA / Tag | License | Files | Isolated Env | Installed Version | PoC | Adapter Status & Role |
|---:|---|---|---|---:|---|---|---|---|
| 1 | `backtrader` | `b853d7c` (`1.9.74.123-55`) | `GPL-3.0` | 378 | `/opt/aqts/isolated_envs/backtrader` | `1.9.78.123` (PyPI wheel > tag) | `PASS` | `PASS` — Isolated referee subprocess (real `bt.Cerebro` orders executed) |
| 2 | `vnpy` | `c6e231ca` (`4.5.0`) | `MIT` | 210 | `/opt/aqts/isolated_envs/vnpy` | `4.5.0` | `PASS` | `PASS` — EventEngine subprocess (45/45 events dispatched & received) |
| 3 | `Qbot` | `f0425ae` (`qbot-pro_v1.2.1`) | `MIT` | 4,463 | `/opt/aqts-research/isolated_envs/Qbot` | Py3.9 + `backtrader 1.9.78.123` + `pyfolio-reloaded` | `PASS` | `NOT_APPLICABLE` (`RESEARCH_ONLY`: desktop/A-share bundle) |
| 4 | `jesse` | `58ff14ff` (`v3.7.4`) | `MIT` | 1,356 | `/root/.../isolated_envs/jesse` | `3.7.4` | `PASS` | `NOT_APPLICABLE` (`RESEARCH_ONLY`: crypto-native) |
| 5 | `freqtrade` | `fffb57865` (`2025.11.2-3230`) | `GPL-3.0-only` | 776 | `/root/.../isolated_envs/freqtrade` | `2026.11-dev-fffb57865` | `PASS` | `NOT_APPLICABLE` (`RESEARCH_ONLY`: crypto/CCXT GPL-3.0) |
| 6 | `nautilus_trader` | `b3cfb5b7fc` (`v1.215.0-8672`) | `LGPL-3.0` | 5,850 | `/opt/aqts/isolated_envs/nautilus_trader` | `1.231.0` (PyPI wheel > tag) | `PASS` | **PARTIAL / P2 (`PASS` bar ingestion, `FAIL` strategy parity)**: ingests bars into real `BacktestEngine`, **registers no strategy** (`trades_count=0`, `final_nav == initial_cash`) |
| 7 | `qlib` | `54355232` (`v0.9.8`) | `MIT` | 643 | `/opt/aqts/isolated_envs/qlib` | `0.9.8` (+ `lightgbm 4.7.0`) | `PASS` | `PASS` — Real Cython `rolling`/`expanding` + `LightGBM` OOS correlation (`train=23`, `oos=11`) |
| 8 | `hummingbot` | `3351adad0` (`v2.18.0`) | `Apache-2.0` | 1,909 | `/opt/aqts-research/isolated_envs/hummingbot` | Built from source | `PASS` | `NOT_APPLICABLE` (`RESEARCH_ONLY`: crypto market-maker) |
| 9 | `Lean` | `5871a1d28` (`18305-1`) | `Apache-2.0` | 6,555 | `None` | — | `BLOCKED` | `BLOCKED` (missing `.NET 10.0 SDK`, ~1.5Gi host free RAM / 0 Swap) |
| 10 | `zipline-reloaded` | `bdf356fa` (`3.2.2`) | `Apache-2.0` | 435 | `/opt/aqts/isolated_envs/zipline-reloaded` | `3.2.1` (PyPI wheel < tag) | `PASS` | `PASS` — Real `exchange_calendars` (`XNYS`), `PerShare`, `FixedBasisPointsSlippage` |
| 11 | `alphalens` | `77084f1` (`v0.4.0`) | `Apache-2.0` | 44 | `/opt/aqts-research/isolated_envs/alphalens` | Py3.9 + `scipy 1.9.3` | `PASS` | `NOT_APPLICABLE` (`RESEARCH_ONLY`: archived upstream) |
| 12 | `ai-trader` | `d03ff6c` (no tag) | **NONE (`[]`)** | 149 | `None` | — | `BLOCKED` | `BLOCKED` (`403 LICENSE_REVIEW_REQUIRED` enforced by `AdapterGatewayRegistry`) |
| 13 | `tradingagents` | `121265d` (`v1.0.1`) | `Apache-2.0` | 234 | `/opt/aqts/isolated_envs/tradingagents` | `1.0.1` (`node`) | `PASS` | `PASS` (read-only CLI check: `dist/cli/main.js --help`, `cli_help_lines=17`, `external_paid_llm_calls=0`) |

## 3. End-to-End Trace Verification (UI/HTTP -> API -> `AdapterGateway` -> Upstream Process)

Tested against an isolated `uvicorn` (`9d5a303` `/opt/aqts/repo` code, `AQTS_ISOLATED_ENVS_DIR=/opt/aqts/isolated_envs`, `127.0.0.1:18020`, `OFFLINE_REPLAY`):

1. **`backtrader` (`POST /api/v2/adapters/compare-backtest` & `/research-job`)**:
   - Invokes `/opt/aqts/isolated_envs/backtrader/bin/python` (`1.9.78.123`).
   - `buy_and_hold` (45 bars): `aqts_engine.final_nav="117519.20"` (1 fill) vs `Backtrader` `final_nav=117716.65` (1 trade, `0.84s`, `max_rss_kb=128980`), difference `-197.45` explained by AQTS `max_position_weight=0.95` cap vs Backtrader ~`0.95*cash` rounding.
   - `sma_crossover` (45 bars): `aqts_engine.final_nav="96751.40"` (5 fills) vs `Backtrader` `final_nav=96719.00` (5 trades, `0.55s`), difference `+32.40`.
   - `research-job`: `JOB-BACKTRADER-00a139f156`, `SUCCEEDED`, `final_nav=117602.81` (`986 @ 97.25`), `GET /api/v2/adapters/jobs/{id}` `200 OK`.
2. **`nautilus_trader` (`POST /api/v2/adapters/compare-backtest` & `/research-job`)**:
   - Invokes `/opt/aqts/isolated_envs/nautilus_trader/bin/python` (`1.231.0`).
   - Real `BacktestEngine` (`AQTS-NAUT-001`, `Venue=NASDAQ`, `NVDA.NASDAQ`) ingests all `45` bars cleanly (`max_rss_kb=329400`), **HOWEVER** `_NAUTILUS_WORKER` ([adapter_gateway.py](file:///opt/aqts/repo/packages/research_os/src/aqts_research/adapter_gateway.py#L576-L637)) does not register any `Strategy` (`engine.add_strategy(...)`) and hardcodes `final_nav == initial_cash` (`100000.0`, `trades_count=0`). Registered as **`BUG-001` (`P2`)** in `FINAL_BUG_REGISTER.json`.
3. **`vnpy` (`POST /api/v2/adapters/research-job`)**:
   - Invokes `/opt/aqts/isolated_envs/vnpy/bin/python` (`4.5.0`): `JOB-VNPY-ea7465fbf3`, `SUCCEEDED`, `exchange=NASDAQ`, `events_dispatched=45`, `events_received=45`, `all_received=true`.
4. **`zipline-reloaded` (`POST /api/v2/adapters/research-job`)**:
   - Invokes `/opt/aqts/isolated_envs/zipline-reloaded/bin/python` (`3.2.1`): `JOB-ZIPLINE-RELOADED-1e890c16d7`, `SUCCEEDED`, `calendar=XNYS`, `calendar_sessions_count=43`, `input_bars_count=45`, `non_session_bars=2`, `PerShare(0.005, min=1.0)`, `FixedBasisPointsSlippage(5.0 bps)`.
5. **`qlib` (`POST /api/v2/adapters/research-job`)**:
   - Invokes `/opt/aqts/isolated_envs/qlib/bin/python` (`0.9.8`): `JOB-QLIB-6a06063587`, `SUCCEEDED`, `train_samples=23`, `oos_samples=11`, `rolling_mean_last=111.45`, `expanding_mean_last=106.711364`.
6. **`tradingagents` (`POST /api/v2/adapters/research-job`)**:
   - Invokes `/opt/aqts/isolated_envs/tradingagents/dist/cli/main.js --help` (`1.0.1` via `/opt/aqts/isolated_envs/tradingagents/node`): `JOB-TA-5386f9feae`, `SUCCEEDED`, `cli_help_lines=17`, `supports_json_stream=true`, `external_paid_llm_calls=0`.
7. **Quarantine Gate (`POST /api/v2/adapters/research-job` with `project_id="ai-trader"`)**:
   - Returns **`HTTP 403 Forbidden`** (`LICENSE_REVIEW_REQUIRED`), `PASS`.

*(Note: Live `/api/v2/adapters` also reports `code_commit_sha: "UNKNOWN"` on jobs executed out of `/opt/aqts/repo` because `--exclude='.git'` omits `.git` from `/opt/aqts/repo` while `AQTS_CODE_COMMIT` env var is unused by `_resolve_repo_commit_sha()` — logged as `P3`.)*
