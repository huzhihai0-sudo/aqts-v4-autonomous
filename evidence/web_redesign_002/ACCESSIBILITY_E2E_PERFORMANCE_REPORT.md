# AQTS 无障碍、浏览器 E2E 与性能实测报告

> 本文件汇总真实 Chromium 156（Playwright 驱动）实测数据，原始日志见 `browser_logs/acceptance_summary.json`。

## 一、无障碍实测（`ACCESSIBILITY_REPORT`）

| 检测项 | 验收标准（Apple HIG / WCAG AA） | 实测结果 | 状态 |
| :--- | :--- | :--- | :--- |
| 浅色模式主标题对比度 | ≥ 4.5:1（大字 ≥ 3:1） | **15.46:1** (`#1D1D1F` on `#F5F5F7`) | **PASS** |
| 浅色模式次要文字对比度 | ≥ 4.5:1 | **7.91:1** (`#515154` on `#FFFFFF`) | **PASS** |
| 深色模式主标题对比度 | ≥ 4.5:1 | **17.32:1** (`#F5F5F7` on `#111113`) | **PASS** |
| 深色模式次要文字对比度 | ≥ 4.5:1 | **8.26:1 – 9.16:1** (`#B4B4BC` on `#1C1C1E`) | **PASS** |
| 移动端触控区域（768px / 390px） | ≥ 44×44 CSS px | **44.0 px**（实测所有可见 `.btn` / `.icon-btn` 最小高度） | **PASS** |
| 无标签图标按钮检查 | 0 个 | **0 个**（全部图标按钮含 `aria-label`） | **PASS** |
| 键盘导航与快捷键 | Skip Link、可见焦点、`Esc` 关弹窗、`Ctrl/Cmd+K` | 全项实测通过（`keyboard_cmdk_and_escape: PASS`） | **PASS** |
| 减少透明效果 / 减少动态效果 | 实体背景回退、禁动画 | 支持系统偏好 + 设置页手动开关，已截屏验证 `accessibility/reduced_transparency_dark.png` | **PASS** |
| 色觉差异适配 | 不单靠颜色表达涨跌 | 所有涨跌幅均附 `▲ +` / `▼ -` 与「绿涨红跌 / 红涨绿跌」切换 | **PASS** |

## 二、真实 Chromium 浏览器 E2E 验收（`WEB_BROWSER_E2E_REPORT`）

- **测试浏览器**：Chromium `156.0.8078.73`（Debian 12），Playwright 真实连接本地 FastAPI + uvicorn 后端。
- **断网 / 零外部网络请求实测**：监控全部网络请求，`external_requests = []`（**0 次外部请求**），`failed_requests = []`（**0 次 4xx/5xx**）。
- **控制台与运行时错误**：`console_errors = []`（0 条），`page_errors = []`（0 条）。
- **5 种分辨率无横向溢出验证**：
  - `1920×1080`：`scroll_width = 1920`, `overflow_x = false`
  - `1480×1000`：`scroll_width = 1480`, `overflow_x = false`
  - `1280×800`：`scroll_width = 1280`, `overflow_x = false`
  - `768×1024`：`scroll_width = 768`, `overflow_x = false`
  - `390×844`：`scroll_width = 390`, `overflow_x = false`
- **9 大业务闭环交互全部实测 PASS**：历史回测运行、数据湖 Dry Run 与正式 CSV 导入、3 策略对比与 IS/OOS 参数优化、组合权重优化、盘前风控校验、本地模拟下单/对账/KillSwitch 与人工解除二次确认、AI 研究（MOCK MODE）、调度作业创建/运行与 SHA-256 备份、`Ctrl+K` 命令面板与 `Esc` 关闭。

## 三、性能实测（`WEB_PERFORMANCE_REPORT`）

| 指标 | 实测数值 | 说明 |
| :--- | :--- | :--- |
| 首屏加载至完整交互（`networkidle` + 看板渲染） | **1,025.3 ms** | 含首次并发拉取 `/api/watchlist`、`/api/strategies`、`/api/status`、`/api/experiments`、`/api/diagnostics`、`/api/sim/account` |
| 13 页平均切换渲染耗时（含真实后端请求与图表绘制） | **310.9 ms** | 每次切换调用 `A.runCleanups()` 释放旧 Canvas 监听与 `ResizeObserver` |
| DOM 节点规模（典型页面） | **313 – 427 节点** | 轻量化原生 DOM，无框架虚拟 DOM 膨胀 |
| 玻璃模糊层数量 | **≤ 2 个常驻层**（侧栏 + 顶栏） | 严控 `backdrop-filter` 面积，避免 GPU 合成负担 |
| 静态资源外部依赖 | **0 KB** | 纯本地静态文件 |
