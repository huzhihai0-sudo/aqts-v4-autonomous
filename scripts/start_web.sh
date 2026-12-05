#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="packages/core/src:packages/data_engine/src:packages/strategy_engine/src:packages/backtest_engine/src:packages/portfolio/src:packages/governance_risk_os/src:packages/research_os/src:packages/trading_os/src:packages/broker_adapters/src:apps/api/src"
echo "Starting AQTS Local Research Web on http://127.0.0.1:8000 (localhost only)..."
uvicorn aqts_api.app:app --host 127.0.0.1 --port 8000
