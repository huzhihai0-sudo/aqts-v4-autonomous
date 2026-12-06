"""Authoritative HKEX board-lot master table and symbol canonicalizer (AQTS-AUD-GAP-04)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DEFAULT_EFFECTIVE_DATE = "2026-12-01"

DEFAULT_HK_BOARD_LOTS: dict[str, int] = {
    "5.HK": 400,
    "388.HK": 100,
    "700.HK": 100,
    "941.HK": 500,
    "1024.HK": 100,
    "1211.HK": 500,
    "1299.HK": 200,
    "1810.HK": 200,
    "2015.HK": 100,
    "2318.HK": 500,
    "2800.HK": 500,
    "3033.HK": 200,
    "3476.HK": 100,
    "3690.HK": 100,
    "9618.HK": 50,
    "9868.HK": 100,
    "9888.HK": 50,
    "9988.HK": 100,
    "9999.HK": 100,
}


@dataclass(frozen=True)
class HkBoardLotResolution:
    symbol: str
    canonical_symbol: str
    lot_size: int
    source: str
    effective_date: str


class UnknownHkBoardLotError(ValueError):
    """Raised when an HKEX symbol has no authoritative board-lot mapping (fail-closed)."""


def canonicalize_hk_symbol(symbol: str) -> str:
    """Normalize leading-zero HK tickers (e.g. '0700.HK' / '00700.HK' -> '700.HK')."""
    clean = symbol.strip().upper()
    if not clean.endswith(".HK"):
        return clean
    code = clean[:-3]
    if code.isdigit():
        return f"{int(code)}.HK"
    return clean


def _load_master_override(override_path: Path | None) -> tuple[dict[str, int], str]:
    if override_path is None or not override_path.exists():
        return {}, DEFAULT_EFFECTIVE_DATE
    try:
        raw = json.loads(override_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}, DEFAULT_EFFECTIVE_DATE
    if not isinstance(raw, dict):
        return {}, DEFAULT_EFFECTIVE_DATE
    eff = str(raw.get("effective_date") or DEFAULT_EFFECTIVE_DATE)
    raw_lots = raw.get("board_lots")
    if not isinstance(raw_lots, dict):
        return {}, eff
    parsed: dict[str, int] = {}
    for k, v in raw_lots.items():
        if isinstance(k, str) and isinstance(v, int) and v > 0:
            parsed[canonicalize_hk_symbol(k)] = v
    return parsed, eff


def resolve_hk_board_lot(
    symbol: str,
    *,
    override_path: Path | None = None,
    live_lot_size: int | None = None,
) -> HkBoardLotResolution:
    """Resolve HKEX board lot using live static_info -> master JSON -> built-in table."""
    canonical = canonicalize_hk_symbol(symbol)
    if isinstance(live_lot_size, int) and live_lot_size > 0:
        return HkBoardLotResolution(
            symbol=symbol,
            canonical_symbol=canonical,
            lot_size=live_lot_size,
            source="LONGBRIDGE_STATIC_INFO",
            effective_date=DEFAULT_EFFECTIVE_DATE,
        )

    json_table, eff_date = _load_master_override(override_path)
    if canonical in json_table:
        return HkBoardLotResolution(
            symbol=symbol,
            canonical_symbol=canonical,
            lot_size=json_table[canonical],
            source="HKEX_MASTER_JSON",
            effective_date=eff_date,
        )

    if canonical in DEFAULT_HK_BOARD_LOTS:
        return HkBoardLotResolution(
            symbol=symbol,
            canonical_symbol=canonical,
            lot_size=DEFAULT_HK_BOARD_LOTS[canonical],
            source="HKEX_MASTER_TABLE",
            effective_date=DEFAULT_EFFECTIVE_DATE,
        )

    if canonical.startswith("SYN_"):
        syn_alias = canonicalize_hk_symbol(canonical[4:])
        if syn_alias in json_table:
            return HkBoardLotResolution(
                symbol=symbol,
                canonical_symbol=canonical,
                lot_size=json_table[syn_alias],
                source="SYNTHETIC_HKEX_ALIAS",
                effective_date=eff_date,
            )
        if syn_alias in DEFAULT_HK_BOARD_LOTS:
            return HkBoardLotResolution(
                symbol=symbol,
                canonical_symbol=canonical,
                lot_size=DEFAULT_HK_BOARD_LOTS[syn_alias],
                source="SYNTHETIC_HKEX_ALIAS",
                effective_date=DEFAULT_EFFECTIVE_DATE,
            )

    raise UnknownHkBoardLotError(
        f"Unknown HKEX board-lot size for symbol {symbol!r} (canonical={canonical!r}); "
        "fail-closed without default 100 fallback."
    )
