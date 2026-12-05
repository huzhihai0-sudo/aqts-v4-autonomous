# AGENTS.md — 仓库工程纪律（TASK-001 基线）

1. **三域物理隔离**：`research_os`（研究）、`governance_risk_os`（风控治理）、`trading_os`（执行域）职责严格分离。
2. **V0 只读红线**：禁止在任何包中引入长桥 `TradeContext` 或券商下单/撤单/资金写接口；禁止执行域导入 LLM 客户端；禁止研究域读取交易密钥。
3. **金融精度与时区**：所有金额、价格、费用、净值必须使用 `decimal.Decimal`；所有时间戳必须携带显式时区（`tzinfo is not None`）。
4. **防前视偏差**：日线策略严格遵循 `T 日收盘生成信号 → T+1 交易时段开盘成交`。
5. **活动库隔离**：SQLite / DuckDB 活动数据库文件禁止放置在 Google Drive 等云盘同步目录中。

## Snapshot 008 增补
008 当期发布引用 snapshot-008，当前任务见 TASKS.md，测试结果见 evidence/setup/。仅在非同步目录运行数据库。接受本地合成资金 OMS 测试；账户接入、外部订单、付费模型与正式服务器仍须独立授权。打包使用 Git 受控源码，保留历史分支、标签和快照；发布前下载回读核对 SHA-256。

## Snapshot 010

当前发布引用 snapshot-010。界面沿用原生 JS 和本地资源。回测结果须来自引擎或已保存净值。交互和截图验收见 evidence/ui-010/。
