# AQTS — Final Production Baseline (`FINAL_PRODUCTION_BASELINE.md`)

- **Acceptance Date (UTC):** `2026-12-06T04:02Z`
- **Production Domain:** `https://aqts.quoriva.eu.cc/`
- **Raw Evidence:** [phase1_baseline.json](file:///opt/aqts-research/final_production_acceptance_20261206/evidence/phase1_baseline.json)

## 1. Confirmed Live Production Version vs Git & Docs

| Item | Observed Value | Comparison / Notes | Status |
|---|---|---|---|
| **Live Production Code Dir** | `/opt/aqts/repo` (`aqts:aqts`, `0700` dir) | Compared byte-for-byte against `git archive 9d5a30357d01badbcb59217b513fd17064160eeb` (excluding `__pycache__`, `.pytest_cache`, `local_state`, `data`) -> **`diff -rq` exit code `0` (0 differences)** | `PASS` |
| **Live Deployed Tag & SHA** | `v4.1.1-phase2-hardened` @ **`9d5a30357d01badbcb59217b513fd17064160eeb`** | Actual live SHA is **`9d5a303`**, NOT earlier `3241fd6` or `6b86c62` | `PASS` |
| **Git Worktree Branch / HEAD** | `/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014` (`refactor/autonomous-ai-v4` & `phase2/hardening-tasks-1-9` @ **`4a79bd35140bbc2cf9d2aeac7a06bc53dea65498`**) | Only 1 commit ahead of live `9d5a303`: adds helper [set_aqts_operator_password.py](file:///root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/infra/production_hardening/set_aqts_operator_password.py) (un-deployed by user instruction) | `PASS` |
| **Stale Baseline Docs Found** | `/opt/aqts/repo/PROJECT_STATUS.md` still cites `6b86c62`; `master_execution/CURRENT_BASELINE.md` cites `6b86c62` / `3241fd6` | Registered as `P3` doc drift in `FINAL_BUG_REGISTER.json` | `PASS` (verified stale) |

## 2. Running Services & Systemd Units

| Service | State | PID | User:Group | WorkingDir / Entrypoint | Key Env & Sandbox | Status |
|---|---|---|---|---|---|---|
| [aqts-web.service](file:///etc/systemd/system/aqts-web.service) | `active (running)`, `enabled` | `2926350` | `aqts:aqts` | `/opt/aqts/repo` -> `/opt/aqts/venv_web/bin/python -m uvicorn aqts_api.app:create_app --factory --host 127.0.0.1 --port 8010` | `TRADING_MODE=paper`, `AQTS_RUNTIME_MODE=SHADOW_ONLINE`, `AQTS_STATE_DIR=/var/lib/aqts`, `AQTS_ISOLATED_ENVS_DIR=/opt/aqts/isolated_envs`, `AQTS_ENABLE_SAFETY_SUPERVISOR_LOOP=1`, `EnvironmentFile=-/etc/aqts/aqts-web.env`, `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes`, `PrivateTmp=yes`, `ReadOnlyPaths=/opt/aqts /etc/aqts`, `ReadWritePaths=/var/lib/aqts` | `PASS` |
| [aqts-quote-sidecar.service](file:///etc/systemd/system/aqts-quote-sidecar.service) | `active (running)`, `enabled` | `2614724` | `aqts:aqts` | `/etc/aqts` -> `/opt/aqts/venv_sidecar/bin/python /etc/aqts/quote_feed_sidecar.py` | `ProtectHome=yes`, `ProtectSystem=strict`, `ReadOnlyPaths=/opt/aqts /etc/aqts` | `PASS` |
| [aqts-paper-trade-sidecar.service](file:///etc/systemd/system/aqts-paper-trade-sidecar.service) | `inactive (dead)`, `disabled` | `0` | `aqts:aqts` | `/etc/aqts/paper_trade_sidecar.py` | Intentionally disabled (`dry_run=true`, zero paper write orders) | `PASS` |

## 3. Python Environments, State & Permissions

- **`/opt/aqts/venv_web`**: `Python 3.12.16`, `48` installed packages (incl. `cryptography==51.0.1`, `fastapi==0.165.0`, `duckdb==2.0.1`, `pyarrow==26.0.0`, `pandas==3.1.2`, `numpy==2.4.6`, `pytest==9.2.0`, `ruff==0.17.6`, `mypy==2.4.1`).
- **`/opt/aqts/venv_sidecar`**: `Python 3.12.16`, `16` installed packages (incl. `longbridge==5.6.1`).
- **`/var/lib/aqts` (`30M`)**: Owned by `aqts:aqts`, holds `agent_platform.db`, `ai_decisions_v4.db`, `aqts_state.db`, `intel_platform.db`, `local_oms.db`, `modes/broker_paper/{paper_auto.db,paper_oms.db}`, `modes/shadow_online/{shadow_oms.db,shadow_predictions.db}`, `safety_audit_v4.db`, `strategy_health_v4.db`, `strategy_lab_v4.db`, `.intel_master.key` (`0600`), `.phase2_schema_ready.json` (`0644`), and `parquet_lake/`.
- **`/etc/aqts`**: All `10` files are `0640 root:aqts` (no world-readable permission).
- **Frontend Static Assets**: `18` files under `/opt/aqts/repo/apps/web/static/` verified against tag `9d5a303` with SHA-256 recorded in [phase1_baseline.json](file:///opt/aqts-research/final_production_acceptance_20261206/evidence/phase1_baseline.json#L515-L588).

## 4. HTTPS, Domain & Reverse Proxy

- **HTTP -> HTTPS**: `http://aqts.quoriva.eu.cc/` returns `301 -> https://aqts.quoriva.eu.cc/`.
- **HTTPS Origin Certificate** ([fullchain.pem](file:///opt/1panel/www/sites/aqts.quoriva.eu.cc/ssl/fullchain.pem)): Self-signed origin cert (`subject=CN=aqts.quoriva.eu.cc`, `issuer=CN=aqts.quoriva.eu.cc`, valid `Dec 4 15:30:52 2026 GMT` – `Dec 1 15:30:52 2036 GMT`, SHA-256 `F1:4E:BA:...`).
- **Basic Auth & Internal Header**: Unauthenticated HTTPS returns `401`; [aqts.quoriva.eu.cc.conf](file:///opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf) contains `2` `proxy_set_header X-AQTS-Proxy-Secret` directives (`location /ws/` and `location /`).

## 5. Scratch Path Dependency Check

- Active systemd services (`aqts-web.service` & `aqts-quote-sidecar.service`) inject `/opt/aqts/repo`, `/opt/aqts/isolated_envs`, and `/var/lib/aqts` via `Environment=` and run under `ProtectHome=yes` with **zero runtime read/write dependency on `/root/.gemini/antigravity/scratch`**.
- **Residual fallback / legacy references observed (`25` matches, classified `P2`/`P3` hygiene issue)**:
  1. [adapter_gateway.py](file:///opt/aqts/repo/packages/research_os/src/aqts_research/adapter_gateway.py#L46) fallback default (when `AQTS_ISOLATED_ENVS_DIR` is unset) still points to `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs`.
  2. `infra/production_hardening/{migrate_to_opt_aqts.sh,rollback_to_snapshot_014.sh}` contain migration defaults from scratch.
  3. 5 unused legacy CLI scripts in `/etc/aqts/` (`audit_longbridge_quotes.py`, `fetch_longbridge_raw.py`, `fix_fetch_tz.py`, `ingest_longbridge_to_lake.py`, `shadow_readonly_probe.py`) contain old scratch defaults.
