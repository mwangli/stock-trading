# AI_GENERATE_START -

ARG DEPENDENCY_IMAGE
FROM ${DEPENDENCY_IMAGE}
COPY stock-core/pyproject.toml ./pyproject.toml
COPY stock-core/dist/ ./dist/
# Model package validation expects the source-tree layout.
RUN uv pip install --python .venv/bin/python --no-deps dist/*.whl \
    && python -m zipfile -e dist/*.whl src
ENV PATH="/opt/stock-core/.venv/bin:$PATH" \
    PYTHONPATH="/opt/stock-core/src"
WORKDIR /runtime
EXPOSE 8765
CMD ["stock-core-serve"]

# AI_GENERATE_END -
