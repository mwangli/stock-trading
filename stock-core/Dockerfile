# AI_GENERATE_START -

FROM python:3.12.0-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STOCK_TRADING_HOME=/runtime \
    STOCK_CORE_MODE=server

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/stock-core
COPY stock-core/pyproject.toml stock-core/uv.lock ./
COPY stock-core/src ./src
RUN pip install --no-cache-dir uv && uv sync --frozen --no-dev
ENV PATH="/opt/stock-core/.venv/bin:$PATH"
WORKDIR /runtime
EXPOSE 8765
CMD ["stock-core-serve"]

# AI_GENERATE_END -
