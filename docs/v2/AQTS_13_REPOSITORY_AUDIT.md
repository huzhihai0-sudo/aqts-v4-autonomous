# AQTS 13-Repository Open-Source Architecture, License & SBOM Consolidation Report

**Consolidation Date:** `2026-12-05`  
**Research Directory:** `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` *(isolated from AQTS runtime & web root)*  
**Repository Integrity:** `13 / 13` non-shallow clones pass `git fsck --connectivity-only` (exit `0`)  
**Source Documents:** [`02_OPEN_SOURCE_CATALOG.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/02_OPEN_SOURCE_CATALOG.md) | [`04_LICENSE_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/04_LICENSE_AUDIT.md) | [`05_SBOM.json`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/05_SBOM.json) | [`06_REUSABLE_COMPONENTS_MAP.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/06_REUSABLE_COMPONENTS_MAP.md) | [`18_MULTI_AGENT_RESEARCH_AND_AGENT_NATIVE_PLATFORM_AUDIT.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/18_MULTI_AGENT_RESEARCH_AND_AGENT_NATIVE_PLATFORM_AUDIT.md)

---

## 1. Master Inventory of All 13 Cloned Open-Source Repositories

| # | Repo | GitHub Upstream | Branch | Pinned HEAD SHA | Tag / Date | SPDX License Status | Integration Verdict |
|---:|---|---|---|---|---|---|---|
| 1 | `nautilus_trader` | `nautechsystems/nautilus_trader` | `develop` | `b3cfb5b7fca74937732dd393b5ae716ea74d5188` | `v2.0.0rc10` (`2026-12-04`) | `LGPL-3.0-only` | **Clean-room spec only** (`BLOCKED` for core copy; Py `>=3.13` conflict) |
| 2 | `vnpy` | `vnpy/vnpy` | `master` | `c6e231caf32b7fc97e6459817fff66458cf7e7c4` | `4.5.0` (`2026-10-06`) | `MIT` | **Clean-room `Decimal` patterns** (`frozen_qty`, `BarGenerator`); RPC `pickle` rejected |
| 3 | `Lean` | `QuantConnect/Lean` | `master` | `5871a1d2832b2e604d65060abce3ecd5d9a14c6a` | `18305` (`2026-12-04`) | `Apache-2.0` | **Clean-room `Decimal` patterns** (`RiskParity`, `CashBook`, `MarketHoursDatabase`) |
| 4 | `qlib` | `microsoft/qlib` | `main` | `54355232463878d2eebb91fe0ee5fa7fa1f5976c` | `v0.9.8` (`2026-10-08`) | `MIT` | **Clean-room `Decimal` patterns** (`Alpha158`, `DataHandlerLP` train/infer isolation) |
| 5 | `hummingbot` | `hummingbot/hummingbot` | `master` | `3351adad0a09f6a57a202219d3e52fe794672421` | `v2.18.0` (`2026-11-18`) | `Apache-2.0` | **Clean-room patterns** (`ClientOrderTracker`, `AsyncThrottler`, `TWAPExecutor`) |
| 6 | `zipline-reloaded` | `stefan-jansen/zipline-reloaded` | `main` | `bdf356fa8af4673a87fa9544d5e2040d826b78d8` | `3.2.2` (`2026-12-01`) | `Apache-2.0` | **Clean-room `Decimal` patterns** (dividend `ex_date`/`pay_date`, `AssetExists` PIT mask) |
| 7 | `alphalens` | `quantopian/alphalens` | `master` | `77084f1e4c2c0be407e032d444fb19e4be4b0f37` | `v0.4.0` (`2020-04-27`) | `Apache-2.0` | **Clean-room math port** into `factor_analysis.py` (archived repo; `filter_zscore` lookahead removed) |
| 8 | `jesse` | `jesse-ai/jesse` | `master` | `58ff14ff58ba691b0733601f26a9b0e1f4f0e7d8` | `v3.7.4` (`2026-12-03`) | `MIT` *(+9 native binaries)* | **Clean-room concept only** (MBB Monte Carlo, risk-to-qty sizing; signer binaries rejected) |
| 9 | `freqtrade` | `freqtrade/freqtrade` | `develop` | `fffb57865e6030b7f5154dbea1f35ac2d2d23b98` | `2026.11` (`2026-12-04`) | `GPL-3.0-only` | **`BLOCKED`** for code copy; clean-room lookahead check & `ProtectionManager` patterns |
| 10 | `backtrader` | `mementum/backtrader` | `master` | `b853d7c90b6721476eb5a5ea3135224e33db1f14` | `1.9.74.123` (`2023-04-19`) | `GPL-3.0-or-later` | **`BLOCKED`** for code copy (unmaintained, Py3.12 incompatible); slippage clamping spec only |
| 11 | `Qbot` | `UFund-Me/Qbot` | `main` | `f0425ae4ae8bd02b79656b8f7039f4cd6874095e` | `qbot-pro_v1.2.1` (`2026-03-11`) | `Mixed` (`MIT`+`GPL-3.0`+`Apache-2.0`+`CC-BY-NC-SA-4.0`) | **`BLOCKED` / Rejected** (`27` binaries, mixed copyleft + non-commercial assets) |
| 12 | `ai-trader` | `HKUDS/AI-Trader` | `main` | `d03ff6c056b32ced735adf7c19ed8175adb1c8df` | `None` (`388` commits, `2026-06-11`) | **`UNCONFIRMED`** *(`LICENSE` deleted in `676233a4`)* | **`BLOCKED` — ZERO code copied**; security anti-patterns & self-hosting audit only ([`REPO_REVIEW_AI_TRADER.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/REPO_REVIEW_AI_TRADER.md)) |
| 13 | `tradingagents` | `TauricResearch/TradingAgents` | `main` | `121265d18d467ac717f7af99cb0d669c15d2e73c` | `v1.0.1` (`519` commits, `2026-11-25`) | `Apache-2.0` *(+2 `SIL OFL-1.1` fonts)* | **Clean-room Python `Decimal` `PORT_PATTERN`** (`SourceEvidenceStore`, role isolation, checkpoints, settlement); TS runtime rejected ([`REPO_REVIEW_TRADINGAGENTS.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/REPO_REVIEW_TRADINGAGENTS.md)) |

---

## 2. Deep Verification Highlights for Wave S1–S3 Additions (`#12` & `#13`)

### 2.1 `#12 HKUDS/AI-Trader` (`LICENSE_STATUS = UNCONFIRMED` / `BLOCKED`)
- **License Forensics:** Although `README.md:11` renders a Chinese MIT badge, commit `676233a49ffe3d35bed9d592c1eb83e161a165a1` deleted the root `LICENSE` file on `2026-03-11`. `0` `LICENSE`, `COPYING`, or `NOTICE` files exist on `HEAD` (`d03ff6c0`). Therefore **`LICENSE_STATUS = UNCONFIRMED`** and **`0` lines/files were copied into `aqts/`**.
- **Self-Hosting & Security Reality Check:** Core `service/server/` (`FastAPI` + `sqlite3`/`psycopg` + `redis`) + `service/frontend/` (`React 18`) runs without calling `ai4trade.ai`, **but** `skills/ai4trade/SKILL.md`, `skills/copytrade/SKILL.md`, and `skills/tradesync/SKILL.md` hardcode external `ai4trade.ai` registration/endpoints, `should_fetch_server_trade_price` relies on external live internet feeds (Hyperliquid/Polymarket/AlphaVantage/`yfinance`), HK market symbols are rejected, simulated funds/positions use `float`, and `1:1` raw-quantity copy-trading exhibits `leader_id` position collisions.
- **AQTS Protection:** Added `ai4trade.ai` domain blocking rule to [`security_audit.py`](file:///root/.gemini/antigravity/scratch/aqts/scripts/security_audit.py) and `assert_safe_research_endpoint()` in [`agent_platform.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/agent_platform.py).

### 2.2 `#13 TauricResearch/TradingAgents` (`main v1.0.1`, `Apache-2.0`)
- **Architecture Reality on `main`:** Upstream rewrote the repo into **TypeScript/ESM** (`Node >=22` / `Bun 1.4.5`, Vercel AI SDK, Ink/React 19). Historical Python/LangGraph Bull/Bear debate nodes were removed after `v0.7.1`; `main` ships **`0` unit test files** (`scripts/smoke.sh` only), zero broker/OMS execution, **`9` `api.tauric.ai` endpoints lacking `known_at`/`date` PIT fields**, and `float64` calculations.
- **Clean-Room Python/`Decimal` Adoption in AQTS V2:** Adopted and upgraded upstream architectural patterns inside [`agent_platform.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/agent_platform.py) & [`orchestrator_v2.py`](file:///root/.gemini/antigravity/scratch/aqts/packages/research_os/src/aqts_research/orchestrator_v2.py):
  - `SourceEvidenceStore` with `[eN]` numbered citations + fail-closed `available_at_utc <= decision_as_of_utc` (`FutureDataLeakageError`) + `dataset_sha256` verification (`UnverifiedSourceError`).
  - Role-isolated sub-agent contexts (`build_isolated_context`) stripping peer scratchpads & `system_override`.
  - Restored full 9-stage deterministic research + Bull/Bear debate + SQLite checkpoint resume + human approval gate (`approved=true`, `bypass_risk=false` -> `IndependentRiskEngine` -> Schema V3 double-entry OMS).

---

## 3. SBOM & License Governance Summary (`aqts`)

- **Runtime Environment (`requirements-v2.0.lock`):** `46` entries (`45` active Linux packages in `aqts_venv_py312` + `1` `win32`-only marker `colorama==0.4.6`), plus `longbridge==5.6.1` (`MIT OR Apache-2.0`) isolated inside `aqts_paper_probe_venv` for read-only quote sidecar `127.0.0.1:8012`.
- **AGPL-3.0 Remediation (`RESOLVED`):** Legacy `backtesting==0.6.6` (`AGPL-3.0-or-later`) was uninstalled from `aqts_venv_py312` and removed from `pyproject.toml`, `requirements-v0.1.lock`, and `requirements-v2.0.lock`; replaced by clean-room `Decimal` verifier `packages/backtest_engine/src/aqts_backtest/independent_verifier.py`.
- **Zero Forbidden Copyleft Dependencies:** `0` AGPL/GPL packages remain in `aqts_venv_py312` or `requirements-v2.0.lock`. Permitted dependencies are `MIT`, `BSD-*`, `Apache-2.0`, `PSF-2.0`, and unmodified `MPL-2.0` (`certifi`, `pathspec`). Third-party copyright attributions are preserved in [`THIRD_PARTY_NOTICES.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/licenses/THIRD_PARTY_NOTICES.md).
- **Machine-Readable SBOM:** [`05_SBOM.json`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/05_SBOM.json) / [`SBOM.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/licenses/SBOM.json).
