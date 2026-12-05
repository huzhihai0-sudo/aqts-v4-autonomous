# AQTS 可复用前端组件库说明（`WEB_COMPONENT_LIBRARY.md`）

全部组件采用原生 HTML5 + CSS Variables + 模块化 JS 实现，零第三方 UI 框架依赖、零外部 CDN，支持 Hover / Active / Focus (`:focus-visible`) / Disabled / Loading / Error / Selected 完整状态。

| 组件名称 | CSS / JS 入口 | 层次与职责 |
| :--- | :--- | :--- |
| `GlassSidebar` | `.glass-sidebar` (`layout.css`, `app.js`) | 功能控制层（Liquid Glass）；4 业务分组导航，桌面支持 `[` 折叠（236px ↔ 68px），移动端自动转为抽屉 |
| `GlassToolbar` | `.glass-toolbar` (`layout.css`, `app.js`) | 功能控制层（Liquid Glass）；全局状态胶囊、标的搜索、`Cmd/Ctrl+K`、市场筛选、日期预设、配色与主题切换 |
| `MetricCard` | `.metric-card` (`components.css`) | 内容数据层（不透明）；等宽数字 `tabular-nums`，自动换行防溢出，涨跌配方向图标 |
| `FinancialChart` | `AQTSCharts.createKlineView` / `createEquityView` (`charts.js`) | 高清 DPR 原生 Canvas 2D；K线/成交量/MA/布林/SR/MACD/RSI/买卖点、缩放/平移/十字光标、`destroy()` 资源回收 |
| `DataTable` | `.table-wrap > table.data-table` (`components.css`) | 独立横向滚动容器、吸顶表头、数值右对齐等宽数字 |
| `StatusIndicator` | `.status-pill` + `.status-dot` (`components.css`) | `ok / warn / danger / info / neutral` 语义胶囊与状态点 |
| `SegmentedControl` | `.segmented-control > .segmented-btn` | Apple 胶囊形分段控件（周期、图高、主题、涨跌配色） |
| `SearchField` | `.search-field` | 带矢量放大镜图标与 `⌘K` 键帽提示的搜索框 |
| `ConfirmationDialog` | `AQTS.confirmDialog()` (`core.js`) | Liquid Glass 模态确认框；用于 KillSwitch、人工解除与取消作业，支持 `Esc` 关闭与焦点恢复 |
| `CommandPalette` | `#cmd-modal` (`app.js`) | `Cmd/Ctrl+K` 全局页面与标的快速跳转面板 |
| `Toast` | `AQTS.toast()` (`core.js`) | 玻璃材质轻量提示，上限 2 条防止堆叠遮挡 |
| `EmptyState / LoadingState / ErrorState` | `AQTS.emptyState / loadingState / errorState` | 诚实空态、不确定进度条（不伪造百分比）、中文可操作错误提示 |
| `LocalSVGIconSet` | `AQTSIcons.icon(name, size)` (`icons.js`) | 24 个统一 1.8px 描边本地矢量图标，零 Emoji、零 `http://` 命名空间 |
