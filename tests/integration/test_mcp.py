"""Exercise MCP handshakes, tools and responses through the SDK client."""

import asyncio
import json
import os
import sys
from uuid import uuid4

import httpx
import pytest
import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from kettle_ops.config import HOME, load
from kettle_ops.mcp_server import create_server
from kettle_ops.operations import execute

SAMPLES = HOME / "samples/projects.yaml"
WRITES = {"kettle_init", "kettle_scan", "kettle_update"}


def params(config, cwd, *options):
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "kettle_ops.mcp_server", "--config", str(config), *options],
        cwd=cwd,
        env={k: os.environ[k] for k in ("KETTLE_NEO4J_URI", "NEO4J_PASSWORD") if k in os.environ},
    )


async def invoke(session, tool, **kwargs):
    response = await session.call_tool("kettle_" + tool, kwargs)
    assert not response.isError, response.content
    assert response.structuredContent == json.loads(response.content[0].text)
    return response.structuredContent


def test_stdio_read_only(tmp_path):
    async def run():
        async with (
            stdio_client(params(SAMPLES, tmp_path)) as channels,
            ClientSession(*channels) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert all(t.annotations.readOnlyHint for t in tools)
            assert not WRITES.intersection(t.name for t in tools)
            assert (await invoke(session, "projects")) == execute("projects", path=SAMPLES)
            assert (await invoke(session, "projects", limit=1))["truncated"]
            for name, args in [
                ("kettle_scan", {"project": "unconfigured"}),
                ("kettle_inspect", {"project": "sample_retail", "check": "invalid"}),
                ("kettle_projects", {"limit": 0}),
                ("kettle_usage", {"project": "sample_retail"}),
            ]:
                assert (await session.call_tool(name, args)).isError
            result = await session.call_tool("kettle_status", {"project": "missing"})
            assert result.isError and not result.structuredContent["success"]
            assert result.structuredContent["warnings"]

    asyncio.run(run())


def test_streamable_http():
    async def run():
        app = create_server(SAMPLES, host="0.0.0.0").streamable_http_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client,
            streamable_http_client("http://127.0.0.1:8765/mcp", http_client=client) as channels,
            ClientSession(*channels[:2]) as session,
        ):
            await session.initialize()
            assert (await invoke(session, "projects"))["summary"]["total"] == 3
            assert not WRITES.intersection(t.name for t in (await session.list_tools()).tools)
            rejected = await client.post(
                "http://untrusted.invalid:8765/mcp",
                headers={"Content-Type": "application/json"},
                json={},
            )
            assert rejected.status_code == 421

    asyncio.run(run())


@pytest.mark.parametrize(("ready", "status"), [(False, 503), (True, 200)])
def test_container_config_and_health(monkeypatch, ready, status):
    monkeypatch.setenv("KETTLE_NEO4J_URI", "bolt://neo4j:7687")
    assert load(SAMPLES).neo4j.uri == "bolt://neo4j:7687"

    def doctor(cmd, *, path):
        assert cmd == "doctor" and path == SAMPLES
        return {"success": ready, "warnings": ["internal details"]}

    monkeypatch.setattr("kettle_ops.mcp_server.execute", doctor)

    async def run():
        app = create_server(SAMPLES, host="0.0.0.0").streamable_http_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
            response = await client.get("http://127.0.0.1:8765/health")
            assert response.status_code == status
            assert "internal details" not in response.text

    asyncio.run(run())


@pytest.mark.parametrize(
    "backend", ["example"] + (["neo4j"] if os.getenv("KETTLE_TEST_NEO4J") == "1" else [])
)
def test_stdio_graph_lifecycle(demo, tmp_path, backend, example_plugin):
    project = demo.name = "test_mcp_" + uuid4().hex
    demo.log_dir = tmp_path / "logs"
    demo.log_dir.mkdir()
    (demo.log_dir / "test.log").write_text("2026/01/01 01:02:03 - test - ERROR: ORA-00942")
    path = tmp_path / "projects.yaml"
    config = {"projects": [demo.model_dump(mode="json")]}
    server = params(path, tmp_path, "--allow-write")
    if backend == "example":
        config["graph"] = {"backend": backend, "options": {"directory": str(tmp_path / "store")}}
        server.env = {"PYTHONPATH": example_plugin}
    path.write_text(yaml.safe_dump(config))

    async def run():
        async with (
            stdio_client(server) as channels,
            ClientSession(*channels) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools if not t.annotations.readOnlyHint} == WRITES
            await invoke(session, "init")
            assert (await invoke(session, "doctor"))["results"][0]["backend"] == backend
            first = await invoke(session, "scan", project=project)
            assert first["results"][0]["files"] == 6
            for cmd, kwargs in [
                ("status", {}),
                ("columns", {"table": "ODS.T_ORDER"}),
                ("upstream", {"table": "ADS.ORDER_REPORT.ORDER_ID"}),
                ("column_issues", {}),
                ("logs", {}),
                ("diagnose", {"log": "test.log"}),
                ("flow", {"file": "main.kjb"}),
                ("callers", {"file": "order.ktr"}),
                ("dependencies", {"file": "main.kjb"}),
                ("references", {"file": "report.sql"}),
                ("search", {"keyword": "order"}),
                ("upstream", {"table": "ADS.ORDER_REPORT"}),
                ("usage", {"table": "ERP.T_ORDER"}),
                ("downstream", {"table": "ERP.T_ORDER"}),
                ("impact", {"table": "ERP.T_ORDER"}),
                ("connection", {"name": "ERP"}),
                ("variable", {"name": "DB_HOST"}),
                ("inspect", {"check": "all"}),
                ("errors", {}),
                ("unresolved", {}),
            ]:
                data = await invoke(session, cmd, project=project, **kwargs)
                assert data == execute(
                    cmd.replace("_", "-"),
                    next(iter(kwargs.values()), ""),
                    project=project,
                    path=path,
                )
            shallow = await invoke(
                session, "downstream", project=project, table="ERP.T_ORDER", depth=1
            )
            assert shallow["truncated"] and len(shallow["results"]) == 1
            (demo.root / "report.sql").write_text("SELECT * FROM")
            updated = await invoke(session, "update", project=project)
            assert updated["results"][0]["stale"] == 1
            assert (await invoke(session, "errors", project=project))["results"][0][
                "status"
            ] == "stale"

    if backend == "example":
        asyncio.run(run())
        return

    from kettle_ops.graph.adapters import neo4j as repository

    db = load(path).neo4j
    with repository.connect(db) as driver, driver.session(database=db.database) as session:
        try:
            asyncio.run(run())
        finally:
            session.run(
                "MATCH (n:KettleEntity {project:$id}) DETACH DELETE n", id=project
            ).consume()
