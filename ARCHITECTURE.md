# AQTS v4 架构说明（Architecture Guide）

本文档用通俗结构说明整个仓库的模块分工，方便二次开发与代码审计。

```text
aqts-v4-autonomous/
├── apps/
│   ├── api/src/aqts_api/          # FastAPI 后端服务
│   │   ├── app.py                 # 应用入口、基础行情/回测/策略接口
│   │   ├── routes_safety.py       # v4 安全底座 API（KillSwitch/风控策略/审计日志）
│   │   └── routes_v4.py           # v4 策略体检、AI决策、新闻适配器、策略实验室、趋势闸门
│   └── web/static/                # 零构建纯原生前端（无需 npm/webpack）
│       ├── index.html             # 单页入口
│       ├── core.js / app.js       # 路由与主导航（5个核心页面 + 高级折叠区）
│       └── pages/page_v4.js       # 概览 / AI决策记录 / 策略实验室 / 设置 / 日志
├── packages/
│   ├── core/                      # 基础类型（Market/Side/Signal/NormalizedBar）与本地状态库
│   ├── data_engine/               # Parquet 数据湖、港股每手股数表、美港股交易日历与质检
│   ├── strategy_engine/           # 16 个内置策略实现 + catalog_zh.py 逐代码中文百科
│   ├── backtest_engine/           # 事件驱动回测引擎（T+1开盘成交）、美港股成本滑点模型、绩效指标
│   ├── portfolio/                 # 多币种账本与 PIT 汇率转换
│   ├── governance_risk_os/        # 独立硬风控层与 safety_foundation.py（纸面锁/熔断/不可篡改审计）
│   ├── research_os/               # strategy_health.py（多标的体检）、ai_decision_engine.py、strategy_lab_v4.py
│   ├── trading_os/                # 本地模拟撮合引擎
│   └── broker_adapters/           # 券商只读与模拟通道协议
├── scripts/
│   └── backfill_longbridge_history.py  # 长桥 5 年+ 前复权日线分页补全工具
└── tests/
    └── unit/
        ├── test_stage1a_zero_trades_and_hk_lot.py  # 0成交显示"—"与港股整手测试
        ├── test_stage1c_safety_foundation.py       # 全部硬风控、熔断、KillSwitch、不可篡改审计测试
        └── test_v4_full_acceptance.py              # 防提示词注入、沙箱拦截、一次性验证集、前向重置测试
```

## 核心数据与安全流向

```text
[历史前复权行情 Parquet] ──► [策略 / AI 决策] ──► (仅输出建议订单 OrderProposal)
                                                        │
                                                        ▼
                                            [独立硬风控层 SafetyGatekeeper]
                                            ├─ TRADING_MODE=paper 校验
                                            ├─ KillSwitch / 单日亏损熔断
                                            ├─ 白名单 / 做空开关 / 无杠杆校验
                                            ├─ 单票与总仓上限 / 超额自动缩减
                                            └─ 默认 dry_run=True（仅记录不下单）
                                                        │
                                                        ▼
                                            [不可篡改审计日志 ImmutableAuditStore]
                                            (SQLite防改删触发器 + SHA-256哈希链)
```
