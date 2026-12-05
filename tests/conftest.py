"""Pytest session defaults: explicitly enforce TRADING_MODE=paper for test suites."""

from __future__ import annotations

import os

os.environ.setdefault("TRADING_MODE", "paper")
