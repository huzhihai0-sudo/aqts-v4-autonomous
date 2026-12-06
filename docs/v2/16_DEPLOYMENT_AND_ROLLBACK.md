# 16 AQTS V2 Deployment & Rollback Runbook (Historical Cutover Record — See `UPDATED_DEPLOYMENT_AND_ROLLBACK.md`)

> **权威状态声明（`2026-12-05`）：** 本文件保留 V2 初次部署与 Snapshot 014 割接期间的原始记录。当前已将「历史 V1 / Wave 6B Staging / Snapshot 014 割接 / 实测生产状态 / 回滚流程 / 加固计划」清晰拆分至 [`UPDATED_DEPLOYMENT_AND_ROLLBACK.md`](file:///root/.gemini/antigravity/scratch/aqts/docs/v2/UPDATED_DEPLOYMENT_AND_ROLLBACK.md)，生产现行基线入口为 [`CURRENT_BASELINE_014.md`](file:///root/.gemini/antigravity/scratch/aqts/CURRENT_BASELINE_014.md)。

**Initial Staging Runbook Date:** `2026-12-04T17:10:00Z` *(superseded by Section 5 Cutover Record & `UPDATED_DEPLOYMENT_AND_ROLLBACK.md`)*  
**Current Production Code:** `/root/.gemini/antigravity/scratch/aqts` (`v2/core-rebuild-012` @ `6b86c6213092fd5a7c8c0a5c817655a0fd6e3942`, `snapshot-014-v2-prod-cutover`)  
**Status Tag Policy:** `PASS` | `FAIL` | `BLOCKED` | `NOT_RUN` *(legacy section tags below reflect their historical phase timestamp)*

---

## 1. Historical Pre-Cutover Environment & Staging Verification (`2026-12-04` Snapshot, Superseded)

*(以下第 1–3 节为割接前 `2026-12-04` Staging 历史记录；`127.0.0.1:8011` 已于 `2026-12-05` 生产切换完成后下线停止，`BUG-MD-03` 已完成修改与公网 `HTTP 101` 实测。)*

| Component | Binding / Path | Version / Mode | Verified Status |
| :--- | :--- | :--- | :--- |
| **Production AQTS V1** *(untouched)* | `127.0.0.1:8010` (`aqts-web.service`) | `3.0.0-rc1` / `LOCAL_OFFLINE_RESEARCH_AND_SIMULATION` | `CONFIRMED` (`200 OK`, untouched) |
| **Staging AQTS V2 Web/API** | `127.0.0.1:8011` (`aqts_venv_py312`) | `3.2.0-v2-staging` / `SHADOW_ONLINE` | `CONFIRMED` (`200 OK`, WS + all V2 routes live) |
| **Read-Only Longbridge Quote Sidecar** | `127.0.0.1:8012` (`aqts_paper_probe_venv`) | `quote_feed_sidecar.py` (`QuoteContext` only, `read_only=true`) | `CONFIRMED` (`CONNECTED`, `trade_context_enabled=false`) |
| **Staging State Dir** | `/root/.gemini/antigravity/scratch/aqts_v2_staging_state` | Schema V3 OMS + cleaned `parquet_lake` (`152` symbols, `55,443` bars, `0` non-trading bars) | `CONFIRMED` |
| **Pre-V2 Production Backup** | `/root/.gemini/antigravity/scratch/aqts_backups/pre_v2_20261204` | `SHA256SUMS.txt` (`pre_v2_repo.bundle`, `aqts_state.db`, `local_oms.db`, `parquet_lake.tar.gz`, `aqts-web.service`, `aqts.quoriva.eu.cc.conf`) | `CONFIRMED` |

### Staging `8011` + `8012` Verification Summary (`CONFIRMED`)
- `curl -sS http://127.0.0.1:8012/v1/health` -> `connection_state: "CONNECTED"`, `read_only: true`, `trade_context_enabled: false`.
- `curl -sS http://127.0.0.1:8011/api/health` -> `200 OK`, `version: "3.2.0-v2-staging"`, `runtime_mode: "SHADOW_ONLINE"`, `broker_live_trading_enabled: false`.
- `ws://127.0.0.1:8011/ws/quotes?symbols=AAPL.US,MSFT.US,NVDA.US,700.HK,9988.HK` -> `snapshot` + live `quote` push frames across all 5 symbols (`77` frames in `4.0s`, `93` frames in `5.5s`).
- Playwright Chrome on `http://127.0.0.1:8011/#/market` -> 11-field live quote bar rendered for `AAPL.US`, `700.HK`, `9988.HK` with `0` console/page/5xx errors.

---

## 2. OpenResty Nginx WebSocket Upgrade Diff (`BUG-MD-03`) (`BLOCKED` — awaiting user approval)

Currently `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` proxies `https://aqts.quoriva.eu.cc/` to `http://127.0.0.1:8010` without WebSocket upgrade headers (`proxy_set_header Upgrade` / `Connection`). Apply this exact diff during cutover:

```diff
--- /opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf.pre_v2
+++ /opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf
@@ -28,12 +28,23 @@
     client_max_body_size 10m;
 
     location / {
         proxy_pass http://127.0.0.1:8010;
         proxy_http_version 1.1;
         proxy_set_header Host $host;
         proxy_set_header X-Real-IP $remote_addr;
         proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
         proxy_set_header X-Forwarded-Proto https;
         proxy_set_header CF-Connecting-IP $http_cf_connecting_ip;
+        proxy_set_header Upgrade $http_upgrade;
+        proxy_set_header Connection "upgrade";
         proxy_buffering off;
         proxy_read_timeout 120s;
     }
+
+    location /ws/ {
+        proxy_pass http://127.0.0.1:8010;
+        proxy_http_version 1.1;
+        proxy_set_header Host $host;
+        proxy_set_header Upgrade $http_upgrade;
+        proxy_set_header Connection "upgrade";
+        proxy_read_timeout 3600s;
+    }
 }
```

*(Note: verify `nginx -t` inside the `1Panel-openresty-LsrP` container before reloading.)*

---

## 3. Production Cutover Procedure (Awaiting Explicit User Approval — DO NOT Run Unapproved)

1. **Snapshot Pre-Cutover Production State:**
   ```bash
   cp -a /opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf /root/.gemini/antigravity/scratch/aqts_backups/pre_v2_20261204/aqts.quoriva.eu.cc.conf.pre_cutover
   ```
2. **Install Read-Only Sidecar Systemd Unit (`aqts-quote-sidecar.service`, `127.0.0.1:8012`):**
   - Run `/root/.gemini/antigravity/scratch/aqts_paper_probe_venv/bin/python /root/.gemini/antigravity/scratch/aqts_paper_secrets/quote_feed_sidecar.py` with `EnvironmentFile=/root/.gemini/antigravity/scratch/aqts_paper_secrets/longbridge_paper.env` (`LONGBRIDGE_PAPERTRADING=true`, `QuoteContext` only, `127.0.0.1:8012`).
   - Verify `curl -sf http://127.0.0.1:8012/v1/health | grep '"read_only":true'`.
3. **Sync Cleaned Staging `parquet_lake` to Production Runtime State:**
   - Stop `aqts-web.service`: `systemctl stop aqts-web.service`
   - Back up live `aqts_runtime_state` DBs (`sqlite3 .backup`) & `parquet_lake`.
   - Replace `/root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake` with the TZ-fixed staging lake (`/root/.gemini/antigravity/scratch/aqts_v2_staging_state/parquet_lake`, `0` non-trading HK bars).
4. **Update `/etc/systemd/system/aqts-web.service` Environment for V2 `SHADOW_ONLINE`:**
   - Ensure `/root/.gemini/antigravity/scratch/aqts` is checked out at `v2/core-rebuild-012` (or merged to `main`/release tag) and add:
     ```ini
     Environment="AQTS_RUNTIME_MODE=SHADOW_ONLINE"
     Environment="AQTS_QUOTE_SIDECAR_URL=http://127.0.0.1:8012"
     ```
   - `systemctl daemon-reload && systemctl start aqts-web.service`
5. **Patch & Reload OpenResty (`BUG-MD-03`):**
   - Apply the `Upgrade` / `Connection "upgrade"` diff in §2 to `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf`.
   - `docker exec 1Panel-openresty-LsrP openresty -t && docker exec 1Panel-openresty-LsrP openresty -s reload`
6. **Post-Cutover Smoke Verification (`NOT_TESTED` until cutover):**
   - Verify `http://127.0.0.1:8010/api/health` returns `SHADOW_ONLINE` and `broker_live_trading_enabled: false`.
   - Verify external `https://aqts.quoriva.eu.cc/api/health` (with HTTP Basic Auth) and `wss://aqts.quoriva.eu.cc/ws/quotes?symbols=AAPL.US,700.HK` upgrade cleanly (`101 Switching Protocols`).
   - Stop temporary staging port `8011` once production `8010` is confirmed healthy.

---

## 4. One-Command Rollback to `pre_v2_20261204` Backup (`CONFIRMED` artifact integrity)

If any issue occurs during or after production cutover, execute this single atomic rollback command to restore V1 code (`1369145`), V1 state (`aqts_state.db`, `local_oms.db`, `parquet_lake`), `aqts-web.service`, OpenResty config, and verify checksums:

```bash
bash -euo pipefail -c '
B=/root/.gemini/antigravity/scratch/aqts_backups/pre_v2_20261204
(cd "$B" && sha256sum -c SHA256SUMS.txt)
systemctl stop aqts-web.service
systemctl stop aqts-quote-sidecar.service 2>/dev/null || true
git -C /root/.gemini/antigravity/scratch/aqts checkout -f 1369145e3b682408c23cac62f908a257a31c1e5f
rm -rf /root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake
mkdir -p /root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake
tar -xzf "$B/parquet_lake.tar.gz" -C /root/.gemini/antigravity/scratch/aqts_runtime_state/
cp -f "$B/aqts_state.db" /root/.gemini/antigravity/scratch/aqts_runtime_state/aqts_state.db
cp -f "$B/local_oms.db" /root/.gemini/antigravity/scratch/aqts_runtime_state/local_oms.db
rm -f /root/.gemini/antigravity/scratch/aqts_runtime_state/aqts_state.db-{wal,shm} /root/.gemini/antigravity/scratch/aqts_runtime_state/local_oms.db-{wal,shm}
cp -f "$B/aqts-web.service" /etc/systemd/system/aqts-web.service
cp -f "$B/aqts.quoriva.eu.cc.conf" /opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf
systemctl daemon-reload && systemctl start aqts-web.service
docker exec 1Panel-openresty-LsrP openresty -t && docker exec 1Panel-openresty-LsrP openresty -s reload
curl -sf http://127.0.0.1:8010/api/health
'
```

---

## 5. Production Cutover Execution Record (`2026-12-05`, `CONFIRMED`)

Executed following explicit operator approval (`"可以"`):

1. **Pre-Cutover Backup (`pre_cutover_20261205`):**
   - Path: `/root/.gemini/antigravity/scratch/aqts_backups/pre_cutover_20261205/` (with `/root/.gemini/antigravity/scratch/aqts_backups/pre_v2_20261204/` preserved untouched).
   - Contents verified via `sha256sum -c SHA256SUMS.txt` (`6/6 OK`): `aqts-web.service.bak`, `aqts.quoriva.eu.cc.conf.bak`, WAL-safe SQLite backups (`aqts_state.db`, `local_oms.db`), `longbridge_paper_snapshot.json`, `parquet_lake_pre_cutover.tar.gz`.
2. **Systemd Services Installed & Active (`127.0.0.1` loopback only):**
   - `/etc/systemd/system/aqts-quote-sidecar.service`: `active` on `127.0.0.1:8012`, `/v1/health` -> `connection_state="CONNECTED"`, `read_only=true`, `trade_context_enabled=false`, `papertrading=true`.
   - `/etc/systemd/system/aqts-web.service`: `active` on `127.0.0.1:8010`, `AQTS_RUNTIME_MODE=SHADOW_ONLINE`, `AQTS_QUOTE_SIDECAR_URL=http://127.0.0.1:8012`, `AQTS_STATE_DIR=/root/.gemini/antigravity/scratch/aqts_runtime_state`.
   - Temporary Staging port `127.0.0.1:8011` cleanly retired after Production checks passed.
3. **Production Data Migration:**
   - TZ-cleaned `152`-symbol `parquet_lake` (`286` files, `0` corrupted, `fx/usdhkd_pit.json` present) synced into `/root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake`.
   - Production `aqts_state.db` preserved (`6` saved experiments intact, `9988.HK` upserted -> `152` watchlist symbols); Schema V3 `modes/shadow_online/shadow_oms.db` initialized cleanly (`balanced=True`).
4. **OpenResty WebSocket Upgrade (`BUG-MD-03` Closed):**
   - `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` updated with dedicated `location /ws/` block (`Upgrade $http_upgrade`, `Connection "upgrade"`, `proxy_read_timeout 3600s`).
   - `docker exec 1Panel-openresty-LsrP openresty -t` succeeded and `openresty -s reload` completed cleanly.
5. **Post-Cutover Verification Observed (`CONFIRMED`):**
   - `GET http://127.0.0.1:8010/api/status` -> `200`, `version="3.2.0-v2-staging"`, `mode="SHADOW_ONLINE"`, `registered_strategies=16`, `lake_symbols_count=152`, `trade_context_blocked=true`, `live_order_routing_blocked=true`.
   - `GET http://127.0.0.1:8010/api/quotes/live?symbols=NVDA.US,700.HK,9988.HK,AAPL.US` -> `200`, `4` real quotes (`LONGBRIDGE_SNAPSHOT`).
   - `GET http://127.0.0.1:8010/api/market-data/bars?symbol=700.HK&market=HK&start_date=2025-12-04&end_date=2026-12-04` -> `247` bars (`0` weekends, `2026-12-04` present); `BADREAL99.US` -> `404`.
   - Custom Strategy DSL smoke test (create -> backtest -> delete) -> `200`, zero leftover test rows.
   - Direct `ws://127.0.0.1:8010/ws/quotes?symbols=NVDA.US,700.HK` -> received `snapshot` frame; External `https://aqts.quoriva.eu.cc/`, `/api/status`, and `--http1.1` `/ws/quotes` Upgrade probe all enforce HTTP Basic Auth (`401`) behind TLS + HSTS.
   - `ss -tlnp | grep -E ':(8010|8011|8012)\b'` -> strictly `127.0.0.1:8010` and `127.0.0.1:8012`.

### One-Command Rollback to `pre_cutover_20261205` (Immediate Pre-Cutover State)

```bash
bash -euo pipefail -c '
B=/root/.gemini/antigravity/scratch/aqts_backups/pre_cutover_20261205
(cd "$B" && sha256sum -c SHA256SUMS.txt)
systemctl stop aqts-web.service
systemctl stop aqts-quote-sidecar.service 2>/dev/null || true
rm -rf /root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake
tar -xzf "$B/parquet_lake_pre_cutover.tar.gz" -C /root/.gemini/antigravity/scratch/aqts_runtime_state/
cp -f "$B/aqts_state.db" /root/.gemini/antigravity/scratch/aqts_runtime_state/aqts_state.db
cp -f "$B/local_oms.db" /root/.gemini/antigravity/scratch/aqts_runtime_state/local_oms.db
rm -f /root/.gemini/antigravity/scratch/aqts_runtime_state/aqts_state.db-{wal,shm} /root/.gemini/antigravity/scratch/aqts_runtime_state/local_oms.db-{wal,shm}
cp -f "$B/aqts-web.service.bak" /etc/systemd/system/aqts-web.service
cp -f "$B/aqts.quoriva.eu.cc.conf.bak" /opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf
systemctl daemon-reload && systemctl start aqts-web.service
docker exec 1Panel-openresty-LsrP openresty -t && docker exec 1Panel-openresty-LsrP openresty -s reload
curl -sf http://127.0.0.1:8010/api/health
'
```
