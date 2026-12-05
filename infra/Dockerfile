FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH="/app/packages/core/src:/app/packages/data_engine/src:/app/packages/strategy_engine/src:/app/packages/backtest_engine/src:/app/packages/portfolio/src:/app/packages/governance_risk_os/src:/app/packages/research_os/src:/app/packages/trading_os/src:/app/packages/broker_adapters/src:/app/apps/api/src"

WORKDIR /app
RUN useradd -m -u 10001 aqts

COPY requirements-v0.1.lock /app/requirements-v0.1.lock


COPY packages /app/packages
COPY apps /app/apps
COPY config /app/config
COPY scripts /app/scripts

RUN mkdir -p /app/local_state /app/local_data_lake && chown -R aqts:aqts /app
RUN --mount=type=bind,target=/input,readonly \
    if [ -d /input/wheelhouse ]; then \
      pip install --no-cache-dir --no-index --find-links=/input/wheelhouse -r /app/requirements-v0.1.lock; \
    else pip install --no-cache-dir -r /app/requirements-v0.1.lock; fi && pip check
USER aqts

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

CMD ["uvicorn", "aqts_api.app:app", "--host", "0.0.0.0", "--port", "8000"]
