#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"
"$REPO_ROOT/.venv/bin/python" "$REPO_ROOT/scripts/doctor.py"
"$REPO_ROOT/.venv/bin/python" "$REPO_ROOT/scripts/security_audit.py"
"$REPO_ROOT/.venv/bin/pytest" -v
