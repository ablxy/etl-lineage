FROM python:3.12-slim-bookworm AS build
WORKDIR /app
ENV UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir uv==0.8.0
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra neo4j --no-install-project
COPY src/ src/
COPY cypher/init.cypher cypher/init.cypher
RUN uv sync --locked --no-dev --extra neo4j --no-editable

FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8765
CMD ["kettle-ops-mcp", "--transport", "streamable-http", "--host", "0.0.0.0"]
