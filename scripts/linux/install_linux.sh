#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"
PY_BIN="${PYTHON_BIN:-python3.12}"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then
  echo "CPython 3.12 is required; set PYTHON_BIN to its path." >&2
  exit 1
fi
"$PY_BIN" -c 'import sys; assert sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12), "CPython 3.12 required"'
"$PY_BIN" -m venv "$REPO_ROOT/.venv"
options=()
if [[ -d "$REPO_ROOT/wheelhouse" ]]; then
  options=(--no-index --find-links "$REPO_ROOT/wheelhouse")
fi
"$REPO_ROOT/.venv/bin/python" -m pip install "${options[@]}" -r "$REPO_ROOT/requirements-v0.1.lock"
"$REPO_ROOT/.venv/bin/python" -m pip check
"$REPO_ROOT/.venv/bin/python" "$REPO_ROOT/scripts/doctor.py"
echo "AQTS Linux installation complete. Run ./scripts/linux/doctor_linux.sh next."
