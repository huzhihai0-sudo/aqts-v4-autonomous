"""15-rule financial data quality validator with non-destructive quarantine."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aqts_core.data_models import (
    BarInterval,
    NormalizedBar,
    QualityIssue,
    QualityIssueCode,
    QualityReport,
)
from aqts_core.types import Market
from aqts_data.market_rules import MarketCalendarService


class DataQualityValidator:
    """Detects anomalies and routes bad bars to quarantine without silent mutation."""

    def __init__(
        self,
        calendar: MarketCalendarService | None = None,
        max_daily_jump_pct: Decimal = Decimal("0.35"),
        suspected_split_drop_pct: Decimal = Decimal("0.45"),
    ) -> None:
        self._calendar = calendar or MarketCalendarService()
        self._max_daily_jump_pct = max_daily_jump_pct
        self._suspected_split_drop_pct = suspected_split_drop_pct

    def validate(
        self,
        bars: tuple[NormalizedBar, ...],
        expected_version: str | None = None,
        check_missing_days: bool = True,
    ) -> tuple[
        tuple[NormalizedBar, ...], tuple[tuple[NormalizedBar, QualityIssue], ...], QualityReport
    ]:
        clean: list[NormalizedBar] = []
        quarantined: list[tuple[NormalizedBar, QualityIssue]] = []
        issues: list[QualityIssue] = []

        seen_keys: set[tuple[str, str, datetime]] = set()
        seen_sym_ts: set[tuple[str, str, datetime]] = set()
        seen_daily_uid: set[tuple[str, date]] = set()
        seen_daily_sym: set[tuple[str, date]] = set()
        last_ts_by_uid: dict[str, datetime] = {}
        last_close_by_uid: dict[str, Decimal] = {}
        versions_by_uid: dict[str, set[str]] = {}
        clean_dates_by_key: dict[tuple[str, str], list[date]] = {}

        for bar in bars:
            bar_issues: list[QualityIssue] = []
            d_str = bar.market_date.isoformat()
            raw_dict: dict[str, object] = {
                "symbol": bar.symbol,
                "timestamp_utc": bar.timestamp_utc.isoformat(),
                "close_raw": str(bar.close_raw),
                "volume": bar.volume,
                "data_version": bar.data_version,
            }

            # 1. Missing provider
            if not bar.provider.strip():
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.MISSING_PROVIDER,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        "Provider identifier is empty",
                        raw_dict,
                    )
                )

            # 2. Version conflict
            versions_by_uid.setdefault(bar.instrument_uid, set()).add(bar.data_version)
            if (expected_version and bar.data_version != expected_version) or len(
                versions_by_uid[bar.instrument_uid]
            ) > 1:
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.VERSION_CONFLICT,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        f"Inconsistent data_version: {bar.data_version}",
                        raw_dict,
                    )
                )

            # 3. Unclosed bar
            if not bar.is_closed:
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.UNCLOSED_BAR,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        "Bar is marked unclosed and excluded from daily research",
                        raw_dict,
                    )
                )

            # 4. Non-positive prices
            if min(bar.open_raw, bar.high_raw, bar.low_raw, bar.close_raw) <= Decimal("0"):
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.NON_POSITIVE_PRICE,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        "OHLC contains zero or negative price",
                        raw_dict,
                    )
                )

            # 5. OHLC relation error
            if (
                bar.low_raw > bar.high_raw
                or bar.open_raw > bar.high_raw
                or bar.open_raw < bar.low_raw
                or bar.close_raw > bar.high_raw
                or bar.close_raw < bar.low_raw
            ):
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.OHLC_RELATION_ERROR,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        "OHLC violates low <= open,close <= high",
                        raw_dict,
                    )
                )

            # 6. Negative volume
            if bar.volume < 0:
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.NEGATIVE_VOLUME,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        f"Negative volume: {bar.volume}",
                        raw_dict,
                    )
                )

            # 7. Adjustment anomaly
            if bar.adj_factor <= Decimal("0") or (
                bar.close_adj is not None and bar.close_adj <= Decimal("0")
            ):
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.ADJUSTMENT_ANOMALY,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        f"Invalid adj_factor={bar.adj_factor} or close_adj={bar.close_adj}",
                        raw_dict,
                    )
                )

            # 8. Exchange timezone & Market date mismatch vs UTC timestamp
            expected_tz = "America/New_York" if bar.market == Market.US else "Asia/Hong_Kong"
            tz_error = False
            try:
                ZoneInfo(bar.exchange_tz)
            except (ZoneInfoNotFoundError, ValueError):
                tz_error = True
            if tz_error or bar.exchange_tz != expected_tz:
                tz_error = True
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.TIMEZONE_ERROR,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        (
                            f"Invalid or mismatched exchange_tz={bar.exchange_tz!r} "
                            f"for {bar.market.value} (expected {expected_tz!r})"
                        ),
                        raw_dict,
                    )
                )

            mapped_date = self._calendar.map_utc_to_market_date(bar.timestamp_utc, bar.market)
            date_mismatch = mapped_date != bar.market_date
            if date_mismatch:
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.MARKET_DATE_MISMATCH,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        f"timestamp_utc maps to {mapped_date}, does not match {bar.market_date}",
                        raw_dict,
                    )
                )

            # 8b. Reject non-trading weekend/holiday daily bars (BUG-MD-04)
            if bar.interval == BarInterval.D1:
                try:
                    is_trading_day = self._calendar.is_trading_day(bar.market, bar.market_date)
                except ValueError:
                    is_trading_day = bar.market_date.weekday() < 5
                if not is_trading_day:
                    bar_issues.append(
                        QualityIssue(
                            QualityIssueCode.NON_TRADING_DAY_BAR,
                            "ERROR",
                            bar.symbol,
                            d_str,
                            (
                                f"Daily bar market_date {d_str} is not a trading day "
                                f"for {bar.market.value}"
                            ),
                            raw_dict,
                        )
                    )

            # 9. Duplicate bar (timestamp identity + daily (symbol, market_date) uniqueness)
            ts_utc = bar.timestamp_utc.astimezone(UTC)
            dedup_key = (bar.instrument_uid, bar.interval.value, ts_utc)
            sym_ts_key = (bar.symbol, bar.interval.value, ts_utc)
            is_dup = dedup_key in seen_keys or sym_ts_key in seen_sym_ts
            if bar.interval == BarInterval.D1:
                daily_uid_key = (bar.instrument_uid, bar.market_date)
                daily_sym_key = (bar.symbol, bar.market_date)
                if daily_uid_key in seen_daily_uid or daily_sym_key in seen_daily_sym:
                    is_dup = True
                else:
                    seen_daily_uid.add(daily_uid_key)
                    seen_daily_sym.add(daily_sym_key)
            if is_dup:
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.DUPLICATE_BAR,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        (
                            f"Duplicate bar for ({bar.symbol}, "
                            f"{bar.market_date.isoformat()}, {ts_utc.isoformat()})"
                        ),
                        raw_dict,
                    )
                )
            else:
                seen_keys.add(dedup_key)
                seen_sym_ts.add(sym_ts_key)

            # 10. Out-of-order timestamp (compare aware datetimes, not ISO strings)
            prev_ts = last_ts_by_uid.get(bar.instrument_uid)
            if prev_ts is not None and ts_utc < prev_ts:
                bar_issues.append(
                    QualityIssue(
                        QualityIssueCode.OUT_OF_ORDER_TIMESTAMP,
                        "ERROR",
                        bar.symbol,
                        d_str,
                        f"Timestamp {ts_utc.isoformat()} precedes previous {prev_ts.isoformat()}",
                        raw_dict,
                    )
                )
            elif not tz_error and not date_mismatch:
                last_ts_by_uid[bar.instrument_uid] = ts_utc

            # 11 & 12. Abnormal price jump & suspected unadjusted split
            prev_close = last_close_by_uid.get(bar.instrument_uid)
            if (
                prev_close is not None
                and prev_close > Decimal("0")
                and bar.close_raw > Decimal("0")
            ):
                pct_change = (bar.close_raw - prev_close) / prev_close
                if pct_change <= -self._suspected_split_drop_pct:
                    bar_issues.append(
                        QualityIssue(
                            QualityIssueCode.SUSPECTED_SPLIT,
                            "WARNING",
                            bar.symbol,
                            d_str,
                            f"Suspected unrecorded split: close dropped {pct_change:.2%}",
                            raw_dict,
                        )
                    )
                elif abs(pct_change) >= self._max_daily_jump_pct:
                    bar_issues.append(
                        QualityIssue(
                            QualityIssueCode.ABNORMAL_PRICE_JUMP,
                            "WARNING",
                            bar.symbol,
                            d_str,
                            f"Abnormal daily jump: {pct_change:.2%}",
                            raw_dict,
                        )
                    )

            errors = [i for i in bar_issues if i.severity == "ERROR"]
            issues.extend(bar_issues)
            if errors:
                quarantined.append((bar, errors[0]))
            else:
                clean.append(bar)
                last_close_by_uid[bar.instrument_uid] = bar.close_raw
                clean_dates_by_key.setdefault((bar.market.value, bar.symbol), []).append(
                    bar.market_date
                )

        # 13. Missing trading days check
        if check_missing_days:
            for (mkt_str, sym), dates in clean_dates_by_key.items():
                if len(dates) >= 2:
                    mkt = Market(mkt_str)
                    expected = set(self._calendar.trading_days_between(mkt, min(dates), max(dates)))
                    missing = sorted(expected - set(dates))
                    for md in missing:
                        issues.append(
                            QualityIssue(
                                QualityIssueCode.MISSING_TRADING_DAY,
                                "WARNING",
                                sym,
                                md.isoformat(),
                                f"Missing expected trading day {md.isoformat()} for {mkt_str}",
                            )
                        )

        total = len(bars)
        score = (
            Decimal("100.00")
            if total == 0
            else (Decimal(len(clean)) * Decimal("100") / Decimal(total)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        counts = dict(Counter(i.code.value for i in issues))
        report = QualityReport(
            total_records=total,
            clean_records=len(clean),
            quarantined_records=len(quarantined),
            quality_score=score,
            issues=tuple(issues),
            issue_counts=counts,
        )
        return tuple(clean), tuple(quarantined), report
