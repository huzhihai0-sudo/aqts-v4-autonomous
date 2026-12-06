"""Pytest session defaults: explicitly enforce TRADING_MODE=paper & ephemeral security env vars."""

from __future__ import annotations

import os
import secrets

from cryptography.fernet import Fernet

from aqts_core.alert_config_store import hash_operator_password

os.environ.setdefault("TRADING_MODE", "paper")
os.environ.setdefault("AQTS_GATEKEEPER_SIGNING_KEY", secrets.token_urlsafe(32))
os.environ.setdefault("AQTS_ALERT_CONFIG_MASTER_KEY", Fernet.generate_key().decode("ascii"))
os.environ.setdefault("AQTS_PROXY_SHARED_SECRET", secrets.token_urlsafe(24))
os.environ.setdefault(
    "AQTS_OPERATOR_PASSWORD_HASH",
    hash_operator_password(secrets.token_urlsafe(18)),
)
