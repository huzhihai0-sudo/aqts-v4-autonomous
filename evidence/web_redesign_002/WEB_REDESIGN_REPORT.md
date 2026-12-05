# AQTS 网页重构与组件/无障碍/性能综合验收报告（`WEB_REDESIGN_REPORT.md`）

- **交付分支**：`web/apple-hig-redesign-002`（基于 Snapshot 008 `97706ce7a3273b3702749c8f178ab1547e6f98c8`）
- **软件版本**：`v3.0.0-rc1`（Snapshot 009 候选）
- **后端影响**：零修改 `packages/`、`apps/api/src/`、`scripts/` 与 `tests/`，100% 保留原有后端 API 契约、金融计算精度、硬风控规则及离线/Docker 部署兼容性。

## 一、13 个重构页面完成状态（13/13 VERIFIED）

| 分组 | 页面 | 路由 / `data-page` | 验收状态 | 核心功能与真实联调说明 |
| :--- | :--- | :--- | :--- | :--- |
| 研究 | 总览看板 | `#/dashboard` | **VERIFIED** | 真实 KPI、最新回测净值/基准/回撤曲线、安全边界与最近实验表 |
| 研究 | 行情与K线 | `#/market` | **VERIFIED** | Liquid Glass 浮动工具条、日线 1D 明确标注、8 图层开关、滚轮缩放/拖拽/十字光标、高度切换、右侧检查器 |
| 研究 | 金融数据中心 | `#/data_lake` | **VERIFIED** | CSV/JSON/Parquet 文件上传与粘贴、Dry Run 预览、正式入库 Parquet、DuckDB 质量分 |
| 研究 | 历史回测 | `#/backtest` | **VERIFIED** | 双栏工作台、不确定进度条、净值/回撤/K线成交点、真实月度收益热力图、HTML/MD/CSV/JSON 导出 |
| 研究 | 策略研究与优化 | `#/compare` | **VERIFIED** | 13 策略实时搜索目录、3 基准对比、IS/OOS 参数网格优化 |
| 研究 | 净值与回撤 | `#/equity` | **VERIFIED** | 最多 4 次历史回测同屏净值+水下回撤叠加对比与绩效指标横评 |
| 研究 | 交易复盘 | `#/trades` | **VERIFIED** | 订单记录数与实际成交数分列、状态/来源标注、一键导出完整 CSV |
| 组合与模拟 | 投资组合 | `#/portfolio` | **VERIFIED** | 4 种优化方法、单资产硬上限、权重条形图、相关性矩阵、历史记录 |
| 组合与模拟 | 风险管理 | `#/risk` | **VERIFIED** | 只读硬风控参数展示、盘前风控预检模拟器、风控审计日志 |
| 组合与模拟 | 本地模拟账户 | `#/sim` | **VERIFIED** | `LOCAL SIMULATION` 警示、USD/HKD 隔离、模拟下单、对账、KillSwitch/解除二次确认弹窗 |
| AI与自动化 | AI研究中心 | `#/ai_research` | **VERIFIED** | 醒目 `MOCK MODE` 警示、10 角色研究闭环、候选策略门禁表与归档 |
| AI与自动化 | 自动化调度与备份 | `#/scheduler` | **VERIFIED** | 恢复并保留作业创建/运行/取消（二次确认）、一键 SHA-256 全量状态备份 |
| 系统 | 系统诊断与设置 | `#/settings` | **VERIFIED** | 浅/深色切换、涨跌配色、减少透明效果开关、本机诊断与里程碑状态 |

## 二、自动化与金融基准验证

- `pytest -v`：**142 passed, 0 failed**
- `ruff check .` & `ruff format --check .`：**0 errors, 114 files formatted**
- `mypy --strict --python-version 3.12 packages apps/api/src scripts tests`：**Success: no issues found in 80 source files**
- `python3 scripts/security_audit.py`：**SECURITY_AUDIT_PASSED: 0 violations**
- `node --check apps/web/static/*.js apps/web/static/pages/*.js`：**8/8 PASS**
- 原始 6 根合成日线 PoC 基准（`scripts/verify_poc_fixture.py`）：初始资金 `10000.00` USD → 期末净值 `9721.70` USD，账本误差 `0.00`（100% 精确一致）。
