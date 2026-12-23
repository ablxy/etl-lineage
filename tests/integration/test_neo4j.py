"""Opt-in integration test. Use only a local test database."""

import json
import os
from uuid import uuid4

import pytest
import yaml
from typer.testing import CliRunner

from kettle_ops.cli import app
from kettle_ops.config import ConfigError, load
from kettle_ops.scanner import build

pytestmark = pytest.mark.skipif(
    os.getenv("KETTLE_TEST_NEO4J") != "1", reason="requires local Neo4j"
)


def test_cli_and_transactions(demo, tmp_path):
    name = demo.name = "test_" + uuid4().hex
    config = tmp_path / "test.yaml"
    config.write_text(yaml.safe_dump({"projects": [demo.model_dump(mode="json")]}))
    from kettle_ops.graph.adapters import neo4j as repository

    db = load(config).neo4j
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(app, [*args, "--config", str(config)])
        assert result.exit_code == 0, (result.stdout, result.exception)
        return json.loads(result.stdout)

    with repository.connect(db) as driver, driver.session(database=db.database) as session:
        try:
            assert run("doctor")["success"] and run("init")["success"]
            first = run("scan")["results"][0]
            assert first["issues"] == 0
            assert run("update")["results"][0]["skipped"] == 6
            assert run("scan")["results"][0]["relationships"] == first["relationships"]
            count = session.run(
                "MATCH (:KettleEntity {project:$p})-[r]->() RETURN count(r) AS n", p=name
            ).single()["n"]
            assert count == first["relationships"]
            assert run("impact", "ERP.T_ORDER")["summary"]["affected_tables"] == 2
            assert run("search", "order", "--limit", "1")["truncated"]
            assert run("downstream", "ERP.T_ORDER", "--depth", "1")["truncated"]
            for args in [
                ("callers", "order.ktr"),
                ("dependencies", "main.kjb"),
                ("references", "report.sql"),
                ("flow", "main.kjb"),
                ("connection", "ERP"),
                ("variable", "DB_HOST"),
                ("upstream", "ADS.ORDER_REPORT"),
            ]:
                assert run(*args)["results"]
            assert not run("inspect", "all")["results"]
            old = session.execute_read(repository.load, name)
            report = demo.root / "report.sql"
            report.write_text("select * from")
            assert run("update")["results"][0]["stale"] == 1
            assert run("errors")["results"][0]["status"] == "stale"
            assert run("usage", "ADS.ORDER_REPORT")["results"][0]["status"] == "stale"
            with pytest.raises(ConfigError):
                session.execute_write(repository.save, name, old, build(demo, old))
            assert run("status")["results"][0]["stale"] == 1
            report.unlink()
            assert run("update")["results"][0]["deleted"] == 1
            assert len(run("usage", "ODS.T_ORDER")["results"]) == 1
            assert run("unresolved")["results"][0]["code"] == "broken-reference"
            assert not run("usage", "ADS.ORDER_REPORT")["results"]
        finally:
            session.run(
                "MATCH (n:KettleEntity {project:$project}) DETACH DELETE n", project=name
            ).consume()
