from kettle_ops.config import Project
from kettle_ops.models import uid
from kettle_ops.scanner import build
from kettle_ops.services.query import Query


def test_incremental(demo):
    g = build(demo)
    same = build(demo, g)
    assert same.edges == g.edges
    assert same.nodes[uid("Project", "erp")].attrs["skipped"] == 6
    (demo.root / "kettle.properties").write_text("DB_SCHEMA=CRM\nDB_HOST=example")
    changed = build(demo, same)
    assert not Query(changed, "erp", 5).run("usage", "ERP.T_ORDER")
    assert Query(changed, "erp", 5).run("usage", "CRM.T_ORDER")
    report = demo.root / "report.sql"
    report.write_text("insert into ads.new_report select * from ods.t_order")
    updated = build(demo, changed)
    assert not Query(updated, "erp", 5).run("usage", "ADS.ORDER_REPORT")
    assert Query(updated, "erp", 5).run("usage", "ADS.NEW_REPORT")
    report.unlink()
    deleted = build(demo, updated)
    assert len(Query(deleted, "erp", 5).run("usage", "ODS.T_ORDER")) == 1
    assert Query(deleted, "erp", 5).run("inspect", "broken-references")
    report.write_text("select * from a")
    assert not build(demo, deleted).issues


def test_stale_and_repair(demo):
    g = build(demo)
    path = demo.root / "trans/order.ktr"
    valid = path.read_bytes()
    path.write_text("<transformation>")
    bad = build(demo, g)
    assert bad.files()["trans/order.ktr"].status == "stale"
    assert Query(bad, "erp", 5).run("usage", "ERP.T_ORDER")[0]["status"] == "stale"
    first = build(demo)
    assert first.files()["trans/order.ktr"].status == "failed"
    path.write_bytes(valid)
    assert build(demo, bad).edges == g.edges
    assert build(demo, first).edges == g.edges


def test_cycle_and_writers(tmp_path):
    for a, b in [("a", "b"), ("b", "a")]:
        (tmp_path / f"{a}.kjb").write_text(f"""<job><entries><entry><name>{a}</name>
        <type>JOB</type><filename>{b}.kjb</filename></entry></entries></job>""")
        (tmp_path / f"{a}.sql").write_text(f"insert into t select * from {a}")
    q = Query(build(Project(name="x", root=tmp_path)), "x", 5)
    assert len(q.run("callers", "a.kjb")) == 2
    assert len(q.run("inspect", "cycles")) == 2
    assert len(q.run("inspect", "multiple-writers")) == 1
