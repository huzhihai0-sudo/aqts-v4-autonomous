# 工程版本记录

- 013-v2-13repos (`snapshot-013-v2-13repos`): 扩展开源量化研究库至 13 个仓库（新增 `HKUDS/AI-Trader` `LICENSE_STATUS=UNCONFIRMED`/`BLOCKED` 与 `TauricResearch/TradingAgents` `main v1.0.1 Apache-2.0`），净室实现七大统一多智能体研究模块（`AgentRegistry`、`ResearchOrchestrator`、`ResearchMemory`/断点恢复、`SignalRegistry`、统一 `ExperimentRegistry`、`SourceEvidenceStore`、`AgentAuditLog`）及 9 阶段辩论审批流，完成 15 项独立安全/隔离/防泄漏 QA 验证，并输出 Doc 18 与 7 份专项报告。
- 012-v2-staging (`v3.2.0-v2-staging`): 完成 11 个开源量化库全历史克隆审计与许可证/SBOM梳理，移除 AGPL 依赖 `backtesting==0.6.6` 并以净室 `Decimal` 独立复算器替代；新建只读 Longbridge `QuoteContext` Sidecar（`127.0.0.1:8012`）与 `/ws/quotes` 实时遥测，修复港股日线 TZ 偏移（`BUG-MD-04`，Staging 零周末K线）；重做按 NAV 比例分配、部分成交与 16 策略/因子 IC 分析/6-Agent 研究实验室；升级 `local_oms.db` 至 Schema V3 复式记账（`debit == credit`）、LIMIT 冻结/撤单、真实 MTM 估值与三模式物理隔离（部署 Staging `127.0.0.1:8011`，保留生产 `8010` 不动，独立 QA 通过 `docs/v2/01..17`）。
- 011：G0–G6 阶段完成与 Chrome 11/11 全通，Longbridge 模拟仓只读同步与引导式终端界面部署（`https://aqts.quoriva.eu.cc/`）。
- 010 继承已核验的 009，新增靛蓝净值图、目标权重图、策略目录、系统日志、表格交互、成本估值与月度净值只读接口。
- 009 引入专业 K 线与检查器、交易复盘、多实验对比、双主题、色彩偏好和 13 个工作区视图。
- 008：继承第三轮 c4e1d3b。修复跨平台部署和有所有权的服务启停，提供离线依赖、港股分段结算费、完整状态备份及恢复、来源标签、三种导入、成交标记、风险预检和双币对账。完整逐项记录见 evidence/setup/CLAUDE_FIX_REGISTER.md。
- 第三轮：修正 PIT、成本、跨市场时间、来源和日历等问题；详见 AUDIT3_VERIFICATION_REPORT.md。历史验收 133 passed、3 deselected。
- 007：v3.0.0-rc1，Git a93bfaf；当期 52 项通过，旧报告保持原样。
