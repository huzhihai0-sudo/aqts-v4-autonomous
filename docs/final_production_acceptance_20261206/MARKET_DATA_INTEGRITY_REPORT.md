# AQTS — Market Data & Longbridge Integrity Report (`MARKET_DATA_INTEGRITY_REPORT.md`)

- **Verified At (UTC):** `2026-12-06T04:10Z` (Sunday — US & HK equity exchanges closed)
- **Raw Evidence:** [phase3_market_data.json](file:///opt/aqts-research/final_production_acceptance_20261206/evidence/phase3_market_data.json)

## 1. Parquet Data Lake & DuckDB Recount (Direct Disk Scan, NOT Old Stats)

| Metric | Old Reported Baseline | Verified Live `/var/lib/aqts/parquet_lake/` Value | Verification Method | Status |
|---|---:|---:|---|---|
| Storage Layout | Flat / 286 files | Hive partitioned `normalized/market={US,HK}/symbol=*/interval=1d/year=*/data.parquet` | `Path.rglob("*.parquet")` | `PASS` |
| Total Parquet Files | `286` (stale) | **`1,036`** (`1,001` US + `35` HK) | Full PyArrow read + DuckDB scan | `PASS` (recounted) |
| Distinct Symbols | `152` | **`152`** (`147` US + `5` HK: `1810.HK`, `3033.HK`, `3476.HK`, `700.HK`, `9988.HK`) | Matches `/api/data/lake/symbols` (`152`) | `PASS` |
| Total Daily Bars | — | **`247,271`** rows (`NVDA.US`: 2,244 rows `2018-01-02..2026-12-04`; `700.HK`: 1,754 rows `2018-01-01..2026-12-03`) | PyArrow & DuckDB `COUNT(*)` identical (`247,271`) | `PASS` |
| Date Span & Intervals | Daily (`1d`) | `2018-01-01` to `2026-12-04`, **100% `interval=1d`** (**0** `1m`/`5m` historical files stored) | Full scan of all 1,036 files | `PASS` (daily only) |
| Schema & Quality Violations | — | `null_close=0`, `dup_date=0`, `non_monotonic=0`, `missing_exchange_tz=0`; `zero_or_neg_volume_rows=197` | Pandas + PyArrow audit | `PASS` |
| Manifest Integrity (`/api/data/lake/symbols`) | `integrity_ok: true` assumed | **`integrity_ok: false`** (**`286` `CORRUPTED_HASH` errors** on `2025`/`2026` files) | Live API + `manifests/lake_manifest.json` (`94,878` bytes, still dated `2026-12-04`, only `286` old entries vs `1,036` `2026-12-05` `lb-v3-fwdadj` files on disk) | **`FAIL` (`BUG-002`, P1/P2)** |

## 2. PIT FX Verification (`usdhkd_pit.json`)

- **File:** `/var/lib/aqts/parquet_lake/fx/usdhkd_pit.json` (`schema_version="aqts-pit-fx-v2"`)
- **Record Count:** **`499`** ECB reference rate points (`ECB_EUROFXREF_HIST`, `https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.xml`), spanning `2024-12-20` (`7.772377`) through `2026-12-04` (`7.833812`).
- **Derived Publication Basis & Provenance Disclosure:** Preserves `available_at_utc` (`15:15:00+00:00` ECB publication timestamp), `pit_timestamp_basis`, `pit_limitation_disclosure`, `retrieval_time_utc`, `records_sha256`, and `max_staleness_hours` (`168h` guard). Does **not** fabricate per-record exact millisecond feed times.

## 3. Live Longbridge Sidecar, Entitlements & Quotes Verification (Read-Only)

- **Sidecar (`http://127.0.0.1:8012/v1/health`):** `connection_state="CONNECTED"`, `reconnect_count=0`, `read_only=true`, `trade_context_enabled=false`, `papertrading=true`, `subscribed_symbols=10` (`1810.HK`, `700.HK`, `AVGO.US`, `GOOG.US`, `NVDA.US`, `SCYB.US`, `SPCX.US`, `SQQQ.US`, `TLT.US`, `TSLA.US`).
- **Entitlements (`GET /api/quotes/entitlements`):** `available=true`; US (`USON=LV1`, `USAA=NBBO`), HK (`HKAA=LV1`, `HKAB=LV2`, `HKAC=LV1`), active packages (`HK_HangSengIndex_AllTerminals`, `US_QBBO_OpenAPI`, `HK_L1_NonMainland_all_platforms`, `CN_Connect`, `2026-12-04` to `2027-01-03`).
- **Live Closed-Market Quotes (`GET /api/quotes/live?symbols=NVDA.US,700.HK,1810.HK`):**
  - `NVDA.US`: `last_price="133.625"`, `source="LONGBRIDGE_WS_PUSH"`, `market_time_utc="2026-12-05T00:59:59+00:00"`, `exchange_tz="America/New_York"`, `market_session_state="CLOSED"`, `status_badge="MARKET_CLOSED"`, `stale=false`.
  - `700.HK`: `last_price="334.400"`, `source="LONGBRIDGE_WS_PUSH"`, `market_time_utc="2026-12-04T08:08:14+00:00"`, `exchange_tz="Asia/Hong_Kong"`, `market_session_state="CLOSED"`, `status_badge="MARKET_CLOSED"`, `stale=false`.
  - `1810.HK`: `last_price="24.020"`, `source="LONGBRIDGE_WS_PUSH"`, `market_session_state="CLOSED"`, `status_badge="MARKET_CLOSED"`, `stale=false`.
- **WebSocket (`ws://127.0.0.1:8010/ws/quotes?symbols=NVDA.US,700.HK`):** Handshake succeeded (`type="snapshot"`, `mode="SHADOW_ONLINE"`, `connection_state="CONNECTED"`, `quotes_cnt=2`), `PASS`.

## 4. Data Source Labeling, Calendar, Search, Lot Size & Gaps Found

| Check | Observed Behaviour & Evidence | Status |
|---|---|---|
| Explicit Source / Freshness Badges | [realtime_quotes.py](file:///opt/aqts/repo/packages/data_engine/src/aqts_data/realtime_quotes.py) enforces `OFFLINE_DISABLED`, `UNAVAILABLE`, `DELAYED`, `STALE`, `MARKET_CLOSED`, `PRE_POST`, `LIVE`, `SYNTHETIC` (synthetic bars clearly tagged). | `PASS` |
| Trading Calendar (`MarketCalendarService`) | `2026-12-06` Sunday -> `False` (US/HK), Thanksgiving `2026-11-26` US -> `False`, `2026-10-01` HK -> `False`. Historical `2018-2024` explicitly marked `ASSUMPTION_HISTORICAL`; post-2026 marked `ASSUMPTION_CARRY_FORWARD`. | `PASS` (disclosed) |
| Symbol Search / Static List | Dedicated `/api/quotes/search` does not exist (`404`); frontend searches over `/api/data/lake/symbols` (`152` symbols) & `/api/watchlist`. | `PASS` (client search) |
| Intraday Minute Bars (`1m`/`5m`) | `0` minute Parquet files in lake; `/api/quotes/history` `404` (only daily `/api/market-data/bars` exists). | `NOT_IMPLEMENTED` (daily-only) |
| **Intraday Live Tick Freq & P50/P95/P99 Latency** | Acceptance ran on Sunday `2026-12-06T04:10Z` when both NYSE/NASDAQ and HKEX are closed. Cannot measure live market-hours tick arrival rate or packet loss. | **`BLOCKED`** |
| Display Board-Lot Endpoint (`BUG-003`) | `GET /api/market-data/board-lots?symbol=UNKNOWN999.HK&market=HK` returned `lot_size=100, source="FALLBACK_DEFAULT_100"` (`1810.HK=200`, `700.HK=100`). Safe fail-closed behavior in `resolve_hk_board_lot_for_order` is verified separately in Phase 4. | **`FAIL` (`BUG-003`, P2)** |
| Bars Basis & Symbol-Market Inference (`BUG-004`) | [app.py](file:///opt/aqts/repo/apps/api/src/aqts_api/app.py#L1659-L1746) hardcodes `adjustment_basis="RAW_UNADJUSTED"` even on `lb-v3-fwdadj` forward-adjusted bars, and defaults `market="US"` when querying `1810.HK` without `market=HK`, misclassifying historical bars as `PROVISIONAL_INTRADAY` (`20:00Z`). | **`FAIL` (`BUG-004`, P2)** |
