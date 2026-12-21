import pytest

from kettle_ops.config import ConfigError, Project
from kettle_ops.scanner import build
from kettle_ops.services.query import Query


@pytest.mark.parametrize(
    ("sql", "reads", "writes"),
    [
        ("SELECT * FROM a JOIN (SELECT * FROM b) s ON a.id=s.id", {"A", "B"}, set()),
        ("INSERT INTO t(id) WITH c AS (SELECT id FROM s.c) SELECT id FROM c", {"S.C"}, {"T"}),
        ("CREATE TABLE t AS SELECT * FROM a UNION ALL SELECT * FROM b", {"A", "B"}, {"T"}),
        ("WITH c AS (SELECT * FROM s) UPDATE t SET id=c.id FROM c", {"S"}, {"T"}),
        ("DELETE FROM t WHERE id IN (SELECT id FROM s)", {"S"}, {"T"}),
        ("MERGE INTO t USING s ON t.id=s.id WHEN MATCHED THEN DELETE", {"S"}, {"T"}),
        ("TRUNCATE TABLE a,b", set(), {"A", "B"}),
        ("INSERT INTO t VALUES (1)", set(), {"T"}),
    ],
)
def test_sql(tmp_path, sql, reads, writes):
    (tmp_path / "a.sql").write_text(sql)
    g = build(Project(name="x", root=tmp_path))
    assert not g.issues
    for rel, expected in [("READS", reads), ("WRITES", writes)]:
        assert {g.nodes[e.target].name for e in g.edges.values() if e.relation == rel} == expected


def test_multi_statement(tmp_path):
    (tmp_path / "a.sql").write_text(
        "INSERT INTO b SELECT * FROM a;\nINSERT INTO d SELECT * FROM c;"
    )
    g = build(Project(name="x", root=tmp_path))
    query = Query(g, "x", 5)
    assert [row["target"] for row in query.run("downstream", "A")] == ["B"]
    assert query.run("upstream", "D")[0]["line"] == 2


def test_demo(demo):
    g = build(demo)
    assert not g.issues
    query = Query(g, "erp", 5)
    assert [r["related_file"] for r in query.run("callers", "order.ktr")] == [
        "jobs/order.kjb",
        "jobs/main.kjb",
    ]
    assert [r["depth"] for r in query.run("dependencies", "main.kjb")] == [1, 2]
    assert {r["branch"] for r in query.run("flow", "main.kjb") if r["relation"] == "NEXT"} == {
        "always",
        "failure",
        "success",
    }
    assert query.run("variable", "DB_HOST")[0]["origin"] == "kettle.properties"
    assert len(query.run("connection", "ERP")) == 4
    assert query.run("references", "report.sql")[0]["file"] == "jobs/main.kjb"
    assert query.run("usage", "ERP.T_ORDER")[0]["line"] == 12
    assert [r["target"] for r in query.run("downstream", "ERP.CUSTOMER")] == ["ODS.CUSTOMER"]
    assert [r["source"] for r in query.run("upstream", "ADS.ORDER_REPORT")] == [
        "ODS.T_ORDER",
        "ERP.T_ORDER",
    ]
    rows = query.run("impact", "ERP.T_ORDER")
    assert any(row.get("via", [])[1:] == ["订单输入", "字段处理", "写入订单"] for row in rows)
    assert query.summary == {
        "affected_jobs": 2,
        "affected_ktrs": 1,
        "affected_tables": 2,
        "affected_sqls": 2,
    }
    shallow = Query(g, "erp", 1)
    assert len(shallow.run("downstream", "ERP.T_ORDER")) == 1 and shallow.truncated


def test_parameters_secrets_and_unknowns(tmp_path):
    (tmp_path / "kettle.properties").write_text("DB_PASSWORD=hidden1\nS=GLOBAL\nA=${B}\nB=${A}")
    (tmp_path / "test.ktr").write_text("""<transformation>
    <info><parameters><parameter><name>S</name><default_value>LOCAL</default_value></parameter></parameters></info>
    <connection><name>abc</name><password>hidden2</password></connection>
    <step><name>query</name><type>ExecSQL</type><connection>abc</connection>
    <sql>insert into ${S}.dst select * from ${A}.src where p='hidden3'</sql></step>
    <step><name>unknown</name><type>JavaScript</type></step>
    </transformation>""")
    g = build(Project(root=tmp_path, name="x", properties=["kettle.properties"]))
    assert "hidden" not in g.model_dump_json()
    assert {n.name for n in g.nodes.values() if n.kind == "Table"} == {"LOCAL.DST"}
    assert {i.code for i in g.issues} == {
        "dynamic-table",
        "unresolved-variable",
        "unsupported-step",
    }


@pytest.mark.parametrize("kind", ["Update", "InsertUpdate", "Delete", "TableOutput"])
def test_writer_variants(tmp_path, kind):
    (tmp_path / "test.ktr").write_text(f"""<transformation><step><name>w</name><type>{kind}</type>
    <schema>ods</schema><table>dst</table><lookup><key><name>id</name><field>src</field></key></lookup>
    </step></transformation>""")
    g = build(Project(root=tmp_path, name="x"))
    assert Query(g, "x", 3).run("usage", "ODS.DST")[0]["relation"] == "WRITES"


def test_same_names(tmp_path):
    for name in ("src", "tgt"):
        base = tmp_path / name
        base.mkdir()
        (base / "copy.ktr").write_text(f"""<transformation>
        <connection><name>db</name><server>{name}</server><database>prod</database></connection>
        <step><name>out</name><type>TableOutput</type><connection>db</connection><table>T</table></step>
        </transformation>""")
    g = build(Project(name="x", root=tmp_path))
    q = Query(g, "x", 3)
    with pytest.raises(ConfigError):
        q.run("usage", "T")
    with pytest.raises(ConfigError):
        q.run("flow", "copy.ktr")
    keys = [n.uid for n in g.nodes.values() if n.kind == "Table"]
    assert len(keys) == 2 and len(q.run("usage", keys[0])) == 1


def test_xml_entities_and_exclusion(tmp_path):
    (tmp_path / "backup").mkdir()
    (tmp_path / "backup/test.sql").write_text("select * from b")
    (tmp_path / "x.KJB").write_text(
        '<!DOCTYPE job [<!ENTITY x SYSTEM "file:///tmp/no">]><job><name>&x;</name></job>'
    )
    g = build(Project(name="x", root=tmp_path))
    assert list(g.files()) == ["x.KJB"]
    assert g.files()["x.KJB"].status == "failed"


def test_shell_references(tmp_path):
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs/main.kjb").write_text("<job/>")
    (tmp_path / "run.sh").write_text(
        "kitchen.sh -file=jobs/main.kjb -password=private.sql\nkitchen.sh /file:jobs/main.kjb\n"
    )
    g = build(Project(name="x", root=tmp_path))
    assert "private.sql" not in g.model_dump_json()
    assert not g.issues
    assert len(Query(g, "x", 3).run("references", "main.kjb")) == 2


def test_kettle_local_file_uri(tmp_path):
    target = tmp_path / "abc def.ktr"
    target.write_text("<transformation/>")
    (tmp_path / "a.kjb").write_text(f"""<job><entries>
    <entry><name>load</name><type>TRANS</type><filename>{target.as_uri()}</filename></entry>
    </entries></job>""")
    g = build(Project(name="x", root=tmp_path))
    assert not g.issues
    assert Query(g, "x", 3).run("dependencies", "a.kjb")[0]["related_file"] == target.name
