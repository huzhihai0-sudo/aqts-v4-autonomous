# AQTS — 13 个开源项目源码真实性核验报告 (`OPEN_SOURCE_SOURCE_VERIFICATION.md`)

> **核验时间 (UTC):** `2026-12-05T11:59Z`  
> **预期基线 RC:** `3241fd6f21596b1ea3e20617028bf22f112cc73c`（已确认是当前 worktree HEAD 的祖先提交）  
> **实际仓库 HEAD:** `/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014` → `fd017e9` (`refactor/autonomous-ai-v4`)；`v2/phase2-remediation-rc` → `d357a24`  
> **统一持久化研究目录:** `/opt/aqts-research/opensource/`（原 `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/` 完整保留作为审计证据）  
> **生产安全边界:** Longbridge 外部模拟写单及实盘交易保持关闭；未执行生产切换。

---

## 1. 汇总统计

| 核验维度 | 统计结果 | 说明 |
|---|---:|---|
| 目标开源仓库总数 | **13 / 13** | 全部来自官方 GitHub 仓库 |
| 真实源码存在数量 | **13 / 13** | 全部存在完整源码树，无空目录/README 冒充 |
| 源码完整数量（非浅克隆 + `git fsck` 通过） | **13 / 13** | 全部 `Shallow=false`、`git fsck --no-dangling rc=0`、`dirty=0` |
| 独立安装成功数量 (`ISOLATED_INSTALLED`) | **11 / 13** | 较前期 `8/13` 新增修复 `alphalens`、`Qbot`、`hummingbot` |
| 最小 PoC 通过数量 (`POC_PASSED`) | **11 / 13** | 11 个已安装项目全部完成真实运行 PoC |
| 实际适配器调用成功数量 (`ADAPTER_RUNTIME_VERIFIED`) | **6 / 13** | 6 个既有适配器全部实测调用上游包并过 `pytest` |
| 已部署生产数量 (`PRODUCTION_RUNTIME_ENABLED`) | **0 / 13** | 严格遵循发布审批，未切换生产 |
| 未解决问题/阻断数量 | **2 / 13** | `Lean`（缺 `.NET 10 SDK` + 0 Swap/1Gi RAM 限制）、`ai-trader`（无 `LICENSE` 强制隔离） |

---

## 2. 全部 13 个仓库逐项核验明细

| # | 项目 (`slug`) | 持久化绝对路径 | Git Remote (`origin`) | 完整 Commit SHA | 历史提交数 (`Shallow`) | `git fsck` | 受控文件数 | 体积 | `LICENSE` 文件 | 安装环境位置 | 运行版本 | 依赖锁文件 | AQTS 适配器 |
|---:|---|---|---|---|---:|---|---:|---|---|---|---|---|---|
| 1 | `backtrader` | `/opt/aqts-research/opensource/backtrader` | `https://github.com/mementum/backtrader.git` | `b853d7c90b6721476eb5a5ea3135224e33db1f14` | 2,404 (`false`) | `PASS (rc=0)` | 378 | 32M | `LICENSE` (`GPL-3.0`, 35,121B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/backtrader` | `1.9.78.123` | `/opt/aqts-research/locks/backtrader.requirements.lock` | `BacktraderSubprocessAdapter` |
| 2 | `vnpy` | `/opt/aqts-research/opensource/vnpy` | `https://github.com/vnpy/vnpy.git` | `c6e231caf32b7fc97e6459817fff66458cf7e7c4` | 6,949 (`false`) | `PASS (rc=0)` | 210 | 366M | `LICENSE` (`MIT`, 1,087B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/vnpy` | `4.5.0` | `/opt/aqts-research/locks/vnpy.requirements.lock` | `VnpySubprocessAdapter` |
| 3 | `Qbot` | `/opt/aqts-research/opensource/Qbot` | `https://github.com/UFund-Me/Qbot.git` | `f0425ae4ae8bd02b79656b8f7039f4cd6874095e` | 151 (`false`) | `PASS (rc=0)` | 4,463 | 1.1G | `LICENSE` (`MIT`, 1,065B) | `/opt/aqts-research/isolated_envs/Qbot` | `0.1.1` (`qbot-pro_v1.2.1`) | `/opt/aqts-research/locks/Qbot.requirements.lock` | — (`RESEARCH_ONLY`) |
| 4 | `jesse` | `/opt/aqts-research/opensource/jesse` | `https://github.com/jesse-ai/jesse.git` | `58ff14ff58ba691b0733601f26a9b0e1f4f0e7d8` | 3,670 (`false`) | `PASS (rc=0)` | 1,356 | 206M | `LICENSE` (`MIT`, 1,068B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/jesse` | `3.7.4` | `/opt/aqts-research/locks/jesse.requirements.lock` | — (`RESEARCH_ONLY`) |
| 5 | `freqtrade` | `/opt/aqts-research/opensource/freqtrade` | `https://github.com/freqtrade/freqtrade.git` | `fffb57865e6030b7f5154dbea1f35ac2d2d23b98` | 33,508 (`false`) | `PASS (rc=0)` | 776 | 856M | `LICENSE` (`GPL-3.0-only`, 35,141B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/freqtrade` | `2026.11-dev-fffb57865` | `/opt/aqts-research/locks/freqtrade.requirements.lock` | — (`RESEARCH_ONLY`) |
| 6 | `nautilus_trader` | `/opt/aqts-research/opensource/nautilus_trader` | `https://github.com/nautechsystems/nautilus_trader.git` | `b3cfb5b7fca74937732dd393b5ae716ea74d5188` | 22,819 (`false`) | `PASS (rc=0)` | 5,850 | 507M | `LICENSE` (`LGPL-3.0`, 7,651B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/nautilus_trader` | `1.231.0` (PyPI wheel) | `/opt/aqts-research/locks/nautilus_trader.requirements.lock` | `NautilusSubprocessAdapter` |
| 7 | `qlib` | `/opt/aqts-research/opensource/qlib` | `https://github.com/microsoft/qlib` | `54355232463878d2eebb91fe0ee5fa7fa1f5976c` | 2,070 (`false`) | `PASS (rc=0)` | 643 | 33M | `LICENSE` (`MIT`, 1,141B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/qlib` | `0.9.8` | `/opt/aqts-research/locks/qlib.requirements.lock` | `QlibSubprocessAdapter` |
| 8 | `hummingbot` | `/opt/aqts-research/opensource/hummingbot` | `https://github.com/hummingbot/hummingbot` | `3351adad0a09f6a57a202219d3e52fe794672421` | 28,234 (`false`) | `PASS (rc=0)` | 1,909 | 708M | `LICENSE` (`Apache-2.0`, 11,352B) | `/opt/aqts-research/isolated_envs/hummingbot` | `20261118` (`v2.18.0`) | `/opt/aqts-research/locks/hummingbot.requirements.lock` | — (`RESEARCH_ONLY`) |
| 9 | `Lean` | `/opt/aqts-research/opensource/Lean` | `https://github.com/QuantConnect/Lean` | `5871a1d2832b2e604d65060abce3ecd5d9a14c6a` | 13,538 (`false`) | `PASS (rc=0)` | 6,555 | 875M | `LICENSE` (`Apache-2.0`, 10,737B) | 未安装 (`BLOCKED`) | — | — | — (`BLOCKED`) |
| 10 | `zipline-reloaded` | `/opt/aqts-research/opensource/zipline-reloaded` | `https://github.com/stefan-jansen/zipline-reloaded` | `bdf356fa8af4673a87fa9544d5e2040d826b78d8` | 6,904 (`false`) | `PASS (rc=0)` | 435 | 215M | `LICENSE` (`Apache-2.0`, 11,347B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/zipline-reloaded` | `3.2.1` (PyPI wheel) | `/opt/aqts-research/locks/zipline-reloaded.requirements.lock` | `ZiplineSubprocessAdapter` |
| 11 | `alphalens` | `/opt/aqts-research/opensource/alphalens` | `https://github.com/quantopian/alphalens` | `77084f1e4c2c0be407e032d444fb19e4be4b0f37` | 522 (`false`) | `PASS (rc=0)` | 44 | 123M | `LICENSE` (`Apache-2.0`, 11,346B) | `/opt/aqts-research/isolated_envs/alphalens` | `0.4.0` | `/opt/aqts-research/locks/alphalens.requirements.lock` | — (`RESEARCH_ONLY`) |
| 12 | `ai-trader` | `/opt/aqts-research/opensource/ai-trader` | `https://github.com/HKUDS/AI-Trader` | `d03ff6c056b32ced735adf7c19ed8175adb1c8df` | 388 (`false`) | `PASS (rc=0)` | 149 | 24M | **无 `LICENSE` 文件** | 强制隔离禁装 | — | — | — (`LICENSE_REVIEW_REQUIRED`) |
| 13 | `tradingagents` | `/opt/aqts-research/opensource/tradingagents` | `https://github.com/tauricresearch/tradingagents` | `121265d18d467ac717f7af99cb0d669c15d2e73c` | 519 (`false`) | `PASS (rc=0)` | 234 | 20M | `LICENSE` (`Apache-2.0`, 11,357B) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/tradingagents` | `1.0.1` (Node `v26.13.1`) | `/opt/aqts-research/locks/tradingagents.package-lock.json` | `TradingAgentsSubprocessAdapter` |

---

## 3. 关键源码取证与合规发现

1. **全部 13 个仓库均通过真源验证，无需重新克隆：** 所有 13 个仓库均为非浅克隆（`Shallow=false`）、官方 GitHub `origin`、完整历史提交、`git fsck --no-dangling` 退出码 `0`。已通过 `rsync -a` 统一沉淀至 `/opt/aqts-research/opensource/`（`dirty=0`，权限 `a+rX`），避免依赖 Antigravity 临时 `scratch` 目录。
2. **`HKUDS/AI-Trader` 许可证删除历史已坐实：** `git log -- "*LICENSE*"` 显示 `1c7a962`（2025-10-30）曾新增 22 行 `LICENSE`，但 `676233a`（2026-03-11, `init update`）将其彻底删除；当前 `HEAD` (`d03ff6c`) 仅在 `README.md` 留有失效链接徽章，工作区无任何 `LICENSE` 文件。保持严格源码隔离，严禁安装、执行或并入。
3. **生产目录 `/opt/aqts/isolated_envs` 发现跨目录权限隐患（已记录、未越权改生产）：** `/opt/aqts/isolated_envs/{backtrader,vnpy,qlib}` 当前以 editable 模式指向 `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/...`，非 root 用户 `aqts` 导入时会触发 `PermissionError`（`vnpy` 退化为 namespace `None`）。正式切换前需经审批改为从 `/opt/aqts-research/opensource/` 构建非 editable wheel 安装至 `/opt/aqts/isolated_envs/`。
