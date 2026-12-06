# 01 Server Environment Audit

**Status Summary:** `CONFIRMED`
**Audit Date:** `2026-12-04T17:13+01:00`
**Audited Host:** `vmi3751817` (`x86_64`)

## 1. Host Hardware & OS Inventory (`CONFIRMED`)

| Dimension | Verified Value |
| :--- | :--- |
| Operating System | `Ubuntu 26.04.1 LTS (Resolute Raccoon)`, Kernel `7.0.0-44-generic` |
| CPU | `AMD EPYC Processor (with IBPB)`, `4 vCPU` (`x86_64`) |
| Memory | `7.7 GiB` total, `~2.0 GiB` available, **`0 B` swap** |
| Disk (`/`) | `/dev/sda1`: `96 GiB` total, `56 GiB` used, `41 GiB` available (`59%` used) |
| Host Python | `Python 3.14.4` |
| Isolated AQTS App Venv | `/root/.gemini/antigravity/scratch/aqts_venv_py312` (`Python 3.12.16`, 45 locked deps) |
| Isolated Longbridge Probe Venv | `/root/.gemini/antigravity/scratch/aqts_paper_probe_venv` (`Python 3.12.16`, `longbridge==5.6.1`) |
| Node.js | `v26.13.1` |
| Docker & Compose | `Docker 29.10.0`, `Docker Compose v5.8.0` |
| Git | `2.53.0` |

## 2. Running Services & Reverse Proxy (`CONFIRMED`)

| Component | Binding / Location | Role & State |
| :--- | :--- | :--- |
| `aqts-web.service` (systemd) | `127.0.0.1:8010` | `active (running)`, `enabled`, PID `2252679`, uvicorn factory `aqts_api.app:create_app` |
| Reverse Proxy (`1Panel-openresty-LsrP`) | `:80`, `:443` (`http2`) | Proxies `https://aqts.quoriva.eu.cc/` -> `http://127.0.0.1:8010` with HTTP Basic Auth (`auth_basic`) and TLS 1.2/1.3 |
| Proxy Config | `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` | **Deficiency noted (`BUG-MD-03`)**: missing WebSocket `Upgrade` / `Connection` proxy headers |
| Local Ollama (`1Panel-ollama-vhzl`) | `127.0.0.1:11434` | Running container (outside AQTS critical execution path) |

## 3. Project Code, Git Baseline & Storage (`CONFIRMED`)

- **Project Root**: `/root/.gemini/antigravity/scratch/aqts`
- **Production Running Commit**: `1369145e3b682408c23cac62f908a257a31c1e5f` (`agy/g1-g6-autonomy-011`, two commits ahead of tag `snapshot-011` at `70ee19c`)
- **V2 Development Branch**: `v2/core-rebuild-012` (branched cleanly from `1369145`, working tree clean prior to Wave 0 docs)
- **Runtime State (`AQTS_STATE_DIR`)**: `/root/.gemini/antigravity/scratch/aqts_runtime_state`
  - `aqts_state.db` (SQLite WAL): `watchlist=151`, `experiments=6`, `portfolio_runs=1`, `ai_research_runs=0`, `scheduler_jobs=0`
  - `local_oms.db` (SQLite WAL, schema v2): `account_state=1`, `positions=0`, `order_intents=0`, `event_log=1`
  - `parquet_lake/`: DuckDB-queryable Parquet bars (`AAPL.US`, `MSFT.US`, `NVDA.US`, `700.HK` present; `9988.HK` currently absent)
  - `longbridge_paper_snapshot.json` & `longbridge_export/*.csv`: persisted read-only snapshot of Longbridge HK paper account (`14` holdings, `153` watchlist symbols)
- **Research Isolation (`AQTS-RESEARCH`)**: `/root/.gemini/antigravity/scratch/AQTS-RESEARCH` — verified outside `/opt/1panel/www/sites/aqts.quoriva.eu.cc` (never exposed over HTTP).
- **Secrets Directory Permissions (`CONFIRMED`, values never read/printed)**:
  - `/root/.gemini/antigravity/scratch/aqts_paper_secrets`: `drwx------` (`0700`, `root:root`)
  - All files inside (`longbridge_paper.env`, `web_basic_auth.txt`, probe/ingest scripts): `-rw-------` (`0600`, `root:root`)

## 4. Answers to PART 1 Integrity Questions (`CONFIRMED`)

1. **Running Code Version**: `1369145` on `127.0.0.1:8010` (`uvicorn aqts_api.app:create_app --factory`).
2. **Baseline Consistency**: Matches local `agy/g1-g6-autonomy-011` HEAD (`1369145`, ahead of `snapshot-011`).
3. **Uncommitted Changes**: None (`clean` before Wave 0 docs).
4. **Unfinished Migrations**: `aqts_state.db` at v1, `local_oms.db` at v2; both match current codebase (`0` pending migrations in V1; V3 OMS ledger migration planned in V2).
5. **Account Persistence**: Persisted in SQLite WAL under `aqts_runtime_state` (NOT lost on restart), **but (`SUSPECTED` -> `CONFIRMED` in Bug Register)** `local_oms.db` only holds synthetic initial cash (`$100k USD / HK$500k`), `avg_cost` MTM valuation, and no double-entry journal, while `longbridge_paper_snapshot.json` is an external read-only JSON file rather than an active Broker Paper sync engine.
6. **Frontend/Backend Data Source Mismatch (`CONFIRMED`)**:
   - Real Longbridge holdings come from `GET /api/paper-snapshot` (`longbridge_paper_snapshot.json`), while `GET /api/sim/account` & `GET /api/sim/valuation` read an unrelated `local_oms.db` with synthetic cash and `avg_cost` valuation.
   - `GET /api/market-data/bars` and `POST /api/backtests/run` silently fall back to synthetic `sin()` bars (`_generate_bars`) when a requested symbol (such as `9988.HK`) has no Parquet files in `parquet_lake`.
   - Web terminal lacks live WebSocket quote streaming (`/ws/quotes` does not exist).

## 5. Pre-V2 Backup & Restore Verification (`CONFIRMED`)

- **Backup Directory**: `/root/.gemini/antigravity/scratch/aqts_backups/pre_v2_20261204`
- **Artifacts Verified by `SHA256SUMS.txt`**:
  - `pre_v2_repo.bundle`: `b38af9cf4e6bedca8a668ca275ee38c8e18970e664e83dff5b76bd6a512f0294` (`git bundle verify` passed + full clone test to `/tmp/aqts_backup_verify_20261204` succeeded)
  - `aqts_state.db`: `237ec0be0ae5ebca5ad13bcb62f7ac4ac0f1cf810ec5b9dbaf47b959d2902ab8` (`PRAGMA integrity_check: ok`, online WAL-safe `sqlite3.Connection.backup`)
  - `local_oms.db`: `a1b667c3b91707e288dc2fa22a49b6ecd5bba78b776d3e29a58877f2b7e5db46` (`PRAGMA integrity_check: ok`, online WAL-safe `sqlite3.Connection.backup`)
  - `parquet_lake.tar.gz`: `71c411a9f663edb5c79cf15eda1089763828ea9bebaadfea4ea2b93c151b379d`
  - `longbridge_paper_snapshot.json`, `longbridge_export/*.csv`, `aqts-web.service`, `aqts.quoriva.eu.cc.conf`: all checksummed and verified (`sha256sum -c` 9/9 `OK`).
