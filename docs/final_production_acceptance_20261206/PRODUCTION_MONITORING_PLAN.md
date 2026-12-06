# AQTS 生产监控与日常巡检计划

- **适用版本**: `v4.1.1-phase2-hardened` (`9d5a30357d01badbcb59217b513fd17064160eeb`)
- **配套长跑采样脚本**: `/opt/aqts-research/final_production_acceptance_20261206/monitor_production_soak.py`

---

## 1. 关键 SLO 与告警阈值

| 监控维度 | 采集途径 | 正常期望 | 告警阈值 | 应急动作 |
|---|---|---|---|---|
| Web 与行情服务存活 | `systemctl is-active aqts-web aqts-quote-sidecar` + `GET /api/health` | 均 `active` / `200 OK` | 非 `active` 或超时 > 3s | 检查 `journalctl -u aqts-web -n 100`，必要时手动重启 |
| 交易安全锁状态 | `GET /api/v4/safety/status` | `paper_mode_locked=true`, `dry_run=true`, `audit_chain_valid=true` | 审计链校验 `false` 或非授权状态变动 | 触发 KillSwitch 排查不可变审计表 |
| Sidecar 状态守卫 | `systemctl is-active aqts-paper-trade-sidecar` | 在授权联调前保持 `inactive / disabled` | 意外变为 `active` | 立即 `systemctl stop aqts-paper-trade-sidecar` |
| 数据湖 Manifest 一致性 | `GET /api/data/lake/symbols` | `integrity_ok=true` | `integrity_ok=false` (`BUG-002` 当前已知 286 项待刷新) | 重建 `lake_manifest.json` 校验和并对账 |
| 主机内存与磁盘水位 | `free -m` / `df -h /` | Available >= `512 MiB`, Disk Used <= `85%` | Available < `300 MiB` (无 Swap) 或 Disk > `90%` | 清理旧研究缓存，检查无失控大日志 |
| 公网反代网关 | `https://aqts.quoriva.eu.cc/` | 未认证返回 `401`，证书有效期监控 | 返回 `200` (Basic Auth 失效) 或 `502` | 检查 OpenResty 配置与 `aqts-web` 进程 |

---

## 2. 一键只读 Soak 启动命令（运维手工执行）

```bash
python3 /opt/aqts-research/final_production_acceptance_20261206/monitor_production_soak.py \
  --base-url http://127.0.0.1:8010 \
  --duration-seconds 3600 \
  --interval-seconds 60 \
  --out /opt/aqts-research/final_production_acceptance_20261206/logs/soak_1h.jsonl
```
