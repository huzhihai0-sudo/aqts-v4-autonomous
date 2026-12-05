# AQTS — 开源项目源码迁移与失败项修复报告 (`OPEN_SOURCE_REPAIR_REPORT.md`)

> **执行时间 (UTC):** `2026-12-05T11:47Z ~ 11:59Z`  
> **基线核对:** 预期基线 RC `3241fd6` 为当前 `refactor/autonomous-ai-v4` HEAD (`fd017e9`) 与 `v2/phase2-remediation-rc` (`d357a24`) 的共同祖先；本次整改未重新开发项目，未重启/切换任何生产服务。

---

## 1. 缺失源码检查与统一持久化迁移

- **13 / 13 仓库源码核验结果：** 全部存在于 `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/`，均具备官方 GitHub `origin`、完整非浅克隆历史与 `git fsck --no-dangling rc=0`，**无缺失或损坏仓库（0 个需重新克隆）**。
- **持久化目录迁移：** 已完整保留旧 `scratch` 目录作为取证基准，并将全部 13 个仓库 `rsync -a` 至生产服务器独立研究目录 `/opt/aqts-research/opensource/`（`dirty=0`，权限 `a+rX`），同步导出 11 份精确依赖锁文件至 `/opt/aqts-research/locks/`。迁移后根分区 `/` 剩余空间 `21–22 GB`。

---

## 2. 5 个前期安装失败项目的逐项修复与处置结果

### 2.1 `alphalens` — **修复成功 (`ISOLATED_INSTALLED=true`, `POC_PASSED=true`)**
- **历史失败原因：** 宿主机 Python 3.12 移除了 `configparser.SafeConfigParser`，导致旧版 `versioneer.py` 与 `empyrical` 安装失败。
- **修复步骤：**
  1. 使用 `uv venv --python 3.9 /opt/aqts-research/isolated_envs/alphalens` 创建独立 Python `3.9.25` 环境。
  2. 安装兼容栈：`setuptools<68`、`numpy==1.24.4`、`pandas==1.5.3`、`empyrical==0.5.5`、`scipy==1.9.3`（修复 `scipy>=1.11` `stats.mode().mode` 返回标量引发的 `IndexError`）。
  3. 从本地源码 `/opt/aqts-research/opensource/alphalens`（commit `77084f1`）构建非 editable wheel 并安装 `alphalens==0.4.0`。
- **PoC 实测证据：** 在 40 个交易日 × 5 只美港股样本上调用 `get_clean_factor_and_forward_returns` + `factor_information_coefficient` → `POC_ROWS=175`, `POC_MEAN_IC_1D=-0.137143`, `POC_MEAN_IC_5D=-0.031429` (`ALPHALENS_POC_PASSED=TRUE`)。
- **锁文件：** `/opt/aqts-research/locks/alphalens.requirements.lock`。

### 2.2 `Qbot` — **修复成功 (`ISOLATED_INSTALLED=true`, `POC_PASSED=true`)**
- **历史失败原因：** `requirements.txt` 固定旧版 `matplotlib==3.2.2` 与 `git+https://github.com/quantopian/pyfolio`（旧 `versioneer`），在 Python 3.12 冲突失败。
- **修复步骤：**
  1. 使用 `uv venv --python 3.9 /opt/aqts-research/isolated_envs/Qbot` 创建独立 Python `3.9.25` 环境。
  2. 以兼容核心依赖替代冲突旧包：`pyfolio-reloaded==0.9.9`、`empyrical==0.5.5`、`matplotlib==3.7.5`、`backtrader==1.9.78.123`、`tushare==1.4.29` 等（跳过桌面 GUI `wxPython`），通过 `qbot_source.pth` 指向 `/opt/aqts-research/opensource/Qbot`。
- **PoC 实测证据：** 导入 `qbot.version` (`0.1.1`) 与 `qbot.strategies.sma_cross_strategy_bt.SmaCross`，在 60 日行情上执行 Backtrader 回测 → `QBOT_BT_FINAL_VALUE=104093.43` (`QBOT_POC_PASSED=TRUE`)。
- **锁文件：** `/opt/aqts-research/locks/Qbot.requirements.lock`。

### 2.3 `hummingbot` — **修复成功 (`ISOLATED_INSTALLED=true`, `POC_PASSED=true`)**
- **历史失败原因：** 默认并发编译 60 个 Cython `.pyx` 扩展 + 139 个依赖解析在 180s 超时 (`rc=124`) 且触发低内存压力。
- **修复步骤：**
  1. 在 `/opt/aqts-research/isolated_envs/hummingbot`（Python `3.12.16`）中预装构建与核心运行依赖（`cython==3.0.12`、`numpy==1.26.4`、`pydantic`、`aiohttp`、`hexbytes` 等）。
  2. 将不含 `.git` 的源码拷贝至磁盘目录 `/var/tmp/hb_build.*`（避免占用 `tmpfs` 内存盘），设置 `os.cpu_count = lambda: 1`、`WITHOUT_CYTHON_OPTIMIZATIONS=1`、`CFLAGS="-O0"`、`CXXFLAGS="-O0"` 单核低内存构建 `hummingbot-20261118-cp312-cp312-linux_x86_64.whl` 并完成安装，源仓库保持 `dirty=0`。
- **PoC 实测证据：** 导入编译产物 `order_book.cpython-312-x86_64-linux-gnu.so`，灌入买/卖盘快照 → `BEST_BID=100.0`, `BEST_ASK=100.5` (`HUMMINGBOT_POC_PASSED=TRUE`)。
- **锁文件：** `/opt/aqts-research/locks/hummingbot.requirements.lock`。

### 2.4 `QuantConnect LEAN` — **评估完成，保持 `BLOCKED`（遵循宿主机资源边界）**
- **核验事实：**
  - 源码含 **23 个 `.csproj` 项目**，全部要求 `<TargetFramework>net10.0</TargetFramework>`。
  - 宿主机 `dotnet` CLI **未安装**（`/usr/share/dotnet`、`/root/.dotnet` 均不存在），且无预构建 LEAN Docker 镜像。
  - 宿主机总内存 `7.7 GiB`、当前可用仅 `~1.0 GiB`、**`Swap: 0B`**，且运行着 Halo、MySQL、OpenBot、AQTS Web/Sidecar 等常驻服务。安装 `.NET 10 SDK` 并编译 23 个 C# 工程（Roslyn 峰值常需 `2–4 GiB` RAM）极易触发宿主机 OOM Killer。
- **处置结论：** 遵循“不得强行绕过服务器资源限制”原则，保持 `BLOCKED`；如需构建 LEAN，应在具备 `>= 8 GiB` 空闲内存或独立 CI/Docker 构建机上完成。

### 2.5 `HKUDS/AI-Trader` — **复核完成，保持 `LICENSE_REVIEW_REQUIRED` 隔离**
- **核验事实：** `git log -- "*LICENSE*"` 证实 `LICENSE` 于 `1c7a962` (2025-10-30) 加入，于 `676233a` (2026-03-11) 被作者删除；当前 `HEAD` (`d03ff6c`) 无 `LICENSE` 文件。
- **处置结论：** 遵循“许可证未确认时保持源码隔离，不得强行绕过许可证”原则，源码仅只读保存在 `/opt/aqts-research/opensource/ai-trader`，禁止安装、运行或接入适配器。

---

## 3. 生产迁移与权限修复闭环状态

1. **`/opt/aqts/isolated_envs/{backtrader,vnpy,qlib}` 非 root 权限问题已修复（2026-12-05T12:51Z 经用户批准执行）：** 已从 `/opt/aqts-research/opensource/` 构建非 editable wheel 并重装至 `/opt/aqts/isolated_envs/`（`chown -R aqts:aqts`），同步更新网站 `/opt/aqts/repo/packages/research_os/src/aqts_research/adapter_gateway.py` 并重启 `aqts-web.service`；线上 `POST /api/v2/adapters/research-job` 实测 6/6 适配器全部 `HTTP 200 SUCCEEDED`，`ai-trader` `HTTP 403`。
2. **明确 `nautilus_trader`（源 `b3cfb5b7fc` vs wheel `1.231.0`）与 `zipline-reloaded`（源 `3.2.2` vs wheel `3.2.1`）版本基线策略：** 如需严格 1:1 对齐，建议将本地源码 checkout 至与已验证 PyPI wheel 一致的 tag，或在独立高内存构建机从源编译。
3. **生产交易安全锁：** Longbridge 外部模拟写单与实盘交易全程保持关闭；下一步可交由 Codex 对 `/opt/aqts-research/reports/` 与 `/opt/aqts-research/opensource/` 执行独立只读审计。
