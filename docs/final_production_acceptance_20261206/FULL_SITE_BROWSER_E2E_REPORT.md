# AQTS 全站浏览器 E2E 与自定义策略验收报告

- **验收日期**: 2026-12-06 (Sunday)
- **测试工具**: Playwright + Headless Chromium (`/root/.gemini/antigravity/scratch/aqts_browser_venv/bin/python`)
- **测试范围**:
  1. 公网域名 HTTPS (`https://aqts.quoriva.eu.cc/`) 鉴权行为
  2. 线上只读 UI (`http://127.0.0.1:8010/`) 全路由与响应式视口检查
  3. 隔离环境 (`http://127.0.0.1:18020/`, 独立临时状态目录 + 真实 Parquet/FX 只读副本) 交互式 UI 操作、负向校验、自定义策略 DSL 全生命周期与 10 类策略真实回测

---

## 1. 公网域名与线上只读浏览器走查

| 检查项 | URL / 路由 | 状态 | 实测结果 | 证据截图 |
|---|---|---|---|---|
| 公网 HTTPS 入口 | `https://aqts.quoriva.eu.cc/` | PASS | 正确拦截未认证访问，返回 HTTP `401` Basic Auth 质询（反向代理双层防护有效） | `screenshots/prod_https_401.png` |
| 线上只读 `#/data_lake` | `http://127.0.0.1:8010/#/data_lake` | PASS (含数据异常告警) | 显式等待加载耗时 `2557.1 ms`；渲染 `152` 行标的；页面顶部准确提示「发现异常（已校验 1036 个 Parquet 文件）」；`overflowX = false`；刷新重载后 Hash 路由 `#/data_lake` 保留 | `screenshots/live_data_lake.png` |
| 线上只读其余 9 个路由 | `dashboard`, `ai_decisions`, `strategy_lab`, `settings`, `logs`, `market`, `backtest`, `equity`, `trades` | PASS | 全部渲染成功，`console.error = 0`、`pageerror = 0`、`HTTP >= 500 = 0` | `screenshots/live_*.png` |
| 响应式三端视口 | Desktop (`1440x900`), Tablet (`768x1024`), Mobile (`390x844`) | PASS | 三种视口均无横向溢出 (`overflow_x = false`) | `screenshots/live_dashboard_*.png` |

---

## 2. 隔离实例 (`127.0.0.1:18020`) 交互式 UI 实测

- **全站 10 路由遍历**: 全部成功渲染（`text_len` 316~2447 字符），`overflow_x = false`，`console.error = 0`、`pageerror = 0`、`HTTP 5xx = 0`。
- **金融图表工作区 (`#/market`)**: 选择 `NVDA.US` 并点击加载按钮 `#btn-mkt-load`，触发放大 `#btn-zoom-in`，右侧检查器 `#mkt-inspector-body` 渲染 `436` 字符实时元数据与指标读数（截图：`screenshots/iso_market.png`）。
- **策略实验室 (`#/strategy_lab`)**: 完整展示 16 个内置策略百科与真实默认参数；点击 `#v4-btn-toggle-ai-lab` 按钮文字由「暂停 AI 研究」切换为「恢复 AI 研究」并可切回（截图：`screenshots/iso_strategy_lab.png`）。
- **金融数据中心 (`#/data_lake`)**: 搜索框 `#lake-sym-search` 输入 `NVDA` 后表格实时过滤为 `1` 行；点击 `#btn-imp-preview` (Dry Run 预览) 正常渲染质量检查结果（截图：`screenshots/iso_data_lake.png`）。
- **历史回测工作台 (`#/backtest`)**:
  - **负向拦截**: 仓位上限 `#bt-cap` 输入 `2` 后点击运行，界面明确拦截并提示「仓位上限须大于 0 且不超过 1」；
  - **正向运行**: 选 `NVDA.US` + `sma_crossover` (`2025-01-02` ~ `2026-12-04`) 点击运行后完整渲染 KPI 指标卡、净值曲线、成交账本与导出入口（截图：`screenshots/iso_backtest.png`）。

---

## 3. 自定义策略平台 DSL (`aqts-dsl-v1`) 全生命周期验证

基于真实后端接口 `/api/custom-strategies` 实测完整 CRUD、版本钉扎、导出导入及安全防御：

| 验证项 | 操作与输入 | 结果 | 实测输出摘要 |
|---|---|---|---|
| 创建与读取 (`POST`/`GET`) | 创建 `P5_01_Single_MA` (`CLOSE > SMA(20)`) | PASS | HTTP `200`, `strategy_id=cs-f431ab2a79`, `@v1` |
| 更新版本 (`PUT`) | 修改描述并调整 `position_weight: 0.80 -> 0.60` | PASS | HTTP `200`, `current_version=2`, `versions` 返回 2 个历史版本 |
| 历史版本钉扎回测差异 | 分别以 `custom:cs-f431ab2a79@v1` 与 `@v2` 运行相同区间回测 | PASS | `@v1 final_nav = 89823.76`, `@v2 final_nav = 94113.10`（版本隔离生效） |
| 导出与再导入 (`GET /export` -> `POST`) | 导出 `@v1` (`aqts-strategy-export-v1`) 并以新名称重新导入 | PASS | HTTP `200`, 生成新 ID `cs-a96f4206c2` |
| 克隆与删除 (`POST /duplicate` -> `DELETE`) | 克隆为 `P5_01_Cloned` 后删除 | PASS | HTTP `200`, 克隆 ID `cs-96fec23820` 成功创建并删除 |
| 代码注入/沙箱逃逸拦截 | 策略名称填入 `__import__('os').system('id')` | PASS | 被 `_check_safe_text` / Pydantic 拒绝，返回 HTTP `422`（零 `eval`/`exec` 执行路径） |
| 多策略对比 (`/api/backtests/compare`) | 对比 `buy_and_hold`, `sma_crossover`, `rsi_mean_reversion` | PASS | HTTP `200`, 返回 `3` 组可比绩效 |
| 参数网格优化 (`/api/optimize/params`) | `max_budget=6` vs `max_budget=24` (`sma_crossover`, 12组网格) | PASS | `budget=6` 精确拦截 (`400: Grid size 12 exceeds budget 6`); `budget=24` 返回 `200` (`trials_executed=12`, 最优 `{fast:5, slow:30}`, IS=`29.7300%`, OOS=`-14.9047%`) |

---

## 4. 十类策略扩展验证（真实 Parquet 日线 `2025-01-02` ~ `2026-12-04`, `CostMode.BASE`）

| 序号 | 策略类型 | 标的 / 市场 | 状态 | 委托笔数 (`orders`) | 平仓交易 (`closed`) | Final NAV | Sharpe | MaxDD (%) | 特殊断言 |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| 01 | 单均线 (`CLOSE vs SMA20`) | `NVDA.US` | PASS | 228 | 28 | 89,823.76 USD | -0.1499 | -26.7201% | 两次引擎运行订单与净值完全一致 |
| 02 | 双均线交叉 (`SMA10 x SMA30`) | `NVDA.US` | PASS | 18 | 9 | 118,199.39 USD | 0.4809 | -17.9349% | 确定性重复运行一致 |
| 03 | RSI 均值回归 (`RSI14 <35 / >65`) | `AAPL.US` | PASS | 96 | 4 | 120,832.75 USD | 0.6949 | -23.1952% | 确定性重复运行一致 |
| 04 | 布林带突破 (`BOLL 20,2`) | `TSLA.US` | PASS | 238 | 7 | 89,667.83 USD | -0.2912 | -23.4412% | 确定性重复运行一致 |
| 05 | MACD 动量 (`12,26,9 + HIST>0`) | `NVDA.US` | PASS | 257 | 18 | 79,413.52 USD | -0.4933 | -27.4388% | 确定性重复运行一致 |
| 06 | 量价突破 (`ROC10>2 + VOL>1e8`) | `NVDA.US` | PASS | 228 | 19 | 98,511.36 USD | 0.0622 | -23.9890% | 确定性重复运行一致 |
| 07 | 多周期趋势代理 (`EMA10/40 + ROC20`) | `AAPL.US` | PASS | 158 | 9 | 109,223.86 USD | 0.3798 | -15.3783% | **架构差异说明**: `aqts-dsl-v1` 仅支持 D1 日线指标（`OperandSpec` 无周期字段），真正多时间框架逻辑位于内置 `multi_timeframe_trend`（同批跑通，NAV `95,448.66`） |
| 08 | 止盈止损风控 (`SL 5% / TP 15%`) | `TSLA.US` | PASS | 457 | 118 | 73,552.58 USD | -1.3924 | -29.9282% | 权重 `0.50` 与止盈止损生效 |
| 09 | 港股整手约束 (`700.HK`) | `700.HK` (`HK`) | PASS | 206 | 12 | 427,328.77 HKD | -0.3323 | -29.7718% | 全部 `700.HK` 订单数量严格为 `100` 股整数倍 (`True`) |
| 10 | 美港跨市场组合 (`NVDA.US + 700.HK`) | `US + HK` (`strict_pit_fx=True`) | PASS | 517 | 28 | 447,115.27 USD | -0.2636 | -26.6803% | 加载 ECB 499 条 PIT 汇率，港股严格 `100` 股整数倍 |

---

## 5. 结论与遗留边界

- **前端 E2E 结论**: **PASS**（公网 401 鉴权、线上全路由、三端响应式、`18020` 交互走查及错误边界提示均通过，零控制台/未捕获 JS/5xx 报错）。
- **自定义策略结论**: **PASS（含已知设计边界）** — 10 类策略均在隔离环境完成创建与真实历史回测（`200`），CRUD/版本/导出导入/注入防御/网格预算保护/确定性复现全部通过；明确记录 `aqts-dsl-v1` 当前仅面向 D1 日线指标、且首次测试 `#/data_lake` 时因 `/api/data/lake/symbols` 每次全量校验 `1,036` 个文件耗费约 `2.56s`（交互延迟提示，无报错）。
