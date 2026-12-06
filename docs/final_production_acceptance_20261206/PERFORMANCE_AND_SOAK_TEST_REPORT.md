# AQTS 性能基准、故障注入与稳定性长跑报告

- **验收日期**: 2026-12-06
- **测试环境**: 隔离实例 (`127.0.0.1:18024` & `18029`) + 线上主机资源实测

---

## 1. 主机资源与线上进程水位

| 监控指标 | 实测值 | 状态说明 |
|---|---|---|
| 主机内存 (`free -m`) | Total `7935 MiB`, Used `6674 MiB`, Free `202 MiB`, Buff/Cache `1506 MiB`, **Available `1261 MiB`**, **Swap `0 MiB`** | 内存余量偏紧且无 Swap，需避免并发高耗能任务 |
| 磁盘空间 (`df -h /`) | Size `96G`, Used `76G (80%)`, **Avail `21G`** | 足够日常归档与回测，需控制历史大体积日志增长 |
| `aqts-web.service` (PID `2926350`) | RSS `207,872 KiB` (~`203.0 MiB`), `%MEM 2.5%`, `%CPU 1.1%`, 已运行 `01:07:24` | 正常 |
| `aqts-quote-sidecar.service` (PID `2614724`) | RSS `52,312 KiB` (~`51.1 MiB`), `%MEM 0.6%`, `%CPU 0.3%`, 已运行 `18:08:58` | 正常 |

---

## 2. 隔离实例并发与计算性能基准 (`PASS`)

| 基准项 | 负载规模 | 实测耗时 / 延迟 | 错误率 | 状态 |
|---|---|---|---:|---|
| 并发健康探针 (`/api/health`) | 20 并发 / 60 请求 | min `30.97 ms`, **P50 `44.70 ms`**, **P95 `49.66 ms`**, P99 `52.86 ms`, max `53.86 ms` | `0 / 60` | PASS |
| 并发状态查询 (`/api/status`) | 10 并发 / 20 请求 | min `193.52 ms`, **P50 `461.78 ms`**, **P95 `638.32 ms`**, P99 `648.82 ms` | `0 / 20` | PASS |
| 单标的全量日线查询 (`/api/market-data/bars`) | `NVDA.US` (2244 bars) / `AAPL.US` (2244 bars) / `700.HK` (1754 bars) | `762.52 ms` / `267.69 ms` / `340.88 ms` | `0` | PASS |
| 跨市场三标的回测 (`/api/backtests/run`) | `NVDA.US + AAPL.US + 700.HK` (`2025-01-02..2026-12-04`, `strict_pit_fx=True`) | **`1982.82 ms`** (`final_nav=428,304.92`, `102` 笔委托) | `0` | PASS |
| 数据湖全量索引 (`#/data_lake` `/api/data/lake/symbols`) | 线上 1,036 个 Parquet 文件 | 约 `2557.1 ms` | `0` | PASS (可后续加缓存优化) |

---

## 3. 故障注入验证：Sidecar 不可用降级 (`PASS`)

在隔离实例 `18024`/`18029` 上将 `LONGBRIDGE_QUOTE_SIDECAR_URL` 指向已关闭端口 `http://127.0.0.1:18999` 模拟行情/交易 Sidecar 断联：
- `GET /api/quotes/live?symbols=NVDA.US,700.HK`：耗时 `19.28 ms`，返回 HTTP `200`（`quotes_count=2`，进程未崩溃）；
- `POST /api/v4/safety/supervisor/tick`：返回 HTTP `200`，精确标出 `sidecar_offline=true`, `reconcile_paused_due_to_sync_failure=true`, **`reconcile_kill_switch_triggered=false`**（未因连接失败误触发熔断）；
- 故障探针结束后 `GET /api/health` 保持 `200 OK`。

---

## 4. 长时间稳定性长跑说明 (`NOT_RUN`)

| 窗口 | 状态 | 说明与可运行工具 |
|---|---|---|
| 1h / 4h / 24h 连续稳定性 Soak Test | **`NOT_RUN`** | 受单次验收窗口时间约束无法在本次会话内完成长跑；已提供非侵入只读长跑采样脚本 `monitor_production_soak.py`（支持 `--duration-seconds 3600 / 14400 / 86400`，按分钟采样 HTTP 状态、安全审计链完整性、KillSwitch 状态与进程 RSS）。 |
