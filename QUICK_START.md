# 快速上手指南（Quick Start）

## 1. 本地零配置启动（无需任何 API Key）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install fastapi uvicorn pydantic pyarrow httpx pytest

export TRADING_MODE=paper
export PYTHONPATH="packages/core/src:packages/data_engine/src:packages/strategy_engine/src:packages/backtest_engine/src:packages/portfolio/src:packages/governance_risk_os/src:packages/research_os/src:packages/trading_os/src:packages/broker_adapters/src:apps/api/src"
python -m uvicorn aqts_api.app:create_app --factory --host 127.0.0.1 --port 8010
```

访问 `http://127.0.0.1:8010` 即可使用内置示例数据进行回测、查看 16 个策略中文说明与测试风控闸门。

## 2. 接入 AI 模型与新闻来源

1. 打开左侧 **「设置」** 页面。
2. 在 **AI 模型接入** 填入 OpenAI 兼容地址、模型名与 API Key（或选择 Anthropic / Webhook），点击 **「测试连接」**。
   - 密钥仅加密保存在服务端本地数据库，前端只展示末四位。
3. 在 **新闻与搜索来源** 添加 Tavily、Brave Search、Serper、NewsAPI 或 RSS 订阅地址，支持单独启用/停用与测试连接。
4. 注意：**依赖大模型读新闻的策略不可用历史回测验证**（存在训练数据泄露），请通过前向 `dry-run` 逐步积累至少 100 次决策样本后再评估质量。

## 3. 对接长桥模拟账户（可选，仅限纸面模拟）

1. 在长桥开放平台申请**模拟账户（Paper Trading）** API Key。
2. 配置环境变量（不要提交进 git）：
   ```bash
   export LONGBRIDGE_PAPERTRADING=true
   export LONGBRIDGE_APP_KEY="your_app_key"
   export LONGBRIDGE_APP_SECRET="your_app_secret"
   export LONGBRIDGE_ACCESS_TOKEN="your_access_token"
   ```
3. 如需拉取 5 年以上前复权历史日线，可使用 `scripts/backfill_longbridge_history.py`。

## 4. 公网部署安全建议

- 后端默认只监听 `127.0.0.1:8010`，公网暴露前**务必**在 Nginx/Caddy 或 Cloudflare Access 配置登录鉴权（如 HTTP Basic Auth）。
- 可选开启应用层 Token 鉴权：设置环境变量 `AQTS_API_ROLE_TOKENS='{"your-strong-token":"admin"}'`。
