"""CSV, JSON, Parquet importers, synthetic generator, and Longbridge read-only placeholder."""

from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pyarrow.parquet as pq

from aqts_core.data_models import BarInterval, DataOriginTag, NormalizedBar
from aqts_core.types import Currency, Market
from aqts_data.market_rules import MarketCalendarService


def _row_to_bar(row: dict[str, str], default_origin: DataOriginTag) -> NormalizedBar:
    return NormalizedBar(
        instrument_uid=row["instrument_uid"],
        symbol=row["symbol"],
        market=Market(row["market"]),
        currency=Currency(row["currency"]),
        interval=BarInterval(row["interval"]),
        provider=row["provider"],
        origin_tag=DataOriginTag(row.get("origin_tag", default_origin.value)),
        timestamp_utc=datetime.fromisoformat(row["timestamp_utc"]),
        market_date=date.fromisoformat(row["market_date"]),
        exchange_tz=row["exchange_tz"],
        ingested_at_utc=datetime.fromisoformat(row["ingested_at_utc"]),
        available_at_utc=datetime.fromisoformat(row["available_at_utc"]),
        data_version=row["data_version"],
        open_raw=Decimal(row["open_raw"]),
        high_raw=Decimal(row["high_raw"]),
        low_raw=Decimal(row["low_raw"]),
        close_raw=Decimal(row["close_raw"]),
        volume=int(row["volume"]),
        is_closed=str(row.get("is_closed", "true")).lower() == "true",
    )


def import_from_csv(
    csv_path: str | Path, origin_tag: DataOriginTag = DataOriginTag.SYNTHETIC
) -> tuple[NormalizedBar, ...]:
    with Path(csv_path).open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        return tuple(_row_to_bar(row, origin_tag) for row in reader)


def import_from_json(
    json_path: str | Path, origin_tag: DataOriginTag = DataOriginTag.SYNTHETIC
) -> tuple[NormalizedBar, ...]:
    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    rows = payload["bars"] if isinstance(payload, dict) else payload
    return tuple(_row_to_bar(row, origin_tag) for row in rows)


def import_from_parquet(parquet_path: str | Path) -> tuple[NormalizedBar, ...]:
    table = pq.read_table(parquet_path)
    pydict = table.to_pydict()
    n = table.num_rows
    out: list[NormalizedBar] = []
    for i in range(n):
        row = {k: str(pydict[k][i]) for k in pydict}
        out.append(_row_to_bar(row, DataOriginTag.SYNTHETIC))
    return tuple(out)


def generate_synthetic_bars(
    symbol: str,
    market: Market,
    start_date: date,
    num_days: int,
    base_price: Decimal,
    data_version: str = "syn-v1",
) -> tuple[NormalizedBar, ...]:
    """Generate explicitly tagged SYNTHETIC daily bars respecting US/HK market calendars."""
    cal = MarketCalendarService()
    ccy = Currency.USD if market == Market.US else Currency.HKD
    tz_name = "America/New_York" if market == Market.US else "Asia/Hong_Kong"
    uid = f"SYN:{market.value}:{symbol}"
    days: list[date] = []
    cur = start_date
    while len(days) < num_days:
        if cal.is_trading_day(market, cur):
            days.append(cur)
        cur += timedelta(days=1)

    bars: list[NormalizedBar] = []
    px = base_price
    ingested = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    for idx, d in enumerate(days):
        sess = cal.get_session(market, d)
        drift = Decimal("1.006") if idx % 3 != 0 else Decimal("0.992")
        o_px = px.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        c_px = (px * drift).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        h_px = (max(o_px, c_px) * Decimal("1.012")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        l_px = (min(o_px, c_px) * Decimal("0.988")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        bars.append(
            NormalizedBar(
                instrument_uid=uid,
                symbol=symbol,
                market=market,
                currency=ccy,
                interval=BarInterval.D1,
                provider="LOCAL_SYNTHETIC_GENERATOR",
                origin_tag=DataOriginTag.SYNTHETIC,
                timestamp_utc=sess.open_utc,
                market_date=d,
                exchange_tz=tz_name,
                ingested_at_utc=ingested,
                available_at_utc=sess.close_utc,
                data_version=data_version,
                open_raw=o_px,
                high_raw=h_px,
                low_raw=l_px,
                close_raw=c_px,
                volume=100_000 + idx * 5_000,
                tick_size=cal.default_tick_size(market, c_px),
            )
        )
        px = c_px
    return tuple(bars)


class LongbridgeReadonlyPlaceholder:
    """Reserved V0.1 read-only quote adapter slot. No account access or TradeContext."""

    adapter_name = "longbridge_readonly_placeholder"
    supports_order_write = False

    def read_bars(self, symbol: str, as_of: datetime) -> tuple[NormalizedBar, ...]:
        raise NotImplementedError(
            "Longbridge read-only adapter is reserved for TASK-003/004 after explicit "
            "read-only OAuth scope authorization; live/paper accounts are disabled."
        )
