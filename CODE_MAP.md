# CODE MAP — 代码与接口地图 (`v3.0.0-rc1` · Snapshot 011)

## 1. 核心 Python 包 (`packages/`)
- `packages/core/src/aqts_core/`:
  - `types.py`, `data_models.py`, `protocols.py`: 强类型 Decimal 金融契约与时区校验
  - `runtime_mode.py`: 三模式互斥隔离（`OFFLINE_REPLAY` / `SHADOW_ONLINE` / `BROKER_PAPER`），禁用 `REAL`/`LIVE` 与跨模式存储/队列回放
  - `local_store.py`: 统一本地 WAL SQLite 状态库
  - `platform_ops.py`: 系统健康诊断、JSONL 审计日志、WAL-safe `sqlite3.Connection.backup` 与 SHA-256 校验恢复
- `packages/data_engine/src/aqts_data/`:
  - `market_rules.py`, `corporate_actions.py`, `quality.py`（UTC 时间戳与日内去重）, `importers.py`, `storage_guard.py`, `parquet_lake.py`, `duckdb_analytics.py`（路径防护与单标的 CTE 过滤）
- `packages/strategy_engine/src/aqts_strategy/`: 12 技术指标 + 13 注册策略插件
- `packages/backtest_engine/src/aqts_backtest/`: 确定性事件驱动回测（跨市场 PIT 停牌/假日 MTM 延续）+ 成本模型 + 绩效分析（严格区分 `None` 与 `0.0000`）
- `packages/portfolio/src/aqts_portfolio/`: 多币种账本（`MissingFxRateError` 缺汇率 fail-closed 与来源追踪）+ 严格硬上限组合优化器
- `packages/governance_risk_os/src/aqts_risk/`: 独立盘前风控引擎（`INVALID_PRICE`/`FUTURE_QUOTE_TIMESTAMP`/`STALE_MARKET_DATA`/NaN 校验）+ KillSwitch
- `packages/trading_os/src/aqts_trading/`: 持久化 SQLite 本地模拟 OMS（v1→v2 迁移、事务级幂等与冲突检测、`get_order`、真实 MTM 回撤/日损与缺汇率拦截）+ 只读占位
- `packages/broker_adapters/src/aqts_broker/contracts.py`: `MockBrokerAdapter`, `LocalPaperBrokerAdapter`, `LongbridgeReadonlyContract`, `PaperAccountProof`, `PaperRunAuthorization`（默认 0 禁用）, `SinglePaperExecutionGateway`, `ShadowReadonlyProbe`, `MockLongbridgePaperTransport`
- `packages/research_os/src/aqts_research/`: 模型驱动 10 角色 AI 工作流 + `LoopbackOllamaAdapter`（仅允许回环）+ 多检验校正/幸存者披露（`optimizer.py`）+ SQLite 持久化调度与 `DriftMonitor`（`scheduler.py`）+ `ResearchIntent`（`intent_protocol.py`）

## 2. Web 应用 (`apps/`)
- `apps/api/src/aqts_api/app.py`: FastAPI 后端（`127.0.0.1`），含 `GET /api/sim/orders/{client_order_id}`、幂等重放/409 冲突校验、严格正整数与整手校验、显式 `base_currency`/`fx_source` 透传、结构化备份 503 处理
- `apps/web/static/`: `index.html`, `styles.css`, `glass.css`, `charts.js`, `core.js`, `ui.js`, `workspace.js`, `equity-plot.js`, `app.js`, `pages/page_{overview,market,research,ops}.js`（零 CDN 15 视图终端，已修复并发竞态、日期对齐、`null`≠`0`、防双击重复下单与 503 反馈）

## 3. 脚本与验收 (`scripts/`, root reports)
- `scripts/doctor.py`, `scripts/security_audit.py`, `scripts/verify_poc_fixture.py`, `scripts/run_offline_autonomy_suite.py`, `scripts/local_service.py`, `scripts/backup_and_restore.py`
- 验收与门禁报告：`FINAL_ACCEPTANCE_REPORT.md`, `OFFLINE_AUTONOMY_REPORT.md`, `PAPER_GATE_REPORT.md`, `PAPER_RUN_AUTHORIZATION.md`, `PAPER_TEST_REPORT.md`, `FINDINGS_REGISTER.md`, `ANTIGRAVITY_EXECUTION_STATE.json`
