# AQTS Shadow OMS 与安全风控底座验收报告

- **验收日期**: 2026-12-06 (Sunday)
- **测试对象**:
  - 线上只读 (`http://127.0.0.1:8010`)：`/api/mode`, `/api/v4/safety/status`, `/api/risk/rules`
  - 隔离实例 (`127.0.0.1:18021`, `18028`)：独立状态目录 + 真实 `NVDA.US` / `AAPL.US` / `700.HK` Parquet + ECB PIT FX
- **核心前提**: 线上 `aqts-paper-trade-sidecar.service` 全程保持 `inactive / disabled`，**未向 Longbridge 提交任何外部模拟或实盘订单**。

---

## 1. 线上安全与模式状态（只读核查 `PASS`）

| 指标 | 实测值 (`http://127.0.0.1:8010`) | 结论 |
|---|---|---|
| `active_mode` (`/api/mode`) | `SHADOW_ONLINE` (`live_trading_allowed=false`, `broker_paper_write_enabled=false`) | PASS |
| `env_trading_mode` / `paper_mode_locked` | `paper` / `true` | PASS |
| `policy.dry_run` / `allow_margin` / `allow_short` | `true` / `false` / `false` | PASS |
| `audit_chain_valid` (`/api/v4/safety/status`) | `true` (`audit_events_count=6`) | PASS |
| 近期关键 `ALERT` 事件 | 记录 `SIDECAR_UNAVAILABLE` (1次，未重复刷屏) 及 `ALERT_CONFIG_DIRECT_ACCESS_BLOCKED` (`missing_or_invalid_proxy_secret`) | PASS |

---

## 2. 周日 `SHADOW_ONLINE` 时效与偏差 Fail-Closed 保护实测 (`PASS`)

- **周日停市陈旧行情拦截 (`SHADOW_ONLINE` @ `18021`)**: `quote-sidecar` 在停市日返回最新一笔 `2026-12-04` 收盘报价（`stale=false`），但 `risk_engine.evaluate_order` 严格校验 `now_utc - quote_timestamp_utc > max_quote_age_seconds (300s)`，所有未过新行情窗口的模拟委托被 **fail-closed 拦截为 `RISK_REJECTED (STALE_MARKET_DATA)`**。
- **价格偏离保护 (`18027`)**: 提交与 `2026-12-04` 真实收盘价 (`138.81`) 偏离 `43.76%` 的测试报价 (`199.55`)，被精确拦截为 `RISK_REJECTED (ABNORMAL_PRICE_DEVIATION:0.4376)`。

---

## 3. Shadow OMS 完整订单生命周期与并发账本验证 (`OFFLINE_REPLAY` @ `18028`, `PASS`)

采用真实 `2026-12-04` 收盘参考价 (`NVDA.US=138.81`, `AAPL.US=345.87`) 跑通全链路：

| 测试场景 | 请求输入 | 实测返回 | 验证结论 |
|---|---|---|---|
| 正常市价买入 | `NVDA.US BUY 10 @ 138.81 MARKET` | HTTP `200`, `FILLED`, `filled_qty=10`, `local_sim_matched` | PASS |
| 超额资金买入拦截 | `NVDA.US BUY 50000 @ 138.81 MARKET` | HTTP `200`, `RISK_REJECTED`, `SINGLE_ORDER_LIMIT` | PASS |
| 部分卖出持仓 | `NVDA.US SELL 4 @ 138.81 MARKET` | HTTP `200`, `FILLED`, `filled_qty=4` | PASS |
| 卖空/超卖拦截 | `NVDA.US SELL 100 @ 138.81 MARKET` (仅持 6 股) | HTTP `200`, `RISK_REJECTED`, `INSUFFICIENT_POSITION` | PASS |
| 限价单部分成交 + 资金冻结 | `NVDA.US BUY 20 @ 138.81 LIMIT (avail=5)` | HTTP `200`, `PARTIALLY_FILLED`, `filled=5, remaining=15`, `frozen_cash.USD = 2083.15` | PASS |
| 撤单释放冻结资金 | `POST /api/sim/orders/p2-lim-1/cancel` | HTTP `200`, `CANCELLED`, `frozen_cash.USD` 由 `2083.15` 归零为 `0.00` | PASS |
| 幂等重放与参数冲突拦截 | 相同 `idempotency_key` 同参重放 vs 异参提交 | 同参返回 `200 (idempotent_replay=true)`；异参返回 HTTP `409` | PASS |
| 非法参数与港股碎股拦截 | `qty=-5`；`700.HK qty=50` | `qty=-5` 返回 HTTP `422`；`700.HK` 非 100 整数倍返回 HTTP `400` | PASS |
| 8 并发下单压力测试 | `ThreadPoolExecutor(8)` 并发 5 个独立买单 + 3 个同幂等键 | 8/8 HTTP `200`（6 笔 `FILLED` + 2 笔 `idempotent_replay=true`），零 5xx/零 SQLite 锁异常 | PASS |
| Kill Switch 与人工复原 | `POST /api/sim/kill-switch` -> 下买单 -> 错误确认 -> `CONFIRM_MANUAL_RESUME` | 熔断期间买单拒为 `KILL_SWITCH_ACTIVE:P2 test`；错误口令 `400`；正确口令 `200` 复位 | PASS |
| 复式记账与对账 | `POST /api/sim/reconcile` + `GET /api/sim/ledger` | `ok=true`, `double_entry_balanced=true`, `discrepancies=[]`, `fills_count=9`, `ledger_entries_count=36` | PASS |
| 重启持久化恢复 | `SIGTERM` 关闭 `18028` 后以同状态目录重启 | 重启前后 `positions` 完全一致 (`{"NVDA.US": 11, "AAPL.US": 6}`)，`audit_chain_valid=true` | PASS |

---

## 4. V4 Safety Gatekeeper 与不可绕过性验证

| 检查项 | 实测结果 | 备注 |
|---|---|---|
| `POST /api/v4/safety/evaluate-proposal` 超限裁剪 | HTTP `200`, `decision="REDUCE"`, `REDUCED_BY_SINGLE_ORDER_NOTIONAL_CAP:5000->142(cap=20000.00)`, `DRY_RUN_MODE_NO_ORDER_SENT` | PASS |
| `PUT /api/v4/safety/policy` 尝试切换 `trading_mode="live"` | HTTP `403` (`PaperModeViolationError`) | PASS |
| `PUT /api/v4/safety/policy` 修改 `dry_run=false` | HTTP `200`（仅当 `actor="operator"` 且目标仍锁定为 `paper` 账户时允许；若请求体代表 `ai_*` 则触发 `403 ProtectedModuleViolationError`） | **提示**: 回环 `127.0.0.1` 未启用 `AQTS_API_ROLE_TOKENS`（`rbac_enabled=false`），依赖 OpenResty 公网基础认证 + 本机最小权限隔离（非公网漏洞，但在运维清单中记明）。 |
