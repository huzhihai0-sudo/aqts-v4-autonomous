# apps/web — AQTS Liquid Glass Quantitative Research Terminal

纯本地离线、零 CDN 的专业中文量化研究与本地模拟终端，基于 Apple Human Interface Guidelines 与克制的 Liquid Glass 分层材质设计，由 `apps/api/src/aqts_api/app.py` 挂载提供服务。

## 目录结构

```text
apps/web/static/
├── index.html          # 语义化三层 macOS 工作台外壳（含 Skip Link / Modal / Cmd+K 命令面板）
├── styles.css          # 主样式表入口
├── design-tokens.css   # Apple HIG 色彩、字体、间距、圆角、Liquid Glass 与无障碍令牌
├── layout.css          # 桌面三层工作台 + 移动端抽屉响应式布局
├── components.css      # 统一组件样式与交互状态（含 44x44 移动端触控下限）
├── icons.js            # 零外联本地 SVG 矢量图标库（无 Emoji、无 Apple 专有图标）
├── core.js             # 状态管理、API 封装、中文错误翻译、数据来源/币种格式化、弹窗与偏好
├── charts.js           # 原生 HTML5 Canvas 2D 高清交互图表（K线/成交量/MA/布林/SR/MACD/RSI/买卖点/净值回撤）
├── app.js              # Hash + data-page 路由、侧边栏折叠、全局工具栏、快捷键
└── pages/
    ├── page_overview.js  # 总览看板、净值与回撤多对比、交易复盘账本（含 CSV 导出）
    ├── page_market.js    # 专业金融图表工作区 + 右侧检查器
    ├── page_research.js  # 金融数据中心、历史回测工作台、策略研究与优化
    └── page_ops.js       # 投资组合、风险管理、本地模拟 OMS、AI研究中心(MOCK)、调度备份、系统设置
```

## 本地验证

```bash
node --check apps/web/static/*.js apps/web/static/pages/*.js
pytest -v
python scripts/security_audit.py
```

## Snapshot 010

首页、策略目录和日志使用 workspace.js，表格与指标卡使用 ui.js，净值范围与键盘操作使用 equity-plot.js。glass.css 在共享的 009 主题令牌上加入玻璃组件。page_overview.js 继续负责多回测对比与交易复盘。原生行情图位于 charts.js。
