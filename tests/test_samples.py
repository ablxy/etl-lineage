"""Exercise the same assertions on parsed graphs and, optionally, Neo4j round trips."""

import os
import shutil
from collections import Counter
from uuid import uuid4

import pytest

from kettle_ops.config import HOME, ConfigError, Project, load
from kettle_ops.models import Graph
from kettle_ops.scanner import build
from kettle_ops.services.query import Query

CONFIG = HOME / "samples/projects.yaml"


@pytest.fixture
def sample(tmp_path):
    def copy(name):
        p = load(CONFIG).select("sample_" + name)
        p.root = shutil.copytree(p.root, tmp_path / name)
        return p

    return copy


@pytest.fixture(params=["memory"] + (["neo4j"] if os.getenv("KETTLE_TEST_NEO4J") == "1" else []))
def scan(request):
    old = Graph()
    project_id = "test_samples_" + uuid4().hex

    def update(project):
        nonlocal old
        if request.param == "neo4j":
            project.name = project_id
        graph = build(project, old)
        if request.param == "neo4j":
            session.execute_write(repository.save, project.name, old, graph)
            saved = session.execute_read(repository.load, project.name)
            assert saved.nodes == graph.nodes
            assert saved.edges == graph.edges
            assert Counter(i.model_dump_json() for i in saved.issues) == Counter(
                i.model_dump_json() for i in graph.issues
            )
            graph = saved
        old = graph
        return Query(graph, project.name, 10)

    if request.param == "memory":
        yield update
        return
    from kettle_ops.graph.adapters import neo4j as repository

    db = load(CONFIG).neo4j
    with repository.connect(db) as driver, driver.session(database=db.database) as session:
        repository.initialize(session)
        try:
            yield update
        finally:
            session.run(
                "MATCH (n:KettleEntity {project:$id}) DETACH DELETE n", id=project_id
            ).consume()


def test_retail_paths_and_modes(sample, scan):
    p = sample("retail")
    q = scan(p)
    assert not q.run("inspect", "all")
    assert "backup/retired.sql" not in q.files
    assert {r["target"] for r in q.run("downstream", "SHOP.ORDERS")} == {
        "STG_CN.ORDERS",
        "OPS.PAYMENT_CHECK",
        "DW.FACT_SALES",
        "MART.CITY_DAILY",
    }
    assert {r["target"] for r in q.run("downstream", "SHOP.REFUNDS")} == {
        "STG_CN.REFUNDS",
        "OPS.REFUND_COUNT",
    }
    assert {r["source"] for r in q.run("upstream", "MART.CITY_DAILY")} == {
        "DW.FACT_SALES",
        "STG_CN.ORDERS",
        "DIM.STORE",
        "SHOP.ORDERS",
        "SHOP.PAYMENTS",
    }
    assert [r["related_file"] for r in q.run("callers", "load.ktr")] == [
        "jobs/extract.kjb",
        "jobs/nightly.kjb",
    ]
    assert q.run("usage", "OPS.FAILED_RUNS")[0]["step"] == "失败留痕"
    assert {r["origin"] for r in q.run("variable", "REGION")} == {"config/demo.properties"}
    assert q.run("variable", "MARKET")[0]["origin"] == "trans/load.ktr"
    assert len(q.run("references", "sql/fact.sql")) == 1
    assert [row["source"] for row in q.run("upstream", "MART.CITY_DAILY.REVENUE")] == [
        "DW.FACT_SALES.AMOUNT",
        "STG_CN.ORDERS.AMOUNT",
        "SHOP.PAYMENTS.AMOUNT",
    ]
    q.run("impact", "SHOP.ORDERS")
    assert q.summary == {
        "affected_tables": 4,
        "affected_sqls": 4,
        "affected_jobs": 2,
        "affected_ktrs": 1,
    }
    assert scan(p).run("status")[0]["skipped"] == 8


def test_retail_change_and_recovery(sample, scan):
    p = sample("retail")
    scan(p)
    (p.root / "config/demo.properties").write_text("REGION=hk\n")
    q = scan(p)
    assert not q.run("usage", "STG_CN.ORDERS")
    assert len(q.run("usage", "STG_HK.ORDERS")) == 2
    path = p.root / "sql/daily.sql"
    valid = path.read_bytes()
    path.write_text("SELECT * FROM")
    bad = scan(p)
    assert bad.run("status")[0]["stale"] == 1
    assert bad.run("usage", "MART.CITY_DAILY")[0]["status"] == "stale"
    path.write_bytes(valid)
    repaired = scan(p)
    assert repaired.g.edges == q.g.edges
    assert not repaired.run("errors")


def test_crm_same_name_isolation(sample, scan):
    p = sample("crm")
    q = scan(p)
    assert not q.run("inspect", "all")
    assert len(q.run("references", "sync.kjb")) == 1
    with pytest.raises(ConfigError):
        q.run("callers", "customer.ktr")
    with pytest.raises(ConfigError):
        q.run("usage", "CORE.CUSTOMER")
    customers = [n for n in q.run("search", "CORE.CUSTOMER") if n["kind"] == "Table"]
    assert len(customers) == 2
    for n in customers:
        region = {"mysql-east/core": "east", "mysql-west/core": "west"}[n["attrs"]["database"]]
        assert [r["target"] for r in q.run("downstream", n["uid"])] == [
            "STAGING.CUSTOMER_" + region.upper(),
            "MART.MEMBER_SUMMARY",
        ]
        assert q.run("usage", n["uid"])[0]["file"] == region + "/customer.ktr"
    (p.root / "east/customer.ktr").unlink()
    q = scan(p)
    assert q.run("inspect", "broken-references")[0]["step"] == "东区"
    assert q.run("usage", "CORE.CUSTOMER")[0]["file"] == "west/customer.ktr"
    assert len(q.run("usage", "STAGING.CUSTOMER_EAST")) == 1


def test_fault_inventory_and_retry(sample, scan):
    p = sample("faults")
    q = scan(p)
    assert Counter(r["code"] for r in q.run("errors")) == {
        "ParseError": 1,
        "XMLSyntaxError": 1,
        "unknown-connection": 1,
        "unsupported-step": 1,
        "broken-hop": 1,
        "unresolved-variable": 2,
        "dynamic-table": 2,
        "broken-reference": 1,
        "dynamic-reference": 1,
    }
    assert {r["entry"] for r in q.run("inspect", "cycles")} == {"loop_a.kjb", "loop_b.kjb"}
    assert q.run("inspect", "multiple-writers")[0]["files"] == ["backfill.sql", "primary.sql"]
    assert not q.run("usage", "ODS.PLACEHOLDER")
    assert not q.truncated
    retry = scan(p)
    status = retry.run("status")[0]
    assert (status["skipped"], status["failed"], status["parsed"]) == (6, 2, 0)
    assert retry.g.edges == q.g.edges
    (p.root / "invalid.sql").write_text("SELECT id FROM src.account")
    (p.root / "malformed.ktr").write_text("<transformation/>")
    (p.root / "removed.ktr").write_text("<transformation/>")
    fixed = scan(p)
    assert not fixed.run("inspect", "broken-references")
    assert fixed.run("status")[0]["failed"] == 0
    assert fixed.run("callers", "removed.ktr")[0]["step"] == "失效转换"


def test_one_change_among_100_files(tmp_path, scan):
    p = Project(name="batch", root=tmp_path, dialect="postgres")
    for stream in range(10):
        for stage in range(10):
            (tmp_path / f"{stream}_{stage}.sql").write_text(
                f"INSERT INTO s{stream}.t{stage + 1} SELECT * FROM s{stream}.t{stage};"
            )
    q = scan(p)
    assert [r["target"] for r in q.run("downstream", "S7.T0")] == [f"S7.T{i}" for i in range(1, 11)]
    (tmp_path / "7_4.sql").write_text("INSERT INTO s7.rejected SELECT * FROM s7.t4;")
    changed = scan(p)
    status = changed.run("status")[0]
    assert (status["skipped"], status["parsed"]) == (99, 1)
    assert [r["target"] for r in changed.run("downstream", "S7.T0")] == [
        "S7.T1",
        "S7.T2",
        "S7.T3",
        "S7.T4",
        "S7.REJECTED",
    ]
    assert len(changed.run("downstream", "S6.T0")) == 10
