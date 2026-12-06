# AQTS V2 — PIT FX Historical Data & Staleness Guard Audit (`Snapshot 014 Remediation`)

- **审计对象：** `usdhkd_pit.json`、`_load_pit_fx_table()`、`_parse_fx_json_file()`、`PitFxRateTable`、`FxRateQuote`、`available_at_utc`、多币种估值与回测路径
- **整改分支：** `v2/post-cutover-remediation-014`（`/root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014`）
- **生成时间（UTC）：** `2026-12-05`

---

## 一、整改前（Snapshot 014 `6b86c62`）已核实缺陷

1. **稀疏仅 18 点：** 生产 `/root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake/fx/usdhkd_pit.json` 仅包含 `18` 个月度/抽样点，存在 `30`–`90` 天连续空白。
2. **缺完整溯源元数据：** 仅有 `"source": "PIT_FX_LAKE"`，缺 `base_currency`、`quote_currency`、`observation_date`、`source_url`、`retrieval_time_utc`、`data_version` 及内容校验哈希。
3. **无真实发布与可获得时间：** `_load_pit_fx_table()` 将日期字符串直接拼接为 `datetime(d.year, d.month, d.day, 0, 0, tzinfo=UTC)`，等于**假设全球汇率在观察日 UTC 零点就已经公布**，会在亚洲盘（如 HK `16:00 HKT = 08:00Z`）引入前视偏差（Look-ahead Bias）。
4. **无限期陈旧沿用：** `PitFxRateTable` 无 `max_staleness` 保护，允许在 `30`–`90` 天无新报价时静默沿用旧汇率。

---

## 二、官方权威数据源选型与实测交叉校验

- **主数据源：** 欧洲中央银行（ECB）官方欧元外汇参考汇率全量历史 XML (`ECB_EUROFXREF_HIST`)
  - URL: `https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml`
  - 抓取与校验脚本：[`scripts/fetch_pit_fx_ecb.py`](file:///root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/scripts/fetch_pit_fx_ecb.py)
  - 输出数据版本：[`data/fx/usdhkd_pit.json`](file:///root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/data/fx/usdhkd_pit.json) (`schema_version: "aqts-pit-fx-v2"`)
  - 覆盖范围：`2024-12-20` 至 `2026-12-04`，共 **`499`** 条官方工作日观测（覆盖当前 Parquet 数据湖 `2025-04-24`–`2026-12-04` 的 `100%` 交易区间，最大连续假日间隔为 **`120.0` 小时 / 5 天**）。
  - 精确三角换算（`Decimal` `ROUND_HALF_UP` 至 6 位小数）：`USD/HKD = Decimal(HKD_per_EUR) / Decimal(USD_per_EUR)`，全部落在香港金管局联系汇率强弱方兑换保证区间 `[7.75, 7.85]` 内。
  - 内容摘要（`records_sha256`）：`dca55730546774aae4317a5e909883b21008f01aa87e081a294bc5ea2dd5c7de`。

### 多官方机构交叉校验结果（实际脚本输出）

| 对比基准 | 重叠样本数 | 重叠日期区间 | 最大绝对偏差 (HKD) | 平均绝对偏差 (HKD) | 最大相对偏差 (bps) |
|---|---|---|---|---|---|
| **美联储 H.10 / FRED (`DEXHKUS`)** | **`473` 天** | `2024-12-20` – `2026-11-23` | `0.034823` | **`0.000894`** | `44.89` |
| **香港金管局 (`HKMA er-eeri-daily`)** | **`50` 天** | `2026-09-18` – `2026-11-30` | **`0.004196`** | **`0.001088`** | **`5.35`** |
| **旧 Snapshot 014 `18` 点表** | `17` 点 | `2025-03-03` – `2026-12-04` | **`0.073113`** | `0.028356` | **`94.06`** |

---

## 三、PIT `available_at_utc` 诚实披露与陈旧度守卫

1. **时间戳机制（`SCHEDULE_DERIVED_CONSERVATIVE`）：**
   - ECB 参考汇率按官方日历于每个工作日约 `16:00 CET/CEST` 发布（已用 `HTTP HEAD` 实测 `2026-12-04` XML `Last-Modified: Fri, 04 Dec 2026 14:56:19 GMT` = `15:56:19 CET`）。
   - 本数据集采用保守发布时间：`observation_date 16:15 Europe/Berlin` 转换为 UTC（冬令时 `15:15:00+00:00`，夏令时 `14:15:00+00:00`）。
   - **诚实限制披露**：由于 ECB XML 文件本身不嵌入逐行电报落地时间戳，因此显式标记 `pit_verification_level = "SCHEDULE_DERIVED_CONSERVATIVE"`（不伪称逐笔 wire-receipt 级 PIT）；即便如此，香港盘收盘 `16:00 HKT (08:00Z)` 严格早于当日 `14:15Z`/`15:15Z`，绝不可能前视当日汇价。
2. **代码加固（`multi_currency_ledger.py` / `event_engine.py` / `app.py`）：**
   - 新增 `StaleFxRateError(MissingFxRateError)` 与 `PitFxUnverifiedError(MissingFxRateError)`。
   - `PitFxRateTable(..., max_staleness=timedelta(hours=168), reject_unverified=strict_pit)`：对 `aqts-pit-fx-v2` 默认启用 `168` 小时（`7` 天）最大陈旧时间阈值；对缺乏 `available_at_utc` 的旧版 v1 JSON（及 `SYNTHETIC_FX`）打标 **`PIT_UNVERIFIED`**，在回测警告中显式披露并在 `strict_pit_fx=True` 时以 HTTP `422` 拒绝。
   - 方向校验：强制要求 `USD/HKD > 1.0`（`7.0..8.5`）且 `HKD/USD < 1.0`（`0.11..0.15`），拒绝任何倒挂汇率。
   - `event_engine._rate_to_target` 不再捕获 `StaleFxRateError` / `PitFxUnverifiedError` 转为反向查询，而是直接阻断。

---

## 四、整改前后多币种回测对比与 9 类自动化测试

### 1. 真实数据湖前后回测数值对比（`04_pit_fx_before_after_diff.json`）

- 标的与策略：`NVDA.US` (`251` bars) + `700.HK` (`247` bars)，`sma_crossover(fast=5, slow=20)`，`2025-12-04` – `2026-12-04`，初始资金 `100,000 USD + 500,000 HKD`，基准货币 `USD`，含美国 TAF/CAT。

| 指标 | 修复前（旧 `18` 点表，`PIT_UNVERIFIED`） | 修复后（ECB `499` 点，`SCHEDULE_DERIVED_CONSERVATIVE`） | 差值（After - Before） |
|---|---|---|---|
| **FX 来源与 PIT 级别** | `PIT_FX_LAKE` (`PIT_UNVERIFIED`) | `ECB_EUROFXREF_HIST` (`SCHEDULE_DERIVED_CONSERVATIVE`) | **可溯源 + 168h 守卫** |
| **末日可见 USD/HKD** | `7.7825`（沿用 12-01） | `7.832918`（2026-12-03 ECB 官方） | `+0.050418 HKD` |
| **末日 Final NAV (`USD`)** | `122940.32` | `122730.66` | **`-$209.66 USD`** |
| **累计收益率 (%)** | `-25.1546` | `-25.2702` | **`-0.1156%`** |
| **Sharpe Ratio** | `-2.4090` | `-2.4308` | `-0.0218` |
| **Sortino Ratio** | `-2.9518` | `-2.9809` | `-0.0291` |

### 2. 新增自动化测试覆盖（[`tests/unit/test_v2_pit_fx_remediation.py`](file:///root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014/tests/unit/test_v2_pit_fx_remediation.py)）
- 覆盖 Section 4.3 全 9 项：汇率方向校验与倒挂拒绝、CET/CEST 夏冬令时转换、`available_at_utc` 港股收盘前视阻断、未来/未验证数据拦截 (`PitFxUnverifiedError`)、`StaleFxRateError` 陈旧拦截（含 18 点表对比）、缺失汇率 `MissingFxRateError`（禁止 1:1）、4 天复活节假期与超 7 天断点、`MultiCurrencyPortfolioLedger` 多币种估值守恒、以及 `NVDA.US+700.HK` 双轮可复现回测（含 `strict_pit_fx=True` 返 `422`）。
- 未删除任何已有测试；原有 `test_v2_wave6_residual_closures.py` 与 `test_g1_web_api_fixes.py` 等保持 `100%` 通过。
