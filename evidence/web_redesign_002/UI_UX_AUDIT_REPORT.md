# AQTS 前端 UI/UX 审计与修复迭代报告（`UI_UX_AUDIT_REPORT.md`）

- **审计对象**：Snapshot 008 原前端（`apps/web/static/`，918 行）+ Codex 未完成分支 `web/rewrite-001`（`5739467`）+ 重构第 1 轮真实 Chromium 渲染截图
- **审计方法**：遵循 `apple-design-skill/SKILL.md` 五大透镜（Accessibility、Platform Conventions、Visual Design & Craft、Interaction、Content & Writing）与真实 Chromium 156 渲染核查

## 一、旧版（Snapshot 008）与 Codex 分支差异核查

1. **Snapshot 008 原前端主要问题**：
   - **[HIGH] 侧边栏使用 Emoji 图标**（`📊/🗄️/📈/⚡...`）：违反 `icons.md` 一致性矢量图标要求。
   - **[HIGH] K 线图缺少交互与指标联动**：原 `charts.js`（108 行）仅绘制静态基础蜡烛图与单条 RSI 线，无滚轮缩放、拖拽平移、十字光标、MACD、布林带、支撑阻力、成交点叠加与右侧检查器。
   - **[MEDIUM] 导航扁平无分组、缺少全局工具栏与命令搜索**：10 个页面平铺无业务分层；缺少市场筛选、涨跌配色切换与移动端抽屉。
   - **[HIGH] 破坏性操作缺少二次确认弹窗**：KillSwitch、解除 KillSwitch、取消作业直接一键触发，违反 `modality.md` 与 `alerts.md` 不可逆/高风险操作确认原则。
2. **Codex `web/rewrite-001` 分支核查结论**：
   - **可复用优势**：模块化前端结构、原生 Canvas 2D K线+MACD+RSI 联动引擎、中文可操作错误翻译、多回测对比、交易明细 CSV 导出、深浅色与涨跌配色切换。
   - **不可直接覆盖原因**：该分支基于第三轮审计代码而非 Snapshot 008，且删除了任务调度与一键备份页、将投资组合与本地模拟盘降级为只读。
   - **整合策略**：严格以 Snapshot 008（`97706ce`）为唯一代码基线，零修改后端金融引擎，完整保留调度/备份/组合优化/本地模拟 OMS/风控预检/AI研究(MOCK)，同时将 Codex 优秀的图表交互、多回测对比、交易复盘与中文错误翻译融合升级为 Apple HIG / Liquid Glass 架构。

## 二、重构第 1 轮真实浏览器截图审查与第 2 轮修复闭环

| 编号 | 严重度 | 位置 | 审查发现（实测证据） | HIG 依据 | 修复方案 | 复测验证结果 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| AUD-01 | **HIGH** | `mobile/market_390x844.png` | 390px 移动端顶部工具栏不换行导致横向溢出（`scrollWidth=583 > 390`） | `layout.md › Adaptability` | 工具栏分组开启 `flex-wrap: wrap`、`#global-origin-badge` 截断、移动端搜索框 `width:100%` | **FIXED**：复测 `scrollWidth=390 == innerWidth`，`overflow_x=false` |
| AUD-02 | **HIGH** | `after_light/dashboard.png` | 数据导入后 `origin_tag` 变为 `PARQUET_LAKE+SYNTHETIC`，KPI 卡片 1 文字溢出 | `layout.md › Visual hierarchy` | `.metric-card` 加 `min-width:0; overflow:hidden`，移除重复胶囊标签，字号改为 `clamp(1rem, 1.35vw, 1.35rem)` | **FIXED**：卡片整齐换行无溢出 |
| AUD-03 | **MEDIUM** | `components.css` | 全局搜索框放大镜图标与占位符“搜索”重叠（CSS 级联覆盖 `padding-left`） | `search-fields.md` | 提高 `.search-field input[type="search"]` 优先级并设 `padding-left: 34px` | **FIXED**：图标与文字间距清晰 |
| AUD-04 | **MEDIUM** | `charts.js` (`390x844`) | 窄屏 K 线 X 轴固定绘制 6 个日期标签导致重叠与右边缘裁切 | `charting-data.md` | 按 `plotW / 92` 动态计算刻度数并左右边界对齐 | **FIXED**：390px 显示 2 个清晰日期，桌面显示 6 个无裁切 |
| AUD-05 | **LOW** | `core.js` | 连续操作触发 7+ 条 Toast 堆叠遮挡右下角表格 | `feedback.md` | 限制 Toast 栈最多同时显示 2 条，持续时间调整为 `2400ms` | **FIXED**：最多仅保留最新 2 条 |
