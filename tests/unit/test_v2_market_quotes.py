"""Unit and FastAPI TestClient tests for V2 market data, TZ fix, and real-time quotes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aqts_api.routes_quotes import create_quotes_router
from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar, QualityIssueCode
from aqts_core.runtime_mode import ModeIsolationError, RuntimeMode
from aqts_core.types import Currency, Market
from aqts_data.longbridge_quotes import (
    classify_market_session,
    normalize_naive_exchange_datetime,
    normalize_push_quote,
)
from aqts_data.quality import DataQualityValidator
from aqts_data.realtime_quotes import RealtimeQuoteHub


def test_bug_md_04_naive_cet_datetime_normalizes_to_exchange_date() -> None:
    # 2026-12-04 00:00:00 HKT == 2026-12-03 16:00:00 UTC == 2026-12-03 17:00:00 CET
    berlin = ZoneInfo("Europe/Berlin")
    hk_naive = datetime(2026, 12, 3, 17, 0, 0)
    hk_exch = normalize_naive_exchange_datetime(hk_naive, Market.HK, local_tz=berlin)
    assert hk_exch.date() == date(2026, 12, 4)
    assert hk_exch.astimezone(UTC) == datetime(2026, 12, 3, 16, 0, 0, tzinfo=UTC)

    # US daily bar: 2026-12-04 00:00:00 EST == 2026-12-04 05:00:00 UTC == 2026-12-04 06:00:00 CET
    us_naive = datetime(2026, 12, 4, 6, 0, 0)
    us_exch = normalize_naive_exchange_datetime(us_naive, Market.US, local_tz=berlin)
    assert us_exch.date() == date(2026, 12, 4)
    assert us_exch.astimezone(UTC) == datetime(2026, 12, 4, 5, 0, 0, tzinfo=UTC)

    # Default host-tz path returns tz-aware datetime in exchange timezone
    default_exch = normalize_naive_exchange_datetime(datetime(2026, 12, 4, 12, 0, 0), Market.US)
    assert default_exch.tzinfo is not None
    assert str(default_exch.tzinfo) == "America/New_York"


def test_classify_market_session_states() -> None:
    # US regular session: 2026-12-04 11:00 EST == 16:00 UTC
    assert classify_market_session(Market.US, datetime(2026, 12, 4, 16, 0, tzinfo=UTC)) == "OPEN"
    # US pre-market: 2026-12-04 08:00 EST == 13:00 UTC
    assert (
        classify_market_session(Market.US, datetime(2026, 12, 4, 13, 0, tzinfo=UTC)) == "PRE_POST"
    )
    # US post-market: 2026-12-04 17:30 EST == 22:30 UTC
    assert (
        classify_market_session(Market.US, datetime(2026, 12, 4, 22, 30, tzinfo=UTC)) == "PRE_POST"
    )
    # US weekend: 2026-12-05 Saturday
    assert classify_market_session(Market.US, datetime(2026, 12, 5, 16, 0, tzinfo=UTC)) == "CLOSED"

    # HK morning session: 2026-12-04 10:00 HKT == 02:00 UTC
    assert classify_market_session(Market.HK, datetime(2026, 12, 4, 2, 0, tzinfo=UTC)) == "OPEN"
    # HK lunch break: 2026-12-04 12:30 HKT == 04:30 UTC
    assert classify_market_session(Market.HK, datetime(2026, 12, 4, 4, 30, tzinfo=UTC)) == "CLOSED"
    # HK afternoon session: 2026-12-04 14:30 HKT == 06:30 UTC
    assert classify_market_session(Market.HK, datetime(2026, 12, 4, 6, 30, tzinfo=UTC)) == "OPEN"
    # HK closed evening: 2026-12-04 20:00 HKT == 12:00 UTC
    assert classify_market_session(Market.HK, datetime(2026, 12, 4, 12, 0, tzinfo=UTC)) == "CLOSED"
    # Unsupported market without hint
    assert classify_market_session("XX", datetime(2026, 12, 4, 12, 0, tzinfo=UTC)) == "UNKNOWN"


def test_quality_quarantines_weekend_and_holiday_hk_bars() -> None:
    # 2026-11-29 is a Sunday (weekend bug seen in V1 700.HK lake)
    sun_open = datetime(2026, 11, 29, 1, 30, tzinfo=UTC)  # 09:30 HKT
    sun_close = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
    sunday_hk_bar = NormalizedBar(
        instrument_uid="LONGBRIDGE:700.HK",
        symbol="700.HK",
        market=Market.HK,
        currency=Currency.HKD,
        interval=BarInterval.D1,
        provider="LONGBRIDGE_QUOTE",
        origin_tag=DataOriginTag.LICENSED_DATA,
        timestamp_utc=sun_open,
        market_date=date(2026, 11, 29),
        exchange_tz="Asia/Hong_Kong",
        ingested_at_utc=sun_close,
        available_at_utc=sun_close,
        data_version="v1",
        open_raw=Decimal("356.00"),
        high_raw=Decimal("360.00"),
        low_raw=Decimal("355.00"),
        close_raw=Decimal("359.20"),
        volume=37_167_039,
    )
    # 2026-11-30 is Monday (valid HK trading day)
    mon_open = datetime(2026, 11, 30, 1, 30, tzinfo=UTC)
    mon_close = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    monday_hk_bar = NormalizedBar(
        instrument_uid="LONGBRIDGE:700.HK",
        symbol="700.HK",
        market=Market.HK,
        currency=Currency.HKD,
        interval=BarInterval.D1,
        provider="LONGBRIDGE_QUOTE",
        origin_tag=DataOriginTag.LICENSED_DATA,
        timestamp_utc=mon_open,
        market_date=date(2026, 11, 30),
        exchange_tz="Asia/Hong_Kong",
        ingested_at_utc=mon_close,
        available_at_utc=mon_close,
        data_version="v1",
        open_raw=Decimal("359.00"),
        high_raw=Decimal("362.00"),
        low_raw=Decimal("357.00"),
        close_raw=Decimal("361.00"),
        volume=20_000_000,
    )
    # 2026-04-03 is Good Friday (HKEX holiday)
    hol_open = datetime(2026, 4, 3, 1, 30, tzinfo=UTC)
    hol_close = datetime(2026, 4, 3, 8, 0, tzinfo=UTC)
    holiday_hk_bar = NormalizedBar(
        instrument_uid="LONGBRIDGE:9988.HK",
        symbol="9988.HK",
        market=Market.HK,
        currency=Currency.HKD,
        interval=BarInterval.D1,
        provider="LONGBRIDGE_QUOTE",
        origin_tag=DataOriginTag.LICENSED_DATA,
        timestamp_utc=hol_open,
        market_date=date(2026, 4, 3),
        exchange_tz="Asia/Hong_Kong",
        ingested_at_utc=hol_close,
        available_at_utc=hol_close,
        data_version="v1",
        open_raw=Decimal("83.00"),
        high_raw=Decimal("84.00"),
        low_raw=Decimal("82.00"),
        close_raw=Decimal("83.50"),
        volume=10_000_000,
    )

    clean, quarantined, report = DataQualityValidator().validate(
        (holiday_hk_bar, sunday_hk_bar, monday_hk_bar),
        expected_version="v1",
        check_missing_days=False,
    )
    assert clean == (monday_hk_bar,)
    assert len(quarantined) == 2
    assert report.issue_counts[QualityIssueCode.NON_TRADING_DAY_BAR.value] == 2


def test_normalize_push_quote_handles_naive_timestamps() -> None:
    recv = datetime(2026, 12, 4, 16, 18, 0, tzinfo=UTC)
    # Naive CET timestamp 17:17:59 -> 16:17:59 UTC -> 1000ms latency
    raw = {
        "symbol": "AAPL.US",
        "last_done": "348.250",
        "bid": "348.200",
        "ask": "348.260",
        "bid_size": 15,
        "ask_size": 40,
        "volume": 10_694_713,
        "turnover": "3721000000.00",
        "timestamp": datetime(2026, 12, 4, 17, 17, 59),
        "entitlement_status": "ENTITLED",
        "subscription_confirmed": True,
    }
    norm = normalize_push_quote(
        raw,
        received_at_utc=recv,
        local_tz=ZoneInfo("Europe/Berlin"),
    )
    assert norm["last_price"] == Decimal("348.250")
    assert norm["bid"] == Decimal("348.200")
    assert norm["ask"] == Decimal("348.260")
    assert norm["market_time_utc"] == datetime(2026, 12, 4, 16, 17, 59, tzinfo=UTC)
    assert norm["latency_ms"] == 1000.0
    assert norm["market_session_state"] == "OPEN"
    assert norm["subscription_confirmed"] is True


def test_offline_replay_forbids_sidecar_and_live_mode() -> None:
    with pytest.raises(ModeIsolationError):
        RealtimeQuoteHub(mode="LIVE")

    call_count = 0

    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        raise AssertionError("OFFLINE_REPLAY must never perform network calls")

    client = httpx.Client(transport=httpx.MockTransport(fail_if_called))
    hub = RealtimeQuoteHub(mode=RuntimeMode.OFFLINE_REPLAY, http_client=client)

    snaps = hub.get_live_quotes(["AAPL.US", "700.HK"])
    assert call_count == 0
    assert len(snaps) == 2
    for snap in snaps:
        assert snap.source == "OFFLINE_DISABLED"
        assert snap.status_badge == "OFFLINE_DISABLED"
        assert snap.entitlement_status == "OFFLINE_DISABLED"
        assert snap.last_price is None

    with pytest.raises(ModeIsolationError):
        hub.subscribe(["AAPL.US"])

    app = FastAPI()
    app.include_router(create_quotes_router(hub))
    with TestClient(app) as tc:
        r_live = tc.get("/api/quotes/live?symbols=AAPL.US")
        assert r_live.status_code == 200
        body = r_live.json()
        assert body["status"] == "OFFLINE_DISABLED"
        assert body["quotes"][0]["status_badge"] == "OFFLINE_DISABLED"
        assert body["quotes"][0]["last_price"] is None

        r_sub = tc.post("/api/quotes/subscribe", json={"symbols": ["AAPL.US"]})
        assert r_sub.status_code == 403

        r_ent = tc.get("/api/quotes/entitlements")
        assert r_ent.status_code == 200
        assert r_ent.json()["status"] == "OFFLINE_DISABLED"

        with tc.websocket_connect("/ws/quotes?symbols=AAPL.US") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "snapshot"
            assert msg["connection_state"] == "OFFLINE_DISABLED"
            assert msg["quotes"][0]["status_badge"] == "OFFLINE_DISABLED"
            ws.send_text(json.dumps({"action": "ping"}))
            pong = ws.receive_json()
            assert pong["type"] == "pong"

    assert call_count == 0


def test_shadow_online_push_snapshot_stale_closed_permission_and_reconnect() -> None:
    # Fixed open US market clock: Friday 2026-12-04 16:18:00 UTC (11:18:00 EST)
    now_utc = datetime(2026, 12, 4, 16, 18, 0, tzinfo=UTC)
    reconnected = {"count": 0, "state": "CONNECTED"}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/subscribe":
            payload = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "subscribed_symbols": payload["symbols"],
                    "connection_state": reconnected["state"],
                },
            )
        if path == "/v1/entitlements":
            return httpx.Response(
                200,
                json={
                    "markets": {"US": {"USAA": "NBBO"}, "HK": {"HKAA": "LV1"}},
                    "packages": [{"key": "US_QBBO_OpenAPI", "name": "LV1 Real-time Quotes"}],
                    "has_us_option": False,
                },
            )
        if path == "/v1/static-info":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"symbol": "AAPL.US", "currency": "USD", "lot_size": 1},
                        {"symbol": "700.HK", "currency": "HKD", "lot_size": 100},
                    ]
                },
            )
        if path == "/v1/simulate-disconnect":
            reconnected["count"] += 1
            reconnected["state"] = "CONNECTED"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "connection_state": "CONNECTED",
                    "reconnect_count": reconnected["count"],
                    "subscribed_symbols": ["AAPL.US", "MSFT.US"],
                },
            )
        if path == "/v1/quotes":
            return httpx.Response(
                200,
                json={
                    "connection_state": reconnected["state"],
                    "quotes": [
                        # 1) Fresh live WS push (1s old)
                        {
                            "symbol": "AAPL.US",
                            "source": "LONGBRIDGE_WS_PUSH",
                            "last_price": "348.250",
                            "bid": "348.200",
                            "ask": "348.260",
                            "bid_size": 13,
                            "ask_size": 97,
                            "volume": 10694713,
                            "turnover": "3720000000.00",
                            "market_time_utc": (now_utc - timedelta(seconds=1)).isoformat(),
                            "received_at_utc": now_utc.isoformat(),
                            "latency_ms": 1000.0,
                            "market_session_state": "OPEN",
                            "entitlement_status": "ENTITLED",
                            "subscription_confirmed": True,
                        },
                        # 2) Stale US quote during open hours (25s old > 15s threshold)
                        {
                            "symbol": "MSFT.US",
                            "source": "LONGBRIDGE_SNAPSHOT",
                            "last_price": "452.900",
                            "bid": "452.800",
                            "ask": "452.950",
                            "bid_size": 40,
                            "ask_size": 80,
                            "volume": 9544874,
                            "turnover": "4300000000.00",
                            "market_time_utc": (now_utc - timedelta(seconds=25)).isoformat(),
                            "received_at_utc": now_utc.isoformat(),
                            "latency_ms": 25000.0,
                            "market_session_state": "OPEN",
                            "entitlement_status": "ENTITLED",
                            "subscription_confirmed": True,
                        },
                        # 3) Closed HK market quote (from 08:08 UTC = 16:08 HKT)
                        {
                            "symbol": "700.HK",
                            "source": "LONGBRIDGE_SNAPSHOT",
                            "last_price": "334.400",
                            "bid": "334.200",
                            "ask": "334.400",
                            "bid_size": 66500,
                            "ask_size": 766400,
                            "volume": 24833868,
                            "turnover": "8300000000.00",
                            "market_time_utc": "2026-12-04T08:08:14+00:00",
                            "received_at_utc": now_utc.isoformat(),
                            "latency_ms": 29386000.0,
                            "market_session_state": "CLOSED",
                            "entitlement_status": "ENTITLED",
                            "subscription_confirmed": True,
                        },
                        # 4) Permission-insufficient option quote
                        {
                            "symbol": "AAPL261218C250000.US",
                            "source": "LONGBRIDGE_SNAPSHOT",
                            "last_price": None,
                            "bid": None,
                            "ask": None,
                            "market_time_utc": None,
                            "received_at_utc": now_utc.isoformat(),
                            "latency_ms": None,
                            "market_session_state": "OPEN",
                            "entitlement_status": "PERMISSION_INSUFFICIENT",
                            "subscription_confirmed": False,
                            "error": "OpenApiException 301604: no quote access",
                        },
                    ],
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    hub = RealtimeQuoteHub(
        mode=RuntimeMode.SHADOW_ONLINE,
        sidecar_url="http://127.0.0.1:8012",
        http_client=client,
        clock=lambda: now_utc,
    )
    static_map = hub.get_static_info(["AAPL.US", "700.HK"])
    assert static_map["700.HK"]["lot_size"] == 100

    async def fake_ws_stream(
        _hub: RealtimeQuoteHub, _syms: list[str]
    ) -> AsyncIterator[dict[str, object]]:
        yield {
            "symbol": "AAPL.US",
            "source": "LONGBRIDGE_WS_PUSH",
            "last_price": "348.350",
            "bid": "348.340",
            "ask": "348.360",
            "bid_size": 20,
            "ask_size": 30,
            "volume": 10700000,
            "market_time_utc": (now_utc - timedelta(seconds=1)).isoformat(),
            "received_at_utc": now_utc.isoformat(),
            "market_session_state": "OPEN",
            "entitlement_status": "ENTITLED",
            "subscription_confirmed": True,
        }
        await asyncio.sleep(0.05)

    app = FastAPI()
    app.include_router(create_quotes_router(hub, ws_stream_factory=fake_ws_stream))

    with TestClient(app) as tc:
        r_sub = tc.post("/api/quotes/subscribe", json={"symbols": ["AAPL.US", "MSFT.US"]})
        assert r_sub.status_code == 200
        assert r_sub.json()["subscribed_symbols"] == ["AAPL.US", "MSFT.US"]

        r_ent = tc.get("/api/quotes/entitlements")
        assert r_ent.status_code == 200
        assert r_ent.json()["has_us_option"] is False

        r_live = tc.get("/api/quotes/live?symbols=AAPL.US,MSFT.US,700.HK,AAPL261218C250000.US")
        assert r_live.status_code == 200
        quotes = {q["symbol"]: q for q in r_live.json()["quotes"]}

        assert quotes["AAPL.US"]["source"] == "LONGBRIDGE_WS_PUSH"
        assert quotes["AAPL.US"]["status_badge"] == "LIVE"
        assert quotes["AAPL.US"]["stale"] is False

        assert quotes["MSFT.US"]["source"] == "LONGBRIDGE_SNAPSHOT"
        assert quotes["MSFT.US"]["status_badge"] == "STALE"
        assert quotes["MSFT.US"]["stale"] is True

        assert quotes["700.HK"]["status_badge"] == "MARKET_CLOSED"
        assert quotes["700.HK"]["stale"] is False
        assert quotes["700.HK"]["lot_size"] == 100

        assert quotes["AAPL261218C250000.US"]["status_badge"] == "PERMISSION_INSUFFICIENT"
        assert quotes["AAPL261218C250000.US"]["last_price"] is None

        # WS stream receives initial snapshot + live push event + dynamic subscribe
        with tc.websocket_connect("/ws/quotes?symbols=AAPL.US") as ws:
            snap_msg = ws.receive_json()
            assert snap_msg["type"] == "snapshot"
            assert snap_msg["quotes"][0]["symbol"] == "AAPL.US"
            push_msg = ws.receive_json()
            assert push_msg["type"] == "quote"
            assert push_msg["quote"]["last_price"] == "348.350"
            ws.send_text(json.dumps({"symbols": ["AAPL.US", "700.HK"]}))
            snap_msg_2 = ws.receive_json()
            assert snap_msg_2["type"] == "snapshot"
            assert {q["symbol"] for q in snap_msg_2["quotes"]} == {"AAPL.US", "700.HK"}


def test_sidecar_unavailable_never_fabricates_prices() -> None:
    def broken_transport(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    client = httpx.Client(transport=httpx.MockTransport(broken_transport))
    hub = RealtimeQuoteHub(mode=RuntimeMode.SHADOW_ONLINE, http_client=client)
    snaps = hub.get_live_quotes(["AAPL.US"])
    assert len(snaps) == 1
    assert snaps[0].source == "SIDECAR_UNAVAILABLE"
    assert snaps[0].status_badge == "UNAVAILABLE"
    assert snaps[0].connection_state == "DISCONNECTED"
    assert snaps[0].last_price is None


def test_web_market_ui_telemetry_fields_and_badges_present() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    page_js = (root / "apps/web/static/pages/page_market.js").read_text(encoding="utf-8")
    core_js = (root / "apps/web/static/core.js").read_text(encoding="utf-8")
    glass_css = (root / "apps/web/static/glass.css").read_text(encoding="utf-8")

    for label in (
        "数据来源",
        "股票代码",
        "最新价",
        "Bid",
        "Ask",
        "成交量",
        "市场时间",
        "本地接收时间",
        "延迟",
        "连接状态",
        "权限状态",
    ):
        assert label in page_js
    assert "/ws/quotes" in page_js
    assert "/api/quotes/live" in page_js
    for badge in ("休市", "延迟", "权限不足", "离线模式"):
        assert badge in core_js
    assert ".quote-telemetry-bar" in glass_css
