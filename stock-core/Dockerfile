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
COPY stock-core/dist/ ./dist/
ARG PYPI_INDEX_URL=https://pypi.org/simple
ARG PYPI_FILES_URL=https://files.pythonhosted.org
# Model package validation expects the source-tree layout.
RUN pip install --no-cache-dir --index-url "$PYPI_INDEX_URL" uv \
    && sed -i "s|https://pypi.org/simple|$PYPI_INDEX_URL|g; s|https://files.pythonhosted.org|$PYPI_FILES_URL|g" uv.lock \
    && UV_DEFAULT_INDEX="$PYPI_INDEX_URL" uv sync --frozen --no-dev --no-install-project \
    && uv pip install --python .venv/bin/python --no-deps dist/*.whl \
    && python -m zipfile -e dist/*.whl src
ENV PATH="/opt/stock-core/.venv/bin:$PATH" \
    PYTHONPATH="/opt/stock-core/src"
WORKDIR /runtime
EXPOSE 8765
CMD ["stock-core-serve"]

# AI_GENERATE_END -
