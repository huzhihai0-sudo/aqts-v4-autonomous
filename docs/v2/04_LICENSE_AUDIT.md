# Open-Source & Dependency License Audit (`AQTS V2`)

**Audit Date:** `2026-12-05T03:20:00Z`  
**Audit Scope:** 13 researched open-source repositories in `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` + 46 locked Python entries in `/root/.gemini/antigravity/scratch/aqts/requirements-v2.0.lock` (45 active Linux packages in `aqts_venv_py312` + 1 `win32`-only entry; `backtesting==0.6.6` `AGPL-3.0` removed & uninstalled) + isolated `longbridge==5.6.1` sidecar probe venv.  
**Machine-Readable Companion:** [`SBOM.json`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/licenses/SBOM.json) / [`05_SBOM.json`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/05_SBOM.json)

---

## 1. Executive Compliance Rulings (`CONFIRMED`)

| Policy Category | Affected Targets | AQTS V2 Ruling | Status Tag |
| :--- | :--- | :--- | :--- |
| **Unconfirmed / Deleted License (`UNCONFIRMED`)** | `ai-trader` (`HKUDS/AI-Trader` — `LICENSE_STATUS = UNCONFIRMED`; `README.md:11` displays an MIT badge, **but commit `676233a4` on `2026-03-11` deleted `LICENSE`** and zero `LICENSE`/`COPYING`/`NOTICE` files exist on `HEAD`) | **Direct code copying, adaptation, linking, or distribution in AQTS is strictly prohibited (`BLOCKED`).** Treated as all-rights-reserved by default; clean-room behavioral/security failure-mode analysis only. | `BLOCKED` |
| **Strong Copyleft (`GPL-3.0`)** | `backtrader` (`GPL-3.0-or-later`), `freqtrade` (`GPL-3.0-only`), `Qbot` (contains `GPL-3.0-or-later` + `CC-BY-NC-SA-4.0`) | **Direct code copying, linking, or importing into AQTS core is strictly prohibited.** Clean-room behavioral/architectural study only. | `BLOCKED` |
| **Network Copyleft (`AGPL-3.0`)** | `backtesting==0.6.6` (was in V1 `pyproject.toml` & `cross_validation.py`) | **REMEDIATED IN V2 (`CONFIRMED`):** `backtesting==0.6.6` removed from `pyproject.toml`, `requirements-v0.1.lock`, `requirements-v2.0.lock`, and uninstalled from `aqts_venv_py312`; `cross_validation.py` replaced by clean-room `Decimal` engine `independent_verifier.py`. Zero AGPL dependencies remain in V2 runtime. | `CONFIRMED` (`RESOLVED`) |
| **Weak Copyleft (`LGPL-3.0`)** | `nautilus_trader` (`LGPL-3.0-only`) | **Copying source into AQTS core is prohibited.** Clean-room architectural study is safe; runtime use is restricted to an optional external LGPL-3.0 §4 dynamically/process-isolated adapter process if ever needed (not selected for V2 core). | `BLOCKED` (for core copy) / `CONFIRMED` |
| **Permissive (`Apache-2.0`)** | `Lean`, `hummingbot`, `zipline-reloaded`, `alphalens`, `tradingagents` (`TauricResearch/TradingAgents` `v1.0.1` `Apache-2.0`, plus bundled `SIL OFL-1.1` fonts in `licenses/OFL-*.txt`), `pyarrow`, `opentelemetry-api`, `tornado`, `tzdata`, `longbridge` (`MIT OR Apache-2.0`) | Permissive for commercial/internal use. Clean-room Python/`Decimal` re-implementation in AQTS requires no source redistribution; any direct code/spec adaptation requires preserving copyright notices, `LICENSE`, and `NOTICE` disclosures in `THIRD_PARTY_NOTICES.md` (and excluding `tradingagents` OFL font blobs unless OFL-1.1 notices are retained). | `CONFIRMED` |
| **Permissive (`MIT` / `BSD` / `PSF-2.0`)** | `vnpy`, `jesse`, `qlib`, `duckdb`, `fastapi`, `pandas`, `numpy`, `pydantic`, `plotly`, `bokeh`, `pytest`, `ruff`, `mypy` | Permissive. Preserve copyright/MIT notice in `THIRD_PARTY_NOTICES.md` if adapted; clean-room `Decimal` re-implementation avoids `float64`/external-dependency baggage. | `CONFIRMED` |
| **File-Level Weak Copyleft (`MPL-2.0`)** | `certifi==2026.11.20`, `pathspec==1.1.1` | Unmodified runtime/dev dependency usage is compatible with proprietary or permissive code; only modifications to MPL-covered files themselves would require disclosure. | `CONFIRMED` |

---

## 2. Researched Open-Source Repositories: Multi-Layer License, Submodule, Binary & Dataset Audit (`CONFIRMED`)

Every repository under `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` was inspected directly on disk for:
1. Root & nested `LICENSE` / `COPYING` / `NOTICE` files
2. Git submodules (`.gitmodules`)
3. Pre-compiled native/executable binaries (`.dll`, `.exe`, `.so`, `.dylib`, `.jar`, `.whl`, `.pyd`, `.node`, `.a`)
4. Embedded large dataset / pickled model artifacts (`>200 KB` `.csv`, `.parquet`, `.zip`, `.h5`, `.pkl`, `.db`, `.bin`, `.feather`, `.npy`, `.sqlite`)

| Repository | Top-Level License (SPDX) | Nested / Mixed License Findings | `.gitmodules` | `NOTICE` Files | Prebuilt Binaries | Data / Model Files (`>200 KB`) | Code Reuse Status |
| :--- | :--- | :--- | :--- | :--- | ---: | ---: | :--- |
| **`nautilus_trader`** | `LGPL-3.0-only` | 24 `crates/*/LICENSE` + `python/LICENSE` (41 symlinked `LICENSE -> ../../LICENSE` files) are `LGPL-3.0-only`; `patches/pyo3-stub-gen/LICENSE-{APACHE,MIT}` dual `Apache-2.0 OR MIT`; `crates/adapters/finfeed/test_data/published/LICENSE` is `MIT` | None | `0` | `0` | `13` (`test_data/` fixtures) | `BLOCKED` (core copy) / `ADAPTER_CANDIDATE` (`CONFIRMED`) |
| **`vnpy`** | `MIT` | Uniform `MIT` (`Copyright (c) 2015-present, Xiaoyou Chen`). External sibling apps (`vnpy_ctastrategy`, etc.) not vendored here. | None | `0` | `0` | `0` | `ADAPTER_CANDIDATE` / Clean-room `Decimal` (`CONFIRMED`) |
| **`Qbot`** | `MIT` (root) — **Contaminated** | **Severe mixed-license violation**: root `LICENSE` claims `MIT`, but tree embeds `docs/LICENSE` (`GPL-3.0`), `pyfunds/coffeelings/LICENSE` (`GPL-3.0`), `qbot/plugins/investool/LICENSE` (`Apache-2.0`), `qbot/asserts/statics/imgs/license_by-nc-sa_4.0.png` (`CC-BY-NC-SA-4.0` non-commercial!), plus `MIT` sub-packages (`easytrader`, `pytrader/frontend`, `bitcoin-arbitrage`), and `requirements.txt` depends on `backtrader` (`GPL-3.0+`). | None | `0` | **`27`** (CTP `thostmduserapi.dll`, `thosttraderapi.dll`, `base.exe`, Go `investool`) | **`1,005`** (A-share CSVs/fixtures) | **`BLOCKED`** (`CONFIRMED`) |
| **`jesse`** | `MIT` | Python codebase is `MIT` (`Copyright (c) 2020 Jesse.Trade`), **but** `requirements.txt` pins `jesse-rust==1.3.1` and repo ships 9 binary signer libraries under `jesse/modes/import_candles_mode/drivers/{Lighter,Apex}/`. | None | `0` | **`9`** (`.so`/`.dll` signer libs) | `0` | `REFERENCE_ONLY` (Python concepts only; drivers `BLOCKED` / `CONFIRMED`) |
| **`freqtrade`** | `GPL-3.0-only` | Uniform `GPL-3.0-only` across root `LICENSE`, `pyproject.toml`, and `ft_client/LICENSE`. | None | `0` | `0` | `13` (`tests/testdata/` feathers/parquets) | **`BLOCKED`** (`CONFIRMED`) |
| **`backtrader`** | `GPL-3.0-or-later` | Uniform `GPL-3.0-or-later` (`LICENSE` + `setup.py:63`). Unmaintained since `2023-04-19`. | None | `0` | `0` | `0` | **`BLOCKED`** (`CONFIRMED`) |
| **`qlib`** | `MIT` | Uniform `MIT` (`Copyright (c) Microsoft Corporation`). Note: `examples/benchmarks/LSTM/` includes 2 pickled model/data artifacts (`csi300_lstm_ts.pkl`, `model_lstm_csi300.pkl`) — do not deserialize `.pkl` files (`dill`/pickle RCE risk). | None | `0` | `0` | `2` (`.pkl` CSI300 LSTM artifacts) | `REFERENCE_ONLY` / Clean-room (`CONFIRMED`) |
| **`hummingbot`** | `Apache-2.0` | Uniform `Apache-2.0` (`Copyright 2023 Hummingbot Foundation`). | None | `0` | `0` | `0` | `REFERENCE_ONLY` / Clean-room (`CONFIRMED`) |
| **`Lean`** | `Apache-2.0` | Uniform `Apache-2.0` (`Copyright 2014 QuantConnect Corporation`). | None | `0` | `0` | `193` (`Tests/TestData/` CSVs) | `REFERENCE_ONLY` / Clean-room (`CONFIRMED`) |
| **`zipline-reloaded`** | `Apache-2.0` | Uniform `Apache-2.0` (`Copyright 2018 Quantopian, Inc.`). | None | `0` | `0` | `2` (`SPY_benchmark.csv`, `treasury_curves.csv`) | `REFERENCE_ONLY` / Clean-room (`CONFIRMED`) |
| **`alphalens`** | `Apache-2.0` | `Apache-2.0` (`Copyright 2018 Quantopian, Inc.`); `versioneer.py` is `CC0-1.0` / Public Domain. Archived since `2020-04-27`. | None | `0` | `0` | `0` | `REFERENCE_ONLY` / Clean-room (`CONFIRMED`) |
| **`ai-trader`** (`HKUDS/AI-Trader`) | **`UNCONFIRMED`** (`LICENSE_STATUS = UNCONFIRMED`) | **`LICENSE` deleted on `HEAD`**: `README.md:11` displays an MIT badge linking to `./LICENSE`, and historical commit `1c7a9621` (`2025-10-30`) added a 22-line `LICENSE`, **but commit `676233a49ffe3d35bed9d592c1eb83e161a165a1` (`2026-03-11`, `init update`) deleted `LICENSE`**. Zero `LICENSE`, `COPYING`, or `NOTICE` files exist on `HEAD` (`d03ff6c056b32ced735adf7c19ed8175adb1c8df`). | None | `0` | `0` *(1 PNG image `assets/logo.png`; 0 native code binaries)* | `0` | **`BLOCKED`** (code copy/distribution strictly prohibited; `CONFIRMED`) |
| **`tradingagents`** (`TauricResearch/TradingAgents`) | `Apache-2.0` | Root `LICENSE` (`Apache-2.0`, `package.json#L6`, Tauric Research). Bundled PDF report fonts in `src/cli/report/fonts.generated.json` (`801 KB`) carry `SIL OFL-1.1` (`licenses/OFL-EncodeSansExpanded.txt`, `licenses/OFL-JetBrainsMono.txt`). Zero `NOTICE` files exist on `HEAD` (`121265d18d467ac717f7af99cb0d669c15d2e73c`). | None | `0` | `0` | `0` *(no dataset/model files; `openapi.json` `727 KB` & `fonts.generated.json` `801 KB` only)* | `REFERENCE_ONLY` / Clean-room Python (`CONFIRMED`; `BLOCKED` as TS runtime dep) |

---

## 3. AQTS Locked Dependency Audit (`requirements-v0.1.lock` + Longbridge Sidecar) (`CONFIRMED`)

Inspection of `/root/.gemini/antigravity/scratch/aqts/requirements-v0.1.lock` (`46` lines = `45` packages installed in `/root/.gemini/antigravity/scratch/aqts_venv_py312` + `1` `sys_platform == "win32"` marker for `colorama==0.4.6`) plus `/root/.gemini/antigravity/scratch/aqts_paper_probe_venv` (`longbridge==5.6.1`):

### 3.1 Summary by SPDX License Family (`CONFIRMED`)

| SPDX License | Count | Packages | Compliance Verdict |
| :--- | ---: | :--- | :--- |
| **`AGPL-3.0-or-later`** | **0 (V2)** *(was 1 in V1)* | `backtesting==0.6.6` (**removed & uninstalled in V2 Wave 3/4**) | **`CONFIRMED` (Resolved)** — Replaced by clean-room `independent_verifier.py`; `0` AGPL packages remain in `aqts_venv_py312` or `requirements-v2.0.lock`. Added `websockets==17.4` (`BSD-3-Clause`, permissive). |
| **`MPL-2.0`** | **2** | `certifi==2026.11.20`, `pathspec==1.1.1` | `CONFIRMED` — Compatible as unmodified dependencies. |
| **`Apache-2.0`** | **3** | `opentelemetry-api==1.45.3`, `pyarrow==26.0.0`, `tornado==6.6.1`, `tzdata==2026.6` *(4 packages; note `packaging==26.4` is `Apache-2.0 OR BSD-2-Clause`)* | `CONFIRMED` — Permissive (`pyarrow` ships `NOTICE.txt`, preserved in `THIRD_PARTY_NOTICES.md`). |
| **`Apache-2.0 OR BSD-2-Clause`** | **1** | `packaging==26.4` | `CONFIRMED` — Permissive. |
| **`MIT OR Apache-2.0`** | **1** (sidecar venv) | `longbridge==5.6.1` (`aqts_paper_probe_venv`) | `CONFIRMED` — Dual-licensed permissive; safe for AQTS V2 isolated Longbridge sidecar. |
| **`MIT`** | **18** | `annotated-doc`, `annotated-types`, `anyio`, `ast-serialize`, `duckdb`, `fastapi`, `h11`, `iniconfig`, `librt`, `mypy`, `mypy-extensions`, `narwhals`, `plotly`, `pluggy`, `pydantic`, `pydantic-core`, `pytest`, `pyyaml`, `ruff`, `typing-inspection` *(20 packages)* | `CONFIRMED` — Permissive. |
| **`MIT-CMU`** | **1** | `pillow==13.0.0` | `CONFIRMED` — Permissive. |
| **`BSD-3-Clause` / `BSD-2-Clause` / Multi-Permissive** | **13** | `bokeh`, `click`, `colorama` (`win32`), `contourpy`, `httpcore`, `httpx`, `idna`, `jinja2`, `markupsafe`, `numpy` (`BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`), `pandas`, `pygments` (`BSD-2-Clause`), `python-dateutil`, `starlette`, `uvicorn`, `xyzservices` *(16 packages)* | `CONFIRMED` — Permissive. |
| **`PSF-2.0`** | **1** | `typing-extensions==4.16.0` | `CONFIRMED` — Permissive. |

*(Exact 46-entry inventory: 1 `AGPL-3.0` + 2 `MPL-2.0` + 4 `Apache-2.0` + 1 `Apache-2.0 OR BSD-2-Clause` + 20 `MIT` + 1 `MIT-CMU` + 16 `BSD-*`/permissive + 1 `PSF-2.0` = `46` entries in `requirements-v0.1.lock`, plus `longbridge==5.6.1` in `aqts_paper_probe_venv`.)*

### 3.2 Completed V2 Remediation Record (`CONFIRMED`)
1. **`backtesting==0.6.6` (`AGPL-3.0`) Removal (`RESOLVED`)**: `backtesting==0.6.6` (which previously triggered AGPL-3.0 §13 network-copyleft exposure via `cross_validation.py`) was completely removed from `pyproject.toml`, `requirements-v0.1.lock`, `requirements-v2.0.lock`, and uninstalled from `aqts_venv_py312` (`ModuleNotFoundError` verified in QA Gate #36), replaced by the first-party clean-room `Decimal` engine `packages/backtest_engine/src/aqts_backtest/independent_verifier.py` (`CONFIRMED`).
2. **Optional `[research]` `vectorbt>=0.26.0`**: Listed as commented/optional in `pyproject.toml`; not installed in `aqts_venv_py312` (`CONFIRMED`). Open-source `vectorbt` v0.26.x is `Apache-2.0` (while `vectorbtpro` is commercial); keep out of core production runtime.

---

## 4. Clean-Room & Attribution Governance Rules for AQTS Engineers (`CONFIRMED`)

1. **Zero Copy-Paste from `UNCONFIRMED` (`ai-trader`), `GPL-3.0` (`backtrader`, `freqtrade`, `Qbot`), `AGPL-3.0`, or `LGPL-3.0` (`nautilus_trader`)**: Engineers implementing upgrades inspired by `ai-trader` (HTTP `429/5xx` cooldowns, negative security test cases), `freqtrade` (lookahead bias detector, composable circuit-breakers), `backtrader` (slippage clamping), or `nautilus_trader` (reconciliation invariants, `TradingState` risk gate) **must write 100% clean-room Python 3.12 + `Decimal` implementations solely from architectural specifications**, without reading/transcribing restricted or unlicensed implementation blocks into `packages/` or `apps/`.
2. **Clean-Room `Decimal` Default for Permissive (`MIT`/`Apache-2.0`) Inspirations**: Because `vnpy`, `jesse`, `qlib`, `alphalens`, `zipline-reloaded`, `hummingbot`, `Lean`, and `tradingagents` (`v1.0.1` TypeScript) rely on IEEE-754 `float64` (or C# `.NET 10` / Node TypeScript), AQTS V2 re-implements adapted algorithms and agent patterns (`SourceEvidenceStore` `[eN]` provenance, post-decision settlement, `Alpha158`/IC factor evaluation, `ClientOrderTracker` 3-tier state machine, `AsyncThrottler`, `RiskParity`/`Black-Litterman`, ex-date vs pay-date dividends) cleanly in native Python 3.12 `Decimal` + `ZoneInfo`, preserving upstream copyright attributions in [`THIRD_PARTY_NOTICES.md`](file:///root/.gemini/antigravity/scratch/AQTS-RESEARCH/licenses/THIRD_PARTY_NOTICES.md). Do **not** bundle `tradingagents` `fonts.generated.json` (`SIL OFL-1.1`).
3. **`AQTS-RESEARCH/opensource/` Isolation**: All 13 cloned repositories remain strictly read-only outside `/root/.gemini/antigravity/scratch/aqts` and are never added to `PYTHONPATH`, `pyproject.toml`, or `/opt/1panel/www/`.
