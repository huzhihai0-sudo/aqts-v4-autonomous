"""Point-in-time read-only fixture data provider backed by local JSON snapshots."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from aqts_core.types import (
    Currency,
    DataLineage,
    Instrument,
    Market,
    MarketBar,
    require_tz_aware,
)


class JsonFixtureDataProvider:
    """Loads immutable local JSON OHLCV fixtures with strict PIT visibility filtering."""

    def __init__(self, fixture_path: str | Path) -> None:
        self._path = Path(fixture_path)
        raw_bytes = self._path.read_bytes()
        self._sha256 = hashlib.sha256(raw_bytes).hexdigest()
        payload = json.loads(raw_bytes.decode("utf-8"))
        self._source: str = payload["source"]
        self._data_version: str = payload["data_version"]
        inst_raw = payload["instrument"]
        self._instrument = Instrument(
            symbol=inst_raw["symbol"],
            market=Market(inst_raw["market"]),
            currency=Currency(inst_raw["currency"]),
            lot_size=int(inst_raw.get("lot_size", 1)),
            exchange_tz=inst_raw.get("exchange_tz", "America/New_York"),
        )
        lineage = DataLineage(
            source=self._source,
            data_version=self._data_version,
            snapshot_sha256=self._sha256,
        )
        self._bars: tuple[MarketBar, ...] = tuple(
            MarketBar(
                instrument=self._instrument,
                timestamp=datetime.fromisoformat(row["timestamp"]),
                available_at=datetime.fromisoformat(row["available_at"]),
                open=Decimal(row["open"]),
                high=Decimal(row["high"]),
                low=Decimal(row["low"]),
                close=Decimal(row["close"]),
                volume=int(row["volume"]),
                lineage=lineage,
            )
            for row in payload["bars"]
        )

    def read_bars(self, symbol: str, as_of: datetime) -> tuple[MarketBar, ...]:
        require_tz_aware(as_of, "as_of")
        if symbol != self._instrument.symbol:
            return ()
        return tuple(bar for bar in self._bars if bar.available_at <= as_of)
