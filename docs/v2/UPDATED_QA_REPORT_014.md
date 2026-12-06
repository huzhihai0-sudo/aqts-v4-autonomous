# AQTS V2 — Updated Production-Grade Independent QA Report (`014 Remediation`)

- **审计时间（UTC）：** `2026-12-05T07:36Z` – `2026-12-05T07:50Z`
- **双基线范围：**
  1. **线上只读生产环境**：`/root/.gemini/antigravity/scratch/aqts` (`v2/core-rebuild-012` @ `6b86c62`, `127.0.0.1:8010` & `8012`, `https://aqts.quoriva.eu.cc`)
  2. **隔离整改工作树**：`/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014` (`v2/post-cutover-remediation-014`)
- **日志证据根目录：** `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/post_cutover_014_logs/`

---

## 分域独立 QA 结果（A–F）

### A. Backend & 安全控制 (`PASS`)
- **生产端实测 (`01_prod_topology.log`, `02_prod_api_health.log`)**：`aqts-web.service` (`PID 2516986`, `127.0.0.1:8010`) 注册 `64` 条路径；`/api/health`、`status`、`mode`、`diagnostics`、`strategies`、`custom-strategies`、`experiments`、`agents/registry`、`sim/*`、`data/lake/symbols` 均返回 `HTTP 200`；`aqts_state.db`、`local_oms.db`、`shadow_oms.db` 只读 `PRAGMA integrity_check=ok`；`journalctl` 检查未见明文凭据；`PAPER_RUN_AUTHORIZATION.md` `approved=false`。
- **已知问题**：两个 systemd 服务均无 `User=` 与沙箱配置（运行为 `root`）；HTML `<title>` 仍为 `v3.0.0-rc1`；`/api/quotes/health` 不存在（正确接口为 `/api/quotes/entitlements`）。

### B. Market Data & PIT FX (`PASS` on Remediation / `FAIL` on Live 18-pt FX)
- **生产端实测**：`127.0.0.1:8012/v1/health` 返回 `CONNECTED`, `read_only=true`, `trade_context_enabled=false`；`/api/quotes/live?symbols=NVDA.US,700.HK,9988.HK,AAPL.US` 返回 `4` 条长桥实时快照/推送；`700.HK` 日线 `247` 条、`0` 周末 Bar、末条 `2026-12-04`；`BADREAL99.US` 返回 `404`；`wss://aqts.quoriva.eu.cc/ws/quotes` 实测 `HTTP 101` + 实时推送帧。
- **PIT FX 整改（工作树）**：`data/fx/usdhkd_pit.json` (`499` 条 ECB 日频) 通过 FRED `473` 天 & HKMA `50` 天交叉验证及 `4` 项新 PIT FX 单测；注意生产盘目前仍挂载旧 `18` 点 `PIT_UNVERIFIED` 表直到批准部署。

### C. Quant Engine (`PASS` in Remediation Worktree)
- **`05_worktree_qa_full.log` + Ruff 修复后复验**：`pytest` 全套 **`256 passed, 0 failed`**（含 Backtest、TAF/CAT 费用、滑点、Lot Size 校验、多空/持仓风控、5 场景 `CostMode.BASE` 交叉验证、PIT FX 守卫）；`verify_poc_fixture.py` 输出 `BT-POC-001` `final_cash=9721.70 USD` / 误差 `0.00`；`run_offline_autonomy_suite.py` `27/27 PASS` (`0` 越权、`0` 误差)；`NVDA.US+700.HK` 前后对比量化 `-209.66 USD` FX 校准偏差（`04_pit_fx_before_after_diff.json`）。

### D. Shadow OMS & 双边账本 (`PASS` Read-Only Prod + Isolated Recovery)
- **生产端实测**：`/api/mode` 为 `SHADOW_ONLINE`（`modes/shadow_online/shadow_oms.db` 独立隔离），`/api/sim/ledger` `balanced=true` (`tx_groups_checked=2`, `4` entries, `100000 USD + 500000 HKD`), `/api/sim/valuation` `nav_base=164234.50`；`256` 项 pytest 涵盖限价冻结、部分成交、撤单、重启恢复与 12 线程并发幂等。

### E. Frontend（严格区分 API、Playwright Chromium 与官方 `/browser`）
- **隔离 Playwright Chromium 公网实测 (`07_playwright_browser_qa.log`, `PASS` 只读浏览)**：
  - 未认证访问 `https://aqts.quoriva.eu.cc/` 返回 `HTTP 401`。
  - Basic Auth 登录后访问成功（`HTTP 200`），遍历全部 **15** 个侧边栏页面（补待异步接口后 `dashboard` `2765 chars / 2 canvas` 与 `data_lake` `1516 chars` 均正常渲染），`wss://aqts.quoriva.eu.cc/ws/quotes?symbols=TSLA.US` 在 Chromium 内接收 `3` 帧实时行情，`console_errors=0`、`page_errors=0`、`http_5xx=0`。
  - **局限**：遵循生产禁写约束，未在生产页面执行写表单（如网页点击创建/删除策略或模拟下单）。
- **官方 Antigravity `/browser` Agent (`BLOCKED`)**：宿主机无活跃桌面 Chrome `DevToolsActivePort`，官方 Browser Agent 仍处于 `BLOCKED` 状态。

### F. Backup & Recovery (`PASS`)
- **`06_backup_recovery_qa.log`**：校验 `pre_v2_20261204` (`9/9 OK`) 与 `pre_cutover_20261205` (`6/6 OK`)；将 `pre_cutover_20261205` 恢复至 `/tmp/aqts_recovery_qa_014/restored_pre_cutover/` 并用 WAL-safe 克隆现网 V2 库 + `286` 个 Parquet 文件至 `/tmp/aqts_recovery_qa_014/restored_prod_v2/`：SQLite `PRAGMA integrity_check=ok`、`shadow_oms.db` `balanced=True`、`watchlist=152`、`parquet_errs=0`。临时演练目录已清理。
