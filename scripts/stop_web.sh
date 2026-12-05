#!/usr/bin/env bash
set -euo pipefail
pkill -f "uvicorn aqts_api.app:app" || true
echo "Stopped AQTS Local Research Web."
