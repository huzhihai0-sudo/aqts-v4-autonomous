"""Prevent active SQLite/DuckDB databases from residing inside cloud-sync folders."""

from __future__ import annotations

from pathlib import Path

FORBIDDEN_SYNC_SEGMENTS = (
    "google drive",
    "googledrive",
    "my drive",
    "gdrive",
    "onedrive",
    "icloud",
    "dropbox",
)


def assert_safe_local_db_path(db_path: str | Path) -> Path:
    """Raise ValueError if an active database path points into a cloud-sync directory."""
    resolved = Path(db_path).expanduser()
    lowered = str(resolved).lower()
    for segment in FORBIDDEN_SYNC_SEGMENTS:
        if segment in lowered:
            raise ValueError(
                f"Active database path {resolved!s} must not reside inside cloud-sync directory "
                f"(matched forbidden segment: {segment!r})."
            )
    return resolved
