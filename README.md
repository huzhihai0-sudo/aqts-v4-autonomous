# AQTS v4 — AI 自主研究与模拟交易系统

> **核心理念**：系统的核心价值不是“保证赚钱”，而是**用严格规则筛掉跑不赢买入持有（`buy_and_hold`）的策略**，只留下在扣除真实手续费与滑点后、经得起样本外与前向时间检验的策略。

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)
[![Trading Mode](https://img.shields.io/badge/Trading_Mode-PAPER_ONLY-orange.svg)](#硬性安全底座)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

---

## 一、这个项目能做什么？

AQTS v4 是一套面向美股与港股的**本地优先（Local-First）量化研究与自主模拟交易系统**，特点是界面极简、决策可追溯、风控硬隔离：

1. **极简 5 页面中文控制台**：
   - **概览**：账户总净资产与持仓（港币/美元自动统一折算）、净值曲线叠加买入持有基准、系统状态、自动交易总开关（默认 `dry-run`），以及最显眼的**一键停止自动交易（KillSwitch）**。
   - **AI 决策记录**：记录每次 AI 决策的时间、标的、动作、置信度、理由、引用新闻链接、风控裁决和 1/5/20 日后验胜率统计（样本不足 100 次明确提示）。
   - **策略实验室**：16 个内置策略的逐代码中文百科（含真实默认参数与不可用标记）、30+ 只股票多标的样本外（OOS）策略体检、以及 AI 策略四道关卡研究流水线。
   - **设置**：AI 模型接入（OpenAI 兼容 / Anthropic / Webhook）、可插拔新闻搜索适配器（Tavily / Brave / Serper / NewsAPI / RSS）、硬性风控参数、做空开关、每日 AI 调用预算。
   - **日志**：基于 SQLite 触发器防改删 + SHA-256 哈希链的不可篡改安全审计日志。
2. **严谨的回测与策略体检**：
   - 严格遵守 **T 日收盘出信号 → T+1 开盘成交**，禁止前视偏差。
   - 扣除美股/港股真实手续费、印花税与滑点；港股严格按每手股数向下取整，资金不足 1 手明确拦截，**0 笔成交一律显示“—”而非虚假的 0.00%**。
   - 支持前复权历史日线（拆股前后价格连续）。
   - 多标的样本外体检自动记录累计试验次数 `N`，试验越多，夏普超额门槛按公式自动收紧，防止过拟合。
3. **AI 策略研究实验室（四道关卡 + 三段数据隔离）**：
   - 数据自动切分为：开发集（65%）→ 一次性锁定验证集（35%，同一策略禁止重复使用）→ 前向模拟盘（默认 90 天，最低 30 天，期间修改代码自动重置计时）。
   - 只有扣除成本后在风险调整收益与最大回撤两项上**同时跑赢买入持有**的策略才会标为“通过”。

---

## 二、硬性安全底座（全部在代码层强制执行）

| 编号 | 安全约束 | 代码实现位置 |
|---|---|---|
| A | **只允许模拟账户**：`TRADING_MODE=paper` 硬锁，非模拟账户直接冻结并报警 | `packages/governance_risk_os/src/aqts_risk/safety_foundation.py` |
| B | **AI 不可修改核心模块**：风控、回测、成本滑点、评分、下单模块禁止 AI 写入 | `PROTECTED_CORE_MODULES` + `assert_ai_write_allowed()` |
| C | **独立硬风控层**：单票上限、总仓上限、单笔超额自动缩减、每日下单次数、单日亏损熔断、白名单、禁用杠杆 | `SafetyGatekeeper.evaluate_proposal()` |
| D | **做空独立开关**：默认关闭，开启后受独立做空仓位上限约束 | `SafetyPolicyConfig.allow_short` |
| E | **持久化 KillSwitch**：一键停止一切下单，重启不丢失，需人工确认解除 | `SafetyGatekeeper.trigger_kill_switch()` |
| F | **默认 `dry-run`**：只记录不下单，需人工在设置中显式开启模拟盘下单 | `SafetyPolicyConfig.dry_run = True` |
| G | **不可篡改审计日志**：SQLite `BEFORE UPDATE/DELETE` 触发器 + SHA-256 哈希链 | `ImmutableAuditStore` |
| H | **提示词防注入**：外部新闻放入 `<<<UNTRUSTED_EXTERNAL_NEWS_DATA>>>` 隔离块 + 注入规则拦截 | `packages/research_os/src/aqts_research/ai_decision_engine.py` |
| I | **沙箱隔离**：AST 白名单 + 空环境变量 + CPU/内存限制 + 支持内核网络命名空间（`unshare -n`）与低权限用户 | `packages/research_os/src/aqts_research/strategy_lab_v4.py` |

---

## 三、3 分钟本地快速启动

### 1. 环境准备
需要 **Python 3.12+**。

```bash
git clone https://github.com/huzhihai0-sudo/aqts-v4-autonomous.git
cd aqts-v4-autonomous
python3 -m venv .venv
source .venv/bin/activate
pip install fastapi uvicorn pydantic pyarrow httpx pytest
```

### 2. 配置环境变量（可选，不配也能用本地示例数据直接跑）

```bash
cp .env.example .env
# 默认 TRADING_MODE=paper，所有 API Key 请在启动后通过网页「设置」页面加密保存，或通过环境变量注入
```

### 3. 启动服务

```bash
export TRADING_MODE=paper
export PYTHONPATH="packages/core/src:packages/data_engine/src:packages/strategy_engine/src:packages/backtest_engine/src:packages/portfolio/src:packages/governance_risk_os/src:packages/research_os/src:packages/trading_os/src:packages/broker_adapters/src:apps/api/src"
python -m uvicorn aqts_api.app:create_app --factory --host 127.0.0.1 --port 8010
```

打开浏览器访问：`http://127.0.0.1:8010`

### 4. 运行自动化验收测试

```bash
PYTHONPATH="packages/core/src:packages/data_engine/src:packages/strategy_engine/src:packages/backtest_engine/src:packages/portfolio/src:packages/governance_risk_os/src:packages/research_os/src:packages/trading_os/src:packages/broker_adapters/src:apps/api/src" \
pytest -v tests/unit/test_stage1a_zero_trades_and_hk_lot.py \
          tests/unit/test_stage1c_safety_foundation.py \
          tests/unit/test_v4_full_acceptance.py
```

---

## 四、延伸文档

- [ARCHITECTURE.md](ARCHITECTURE.md)：目录结构、模块职责与核心数据流说明
- [QUICK_START.md](QUICK_START.md)：详细安装、长桥模拟账户对接、历史前复权数据拉取与常见问题

---

## 免责声明

本项目仅供量化研究、教学与**纸面模拟（Paper Trading）**使用，不构成任何投资建议，且代码层强制禁止连接实盘账户。使用者需自行承担合规与研究风险。
