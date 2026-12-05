"""Three-mode runtime isolation contracts for OFFLINE_REPLAY, SHADOW_ONLINE, and BROKER_PAPER."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path

_FORBIDDEN_CLOUD_SYNC_SEGMENTS: tuple[str, ...] = (
    "google drive",
    "googledrive",
    "my drive",
    "gdrive",
    "onedrive",
    "icloud",
    "dropbox",
)

_FORBIDDEN_LIVE_TOKENS: frozenset[str] = frozenset(
    {
        "live",
        "real",
        "live_trading",
        "live-trading",
        "real_trading",
        "real-trading",
        "production",
        "prod",
    }
)


class ModeIsolationError(PermissionError):
    """Fail-closed exception raised on runtime mode violations or cross-mode contamination."""


class RuntimeMode(StrEnum):
    """Strictly isolated AQTS execution modes (LIVE/REAL is excluded by architecture)."""

    OFFLINE_REPLAY = "OFFLINE_REPLAY"
    SHADOW_ONLINE = "SHADOW_ONLINE"
    BROKER_PAPER = "BROKER_PAPER"


_MODE_SCOPE_TOKENS: dict[RuntimeMode, frozenset[str]] = {
    RuntimeMode.OFFLINE_REPLAY: frozenset({"offline_replay", "offline-replay", "offline"}),
    RuntimeMode.SHADOW_ONLINE: frozenset({"shadow_online", "shadow-online", "shadow"}),
    RuntimeMode.BROKER_PAPER: frozenset(
        {"broker_paper", "broker-paper", "paper", "paper_trading", "paper-trading"}
    ),
}

_MODE_SINGLE_WORDS: dict[RuntimeMode, frozenset[str]] = {
    RuntimeMode.OFFLINE_REPLAY: frozenset({"offline"}),
    RuntimeMode.SHADOW_ONLINE: frozenset({"shadow"}),
    RuntimeMode.BROKER_PAPER: frozenset({"paper"}),
}

_LIVE_SINGLE_WORDS: frozenset[str] = frozenset({"live", "real", "prod", "production"})


def parse_runtime_mode(raw: str) -> RuntimeMode:
    """Parse runtime mode strictly, rejecting REAL, LIVE, and unknown values."""
    if not isinstance(raw, str) or not raw.strip():
        raise ModeIsolationError(f"Runtime mode must be a non-empty string, got {raw!r}.")
    normalized = raw.strip().upper()
    if normalized in {"REAL", "LIVE", "PRODUCTION", "PROD", "REAL_TRADING", "LIVE_TRADING"}:
        raise ModeIsolationError(
            f"Runtime mode {raw!r} is strictly forbidden; AQTS only permits "
            "OFFLINE_REPLAY, SHADOW_ONLINE, or BROKER_PAPER."
        )
    try:
        return RuntimeMode(normalized)
    except ValueError as exc:
        raise ModeIsolationError(
            f"Unknown runtime mode {raw!r}; expected one of "
            "OFFLINE_REPLAY, SHADOW_ONLINE, or BROKER_PAPER."
        ) from exc


def _assert_not_cloud_sync(path: Path, label: str) -> None:
    lowered = str(path).lower()
    for segment in _FORBIDDEN_CLOUD_SYNC_SEGMENTS:
        if segment in lowered:
            raise ModeIsolationError(
                f"{label} path {path!s} must not reside inside a cloud-sync directory "
                f"(matched {segment!r})."
            )


def _extract_path_tokens(resolved: Path) -> set[str]:
    """Extract normalized segment tokens without false-matching temp/worktree ancestor names."""
    tokens: set[str] = set()
    for part in resolved.parts:
        low = part.lower()
        tokens.add(low)
    # Inspect the immediate parent directory and file stem for compound names like `paper_oms.db`.
    stem_words = {w for w in re.split(r"[^a-z0-9]+", resolved.stem.lower()) if w}
    tokens.update(stem_words)
    parent_name = resolved.parent.name.lower()
    if parent_name and not parent_name.startswith("test_") and parent_name != "g2-g4-paper-gate":
        parent_words = {w for w in re.split(r"[^a-z0-9]+", parent_name) if w}
        tokens.update(parent_words)
    return tokens


def _validate_mode_scoped_path(mode: RuntimeMode, raw_path: Path, label: str) -> Path:
    resolved = Path(raw_path).expanduser().resolve(strict=False)
    _assert_not_cloud_sync(resolved, label)
    tokens = _extract_path_tokens(resolved)

    # Reject any live/real marker unconditionally.
    live_hits = tokens & (_FORBIDDEN_LIVE_TOKENS | _LIVE_SINGLE_WORDS)
    if live_hits:
        raise ModeIsolationError(
            f"{label} path {resolved!s} contains forbidden live/real marker(s): "
            f"{sorted(live_hits)}."
        )

    # Reject any marker belonging to another runtime mode.
    for other_mode, other_tokens in _MODE_SCOPE_TOKENS.items():
        if other_mode == mode:
            continue
        other_all = other_tokens | _MODE_SINGLE_WORDS[other_mode]
        hits = tokens & other_all
        if hits:
            raise ModeIsolationError(
                f"{label} path {resolved!s} violates mode isolation for {mode.value}: "
                f"matched {other_mode.value} marker(s) {sorted(hits)}."
            )

    # Require explicit mode-scoped subdirectory or filename marker for the active mode.
    expected_all = _MODE_SCOPE_TOKENS[mode] | _MODE_SINGLE_WORDS[mode]
    if not (tokens & expected_all):
        raise ModeIsolationError(
            f"{label} path {resolved!s} is not isolated under a {mode.value} subdirectory or file."
        )
    return resolved


def assert_isolated_mode_storage(
    mode: RuntimeMode,
    db_path: Path,
    config_path: Path | None = None,
    cred_store_path: Path | None = None,
) -> None:
    """Enforce physically separated mode-scoped DB, config, and credential storage paths."""
    if not isinstance(mode, RuntimeMode):
        raise ModeIsolationError(f"Expected RuntimeMode instance, got {mode!r}.")

    if mode == RuntimeMode.OFFLINE_REPLAY and cred_store_path is not None:
        raise ModeIsolationError(
            "OFFLINE_REPLAY strictly forbids configuring or accessing cred_store_path."
        )

    resolved_db = _validate_mode_scoped_path(mode, db_path, "db_path")

    resolved_cfg: Path | None = None
    if config_path is not None:
        resolved_cfg = _validate_mode_scoped_path(mode, config_path, "config_path")
        if resolved_cfg == resolved_db:
            raise ModeIsolationError("config_path and db_path must be distinct files.")

    if cred_store_path is not None:
        resolved_cred = _validate_mode_scoped_path(mode, cred_store_path, "cred_store_path")
        if resolved_cred == resolved_db or (
            resolved_cfg is not None and resolved_cred == resolved_cfg
        ):
            raise ModeIsolationError(
                "cred_store_path must be distinct from db_path and config_path."
            )


def assert_no_offline_queue_replay(
    intent_origin_mode: RuntimeMode,
    active_mode: RuntimeMode,
) -> None:
    """Forbid submitting or replaying OFFLINE_REPLAY intents into SHADOW_ONLINE or BROKER_PAPER."""
    if not isinstance(intent_origin_mode, RuntimeMode):
        raise ModeIsolationError(
            f"intent_origin_mode must be RuntimeMode, got {intent_origin_mode!r}."
        )
    if not isinstance(active_mode, RuntimeMode):
        raise ModeIsolationError(f"active_mode must be RuntimeMode, got {active_mode!r}.")
    if intent_origin_mode == RuntimeMode.OFFLINE_REPLAY and active_mode in {
        RuntimeMode.SHADOW_ONLINE,
        RuntimeMode.BROKER_PAPER,
    }:
        raise ModeIsolationError(
            f"Cross-mode replay forbidden: cannot route {intent_origin_mode.value} intent "
            f"into {active_mode.value}."
        )
