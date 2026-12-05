#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"
"$REPO_ROOT/.venv/bin/python" -m pip install -r "$REPO_ROOT/requirements-v0.1.lock"
echo "AQTS dependencies refreshed from requirements-v0.1.lock."
