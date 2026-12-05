# Snapshot 010 界面与回归验收

在 Codex Cloud Debian 13、CPython 3.12.14、Chromium 156.0.8078.79 上运行。验收数据均为明确标注的合成样本。软件仍为 v3.0.0-rc1，继承 snapshot-009 的 20479b254f0377e7cee022c6e5e4bcc02a9989d7，界面实现提交为 43ce7738e4e7c568aee2faba52217f4ebc633c41。

| 检查 | 实测结果 |
|---|---|
| 回归 | 144 passed，0 failed，0 skipped，0 deselected。新增 2 项只读投影测试，2 条第三方弃用提示。 |
| 代码检查 | Ruff 和格式通过。strict mypy 检查 packages、apps/api/src、scripts 共 58 个 Python 文件，0 个错误。pip check 无冲突，安全边界扫描 0 违规。沿用原锁文件。 |
| 原始 6 根日线 | 初始 10,000.00 USD，期末 9,721.70 USD，账本最大误差 0.00，2 笔交易。 |
| 数据与回测 | 独立断网副本在浏览器导入 CSV、JSON、Parquet，每份 45 条；筛选 4 根 K 线，核对悬停收盘、成交日期和成交价。合成实验 2 笔成交，期末 11,375.53 USD 与现金加持仓市值一致。 |
| 组合与风控 | 三资产各 25%，剩余现金 25%。硬仓位上限生效，过大订单的盘前预检被拦截。 |
| 本地模拟、研究、恢复 | SQLite 虚拟账户成交、对账、服务重启后状态一致。两个研究目标驱动不同策略的 Mock 提案，备份恢复 9 个文件，逐库比较与 Parquet 字节比对通过。 |
| 交互与视觉 | 15 个页面分别验收 390×844、768×1024、1280×800、1920×1080、2560×1440、3840×2160，共 90 个窗口与页面组合。检查页面可见、无横向页面溢出。复验深浅主题、主题持久化、手机抽屉、命令搜索、归档详情、参数预填、表格翻页与筛选，以及图表键盘提示、缩放。 |
| 错误与空状态 | 额外通过本地浏览器请求夹具返回空实验、空组合及估值 HTTP 503，确认页面解释原因。正常只读流程无写入请求、无外联和浏览器错误。 |
| 运行边界 | 当前云实例回环地址 127.0.0.1:8010。独立业务回归在只启用 loopback 的 Linux 网络命名空间执行，Chromium 未产生外部请求。 |

截图 dashboard-light.png、dashboard-dark.png、mobile.png、market.png、saved-backtest.png 来自运行中的本地服务，before-009.png 来自实际还原的 009。初次安装尚无实验时显示空状态。K 线和科学计算沿用现有实现。组合图显示最近优化的目标权重。账户总资产使用账本的平均成本和合成汇率，日内盈亏、实时行情和跨策略归因缺少数据源。

源码变更集中在 apps/web/static/ 的 app.js、core.js、charts.js、index.html、styles.css、glass.css、ui.js、workspace.js、equity-plot.js 以及 pages/page_{ops,overview,research,market}.js。后端 app.py 提供只读估值和月末净值投影，以及数据湖最近入库时间。新增回归在 tests/integration/test_workspace_views.py。

复验时对隔离副本使用 browser-harness.patch 适配历史浏览器脚本的元素选择器和证据路径，随后运行 evidence/setup/browser_acceptance.py。视图检查使用本目录 visual_acceptance.py。原始脚本保留。

Windows 原生、Safari/iOS、真实行情与实际模型未验收。正式 TASK-013 仍开放。下一步是在目标电脑验证安装、浏览器和缩放，并按授权接入合法历史数据。
