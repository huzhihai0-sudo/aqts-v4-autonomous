# AQTS V2 — 13 Open-Source Projects Install & Integration Matrix (`OPEN_SOURCE_INSTALL_MATRIX.md`)

> **更新日期 (UTC):** `2026-12-05T11:59Z`  
> **状态术语严格区分：**  
> `SOURCE_CLONED` != `ISOLATED_INSTALLED` != `POC_PASSED` != `ADAPTER_IMPLEMENTED` != `STAGING_ENABLED` != `PRODUCTION_RUNTIME_ENABLED` != `CORE_PATH_ENABLED`。  
> **持久化研究根目录:** `/opt/aqts-research/`（源码 `/opt/aqts-research/opensource/`，新修独立环境 `/opt/aqts-research/isolated_envs/`，锁文件 `/opt/aqts-research/locks/`）。

| # | 项目 (`slug`) | 上游 Commit / Tag | 许可证 | 独立环境安装 (`ISOLATED_INSTALLED`) | 最小 PoC (`POC_PASSED`) | 统一适配器 (`ADAPTER_IMPLEMENTED`) | `STAGING_ENABLED` | `PROD_RUNTIME_ENABLED` | `CORE_PATH_ENABLED` | 最终定级与理由 |
|---:|---|---|---|---|---|---|---|---|---|---|
| 1 | **`backtrader`** | `b853d7c` / `1.9.74.123-55` (`1.9.78.123`) | `GPL-3.0` | `true` | `true` | **`true`** (`BacktraderSubprocessAdapter`) | `false` | `false` | `false` | **`PASS`（隔离回测裁判）**：GPL-3.0 子进程隔离，实测 45 日回测 `final_nav=117602.81` |
| 2 | **`vnpy`** | `c6e231ca` / `4.5.0` | `MIT` | `true`（无 GUI 核心） | `true` | **`true`** (`VnpySubprocessAdapter`) | `false` | `false` | `false` | **`PASS`（事件总线/网关候选）**：实测 `EventEngine` 45/45 事件分发 |
| 3 | **`nautilus_trader`** | `b3cfb5b7fc` / `v1.215.0+` (`wheel 1.231.0`) | `LGPL-3.0` | `true` | `true` | **`true`** (`NautilusSubprocessAdapter`) | `false` | `false` | `false` | **`PASS`（高性能事件回测裁判）**：PyPI 预编译 wheel 规避 Rust 内存超限，子进程防 LGPL 传染 |
| 4 | **`zipline-reloaded`** | `bdf356fa` / `3.2.2` (`wheel 3.2.1`) | `Apache-2.0` | `true` | `true` | **`true`** (`ZiplineSubprocessAdapter`) | `false` | `false` | `false` | **`PASS`（美港日历与费用验证）**：实测 `XNYS` 43 交易日与 `PerShare`/滑点模型 |
| 5 | **`qlib`** | `54355232` / `v0.9.8` | `MIT` | `true`（表格核心+Cython） | `true` | **`true`** (`QlibSubprocessAdapter`) | `false` | `false` | `false` | **`PASS`（ML 与 Cython 因子算子）**：Cython rolling/expanding + LightGBM 实测通过 |
| 6 | **`tradingagents`** | `121265d` / `v1.0.1` | `Apache-2.0` | `true`（Node v26.13.1 隔离构建） | `true` | **`true`** (`TradingAgentsSubprocessAdapter`) | `false` | `false` | `false` | **`PASS`（只读研究 CLI 顾问）**：零付费 LLM 调用、去密钥运行 |
| 7 | **`freqtrade`** | `fffb57865` / `2025.11.2+` | `GPL-3.0-only` | `true` | `true` | `false` | `false` | `false` | `false` | **`RESEARCH_ONLY`**：加密资产/CCXT 原生且 GPL-3.0，不接入美港股路径 |
| 8 | **`jesse`** | `58ff14ff` / `v3.7.4` | `MIT` | `true` | `true` | `false` | `false` | `false` | `false` | **`RESEARCH_ONLY`**：加密资产原生，不接入美港股核心交易链 |
| 9 | **`hummingbot`** | `3351adad0` / `v2.18.0` (`20261118`) | `Apache-2.0` | **`true`（已修复）** | **`true`（已修复）** | `false` | `false` | `false` | `false` | **`RESEARCH_ONLY`**：单核 `-O0` + 磁盘 `/var/tmp` 完成全部 60 个 Cython 扩展 wheel 构建，OrderBook PoC 通过 (`100.0/100.5`)；加密做市属性不接入美港股核心 |
| 10 | **`alphalens`** | `77084f1` / `v0.4.0` | `Apache-2.0` | **`true`（已修复）** | **`true`（已修复）** | `false` | `false` | `false` | `false` | **`RESEARCH_ONLY`**：Python 3.9.25 + `scipy==1.9.3` 独立环境构建安装成功，因子 IC PoC 通过（175 行）；上游已归档，生产继续由 AQTS 原生因子模块承担 |
| 11 | **`Qbot`** | `f0425ae` / `qbot-pro_v1.2.1` (`0.1.1`) | `MIT` | **`true`（已修复）** | **`true`（已修复）** | `false` | `false` | `false` | `false` | **`RESEARCH_ONLY`**：Python 3.9.25 + `pyfolio-reloaded` + `matplotlib<3.8` 解决旧依赖冲突，`SmaCross` 回测 PoC 通过 (`104093.43`)；桌面 GUI/混合脚本不接入生产 |
| 12 | **`Lean`** | `5871a1d28` / `18305` | `Apache-2.0` | **`false`**（缺 `.NET 10.0 SDK`） | `false` | `false` | `false` | `false` | `false` | **`BLOCKED`**：23 个 `.csproj` 要求 `net10.0`，宿主机无 `dotnet` 且可用内存仅 `~1.0Gi` / `0B Swap`，不强行越界编译 |
| 13 | **`ai-trader`** | `d03ff6c` / `NONE` | **`NO_LICENSE_FILE`** | **`false`**（强制隔离禁装禁拷） | `false` | `false` | `false` | `false` | `false` | **`LICENSE_REVIEW_REQUIRED`**：`LICENSE` 已于 `676233a` 删除，严禁安装、执行或部署 |

## 汇总统计（13 / 13 实盘核验）

- **真实源码存在数量:** `13 / 13`
- **源码完整数量 (`git fsck` + 非浅克隆):** `13 / 13`
- **独立安装成功数量 (`ISOLATED_INSTALLED`):** **`11 / 13`**（较上次 `8 / 13` 提升 +3）
- **最小 PoC 通过数量 (`POC_PASSED`):** **`11 / 13`**
- **实际适配器调用成功数量 (`ADAPTER_RUNTIME_VERIFIED`):** **`6 / 13`**
- **已部署生产数量 (`PRODUCTION_RUNTIME_ENABLED` / `CORE_PATH_ENABLED`):** **`0 / 13`**
- **未解决/阻断数量:** **`2 / 13`**（`Lean` 受宿主机 `.NET 10 SDK` 与内存预算约束；`ai-trader` 因上游删除 `LICENSE` 强制合规隔离）
