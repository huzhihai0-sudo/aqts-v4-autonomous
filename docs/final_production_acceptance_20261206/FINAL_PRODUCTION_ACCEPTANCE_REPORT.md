# AQTS 最终生产验收总报告 (`FINAL_PRODUCTION_ACCEPTANCE_REPORT.md`)

- **验收日期**: 2026-12-06 (Sunday)
- **验收负责人**: Antigravity（唯一主开发、部署及运维）
- **独立审计移交对象**: Codex（见 `CODEX_FINAL_AUDIT_HANDOFF.md`）
- **线上生产部署版本**: Commit `9d5a30357d01badbcb59217b513fd17064160eeb`（Tag `v4.1.1-phase2-hardened`；`/opt/aqts/repo` 与 `git archive` 逐字节一致）
- **开发仓基准**: `/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014` (`HEAD=4a79bd35140bbc2cf9d2aeac7a06bc53dea65498`, `refactor/autonomous-ai-v4`；仅新增未上线运维脚本 `infra/production_hardening/set_aqts_operator_password.py`)
- **正式访问入口**: `https://aqts.quoriva.eu.cc/`（未认证返回 `401` Basic Auth）
- **Google Drive 同步目录**: `08_阶段验收报告` (`1AJ2otONYRDV4e1Qgs_2DtesV3BYpRNQy`) -> 子目录 `final_production_acceptance_20261206` (`1Vq-94VmGNANkNSTNdU4sXUkK7H6LUw10`)

---

## 1. 验收总结论：**有条件通过（`CONDITIONAL PASS`）— 暂不建议无人值守自动模拟实盘运行，待处理已知 P1/P2 缺陷与开市联调**

本次验收严格遵守**生产只读红线**（零修改线上代码/数据库/配置/systemd/OpenResty，未启动 `aqts-paper-trade-sidecar`，零外部真实/模拟委托下单，零密钥泄漏），全覆盖 **33 项验收矩阵项**：
- **`PASS`: `24` 项**
- **`FAIL`: `3` 项**（对应 9 条明确登记缺陷 `BUG-001`..`BUG-009`）
- **`BLOCKED`: `4` 项**（受周日美港股休市、无外部付费 LLM Key/预算、GPL/无证仓库策略及人工停用 paper-sidecar 边界限制）
- **`NOT_RUN`: `2` 项**（1h/4h/24h 多小时连续 Soak 长跑窗口，已交付 `monitor_production_soak.py`）

### 核心准入判断依据
1. **已证明完全可用且稳健的能力 (`PASS`)**:
   - **生产部署与运行时**: `aqts-web` (`127.0.0.1:8010`) 与 `aqts-quote-sidecar` (`127.0.0.1:8012`) 稳定运行、`aqts-paper-trade-sidecar` 严格禁用；121 路径 / 135 接口、18 个前端静态资产 SHA-256 精确匹配。
   - **底层行情湖与定量计算内核**: 1,036 个 Parquet 文件 (`152` 标的、`247,271` 行日线) PyArrow 与 DuckDB 核对一致；ECB 499 条 PIT FX（防未来函数 `<15:15Z` 与 `>168h` 断流守卫）；回测内核 4 场景独立账本误差 `0.00`、`NVDA.US+700.HK` 公式核算完全吻合、拆股不变性通过。
   - **全站浏览器 E2E 与自定义策略平台**: Chromium 实测全 10 路由、`desktop/tablet/mobile` 零横向溢出、零控制台/JS/5xx 错误；10 类自定义策略 DSL 均在真实 US/HK 数据通过、CRUD/版本钉扎/注入防御/网格优化/确定性全部通过。
   - **AI/新闻平台与 Shadow OMS + Risk OS**: 密钥 SQLite 落盘密文存储、SSRF 默认阻断、Prompt 注入清洗 (`[已屏蔽外部指令文本]`)、无浏览器后台定时运行 2 轮；Shadow OMS 全状态机、冻结/撤单解冻、8 线程并发、Kill Switch 熔断复原、复式记账对账（`36` 条分录平衡）、重启恢复全部通过；`uvx pip-audit` 零 CVE 漏洞；备份还原演练（`sha256sum -c`、12/12 线上与 11/11 备份 SQLite `ok`、`G3:v4_phase2` 回滚守卫 `rc=0`、隔离恢复起服与回测）通过。
   - **功能自动化回归**: `pytest` **`388 passed / 0 failed`** (`105.56s`)、`security_audit.py` **`0 violations`**、`verify_poc_fixture.py` 与 `run_offline_autonomy_suite.py` (`27/27 runs`) 全通过。

2. **尚存明确缺陷与未关闭风险（详见 `FINAL_BUG_REGISTER.json`）**:
   - **`BUG-002` (P1)**: 线上 `GET /api/data/lake/symbols` 返回 `integrity_ok: false`（`286 CORRUPTED_HASH`），系 2026-12-05 长桥补采更新文件后未刷新 `manifests/lake_manifest.json` 所致。
   - **`BUG-001` (P2)**: Nautilus 适配器未加载 `Strategy`，`compare-backtest?referee=nautilus_trader` 恒返 0 笔成交；**`BUG-008` (P2)**: `strategy_health.py:196` `EnsembleStrategy` 未导入 `BarInterval` 存在潜在 `NameError`；**`BUG-003` (P2)**: 港股未知标的默认按 100 股兜底而非 fail-closed；**`BUG-004` (P2)**: `/api/market-data/bars` 硬编码 `RAW_UNADJUSTED` 且默认 `market=US`；**`BUG-005` (P2)**: 源码/配置遗留 `/root/.gemini/antigravity/scratch` 兜底及 `/etc/aqts/` 历史脚本；**`BUG-009` (P3)**: `ruff check` (`496`) 与 `mypy --strict` (`14` 错误 / 8 文件) 未零错；**`BUG-006`/`BUG-007` (P3)**: 文档版本滞后、`code_commit_sha=UNKNOWN`、回环 `rbac_enabled=false`。

---

## 2. 分章节验收证据索引

| 章节 | 交付文档 | 状态摘要 |
|---|---|---|
| 一、二 | `FINAL_PRODUCTION_BASELINE.md` | **PASS**（线上 9d5a303 一致、systemd/权限/反代/资源已验证） |
| 三 | `OPEN_SOURCE_SOURCE_MANIFEST.json`, `OPEN_SOURCE_FINAL_INTEGRATION_REPORT.md` | **11/13 PASS**, Lean/ai-trader `BLOCKED`, `BUG-001` FAIL |
| 四 | `MARKET_DATA_INTEGRITY_REPORT.md` | PyArrow/DuckDB/PIT FX **PASS**; `BUG-002` Manifest FAIL; 日内频次 `BLOCKED` (周日) |
| 五 | `BACKTEST_FINANCIAL_CORRECTNESS_REPORT.md` | **PASS**（4场景 0.00 差、跨市场 260 年化、拆股不变性、独立 Engine 校验） |
| 六、七 | `FULL_SITE_BROWSER_E2E_REPORT.md`, `ALL_FEATURES_ACCEPTANCE_MATRIX.json` | **PASS**（Chromium 10路由、10类自定义策略、CRUD/优化/确定性） |
| 八 | `AI_NEWS_AUTOMATION_ACCEPTANCE.md` | **PASS**（加密落盘/SSRF/注入清洗/2轮后台调度/Agent 403）; 外部付费 LLM `BLOCKED` |
| 九 | `SHADOW_OMS_RISK_ACCEPTANCE.md` | **PASS**（Shadow OMS 完整生命周期/冻结/并发/对账/重启恢复）; 真实模拟委托 `BLOCKED` |
| 十 | `SECURITY_AND_PERMISSIONS_REPORT.md` | **PASS**（`0640`/`0600` 权限、0 日志泄漏、SQLi/XSS/Traversal/CSRF 拦截、`0` CVE） |
| 十一 | `PERFORMANCE_AND_SOAK_TEST_REPORT.md`, `PRODUCTION_MONITORING_PLAN.md`, `monitor_production_soak.py` | 压测与故障注入 **PASS**; 1h/4h/24h Soak **`NOT_RUN`** |
| 十二 | `BACKUP_RESTORE_VERIFICATION.md` | **PASS**（SHA-256、12+11 库完整性、G3 守卫、隔离恢复起服与回测） |
| 十三 | `FINAL_REGRESSION_RESULTS.json`, `FINAL_BUG_REGISTER.json` | `pytest`(388)/`security_audit`/`poc`/`autonomy` **PASS**; `ruff`/`mypy` **FAIL** |
| 十四 | `CODEX_FINAL_AUDIT_HANDOFF.md`, `bundles/*`, `SHA256SUMS.txt` | **PASS**（已同步至 Google Drive `1Vq-94VmGNANkNSTNdU4sXUkK7H6LUw10` 并完成下载回环 SHA-256 核验） |

---

## 3. 建议优先整改顺序（下一步发布门禁）

1. **P1 立即修复 (`BUG-002`)**: 使用原子校验重建 `/var/lib/aqts/parquet_lake/manifests/lake_manifest.json`，使线上 `/api/data/lake/symbols` 恢复 `integrity_ok: true`。
2. **P2 代码与风控收口 (`BUG-008`, `BUG-001`, `BUG-003`, `BUG-004`, `BUG-005`)**: 补齐 `strategy_health.py` 的 `BarInterval` 导入；为 `NautilusSubprocessAdapter` 增加可配置策略或禁用误导性空跑对比；港股未知每手股数改为 fail-closed；修正 `/api/market-data/bars` 口径标签与 `.HK` 市场推断；清理 `/etc/aqts/*.py` 旧脚本并替换默认路径。
3. **开市窗口与长跑补充**: 在美/港股盘中时段使用 `monitor_production_soak.py` 执行 1h/4h/24h 只读稳定性采集与实时 Tick 延迟测试；如确认授权，再单独开启 `aqts-paper-trade-sidecar` 进行 1 股模拟单联调。
