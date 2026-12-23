FROM python:3.12-slim-bookworm AS python
FROM python AS build
WORKDIR /app
ENV UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir uv==0.8.0
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ src/
COPY cypher/init.cypher cypher/init.cypher
RUN uv sync --locked --no-dev --no-editable

FROM neo4j:5.26-community
# Retain Neo4j's Java runtime, startup scripts and /data layout.
RUN apt-get update && apt-get install -y --no-install-recommends \
    git libexpat1 libffi8 libsqlite3-0 libbz2-1.0 liblzma5 libuuid1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=python /usr/local/ /usr/local/
COPY --from=build /app/.venv /app/.venv
COPY scripts/container-start.sh /app/container-start.sh
ENV PATH="/app/.venv/bin:/usr/local/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER neo4j
RUN python -c "import ssl, sqlite3, pyexpat, kettle_ops.mcp_server"
EXPOSE 8765 7474 7687
ENTRYPOINT ["tini", "--", "/bin/bash", "/app/container-start.sh"]
