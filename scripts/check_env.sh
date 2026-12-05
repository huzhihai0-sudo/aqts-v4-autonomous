#!/usr/bin/env bash
set -euo pipefail
python3 --version
echo "Checking core packages..."
python3 -c "import fastapi, uvicorn, duckdb, pyarrow, pandas, numpy, plotly; print('ENV_OK')"
