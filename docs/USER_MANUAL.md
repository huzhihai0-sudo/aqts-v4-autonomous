# AI 自主量化交易系统 — 用户使用手册（v3.0-offline-ready）

## 1. 快速启动（本地离线）
1. 安装依赖：`bash scripts/install_local.sh`
2. 环境检测：`bash scripts/check_env.sh`
3. 启动本地研究控制中心：`bash scripts/start_web.sh`（默认仅监听 `http://127.0.0.1:8000`，零外部 CDN 依赖）
4. 停止服务：`bash scripts/stop_web.sh`

## 2. 核心功能导览
- **17 页中文控制中心**：覆盖系统总览、金融数据中心、自选股池、K 线与 12 项指标分析、13 类策略研究、历史回测中心、多策略比较、投资组合分析、交易复盘、风险分析、15 类数据质量巡检、AI 研究中心、实验历史、研究报告中心、系统设置与任务状态。
- **命令行回测演示**：`python scripts/run_backtest_demo.py --symbol SYN_DEMO.US --strategy sma_crossover --cash 100000.00 --cost-mode BASE`
- **安全边界提示**：当前所有数据标明 `SYNTHETIC`，模拟账户标明 `LOCAL SIMULATION`，严禁连接真实券商或提交实盘订单。
