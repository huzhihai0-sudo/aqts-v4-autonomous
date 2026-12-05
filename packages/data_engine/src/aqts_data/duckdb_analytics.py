"""DuckDB SQL analytics and strict Point-in-Time (PIT) query engine over Parquet lake."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from aqts_core.types import require_tz_aware
from aqts_data.storage_guard import assert_safe_local_db_path

_BAR_IDENTITY = "instrument_uid, interval, CAST(timestamp_utc AS TIMESTAMPTZ)"


def _latest_visible_cte(extra_where: str = "") -> str:
    """Keep the newest visible timestamps; only canonical vN ties have numeric precedence."""
    return f"""
        candidates AS (
            SELECT * FROM read_parquet(?, union_by_name=true)
            WHERE CAST(available_at_utc AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)
            {extra_where}
            QUALIFY dense_rank() OVER (
                PARTITION BY {_BAR_IDENTITY}
                ORDER BY CAST(available_at_utc AS TIMESTAMPTZ) DESC,
                         CAST(ingested_at_utc AS TIMESTAMPTZ) DESC
            ) = 1
        ), pit AS (
            SELECT * FROM candidates
            WINDOW bar AS (PARTITION BY {_BAR_IDENTITY})
            QUALIFY CASE
                WHEN count(*) OVER bar = 1 THEN TRUE
                WHEN bool_and(regexp_full_match(data_version, 'v(0|[1-9][0-9]*)')) OVER bar
                     AND count(DISTINCT data_version) OVER bar = count(*) OVER bar
                THEN row_number() OVER (
                    PARTITION BY {_BAR_IDENTITY}
                    ORDER BY length(data_version) DESC, data_version DESC
                ) = 1
                ELSE error('VERSION_CONFLICT: ambiguous revisions; pin a data_version')
            END
        )
    """  # noqa: S608


class DuckDBAnalyticsEngine:
    """Executes read-only SQL queries directly against partitioned Parquet files."""

    def __init__(self, lake_root: str | Path) -> None:
        raw_path = Path(lake_root)
        if ".." in raw_path.parts:
            raise ValueError(f"Unsafe path traversal in lake_root: {lake_root!r}")
        self._root = assert_safe_local_db_path(raw_path)
        norm_dir = self._root / "normalized"
        for check_path in (self._root, norm_dir):
            if check_path.is_symlink():
                raise ValueError(f"Unsafe symlink in data lake: {check_path}")
        if norm_dir.exists():
            for child in norm_dir.rglob("*"):
                if child.is_symlink():
                    raise ValueError(f"Unsafe symlink in data lake: {child}")
        self._norm_dir = norm_dir
        self._glob = str(self._norm_dir / "**" / "*.parquet")
        self._conn = duckdb.connect(database=":memory:")

    def __enter__(self) -> DuckDBAnalyticsEngine:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def _has_parquet_files(self) -> bool:
        return self._norm_dir.exists() and any(self._norm_dir.rglob("*.parquet"))

    def _query(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        rel = self._conn.execute(sql, params or [])
        cols = [d[0] for d in rel.description] if rel.description else []
        return [dict(zip(cols, row, strict=True)) for row in rel.fetchall()]

    def query_pit_bars(
        self,
        as_of_utc: datetime,
        symbols: tuple[str, ...] | None = None,
        market: str | None = None,
        interval: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        data_version: str | None = None,
    ) -> list[dict[str, Any]]:
        """Strict Point-in-Time query: never returns bars with available_at_utc > as_of_utc."""
        require_tz_aware(as_of_utc, "as_of_utc")
        if start_date is not None:
            date.fromisoformat(start_date)
        if end_date is not None:
            date.fromisoformat(end_date)
        if not self._has_parquet_files():
            return []

        clauses: list[str] = []
        params: list[Any] = [self._glob, as_of_utc.isoformat()]
        if data_version:  # explicit pin: restrict candidate versions before picking the latest
            clauses.append("data_version = ?")
            params.append(data_version)
        if symbols:
            clauses.append(f"symbol IN ({','.join('?' for _ in symbols)})")
            params.extend(symbols)
        if market:
            clauses.append("market = ?")
            params.append(market)
        if interval:
            clauses.append("interval = ?")
            params.append(interval)
        inner = "".join(f" AND {c}" for c in clauses)

        outer: list[str] = []
        if start_date:
            outer.append("market_date >= ?")
            params.append(start_date)
        if end_date:
            outer.append("market_date <= ?")
            params.append(end_date)
        where_sql = (" WHERE " + " AND ".join(outer)) if outer else ""
        # inner predicates (data_version/symbol/market/interval) precede outer date bounds.
        sql = (
            f"WITH {_latest_visible_cte(inner)} "  # noqa: S608
            "SELECT symbol, market, interval, market_date, timestamp_utc, "
            "available_at_utc, data_version, origin_tag, "
            "CAST(close_raw AS DOUBLE) AS close_raw, volume, quality_status "
            f"FROM pit{where_sql} "
            "ORDER BY symbol, market_date, CAST(timestamp_utc AS TIMESTAMPTZ)"
        )
        return self._query(sql, params)

    def query_cross_market_alignment(
        self, us_symbol: str, hk_symbol: str, as_of_utc: datetime
    ) -> list[dict[str, Any]]:
        require_tz_aware(as_of_utc, "as_of_utc")
        if not self._has_parquet_files():
            return []
        sql = (
            f"WITH {_latest_visible_cte('AND symbol IN (?, ?)')}, "  # noqa: S608
            "base AS ("
            "  SELECT symbol, market_date, CAST(close_raw AS DOUBLE) AS close_raw FROM pit"
            "), "
            "us AS (SELECT market_date, close_raw AS us_close FROM base WHERE symbol = ?), "
            "hk AS (SELECT market_date, close_raw AS hk_close FROM base WHERE symbol = ?) "
            "SELECT COALESCE(us.market_date, hk.market_date) AS aligned_date, "
            "       us.us_close, hk.hk_close "
            "FROM us FULL OUTER JOIN hk ON us.market_date = hk.market_date "
            "ORDER BY aligned_date"
        )
        return self._query(
            sql,
            [self._glob, as_of_utc.isoformat(), us_symbol, hk_symbol, us_symbol, hk_symbol],
        )

    def query_rolling_stats(
        self, symbol: str, as_of_utc: datetime, window: int = 5
    ) -> list[dict[str, Any]]:
        require_tz_aware(as_of_utc, "as_of_utc")
        if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
            raise ValueError("window must be positive")
        if not self._has_parquet_files():
            return []
        preceding = int(window - 1)
        sql = (
            f"WITH {_latest_visible_cte('AND symbol = ?')} "  # noqa: S608
            "SELECT symbol, market_date, "
            "       CAST(close_raw AS DOUBLE) AS close_raw, "
            "       AVG(CAST(close_raw AS DOUBLE)) OVER ("
            "           PARTITION BY symbol "
            "           ORDER BY market_date, CAST(timestamp_utc AS TIMESTAMPTZ) "
            f"          ROWS BETWEEN {preceding} PRECEDING AND CURRENT ROW"
            "       ) AS rolling_ma "
            "FROM pit "
            "ORDER BY market_date, CAST(timestamp_utc AS TIMESTAMPTZ)"
        )
        return self._query(sql, [self._glob, as_of_utc.isoformat(), symbol])

    def query_quality_summary(self) -> list[dict[str, Any]]:
        if not self._has_parquet_files():
            return []
        sql = (
            "SELECT market, symbol, origin_tag, data_version, quality_status, "
            "       COUNT(*) AS bar_count, "
            "       MIN(market_date) AS first_date, "
            "       MAX(market_date) AS last_date "
            "FROM read_parquet(?, union_by_name=true) "
            "GROUP BY market, symbol, origin_tag, data_version, quality_status "
            "ORDER BY market, symbol"
        )
        return self._query(sql, [self._glob])

    def query_symbol_catalog(self) -> list[dict[str, Any]]:
        """Fast DuckDB aggregation over all normalized Parquet partitions by symbol."""
        if not self._has_parquet_files():
            return []
        sql = (
            "SELECT "
            "  symbol, "
            "  arg_min(market, CAST(timestamp_utc AS TIMESTAMPTZ)) AS market, "
            "  arg_min(currency, CAST(timestamp_utc AS TIMESTAMPTZ)) AS currency, "
            "  CAST(COUNT(*) AS BIGINT) AS row_count, "
            "  MIN(market_date) AS start_date, "
            "  MAX(market_date) AS end_date, "
            "  arg_max(data_version, CAST(timestamp_utc AS TIMESTAMPTZ)) AS data_version, "
            "  string_agg(DISTINCT origin_tag, '+' ORDER BY origin_tag) AS origin_tag, "
            "  arg_min(provider, CAST(timestamp_utc AS TIMESTAMPTZ)) AS provider, "
            "  arg_max(ingested_at_utc, CAST(ingested_at_utc AS TIMESTAMPTZ)) "
            "    AS last_ingested_at_utc "
            "FROM read_parquet(?, union_by_name=true) "
            "GROUP BY symbol "
            "ORDER BY symbol"
        )
        rows = self._query(sql, [self._glob])
        for row in rows:
            row["row_count"] = int(row["row_count"])
        return rows
