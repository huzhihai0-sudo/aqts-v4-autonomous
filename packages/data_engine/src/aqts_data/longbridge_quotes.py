"""Clean-room Longbridge quote/timestamp normalizers (zero SDK imports)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market, require_tz_aware
from aqts_data.market_rules import MarketCalendarService

_US_TZ_NAME = "America/New_York"
_HK_TZ_NAME = "Asia/Hong_Kong"
_US_TZ = ZoneInfo(_US_TZ_NAME)
_HK_TZ = ZoneInfo(_HK_TZ_NAME)

_VALID_QUOTE_SOURCES = frozenset({"LONGBRIDGE_WS_PUSH", "LONGBRIDGE_SNAPSHOT"})


class DailyQuote(Protocol):
    @property
    def open(self) -> Decimal: ...
    @property
    def high(self) -> Decimal: ...
    @property
    def low(self) -> Decimal: ...
    @property
    def close(self) -> Decimal: ...
    @property
    def volume(self) -> int: ...


def infer_market_from_symbol(symbol: str, market: Market | str | None = None) -> Market:
    """Resolve Market enum from explicit market hint or symbol suffix."""
    if isinstance(market, Market):
        return market
    if isinstance(market, str) and market.strip():
        upper = market.strip().upper()
        if upper in ("US", "HK"):
            return Market(upper)
    sym_u = symbol.strip().upper()
    if sym_u.endswith(".HK"):
        return Market.HK
    return Market.US


def exchange_tz_for_market(market: Market | str) -> tuple[str, ZoneInfo]:
    """Return canonical IANA timezone name and ZoneInfo for a Market."""
    mkt = market if isinstance(market, Market) else Market(str(market).strip().upper())
    if mkt == Market.HK:
        return _HK_TZ_NAME, _HK_TZ
    return _US_TZ_NAME, _US_TZ


def normalize_naive_exchange_datetime(
    raw_ts: datetime | str,
    market: Market | str,
    *,
    local_tz: tzinfo | None = None,
) -> datetime:
    """Normalize SDK naive OS-local or aware datetime into exchange timezone (BUG-MD-04).

    Longbridge Python SDK returns naive datetimes in the host OS local timezone
    (e.g. Europe/Berlin CET/CEST), not UTC and not the exchange timezone.
    Naive values are localized using ``local_tz`` (or ``datetime.now().astimezone().tzinfo``),
    converted to UTC, and finally converted to ``America/New_York`` or ``Asia/Hong_Kong``.
    """
    dt = datetime.fromisoformat(raw_ts) if isinstance(raw_ts, str) else raw_ts
    if dt.tzinfo is None or dt.utcoffset() is None:
        host_tz = local_tz if local_tz is not None else datetime.now().astimezone().tzinfo
        dt = dt.replace(tzinfo=host_tz)
    ts_utc = dt.astimezone(UTC)
    _, exch_zone = exchange_tz_for_market(market)
    return ts_utc.astimezone(exch_zone)


def classify_market_session(
    market: Market | str,
    at_utc: datetime | None = None,
    *,
    trade_session: str | None = None,
    trade_status: str | None = None,
    calendar: MarketCalendarService | None = None,
) -> str:
    """Classify current exchange session into OPEN, PRE_POST, CLOSED, or UNKNOWN."""
    raw_mkt = market.value if isinstance(market, Market) else str(market).strip().upper()
    if raw_mkt not in ("US", "HK"):
        sess_hint = str(trade_session or "").upper()
        if "INTRADAY" in sess_hint:
            return "OPEN"
        if any(tok in sess_hint for tok in ("PRE", "POST", "OVERNIGHT")):
            return "PRE_POST"
        return "UNKNOWN"

    mkt = Market(raw_mkt)
    now_utc = (at_utc or datetime.now(UTC)).astimezone(UTC)
    cal = calendar or MarketCalendarService()
    _, exch_zone = exchange_tz_for_market(mkt)
    local_dt = now_utc.astimezone(exch_zone)
    local_date = local_dt.date()

    try:
        is_trading = cal.is_trading_day(mkt, local_date)
    except ValueError:
        if local_date.weekday() >= 5:
            return "CLOSED"
        return "UNKNOWN"

    if not is_trading:
        return "CLOSED"

    status_u = str(trade_status or "").upper()
    if any(tok in status_u for tok in ("HALT", "SUSPEND", "DELIST", "EXPIRED")):
        return "CLOSED"

    sess = cal.get_session(mkt, local_date)
    if mkt == Market.US:
        pre_start = datetime.combine(local_date, time(4, 0), tzinfo=exch_zone).astimezone(UTC)
        post_end = datetime.combine(local_date, time(20, 0), tzinfo=exch_zone).astimezone(UTC)
        if sess.open_utc <= now_utc < sess.close_utc:
            return "OPEN"
        if pre_start <= now_utc < sess.open_utc or sess.close_utc <= now_utc < post_end:
            return "PRE_POST"
        return "CLOSED"

    # HKEX
    pre_start = datetime.combine(local_date, time(9, 0), tzinfo=exch_zone).astimezone(UTC)
    if sess.is_half_day:
        cas_end = datetime.combine(local_date, time(12, 10), tzinfo=exch_zone).astimezone(UTC)
        if sess.open_utc <= now_utc < sess.close_utc:
            return "OPEN"
        if pre_start <= now_utc < sess.open_utc or sess.close_utc <= now_utc < cas_end:
            return "PRE_POST"
        return "CLOSED"

    cas_end = datetime.combine(local_date, time(16, 10), tzinfo=exch_zone).astimezone(UTC)
    if sess.lunch_start_utc is not None and sess.lunch_end_utc is not None:
        if (sess.open_utc <= now_utc < sess.lunch_start_utc) or (
            sess.lunch_end_utc <= now_utc < sess.close_utc
        ):
            return "OPEN"
        if sess.lunch_start_utc <= now_utc < sess.lunch_end_utc:
            return "CLOSED"
    elif sess.open_utc <= now_utc < sess.close_utc:
        return "OPEN"
    if pre_start <= now_utc < sess.open_utc or sess.close_utc <= now_utc < cas_end:
        return "PRE_POST"
    return "CLOSED"


def _get_field(payload: Mapping[str, Any] | Any, *names: str) -> Any:
    if isinstance(payload, Mapping):
        for name in names:
            if name in payload and payload[name] is not None:
                return payload[name]
        return None
    for name in names:
        if hasattr(payload, name):
            val = getattr(payload, name)
            if val is not None:
                return val
    return None


def _to_opt_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        dec = Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _to_opt_int(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def normalize_push_quote(
    payload: Mapping[str, Any] | Any,
    *,
    symbol: str | None = None,
    market: Market | str | None = None,
    source: str | None = None,
    received_at_utc: datetime | None = None,
    local_tz: tzinfo | None = None,
    calendar: MarketCalendarService | None = None,
) -> dict[str, Any]:
    """Normalize a push or snapshot quote payload without importing any broker SDK."""
    sym_raw = symbol or _get_field(payload, "symbol")
    if not sym_raw or not str(sym_raw).strip():
        raise ValueError("Quote payload missing symbol")
    clean_symbol = str(sym_raw).strip()
    mkt = infer_market_from_symbol(clean_symbol, market or _get_field(payload, "market"))
    ccy = Currency.HKD if mkt == Market.HK else Currency.USD
    tz_name, _ = exchange_tz_for_market(mkt)

    recv_raw = received_at_utc or _get_field(payload, "received_at_utc")
    if recv_raw is None:
        recv_utc = datetime.now(UTC)
    elif isinstance(recv_raw, str):
        recv_dt = datetime.fromisoformat(recv_raw)
        if recv_dt.tzinfo is None or recv_dt.utcoffset() is None:
            recv_dt = recv_dt.replace(tzinfo=UTC)
        recv_utc = recv_dt.astimezone(UTC)
    else:
        require_tz_aware(recv_raw, "received_at_utc")
        recv_utc = recv_raw.astimezone(UTC)

    raw_ts = _get_field(payload, "market_time_utc", "timestamp")
    market_time_exch: datetime | None = None
    market_time_utc: datetime | None = None
    if raw_ts is not None:
        market_time_exch = normalize_naive_exchange_datetime(raw_ts, mkt, local_tz=local_tz)
        market_time_utc = market_time_exch.astimezone(UTC)

    latency_raw = _get_field(payload, "latency_ms")
    if latency_raw is not None:
        latency_ms: float | None = round(float(latency_raw), 3)
    elif market_time_utc is not None:
        latency_ms = round((recv_utc - market_time_utc).total_seconds() * 1000.0, 3)
    else:
        latency_ms = None

    raw_source = str(source or _get_field(payload, "source") or "LONGBRIDGE_WS_PUSH").strip()
    norm_source = raw_source if raw_source in _VALID_QUOTE_SOURCES else raw_source

    trade_session = _get_field(payload, "trade_session")
    trade_status = _get_field(payload, "trade_status")
    session_state_raw = _get_field(payload, "market_session_state")
    if session_state_raw in {"OPEN", "PRE_POST", "CLOSED", "UNKNOWN"}:
        session_state = str(session_state_raw)
    else:
        session_state = classify_market_session(
            mkt,
            at_utc=recv_utc,
            trade_session=str(trade_session) if trade_session is not None else None,
            trade_status=str(trade_status) if trade_status is not None else None,
            calendar=calendar,
        )

    entitlement_status = str(_get_field(payload, "entitlement_status") or "UNKNOWN")
    sub_confirmed = bool(_get_field(payload, "subscription_confirmed") or False)

    return {
        "symbol": clean_symbol,
        "market": mkt,
        "currency": ccy,
        "source": norm_source,
        "last_price": _to_opt_decimal(_get_field(payload, "last_price", "last_done")),
        "bid": _to_opt_decimal(_get_field(payload, "bid", "best_bid")),
        "ask": _to_opt_decimal(_get_field(payload, "ask", "best_ask")),
        "bid_size": _to_opt_int(_get_field(payload, "bid_size", "bid_volume")),
        "ask_size": _to_opt_int(_get_field(payload, "ask_size", "ask_volume")),
        "volume": _to_opt_int(_get_field(payload, "volume")),
        "turnover": _to_opt_decimal(_get_field(payload, "turnover")),
        "market_time_utc": market_time_utc,
        "market_time_exchange_tz": market_time_exch,
        "exchange_tz": tz_name,
        "received_at_utc": recv_utc,
        "latency_ms": latency_ms,
        "market_session_state": session_state,
        "entitlement_status": entitlement_status,
        "subscription_confirmed": sub_confirmed,
    }


def normalize_daily_quote(
    candle: DailyQuote,
    *,
    symbol: str,
    market: Market,
    session_date: date,
    available_at: datetime,
    received_at: datetime,
    revision: str,
    origin: DataOriginTag,
) -> NormalizedBar:
    """Caller supplies publication and receipt times for this exact revision."""
    require_tz_aware(available_at, "available_at")
    require_tz_aware(received_at, "received_at")
    calendar = MarketCalendarService()
    session = calendar.get_session(market, session_date)
    if available_at < session.close_utc or received_at < available_at:
        raise ValueError("Completed candle requires close <= publication <= receipt")
    if not revision or not symbol.endswith("." + market.value):
        raise ValueError("Missing revision or symbol/market mismatch")
    return NormalizedBar(
        instrument_uid=f"LONGBRIDGE:{symbol}",
        symbol=symbol,
        market=market,
        currency=Currency.USD if market == Market.US else Currency.HKD,
        interval=BarInterval.D1,
        provider="LONGBRIDGE_QUOTE",
        origin_tag=origin,
        timestamp_utc=session.open_utc,
        market_date=session_date,
        exchange_tz=_US_TZ_NAME if market == Market.US else _HK_TZ_NAME,
        ingested_at_utc=received_at,
        available_at_utc=available_at,
        data_version=revision,
        open_raw=candle.open,
        high_raw=candle.high,
        low_raw=candle.low,
        close_raw=candle.close,
        volume=candle.volume,
        tick_size=calendar.default_tick_size(market, candle.close),
    )
