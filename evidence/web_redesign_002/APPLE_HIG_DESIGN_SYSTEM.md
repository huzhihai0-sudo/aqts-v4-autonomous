# AQTS Apple HIG / Liquid Glass Design System (`APPLE_HIG_DESIGN_SYSTEM.md`)

- **设计名称**：AQTS — Liquid Glass Quantitative Research Terminal
- **开源设计规范来源**：`https://github.com/dickwu/apple-design-skill`
- **实际使用提交**：`ab027f02f51572fcf494cbc182dd26b888a1d2bd`（2026-11-27，MIT License，Copyright (c) 2026 Peilin Wu）
- **参考官方规范**：Apple Human Interface Guidelines (`accessibility.md`, `color.md`, `typography.md`, `layout.md`, `liquid-glass.md`, `materials.md`, `dark-mode.md`, `motion.md`, `icons.md`, `buttons.md`, `sidebars.md`, `toolbars.md`, `charting-data.md`, `entering-data.md`, `generative-ai.md`, `loading.md`)
- **实现文件**：`apps/web/static/design-tokens.css`、`layout.css`、`components.css`、`icons.js`

## 1. 两层材质纪律（Layer Discipline）

遵循 `liquid-glass.md › The two layers` 与 `materials.md › Liquid Glass`：
- **功能控制层（Liquid Glass）**：仅用于左侧导航栏（`.glass-sidebar`）、顶部全局工具栏（`.glass-toolbar`）、浮动图表控制条（`.glass-chart-bar`）、模态确认框与命令面板（`.glass-modal`）、Toast 提示（`.glass-toast`）。参数为 `backdrop-filter: blur(24px) saturate(1.4)` + 半透明填充 + 1px 细边框与顶部高光。
- **内容数据层（Opaque Surfaces）**：主卡片（`.card`）、KPI 卡片（`.metric-card`）、Canvas 金融图表（`.chart-surface`）、数据表格（`.table-wrap`）全部采用不透明实体背景，确保高密度金融数字与 K 线最高可读性，杜绝“卡片全糊”与多层模糊叠加。
- **降级与无障碍回退**：提供 `@supports not (backdrop-filter: blur(1px))` 实体回退、`prefers-reduced-transparency: reduce` 媒体查询、设置页手动「减少透明效果」开关、`prefers-contrast: more` 高对比边框增强与 `prefers-reduced-motion: reduce` 动画降级。

## 2. 色彩与金融语义令牌

| 角色 | 浅色模式 | 深色模式 | 实测对比度 / 说明 |
| :--- | :--- | :--- | :--- |
| 页面背景 `--bg-page` | `#F5F5F7` | `#111113` | Apple macOS 视觉基色 |
| 主内容面 `--bg-surface` | `#FFFFFF` | `#1C1C1E` | 不透明内容层 |
| 次级内容面 `--bg-surface-secondary` | `#F0F0F4` | `#252527` | 表头、读数条、分段控件底槽 |
| 主文字 `--text-primary` | `#1D1D1F` | `#F5F5F7` | 实测 15.46:1（浅）/ 17.32:1（深） |
| 次文字 `--text-secondary` | `#515154` | `#B4B4BC` | 实测 7.91:1（浅）/ 8.26:1（深），远超 4.5:1 |
| 强调色 `--accent` / `--accent-bg` | `#0066CC` / `#007AFF` | `#409CFF` / `#0A84FF` | 仅限主操作按钮与激活态，遵守 `buttons.md` 每视图 1–2 个主按钮约束 |
| 金融涨跌 `--color-up` / `--color-down` | `#137A3A` / `#C92A2A` | `#32D74B` / `#FF5A52` | 支持「绿涨红跌 / 红涨绿跌」一键切换，且所有涨跌幅均配 `▲ +` / `▼ -` 符号（不单靠颜色） |

## 3. 排版、间距、圆角与动效

- **原生系统字体栈**：`-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`（零在线字体、零专有字体分发）。
- **等宽金融数字**：所有表格、KPI、图表面板强制 `font-variant-numeric: tabular-nums`。
- **4px 基准间距**：`4 / 8 / 12 / 16 / 20 / 24 / 32 / 48px`。
- **一致圆角层级**：小控件 `8px`、普通卡片 `12px`、主面板 `16px`、弹窗 `20px`、分段控件 `999px` 胶囊形。
- **克制交互动效**：`140–240ms cubic-bezier(0.2, 0.8, 0.2, 1)`，实时行情/风险提示无干扰动画。
