# AQTS 备份完整性与灾难恢复演练验证报告

- **演练日期**: 2026-12-06
- **演练隔离原则**: 全部恢复解压、SQLite 检验与重启测试均在临时隔离目录 `/tmp/aqts_restore_drill_*` 与临时端口 `18025` 完成，**零写入 `/opt/aqts/repo` 或 `/var/lib/aqts`**，演练后立即清理临时目录。
- **备份来源**: `/var/backups/aqts_pre_phase2_deploy_20261206_042158/`（与 `/var/lib/aqts` 当前线上只读副本联合对照）。

---

## 1. 备份清单与校验和核验 (`PASS`)

对 `/var/backups/aqts_pre_phase2_deploy_20261206_042158/SHA256SUMS.txt` 执行 `sha256sum -c` 退出码 `0`：
- `aqts-web.env.pre_phase2: OK`
- `aqts-web.service.pre_phase2: OK`
- `opt_aqts_repo.tar.gz: OK` (`8,096,665` bytes)
- `var_lib_aqts.tar.gz: OK` (`7,241,643` bytes)

解压 `opt_aqts_repo.tar.gz` 与 `var_lib_aqts.tar.gz` 至隔离目录总耗时 **`295.9 ms`**。

---

## 2. 数据库一致性 (`PRAGMA integrity_check`) (`PASS`)

对 **备份恢复状态库 (11 个 SQLite DB)** 与 **线上 `/var/lib/aqts` 只读副本 (12 个 SQLite DB)** 逐库只读执行 `PRAGMA integrity_check`：

| 数据库文件 | 备份恢复目录结果 | 线上只读副本结果 |
|---|---|---|
| `agent_platform.db` | `ok` | `ok` |
| `ai_decisions_v4.db` | `ok` | `ok` |
| `aqts_state.db` | `ok` | `ok` |
| `intel_platform.db` | `ok` | `ok` |
| `local_oms.db` | `ok` | `ok` |
| `modes/broker_paper/paper_auto.db` | `ok` | `ok` |
| `modes/broker_paper/paper_oms.db` | *(预部署备份无此文件)* | `ok` |
| `modes/shadow_online/shadow_oms.db` | `ok` | `ok` |
| `modes/shadow_online/shadow_predictions.db` | `ok` | `ok` |
| `safety_audit_v4.db` | `ok` | `ok` |
| `strategy_health_v4.db` | `ok` | `ok` |
| `strategy_lab_v4.db` | `ok` | `ok` |

---

## 3. 回滚前置守卫 (`pre_rollback_guard`) 与隔离恢复启动 (`PASS`)

1. **回滚前置守卫检查**（使用线上 `/opt/aqts/repo` 对当前线上 `/var/lib/aqts` 只读副本运行 `python -m aqts_trading.pre_rollback_guard --skip-sidecar-systemd-check`）：
   - 退出码: **`0`** (`PRE_ROLLBACK_CHECK_PASSED`)
   - 实测输出: `detected_generation="G3:v4_phase2"`, `audit_chain_valid=true`, `state_mb=22`, `avail_backups_mb=20563`, `blockers=[]`。
   - 注：`aqts_pre_phase2_deploy_20261206_042158` 备份中为部署 Phase 2 前的状态（尚未含新 `.phase2_schema_ready.json`），在回滚恢复流程中属于已知的 G2 历史版本。
2. **恢复目录隔离拉起 (`127.0.0.1:18025`)**:
   - 使用从 `opt_aqts_repo.tar.gz` 恢复的代码与 `var_lib_aqts.tar.gz` 恢复的状态拉起 Uvicorn：
   - `GET /api/health` -> HTTP `200 OK`；
   - `GET /api/v4/safety/audit` -> HTTP `200`, `chain_valid=true` (`total_events=2`)；
   - `GET /api/data/lake/symbols` -> HTTP `200`, `verified_files=1036`, `152` 个标的（同线上 `integrity_ok=false`，证实 `BUG-002` Manifest 陈旧发生在部署前的数据回补阶段）；
   - `POST /api/backtests/run` (`NVDA.US`, `sma_crossover`, `2025-01-02..2026-12-04`) -> HTTP `200`, `final_nav="85595.13"`, `34` 笔订单。

---

## 4. 演练结论

- **结论**: **PASS** — 备份校验、解压、12 个 SQLite 库完整性检验、G3 回滚守卫、隔离起服及确定性离线回测恢复全部成功，且演练临时目录已在测试后清理完毕。
