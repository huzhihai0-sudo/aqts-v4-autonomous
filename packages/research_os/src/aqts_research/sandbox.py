"""Ensure the research domain never accesses broker or trading credentials."""

from __future__ import annotations

from collections.abc import Mapping

FORBIDDEN_SECRET_PREFIXES = (
    "LONGBRIDGE_APP_SECRET",
    "LONGBRIDGE_ACCESS_TOKEN",
    "LONGPORT_APP_SECRET",
    "LONGPORT_ACCESS_TOKEN",
    "IBKR_PASSWORD",
    "BROKER_LIVE_KEY",
    "TRADE_API_SECRET",
)


def assert_no_broker_secrets_in_env(env: Mapping[str, str]) -> None:
    """Reject execution if broker trading secrets are injected into the research environment."""
    leaked = [k for k in env if any(k.upper().startswith(p) for p in FORBIDDEN_SECRET_PREFIXES)]
    if leaked:
        raise PermissionError(
            f"Research domain must not receive broker trading secrets: {sorted(leaked)}"
        )
