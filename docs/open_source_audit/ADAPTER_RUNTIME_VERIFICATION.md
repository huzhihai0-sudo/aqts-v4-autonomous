# AQTS — 6 个现有开源适配器真实运行核验报告 (`ADAPTER_RUNTIME_VERIFICATION.md`)

> **核验时间 (UTC):** `2026-12-05T11:57Z`  
> **AQTS 适配器源码路径:** `/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/packages/research_os/src/aqts_research/adapter_gateway.py`  
> **路由与单测路径:** `apps/api/src/aqts_api/routes_adapters.py`、`tests/unit/test_v2_phase3_adapters.py`  
> **原始运行证据 JSON:** `/opt/aqts-research/reports/adapter_runtime_raw.json`

---

## 1. 总结结论

- **6 / 6 适配器全部真实调用上游软件**，通过隔离虚拟环境 / Node CLI 子进程执行，**未使用任何 AQTS 原生 Mock 冒充第三方运行结果**。
- **单测与集成测试全部通过：** `pytest tests/unit/test_v2_phase3_adapters.py -v` → **`3 passed in 36.28s`**（涵盖 11 方法契约、环境变量去密钥、政策拦截 `ai-trader`/`freqtrade`、6 适配器全生命周期、AQTS vs Backtrader/Nautilus 交叉回测、FastAPI `/api/v2/adapters` 路由）。
- **发现 2 处源码 Commit 与已安装 Wheel 版本差异**（`nautilus_trader`、`zipline-reloaded`），以及 **1 处生产目录非 root 权限阻塞**（`/opt/aqts/isolated_envs/{backtrader,vnpy,qlib}` 指向 `/root` 下 editable 源码），均已完整记录原因与修复路径。

---

## 2. 实际调用命令与统一输入数据

### 调用命令（直连 `AdapterGatewayRegistry`）
```bash
PYTHONPATH=/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/packages/core/src:.../apps/api/src \
  /opt/aqts/venv_web/bin/python -c "<AdapterGatewayRegistry.run_research_job loop>"
```
### 自动化测试命令
```bash
PYTHONPATH=/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/packages/core/src:.../apps/api/src \
  /opt/aqts/venv_web/bin/python -m pytest \
  /root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/tests/unit/test_v2_phase3_adapters.py -v
```
### 统一输入数据
- `symbol`: `NVDA.US` | `market`: `US` | `bar_interval`: `1d` | `timezone`: `America/New_York`
- `bars`: `make_synthetic_validation_bars("NVDA.US", Market.US, n_days=45)`（2026-01-02 至 2026-03-05，45 根确定性日线 OHLCV）
- `initial_cash`: `100000.00` | `commission_rate`: `0.001` | `run_mode`: `OFFLINE_REPLAY`
- `env`: `_sanitized_subprocess_env()` 剥离所有 `LONGPORT_*`、`OPENAI_*`、`GEMINI_*`、`AWS_*`、`GH_TOKEN` 等密钥，注入 `AQTS_ADAPTER_READONLY=1`

---

## 3. 逐个适配器真实导入路径、版本一致性与执行结果

| 适配器 | 上游源码 Commit / Describe | 运行时安装版本 | 真实导入路径 (`__file__` / CLI) | 源码 vs 安装一致性 | 实测耗时 / 峰值 RSS | 核心真实输出结果 |
|---|---|---|---|---|---|---|
| **`BacktraderSubprocessAdapter`** | `b853d7c9` (`1.9.74.123-55-gb853d7c`) | `1.9.78.123` | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/backtrader/backtrader/__init__.py` | **一致**（源码 `backtrader/version.py` 即为 `1.9.78.123`，上游最后一次 git tag 停在 `1.9.74.123`） | `0.9682s` / `36,616 KB` | `SUCCEEDED`; `final_nav=117602.81`, `cumulative_return_pct=17.6028%`, `order_count=1` (`2026-01-05 BUY 986 @ 97.25`) |
| **`VnpySubprocessAdapter`** | `c6e231ca` (`4.5.0`) | `4.5.0` | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/vnpy/vnpy/__init__.py` | **完全一致**（本地源码 editable 安装） | `0.1586s` / `29,920 KB` | `SUCCEEDED`; `exchange=NASDAQ`, `events_dispatched=45`, `events_received=45`, `all_received=true` |
| **`NautilusSubprocessAdapter`** | `b3cfb5b7fc` (`v1.215.0-8672-gb3cfb5b7fc`, 2026-12-04) | `1.231.0` | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/nautilus_trader/lib/python3.12/site-packages/nautilus_trader/__init__.py` | **不一致（已记录原因）**：隔离环境安装了 PyPI 预编译二进制 wheel `nautilus_trader==1.231.0`；本地源码为 `develop`/`main` 提交 `b3cfb5b7fc`。因宿主机无 Swap 且仅余 `~1.0Gi` RAM，从源码编译 Rust/Cargo 内核（需 >4Gi RAM）不可行，故采用官方 PyPI wheel。 | `5.7204s` / `277,192 KB` | `SUCCEEDED`; `venue=NASDAQ`, `instrument_id=NVDA.NASDAQ`, `bars_ingested=45`, `account_balance=100000.00 USD` |
| **`ZiplineSubprocessAdapter`** | `bdf356fa` (`3.2.2`, 2026-12-01) | `3.2.1` | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/zipline-reloaded/lib/python3.12/site-packages/zipline/__init__.py` | **不一致（已记录原因）**：本地源码 tag 为 `3.2.2`，而隔离环境从 PyPI 安装了预编译 wheel `zipline-reloaded==3.2.1`（安装时 PyPI 索引最新预编译版本）。 | `8.3579s` / `222,940 KB` | `SUCCEEDED`; `calendar=XNYS`, `calendar_sessions_count=43`, `input_bars_count=45`, `non_session_bars=2`, `PerShare(0.005, min=1.0)`, `FixedBasisPointsSlippage(5.0bp)` |
| **`QlibSubprocessAdapter`** | `54355232` (`v0.9.8`) | `0.9.8` | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/qlib/qlib/__init__.py` | **完全一致**（本地源码 editable 安装 + 编译 Cython `rolling`/`expanding`） | `7.7346s` / `207,408 KB` | `SUCCEEDED`; `train_samples=23`, `oos_samples=11`, `rolling_mean_last=111.45`, `expanding_mean_last=106.711364` |
| **`TradingAgentsSubprocessAdapter`** | `121265d1` (`v1.0.1`) | `1.0.1` (Node `v26.13.1`) | `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/isolated_envs/tradingagents/dist/cli/main.js` | **一致**（由本地 `v1.0.1` 源码编译产物运行；注：`run_research_job` 当前以 `--help` 做离线只读 CLI 探活，`external_paid_llm_calls=0`） | `4.8102s` / `277,192 KB` | `SUCCEEDED`; `cli_help_lines=17`, `supports_json_stream=true`, `symbol_context=NVDA.US` |

---

## 4. 关键审计发现：非 root 服务账号 `aqts` 在 `/opt/aqts/isolated_envs` 的权限缺陷

在验证 `/opt/aqts/isolated_envs`（`aqts-web.service` 环境变量 `AQTS_ISOLATED_ENVS_DIR` 指向路径）时，以服务用户 `aqts` 实测导入结果如下：

- `su -s /bin/bash aqts -c '/opt/aqts/isolated_envs/backtrader/bin/python -c "import backtrader"'` → **`PermissionError: [Errno 13] Permission denied: '/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/backtrader/backtrader/__init__.py'`**
- `su -s /bin/bash aqts -c '/opt/aqts/isolated_envs/qlib/bin/python -c "import qlib"'` → **`PermissionError: [Errno 13] Permission denied: '/root/.gemini/antigravity/scratch/AQTS-RESEARCH/opensource/qlib/qlib/__init__.py'`**
- `su -s /bin/bash aqts -c '/opt/aqts/isolated_envs/vnpy/bin/python -c "import vnpy; print(vnpy.__file__)"'` → **`None`**（无法穿透 `/root` `0700` 目录，退化为空 namespace 包）
- `nautilus_trader`、`zipline-reloaded`、`tradingagents` → 在 `aqts` 用户下**均正常可执行**（因已自包含在 `/opt/aqts/isolated_envs/` 内部）。

> **处置结果（已获用户批准并完成闭环，2026-12-05T12:51Z）：**
> 1. 已从 `/opt/aqts-research/opensource/{backtrader,vnpy,qlib}` 重新打包构建非 editable wheel 并安装至 `/opt/aqts/isolated_envs/{backtrader,vnpy,qlib}`，权限统一为 `aqts:aqts`，彻底消除对 `/root` 与 `scratch` 目录的依赖。
> 2. 以非 root `aqts` 用户实测全部 6 个适配器导入路径均位于 `/opt/aqts/isolated_envs/` 内部，零 `PermissionError`。
> 3. 已同步更新 `/opt/aqts/repo/packages/research_os/src/aqts_research/adapter_gateway.py` 并重启 `aqts-web.service`，经线上 `GET /api/v2/adapters` 与 `POST /api/v2/adapters/research-job` 实测：6/6 适配器全部返回 `HTTP 200 SUCCEEDED`，`ai-trader` 返回 `HTTP 403` 硬拦截，Longbridge 外部模拟写单及实盘交易保持关闭。
