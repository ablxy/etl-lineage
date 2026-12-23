#!/bin/sh
# Isolate the smoke test from the user's Compose override, ports and Neo4j volume.
set -eu
cd "$(dirname "$0")/.."
project="kettle-test-$(openssl rand -hex 6)"
NEO4J_PASSWORD=$(openssl rand -hex 24)
export NEO4J_PASSWORD KETTLE_DATA_DIR="$PWD/samples"
export MCP_PORT=0 NEO4J_PORT=0 NEO4J_HTTP_PORT=0

compose() {
    docker compose -f docker-compose.yml -p "$project" "$@"
}
cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then compose logs --tail 60 mcp; fi
    compose down --volumes --rmi local
}
trap cleanup EXIT

test "$(compose config --services)" = mcp
compose up -d --build --wait --wait-timeout 150
test "$(compose ps --services --status running)" = mcp
curl --noproxy '*' -fsS "http://$(compose port mcp 8765)/health"
curl --noproxy '*' -fsS "http://$(compose port mcp 7474)/browser/" >/dev/null
compose exec -T mcp kettle-ops update --project sample_retail
container=$(compose ps -q mcp)
compose stop mcp
test "$(docker inspect --format '{{.State.ExitCode}}' "$container")" = 0

# A new container must still have the graph before any rescan.
compose up -d --force-recreate --wait --wait-timeout 150
compose exec -T mcp python - <<'PY'
import asyncio

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def verify():
    async with (
        streamable_http_client("http://127.0.0.1:8765/mcp") as channels,
        ClientSession(*channels[:2]) as session,
    ):
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert tools and all(t.annotations.readOnlyHint for t in tools)
        response = await session.call_tool(
            "kettle_upstream", {"project": "sample_retail", "table": "MART.CITY_DAILY.REVENUE"}
        )
        assert not response.isError
        assert [row["source"] for row in response.structuredContent["results"]] == [
            "DW.FACT_SALES.AMOUNT", "STG_CN.ORDERS.AMOUNT", "SHOP.PAYMENTS.AMOUNT"
        ]
        print("Single-container MCP and Neo4j persistence verified.")


asyncio.run(verify())
PY
