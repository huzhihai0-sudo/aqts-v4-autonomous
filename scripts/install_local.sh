#!/usr/bin/env bash
set -euo pipefail
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements-v0.1.lock
echo "AQTS local environment installed successfully."
