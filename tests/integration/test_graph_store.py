"""Contract suite for local and externally installed graph stores."""

import json
import os
from collections import Counter
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from typer.testing import CliRunner

from kettle_ops.cli import app
from kettle_ops.config import HOME, ConfigError, GraphConfig, load
from kettle_ops.graph import GraphError, GraphQuery, open_store
from kettle_ops.models import Graph
from kettle_ops.scanner import build
from kettle_ops.services.query import Query

BACKENDS = ["example"]
if os.getenv("KETTLE_TEST_NEO4J") == "1":
    BACKENDS.append("neo4j")
if os.getenv("KETTLE_TEST_GRAPH_CONFIG"):
    BACKENDS.append("external")


@pytest.fixture(params=BACKENDS)
def backend(request, tmp_path):
    if request.param == "external":
        return load(Path(os.environ["KETTLE_TEST_GRAPH_CONFIG"])).graph
    if request.param == "neo4j":
        return load(HOME / "samples/projects.yaml").graph
    request.getfixturevalue("example_plugin")
    return GraphConfig(backend="example", options={"directory": str(tmp_path / "store")})


def test_store_contract(backend, demo):
    """Use a disposable database. Two unique test projects will be written."""
    demo.name = "contract_" + uuid4().hex
    other = demo.model_copy(update={"name": demo.name + "_other"})
    first = build(demo)
    second = build(other)
    with open_store(backend) as store:
        store.initialize()
        store.initialize()
        assert store.health_check()
        assert store.load(demo.name) == Graph()
        store.save(demo.name, Graph(), first)
        store.save(demo.name, Graph(), first)  # retry after a lost acknowledgement
        store.save(other.name, Graph(), second)

    # A failed write must not publish a partial graph or advance the revision.
    invalid = build(demo, first)
    edge = next(iter(invalid.edges.values()))
    invalid.link(edge.model_copy(update={"target": "missing"}))
    with pytest.raises((ConfigError, GraphError)), open_store(backend) as store:
        store.save(demo.name, first, invalid)

    with open_store(backend) as store:
        assert store.load(demo.name) == first
        for command, value in [
            ("upstream", "ads.order_report.order_id"),
            ("upstream", "ADS.ORDER_REPORT"),
            ("downstream", "ERP.T_ORDER"),
            ("impact", "ERP.T_ORDER"),
            ("inspect", "cycles"),
            ("upstream", "ADS.ORDER_REPORT.MISSING"),
        ]:
            for depth in (1, 5):
                subgraph = store.query(demo.name, GraphQuery(command, value, depth))
                expected = Query(first, demo.name, depth)
                got = Query(subgraph, demo.name, depth)
                assert got.run(command, value) == expected.run(command, value)
                assert got.truncated == expected.truncated
                assert got.warnings == expected.warnings
                assert got.summary == expected.summary
        (demo.root / "report.sql").unlink()
        changed = build(demo, first)
        store.save(demo.name, first, changed)
    with pytest.raises((ConfigError, GraphError)), open_store(backend) as store:
        store.save(demo.name, first, build(demo, first))
    with open_store(backend) as store:
        actual = store.load(demo.name)
        assert actual.nodes == changed.nodes and actual.edges == changed.edges
        assert Counter(i.model_dump_json() for i in actual.issues) == Counter(
            i.model_dump_json() for i in changed.issues
        )
        assert store.load(other.name) == second


def test_cli_uses_external_adapter(example_plugin, tmp_path, demo, monkeypatch):
    monkeypatch.setenv("KETTLE_NEO4J_URI", "bolt://invalid.invalid:7687")
    path = tmp_path / "plugin.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "graph": {"backend": "example", "options": {"directory": str(tmp_path / "graph")}},
                "projects": [demo.model_dump(mode="json")],
            }
        )
    )
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(app, [*args, "--config", str(path)])
        assert result.exit_code == 0, result.stdout
        return json.loads(result.stdout)

    assert run("init")["results"][0]["backend"] == "example"
    assert run("scan")["results"][0]["parsed"] == 6
    assert run("update")["results"][0]["skipped"] == 6
    assert (
        run("upstream", "ADS.ORDER_REPORT.ORDER_ID")["results"][0]["source"]
        == "ODS.T_ORDER.ORDER_ID"
    )
