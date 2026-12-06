"""AQTS local-only FastAPI research & simulation web backend."""

from __future__ import annotations

from typing import Any

from aqts_api.app import create_app

__all__ = ["app", "create_app"]


def __getattr__(name: str) -> Any:
    if name == "app":
        from aqts_api import app as app_module

        return app_module.app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
