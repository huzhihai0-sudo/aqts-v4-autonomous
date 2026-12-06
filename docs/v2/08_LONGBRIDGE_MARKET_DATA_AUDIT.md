# 08 Longbridge Market Data Audit (Wave 1 Part 5)

**Audit Timestamp:** `2026-12-04T16:17:58Z`–`2026-12-04T16:18:22Z` (`2026-12-04T17:17+01:00` CET / `2026-12-04T11:18-05:00` EST / `2026-12-05T00:18+08:00` HKT)
**SDK & Runtime:** `longbridge==5.6.1` in isolated `/root/.gemini/antigravity/scratch/aqts_paper_probe_venv/bin/python` (`Python 3.12.16`)
**Mode & Safety Guarantee (`CONFIRMED`):** Strictly read-only `QuoteContext` only (`TradeContext` never imported or called; `LONGBRIDGE_PAPERTRADING=true`; zero credentials logged or persisted; secret-redaction assertion passed on all outputs).
**Evidence Artifacts:**
- Probe script (`chmod 600`): `/root/.gemini/antigravity/scratch/aqts_paper_secrets/audit_longbridge_quotes.py`
- Redacted live audit JSON: `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/longbridge_quote_audit_raw.json`
- Staging daily candles JSON (5 target symbols): `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/target5_daily_sample.json`

> **Executive Separation (`CONFIRMED`):**
> 1. **Live Longbridge `QuoteContext` Capability: `CONFIRMED` OPERATIONAL.** Real-time US LV1/NBBO WebSocket `PushQuote` & `PushDepth` streams, snapshot `quote()`/`depth()`, `static_info()`, `trading_session()`, `history_candlesticks_by_date()`, and full `QuoteContext` reconnect/resubscribe all succeeded cleanly against the live Longbridge OpenAPI server.
> 2. **AQTS V1 Market Data Integration: `CONFIRMED` DEFECTIVE (`BUG-MD-01`, `BUG-MD-02`, `BUG-MD-03` + newly discovered V1 HK date-shift bug).** None of the live `QuoteContext` capabilities are wired into AQTS V1 (`packages/`, `apps/`); all V1 bugs remain unresolved in the codebase until Wave 3.

---

## 1. Auth, Paper Mode & SDK API Findings (`CONFIRMED`)

| Check | Result | Evidence / Notes | Status |
| :--- | :--- | :--- | :--- |
| Env & Paper Flag | `LONGBRIDGE_PAPERTRADING=true` | Loaded from `/root/.gemini/antigravity/scratch/aqts_paper_secrets/longbridge_paper.env` without printing secrets. Token JWT claims: `iss="longbridge"`, `sub="access_token"`, `ac="lb_papertrading"`, `region_home="HK"`, `ik_masked="****6299"`, `exp_utc="2027-02-06T14:49:55+00:00"`, `is_expired=false`. | `CONFIRMED` |
| `Config` Factory Drift | `Config.from_apikey_env()` | `Config.from_env()` does **not** exist in `longbridge==5.6.1` (`hasattr(Config, "from_env") == False`). `Config.from_apikey_env()` and `Config.from_apikey(..., enable_papertrading=...)` are the actual SDK methods. | `CONFIRMED` |
| `subscribe()` Signature Drift | `subscribe(symbols, sub_types)` | Passing `is_first_push=True` raises `TypeError: QuoteContext.subscribe() got an unexpected keyword argument 'is_first_push'` in `longbridge==5.6.1`. Calling `ctx.subscribe(symbols, [SubType.Quote, SubType.Depth])` without `is_first_push` still delivers an immediate initial snapshot push for every subscribed symbol. | `CONFIRMED` |
| `QuoteContext` Close Lifecycle | No `.close()` method | `hasattr(QuoteContext, "close") == False`. Context teardown uses `ctx.unsubscribe(...)`, `del ctx`, and `gc.collect()`. | `CONFIRMED` |
| Naive OS-Local Timestamp Quirk | `tzinfo=None` in `CET` (`UTC+1`) | `SecurityQuote.timestamp`, `PushQuote.timestamp`, and `Candlestick.timestamp` return **naive Python `datetime` objects in the OS local timezone (`Europe/Berlin`, `CET`)**, **not** UTC and **not** exchange timezone. Consumers **must** localize/convert via `.astimezone(UTC)` -> `.astimezone(exchange_tz)`. | `CONFIRMED` |

---

## 2. Account Quote Entitlements (`CONFIRMED`)

`ctx.member_id()` = `22953111`.

### 2.1 `ctx.quote_package_details()` (4 Active Packages, `2026-12-03T17:16:26` -> `2027-01-02T17:16:26`)

| Package Key | Name | Scope & Description | Market Status |
| :--- | :--- | :--- | :--- |
| `US_QBBO_OpenAPI` | `LV1 Real-time Quotes` | Nasdaq real-time quotes with best bid and offer (including overnight trading), OpenAPI only | `CONFIRMED` |
| `HK_HangSengIndex_AllTerminals` | `Real-time Quotes` | Hang Seng Index real-time quotes | `CONFIRMED` |
| `HK_L2_Mainland_all_platforms` | `LV2 Advanced Quotes` | HKEX stocks real-time quotes with 10 levels bid & ask (mainland China only note on package description) | `CONFIRMED` (10-level live HK depth `NOT_TESTED` due to closed HK market & DE host IP) |
| `CN_Connect` | `ChinaConnect  LV1 Real-time Quotes` | Real-time quotes with 1 level bid & ask for A-shares from China Connect | `CONFIRMED` |
| `USOption` (absent) | N/A | Console table reports: *"You do not have access to the market's Open API data. Please visit the Quotes Store to purchase."* | `CONFIRMED` (No OpenAPI access) |

### 2.2 `ctx.quote_level()` Summary (`CONFIRMED`)

- **US:** `USAA: NBBO`, `USON: LV1`, `USAB: Delay`, `USBK/USZA/USZB/USZC/USZD: LV0`
- **HK:** `HKAB: LV2`, `HKAA: LV1`, `HKAC: LV1`, `HKBK/HKZA/HKZB: LV0`
- **CN (Connect):** `SHAA/SHAB/SZAA/SZAB: LV1`, `SHAC/SHAD/SHBA/SHBK/SHZA/SZAC/SZAD/SZBA: Delay`
- **SG:** `SGBK: Delay`

---

## 3. Static Info & Trading Sessions (`CONFIRMED`)

### 3.1 `ctx.static_info(["AAPL.US", "MSFT.US", "NVDA.US", "700.HK", "9988.HK"])` (`CONFIRMED`)

| Symbol | Name (EN / CN) | Exchange | Currency | `lot_size` | Board | Derivatives | Total Shares |
| :--- | :--- | :--- | :--- | ---: | :--- | :--- | ---: |
| `AAPL.US` | Apple / 苹果 | `NASD` | `USD` | `1` | `SecurityBoard.USMain` | `Option` | `14,532,182,000` |
| `MSFT.US` | Microsoft / 微软 | `NASD` | `USD` | `1` | `SecurityBoard.USMain` | `Option` | `7,426,194,552` |
| `NVDA.US` | NVIDIA / 英伟达 | `NASD` | `USD` | `1` | `SecurityBoard.USMain` | `Option` | `24,100,000,000` |
| `700.HK` | TENCENT / 腾讯控股 | `SEHK` | `HKD` | `100` | `SecurityBoard.HKEquity` | `Warrant` | `9,092,644,829` |
| `9988.HK` | BABA-W / 阿里巴巴-W | `SEHK` | `HKD` | `100` | `SecurityBoard.HKEquity` | `Warrant` | `19,901,959,514` |

### 3.2 `ctx.trading_session()` & Live Clock Alignment (`CONFIRMED`)

- **`Market.US` (`America/New_York`):** `Pre` `04:00:00`–`09:30:00`, `Intraday` `09:30:00`–`16:00:00`, `Post` `16:00:00`–`20:00:00`. At audit time `11:18:00-05:00` (Friday `2026-12-04`), US regular `Intraday` session was **LIVE**.
- **`Market.HK` (`Asia/Hong_Kong`):** `Intraday` `09:30:00`–`12:00:00`, `Intraday` `13:00:00`–`16:00:00`. At audit time `00:18:00+08:00` (Saturday `2026-12-05` HKT), HK market was **CLOSED** (last trade tick from `2026-12-04T16:08:14+08:00` close auction).
- **`Market.CN`:** `09:30:00`–`11:30:00`, `13:00:00`–`14:57:00`.
- **`Market.SG`:** `09:00:00`–`12:00:00`, `13:00:00`–`17:00:00`.

---

## 4. Snapshot `quote()`, `depth()` & 12-Second Live WebSocket Push Results (`CONFIRMED`)

### 4.1 Snapshot `ctx.quote(symbols)` & `ctx.depth(sym)` (at `2026-12-04T16:17:58Z`, HTTP/WS RTT `~281 ms`)

| Symbol | `last_done` | Best Bid (Vol / Orders) | Best Ask (Vol / Orders) | Market Time (Exchange TZ) | Market Time (UTC) | Snapshot Latency (ms) | Status |
| :--- | ---: | :--- | :--- | :--- | :--- | ---: | :--- |
| `AAPL.US` | `348.065` | `347.960` (`13` / `0`) | `347.970` (`97` / `0`) | `2026-12-04T11:17:58-05:00` | `2026-12-04T16:17:58+00:00` | `870.2` | `CONFIRMED` (LIVE) |
| `MSFT.US` | `452.780` | `452.310` (`40` / `0`) | `452.380` (`80` / `0`) | `2026-12-04T11:17:58-05:00` | `2026-12-04T16:17:58+00:00` | `870.2` | `CONFIRMED` (LIVE) |
| `NVDA.US` | `137.930` | `137.650` (`233` / `0`) | `137.680` (`96` / `0`) | `2026-12-04T11:17:58-05:00` | `2026-12-04T16:17:58+00:00` | `870.2` | `CONFIRMED` (LIVE) |
| `700.HK` | `334.400` | `334.200` (`66,500` / `113`) | `334.400` (`766,400` / `24`) | `2026-12-04T16:08:14+08:00` | `2026-12-04T08:08:14+00:00` | `29,384,870.2` (~8h10m) | `CONFIRMED` (CLOSED) |
| `9988.HK` | `83.750` | `83.700` (`510,600` / `18`) | `83.750` (`4,055,000` / `33`) | `2026-12-04T16:08:14+08:00` | `2026-12-04T08:08:14+00:00` | `29,384,870.2` (~8h10m) | `CONFIRMED` (CLOSED) |

*Notes:*
- US `quote()` objects populated `pre_market_quote` and `post_market_quote` (`overnight_quote` was `None` with `enable_overnight=False`).
- `depth()` returned 1 bid/ask level for US (`US_QBBO_OpenAPI`) and 1 bid/ask level for HK while closed (`order_num > 0` for SEHK, `0` for US QBBO).

### 4.2 12-Second `set_on_quote` + `set_on_depth` Push Collection (`CONFIRMED`)

`ctx.subscriptions()` confirmed all 5 symbols subscribed with `[SubType.Quote, SubType.Depth]`.

| Symbol | `PushQuote` Count (12s) | `PushDepth` Count (12s) | Latency Min / Median / Max (ms)* | Price & Volume Progression (First -> Last Push) | Market State Observed |
| :--- | ---: | ---: | :--- | :--- | :--- |
| `AAPL.US` | `41` | `34` | `269.0` / `778.3` / `1283.5` | `348.065` (vol `10,688,254`) -> `348.250` (vol `10,694,713`) | `CONFIRMED` LIVE Intraday |
| `MSFT.US` | `41` | `34` | `258.1` / `863.7` / `1903.6` | `452.800` (vol `9,539,212`) -> `452.900` (vol `9,544,874`) | `CONFIRMED` LIVE Intraday |
| `NVDA.US` | `42` | `47` | `260.6` / `718.1` / `1283.4` | `137.940` (vol `160,917,326`) -> `138.150` (vol `161,062,080`) | `CONFIRMED` LIVE Intraday |
| `700.HK` | `1` | `1` | `29,386,903.2` (initial snapshot) | `334.400` (vol `24,833,868`, `16:08:14+08:00`) | `CONFIRMED` CLOSED (initial snapshot only) |
| `9988.HK` | `1` | `1` | `29,386,903.5` (initial snapshot) | `83.750` (vol `87,304,518`, `16:08:14+08:00`) | `CONFIRMED` CLOSED (initial snapshot only) |

*\*Note on latency metric: `PushQuote.timestamp` has 1-second precision (`HH:MM:SS`, no sub-second microseconds), so `received_at_utc - market_time_utc` includes up to `~1000 ms` of sub-second truncation plus ~`250–900 ms` network/exchange transport delay.*

### 4.3 Reconnect & Resubscribe Test (`CONFIRMED`)

- Executed `ctx.unsubscribe(TARGET_SYMBOLS, [SubType.Quote, SubType.Depth])` (`ok=True`), `del ctx`, `gc.collect()`, `sleep(1.0)`, then opened fresh `ctx2 = QuoteContext(cfg)` and re-subscribed all 5 symbols.
- `ctx2.subscriptions()` immediately confirmed all 5 symbols (`[SubType.Quote, SubType.Depth]`).
- Within `4.0` seconds after reconnect:
  - `AAPL.US`: `15` `PushQuote` + `13` `PushDepth` (latest `348.292` at `11:18:19-05:00`, latency `665.4 ms`)
  - `MSFT.US`: `15` `PushQuote` + `13` `PushDepth` (latest `452.900` at `11:18:19-05:00`, latency `663.8 ms`)
  - `NVDA.US`: `15` `PushQuote` + `18` `PushDepth` (latest `138.130` at `11:18:19-05:00`, latency `671.8 ms`)
  - `700.HK` & `9988.HK`: `1` `PushQuote` + `1` `PushDepth` initial snapshot each; `ctx2.quote(TARGET_SYMBOLS)` returned fresh quotes for all 5 symbols.

### 4.4 Permission-Insufficient & Unsupported Probes (`CONFIRMED`)

| Probe | Outcome | Observed Behavior |
| :--- | :--- | :--- |
| `ctx2.option_quote(["AAPL261218C250000.US"])` | **Blocked (`301604`)** | Raised `OpenApiException(kind=ErrorKind.OpenApi, code=301604, message="no quote access")`, matching absent `USOption` entitlement. |
| `ctx2.quote(["AAPL261218C250000.US"])` | Empty `[]` | Returned `[]` (`result_count=0`) instead of raising; callers must treat empty `quote()` responses for requested symbols as missing/unentitled rather than silent success. |
| `ctx2.quote(["600519.SH"])` / `ctx2.depth("600519.SH")` | Succeeded | Returned `last_done=1513.00`, 1-level depth `1513.00 / 1513.66` (`CN_Connect` LV1 active). |

---

## 5. Historical Daily Candles & `ingest_longbridge_to_lake.py` Audit (`CONFIRMED`)

Read-only fetch via `ctx2.history_candlesticks_by_date(sym, Period.Day, AdjustType.NoAdjust, date(2025, 12, 1), date(2026, 12, 4))` succeeded for all 5 targets into `/root/.gemini/antigravity/scratch/AQTS-RESEARCH/test-results/target5_daily_sample.json` (production `/root/.gemini/antigravity/scratch/aqts_runtime_state` left completely untouched):

| Symbol | Bars | First Exchange Date | Last Exchange Date | Last Bar Close / Vol | Raw SDK Naive Timestamp (`CET`) | Exchange TZ Timestamp |
| :--- | ---: | :--- | :--- | :--- | :--- | :--- |
| `AAPL.US` | `255` | `2025-12-01` | `2026-12-04` | `348.292` / `10,703,950` | `2026-12-04T06:00:00` | `2026-12-04T00:00:00-05:00` |
| `MSFT.US` | `255` | `2025-12-01` | `2026-12-04` | `452.900` / `9,546,787` | `2026-12-04T06:00:00` | `2026-12-04T00:00:00-05:00` |
| `NVDA.US` | `255` | `2025-12-01` | `2026-12-04` | `138.150` / `161,131,898` | `2026-12-04T06:00:00` | `2026-12-04T00:00:00-05:00` |
| `700.HK` | `250` | `2025-12-01` | `2026-12-04` | `334.400` / `24,833,868` | **`2026-12-03T17:00:00`** | `2026-12-04T00:00:00+08:00` |
| `9988.HK` | `250` | `2025-12-01` | `2026-12-04` | `83.750` / `87,304,518` | **`2026-12-03T17:00:00`** | `2026-12-04T00:00:00+08:00` |

### Critical Discovery: V1 HK Daily Bar `-1 Day` Date-Shift Bug (`CONFIRMED`)

1. **`fetch_longbridge_raw.py:112` (`aqts_paper_secrets`)** wrote `"date": ts.strftime("%Y-%m-%d")` directly on the naive OS-local (`CET`) `Candlestick.timestamp`. Because HK midnight (`00:00:00+08:00`) equals `16:00:00 UTC` = `17:00:00 CET` **of the previous calendar day**, every HK daily bar was tagged with `market_date - 1 day` (`raw_naive_local_date = 2026-12-03` for `2026-12-04`).
2. **`ingest_longbridge_to_lake.py:44-59,91-119`** consumed that shifted `date` string, caught `cal.is_trading_day(Market.HK, d) == False` for Sunday dates, fell back to building a synthetic `09:30–16:00 HKT` session on Sunday, and `DataQualityValidator` (`packages/data_engine/src/aqts_data/quality.py:191-203`) only checked `map_utc_to_market_date(timestamp_utc) == market_date` without rejecting non-trading/weekend dates.
3. **Direct Parquet Verification (`CONFIRMED`):** Read-only inspection of `/root/.gemini/antigravity/scratch/aqts_runtime_state/parquet_lake/normalized/market=HK/symbol=700.HK/interval=1d/year=2026/data.parquet` confirms `700.HK` contains **`2026-11-29 356.000 359.200 37167039 CLEAN`** (a **Sunday**) and **`2026-12-03 339.000 334.400 24833868 CLEAN`** (actually Friday `2026-12-04`!).
4. Note also: `AAPL.US` intraday daily bar for `2026-12-04` was still open during US trading hours (`11:18 EST`), whereas `ingest_longbridge_to_lake.py:93` clamped `available_at_utc = min(cl_utc, now_utc - 1s)` and marked all bars `is_closed=True` (`NormalizedBar` default). In V2, unclosed same-day daily bars must be flagged `is_closed=False` (or excluded from completed-day `D1` research datasets until session close).

---

## 6. AQTS V1 Market Data Failure Root Causes (`CONFIRMED` Unresolved Until Wave 3)

| ID | Component & Exact Location | Root Cause | Status |
| :--- | :--- | :--- | :--- |
| **`BUG-MD-01`** | `apps/api/src/aqts_api/app.py:448-465` (`_load_bars_for_symbol`), `:213-271` (`_generate_bars`); `packages/data_engine/src/aqts_data/importers.py:130-140` (`LongbridgeReadonlyPlaceholder`); `packages/broker_adapters/src/aqts_broker/contracts.py:87-97` (`LongbridgeReadonlyContract`) | When a symbol is missing from `parquet_lake` (such as `9988.HK`, which exists in `longbridge_paper_snapshot.json` holdings/watchlist but has no directory under `parquet_lake/normalized/market=HK/`), `_load_bars_for_symbol` silently falls back to `math.sin()` `_generate_bars(..., origin_tag=SYNTHETIC)`. `LongbridgeReadonlyPlaceholder.read_bars()` raises `NotImplementedError` and `LongbridgeReadonlyContract.assert_not_live()` fails closed. Additionally, `app.py:900` hardcodes `lot_sizes[sym] = 100 if mkt == Market.HK else 1` instead of using `static_info().lot_size` (which breaks HK stocks with non-100 lot sizes). | `CONFIRMED` (Defective in V1) |
| **`BUG-MD-02`** | `apps/api/src/aqts_api/app.py` (entire router); `apps/web/static/pages/page_market.js:17,31-32,160`; `packages/data_engine/src/aqts_data/longbridge_quotes.py:27-67` | Zero live quote/depth or WebSocket streaming endpoints exist in `app.py` (`/ws/quotes` does not exist). `page_market.js` disables minute bars (`分钟 (未支持)`) and only fetches `GET /api/market-data/bars` (`1D` daily). `longbridge_quotes.py` only implements `normalize_daily_quote()` for completed daily bars and has no `QuoteContext` adapter, subscription manager, reconnect handler, or push normalizer. | `CONFIRMED` (Defective in V1) |
| **`BUG-MD-03`** | `/opt/1panel/www/conf.d/aqts.quoriva.eu.cc.conf:30-40` | OpenResty `location /` sets `proxy_http_version 1.1` and `proxy_buffering off`, **but omits `proxy_set_header Upgrade $http_upgrade;` and `proxy_set_header Connection "upgrade";`**, preventing WebSocket upgrade handshake through `https://aqts.quoriva.eu.cc/`. | `CONFIRMED` (Defective in V1) |
| **`BUG-MD-04` (New)** | `aqts_paper_secrets/fetch_longbridge_raw.py:112`, `ingest_longbridge_to_lake.py:44-59,119`, `packages/data_engine/src/aqts_data/quality.py:191-203` | `Candlestick.timestamp` naive OS-local (`CET`) date extraction shifted all HK daily bars in `parquet_lake` back by `-1` day (including storing Monday bars on Sundays as `CLEAN` because `DataQualityValidator` does not check `is_trading_day()`). | `CONFIRMED` (Defective in V1 lake) |

---

## 7. Items Not Tested / Blocked in This Audit

| Item | Tag | Reason |
| :--- | :--- | :--- |
| Live HK `PushQuote` ticks & HK LV2 10-level `depth()` | `NOT_TESTED` | Audit ran at `2026-12-05T00:18+08:00` HKT (Saturday after midnight, HKEX closed); additionally `HK_L2_Mainland_all_platforms` notes mainland-China restriction while host is in Germany (`CET`). |
| US Options live quote/chain data | `BLOCKED` | Account lacks `USOption` OpenAPI quote package (`OpenApiException code=301604: "no quote access"`). |
| AQTS `aqts-web` WebSocket runtime & V2 ingestion | `NOT_TESTED` | Read-only audit wave; V1 `aqts` source code and `aqts_runtime_state` production lake were intentionally left unmodified until Wave 3. |
