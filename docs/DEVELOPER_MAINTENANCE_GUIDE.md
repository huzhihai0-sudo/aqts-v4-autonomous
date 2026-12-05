# 开发与维护手册（v3.0-offline-ready）

- **代码结构**：Monorepo 划分 `packages/{core, data_engine, strategy_engine, backtest_engine, portfolio, governance_risk_os, research_os, trading_os, broker_adapters}` + `apps/{api, web}` + `tests/{unit, integration, security, fixtures}` + `infra/`。
- **强制门禁命令**：
  ```bash
  ruff check . && ruff format --check .
  mypy --python-version 3.12 packages apps/api/src scripts tests
  python scripts/security_audit.py
  pytest -v
  ```
- **三域隔离纪律**：严禁在 `trading_os` 导入 LLM 客户端；严禁在任何包导入 `TradeContext`；严禁将活动数据库置于云盘同步目录。
