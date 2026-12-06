# AQTS V2 — Updated Deployment, Current Topology & Rollback Runbook (`014 Remediation`)

> 本文件统一了历史文档中混杂的 V1、Wave 6B Staging、Snapshot 014 割接与本次核验状态。[`16_DEPLOYMENT_AND_ROLLBACK.md`](file:///root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/docs/v2/16_DEPLOYMENT_AND_ROLLBACK.md) 已同步指向本文件作为唯一现行版本。

---

## 一、四阶段状态清晰分离（严禁混淆）

| 阶段 | 时间 (UTC) | 分支 / Commit | 端口拓扑 | 当前状态 |
|---|---|---|---|---|
| **1. 历史 V1 生产状态** | `2026-12-04 17:10Z` 前 | `1369145` (`3.0.0-rc1`) | `aqts-web.service` @ `127.0.0.1:8010` (`LOCAL_SIMULATION_ONLY`) | **已被 Snapshot 014 取代**（完整备份保留于 `pre_v2_20261204`） |
| **2. Wave 6B Staging 验收** | `2026-12-04` – `2026-12-05 04:25Z` | `5fac954` / `fdf5a9f` (`snapshot-013-v2-wave6`) | 临时 Staging `127.0.0.1:8011` + Sidecar `8012` | **已退休关闭**（`8011` 进程已下线，无监听） |
| **3. Snapshot 014 生产切换** | `2026-12-05 06:26Z` | `v2/core-rebuild-012` @ `6b86c62` (`snapshot-014-v2-prod-cutover`) | `8010` + `8012` + OpenResty `/ws/` | **现网正在运行（不可覆盖历史基线）** |
| **4. 隔离整改分支（待审批合入）** | `2026-12-05 07:45Z` | `v2/post-cutover-remediation-014` (`remediation_014`) | 未部署（仅在 `/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014` 验证） | **等待用户明确批准后部署与重启** |

---

## 二、当前实测生产环境拓扑（`2026-12-05T07:36Z`）

- **`aqts-web.service`**：`active (running)`, PID `2516986`, 监听 `127.0.0.1:8010`, `WorkingDirectory=/root/.gemini/antigravity/scratch/aqts`, `AQTS_STATE_DIR=/root/.gemini/antigravity/scratch/aqts_runtime_state`, `AQTS_RUNTIME_MODE=SHADOW_ONLINE`, `AQTS_QUOTE_SIDECAR_URL=http://127.0.0.1:8012`。
- **`aqts-quote-sidecar.service`**：`active (running)`, PID `2516672`, 监听 `127.0.0.1:8012`, `QuoteContext` 只读 (`read_only=true`, `trade_context_enabled=false`)。
- **`1Panel-openresty-LsrP`**：Docker 容器运行中，`openresty -t` 通过，监听 `0.0.0.0/::` `80/443`，配置 `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf` 含 `location /ws/` (`Upgrade` / `Connection "upgrade"`) 与 Basic Auth。
- **未完成的生产项与风险**：
  1. 生产状态目录 `parquet_lake/fx/usdhkd_pit.json` 仍为 `18` 点旧表（待用户批准后更换为 ECB `499` 点 v2 文件并部署 `v2/post-cutover-remediation-014`）。
  2. 两项 systemd 服务仍以 `root` 运行且缺沙箱（加固方案见下文第四节，待批准）。
  3. 官方 Antigravity `/browser` Agent 受限于无桌面 `DevToolsActivePort` (`BLOCKED`)；`BROKER_PAPER` 写单保持冻结。

---

## 三、标准回滚操作步骤（均已通过隔离校验）

### A. 回滚到割接前 V1 生产状态（`pre_cutover_20261205`，SHA-256 `6/6 OK`）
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
*(若需连同 Git 仓库一并退回 V1 原始 `1369145` 基线，可使用 `/root/.gemini/antigravity/scratch/aqts_backups/pre_v2_20261204/` 并 `git checkout -f 1369145e3b682408c23cac62f908a257a31c1e5f`；已在隔离目录验证全套 SHA-256 与 SQLite/Parquet 恢复完整性。)*

---

## 四、待用户明确批准的下阶段生产变更计划（本阶段尚未执行）

1. **合入 `v2/post-cutover-remediation-014` 到生产并更新 ECB 499 点 `usdhkd_pit.json`**（先做新一次只读热备，再原子替换 `parquet_lake/fx/usdhkd_pit.json`、重启 `aqts-web.service` 并复测 `/api/status` & `/api/backtests/run` `strict_pit_fx=true`）。
2. **`systemd` 安全加固建议（降权与沙箱）**：
   - 新建系统用户 `aqts:aqts`；将部署程序迁移至 `/opt/aqts`、运行状态迁移至 `/var/lib/aqts`、只读 Longbridge 凭据迁移至 `/etc/aqts/longbridge_paper.env` (`0640 root:aqts` 或 systemd `LoadCredentialEncrypted`)。
   - 添加 `User=aqts`、`Group=aqts`、`NoNewPrivileges=yes`、`PrivateTmp=yes`、`ProtectSystem=strict`、`ProtectHome=yes`、`CapabilityBoundingSet=`、`RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`（`aqts-web.service` 仅放行 `ReadWritePaths=/var/lib/aqts`）。
3. **仅在全部生产发布后验证通过且获您批准时，创建正式 `Snapshot 015`。**
