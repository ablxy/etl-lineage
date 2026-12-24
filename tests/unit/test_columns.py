import pytest

from kettle_ops.config import HOME, ConfigError, Project, load
from kettle_ops.scanner import build
from kettle_ops.services.query import Query


def query(project, depth=5):
    return Query(build(project), project.name, depth)


def sql_query(root, sql, **kwargs):
    (root / "test.sql").write_text(sql)
    return query(Project(root=root, name="unit", **kwargs))


def origins(q, field):
    return {r["source"] for r in q.run("upstream", field)}


def test_retail_value_paths():
    q = query(load(HOME / "samples/projects.yaml").select("sample_retail"))
    path = q.run("upstream", "mart.city_daily.revenue")
    assert [r["source"] for r in path] == [
        "DW.FACT_SALES.AMOUNT",
        "STG_CN.ORDERS.AMOUNT",
        "SHOP.PAYMENTS.AMOUNT",
    ]
    assert path[0]["expression"] == "SUM(amount)"
    assert path[2]["via"][1:] == ["读取已支付订单", "字段标准化", "写订单"]
    assert {r["target"] for r in q.run("downstream", "SHOP.ORDERS.ID")} == {
        "STG_CN.ORDERS.ORDER_ID",
        "OPS.PAYMENT_CHECK.ORDER_ID",
        "DW.FACT_SALES.ORDER_ID",
    }
    assert not q.run("downstream", "SHOP.ORDERS.MARKET")
    assert q.run("usage", "SHOP.ORDERS.MARKET")[0]["role"] == "where"
    assert not origins(q, "OPS.REFUND_COUNT.TOTAL")
    assert origins(q, "STG_CN.REFUNDS.AMOUNT") == {"SHOP.REFUNDS.AMOUNT"}
    q.run("impact", "SHOP.PAYMENTS.AMOUNT")
    assert q.summary["affected_columns"] == 3 and q.summary["affected_jobs"] == 2


def test_cte_join_expressions_and_redaction(tmp_path):
    q = sql_query(
        tmp_path,
        """INSERT INTO ads.sales (id, net, label)
    WITH totals AS (
        SELECT o.key_id AS id, p.price * o.qty AS subtotal, o.label
        FROM shop.orders o JOIN shop.prices p ON o.product_id = p.id
        WHERE o.state = 'secret-state'
    )
    SELECT id, subtotal, COALESCE(label, 'secret-label') FROM totals""",
    )
    assert origins(q, "ADS.SALES.NET") == {"SHOP.PRICES.PRICE", "SHOP.ORDERS.QTY"}
    assert origins(q, "ADS.SALES.ID") == {"SHOP.ORDERS.KEY_ID"}
    assert origins(q, "ADS.SALES.LABEL") == {"SHOP.ORDERS.LABEL"}
    assert "secret-" not in q.g.model_dump_json()
    assert q.run("usage", "SHOP.PRICES.ID")[0]["role"] == "join"
    assert not q.run("downstream", "SHOP.PRICES.ID")
    assert not q.run("column-issues")


def test_union_and_database_isolation():
    q = query(load(HOME / "samples/projects.yaml").select("sample_crm"))
    rows = q.run("upstream", "MART.MEMBER_SUMMARY.TIER")
    assert len({r["source_uid"] for r in rows if r["source"] == "CORE.CUSTOMER.TIER"}) == 2
    with pytest.raises(ConfigError):
        q.run("usage", "CORE.CUSTOMER.TIER")
    east = next(r for r in rows if r["file"] == "east/customer.ktr")
    assert {r["target"] for r in q.run("downstream", east["source_uid"])} == {
        "STAGING.CUSTOMER_EAST.TIER",
        "MART.MEMBER_SUMMARY.TIER",
    }


def test_unknown_and_configured_star(tmp_path):
    sql = "INSERT INTO ods.dest SELECT s.* FROM src.a s"
    unknown = sql_query(tmp_path, sql)
    assert unknown.run("column-issues")
    assert not unknown.run("columns", "ODS.DEST")
    assert unknown.run("upstream", "ODS.DEST")[0]["source"] == "SRC.A"
    known = sql_query(
        tmp_path, sql, table_columns={"src.a": ["KEY", "AMT"], "ods.dest": ["ID", "VALUE"]}
    )
    assert origins(known, "ODS.DEST.VALUE") == {"SRC.A.AMT"}
    assert origins(known, "ODS.DEST.ID") == {"SRC.A.KEY"}
    assert not known.run("column-issues")


def test_ambiguous_unqualified_column(tmp_path):
    sql = "CREATE TABLE t AS SELECT id FROM a JOIN b ON a.ref=b.ref"
    q = sql_query(tmp_path, sql)
    assert not origins(q, "T.ID")
    assert q.run("column-issues")
    known = sql_query(tmp_path, sql, table_columns={"a": ["id", "ref"], "b": ["other", "ref"]})
    assert origins(known, "T.ID") == {"A.ID"}


def test_multistatement_update_and_merge(tmp_path):
    q = sql_query(
        tmp_path,
        """UPDATE tgt SET price = s.cost * 2 FROM src s WHERE tgt.id=s.id;
    MERGE INTO final f USING tgt t ON f.id=t.id
      WHEN MATCHED THEN UPDATE SET f.net=t.price;
    DELETE FROM scratch WHERE expired = 1""",
    )
    assert origins(q, "FINAL.NET") == {"SRC.COST", "TGT.PRICE"}
    assert not q.run("downstream", "SRC.ID")
    assert q.run("usage", "SCRATCH.EXPIRED")[0]["role"] == "condition"


def test_ktr_across_files_and_disabled_path(demo):
    (demo.root / "trans/next.ktr").write_text("""<transformation>
    <step><name>input</name><type>TableInput</type><sql>SELECT order_id, ignored FROM ODS.T_ORDER</sql></step>
    <step><name>rename</name><type>SelectValues</type><fields>
      <field><name>order_id</name><rename>new_id</rename></field></fields></step>
    <step><name>out</name><type>TableOutput</type><table>ODS.NEW</table>
      <fields><field><stream_name>new_id</stream_name><column_name>key_id</column_name></field></fields></step>
    <order><hop><from>input</from><to>rename</to></hop><hop><from>rename</from><to>out</to></hop></order>
    </transformation>""")
    q = query(demo)
    assert origins(q, "ODS.NEW.KEY_ID") == {"ODS.T_ORDER.ORDER_ID", "ERP.T_ORDER.ID"}
    assert not q.run("downstream", "ODS.T_ORDER.IGNORED")
    assert origins(q, "ODS.T_ORDER.ORDER_ID") == {"ERP.T_ORDER.ID"}
    shallow = query(demo, depth=1)
    assert origins(shallow, "ADS.ORDER_REPORT.ORDER_ID") == {"ODS.T_ORDER.ORDER_ID"}
    assert shallow.truncated


def test_ktr_match_keys_are_not_writes(tmp_path):
    (tmp_path / "load.ktr").write_text("""<transformation>
    <step><name>input</name><type>TableInput</type><sql>SELECT id, a FROM raw_item</sql></step>
    <step><name>upsert</name><type>InsertUpdate</type>
      <lookup><table>dst</table><key><name>id</name><field>pk</field></key>
      <value><name>amount</name><rename>a</rename></value></lookup></step>
    <order><hop><from>input</from><to>upsert</to></hop></order>
    </transformation>""")
    q = query(Project(name="x", root=tmp_path))
    assert origins(q, "DST.AMOUNT") == {"RAW_ITEM.A"}
    assert not origins(q, "DST.PK")
    assert q.run("usage", "DST.PK")[0]["role"] == "match"


def test_column_incremental_stale_and_removal(demo):
    report = demo.root / "report.sql"
    g = build(demo)
    assert g.edges == build(demo, g).edges
    report.write_text("SELECT * FROM")
    stale = build(demo, g)
    assert (
        Query(stale, demo.name, 5).run("upstream", "ADS.ORDER_REPORT.ORDER_ID")[0]["status"]
        == "stale"
    )
    report.write_text("INSERT INTO ADS.ORDER_REPORT (new_id) SELECT order_id FROM ODS.T_ORDER")
    restored = build(demo, stale)
    q = Query(restored, demo.name, 5)
    assert not q.run("search", "ADS.ORDER_REPORT.ORDER_ID")
    assert origins(q, "ADS.ORDER_REPORT.NEW_ID") == {"ODS.T_ORDER.ORDER_ID", "ERP.T_ORDER.ID"}
    report.unlink()
    deleted = Query(build(demo, restored), demo.name, 5)
    assert len(deleted.run("columns", "ODS.T_ORDER")) == 1
    assert not deleted.run("search", "ADS.ORDER_REPORT")


def test_mutation_derived_tables(tmp_path):
    q = sql_query(
        tmp_path,
        """
        WITH q AS (SELECT id, price FROM raw)
        UPDATE t SET amt=q.price FROM q WHERE t.id=q.id;
        MERGE INTO dst USING (SELECT amt,id FROM t) q ON dst.id=q.id
        WHEN MATCHED THEN UPDATE SET net=q.amt
    """,
    )
    assert origins(q, "DST.NET") == {"T.AMT", "RAW.PRICE"}
    assert not q.run("column-issues")


def test_select_star_with_merged_keys(tmp_path):
    q = sql_query(
        tmp_path,
        "CREATE TABLE tmp AS SELECT * FROM a JOIN b USING(id)",
        table_columns={"a": ["id", "name"], "b": ["id"]},
    )
    assert q.run("column-issues")
    assert not q.run("columns", "TMP")
    assert q.run("usage", "A.ID")[0]["role"] == "join"
    assert q.run("usage", "B.ID")[0]["role"] == "join"


def test_unmatched_ktr_field(tmp_path):
    (tmp_path / "load.ktr").write_text("""<transformation>
    <step><name>input</name><type>TableInput</type><sql>SELECT a FROM raw_item</sql></step>
    <step><name>out</name><type>TableOutput</type><table>dst</table>
    <fields><field><stream_name>missing</stream_name><column_name>id</column_name></field></fields>
    </step><order><hop><from>input</from><to>out</to></hop></order>
    </transformation>""")
    q = query(Project(name="x", root=tmp_path))
    assert "missing" in q.run("column-issues")[0]["detail"]
    assert not q.run("columns", "DST")


def test_predicates_survive_missing_schema_and_group_alias(tmp_path):
    q = sql_query(
        tmp_path,
        """
        INSERT INTO dst SELECT * FROM a JOIN b ON a.id=b.fk WHERE b.enabled=1;
        CREATE TABLE totals AS SELECT amount AS net FROM sales GROUP BY net
    """,
    )
    assert q.run("usage", "A.ID")[0]["role"] == "join"
    assert q.run("usage", "B.ENABLED")[0]["role"] == "where"
    assert not q.run("search", "SALES.NET")
    assert origins(q, "TOTALS.NET") == {"SALES.AMOUNT"}


def test_sql_origin_types_and_no_source_summary(tmp_path):
    q = sql_query(
        tmp_path,
        """INSERT INTO dst (id, alias_id, amount, total, flag, ts, n)
           WITH q AS (SELECT id, id AS renamed, qty * price AS net,
                             SUM(price) AS s, 'private-string' AS tag,
                             CURRENT_TIMESTAMP AS created, COUNT(*) AS cnt
                      FROM src GROUP BY id, qty, price)
           SELECT id, renamed, net, s, tag, created, cnt FROM q""",
    )
    assert {n["attrs"]["column"]: n["attrs"]["origin_type"] for n in q.run("columns", "dst")} == {
        "ID": "DIRECT",
        "ALIAS_ID": "RENAME",
        "AMOUNT": "CALCULATED",
        "TOTAL": "AGGREGATED",
        "FLAG": "CONSTANT",
        "TS": "SYSTEM",
        "N": "AGGREGATED",
    }
    assert q.run("upstream", "dst.total")[0]["origin_type"] == "AGGREGATED"
    for col, origin in [("flag", "CONSTANT"), ("ts", "SYSTEM"), ("n", "AGGREGATED")]:
        assert not q.run("upstream", "dst." + col)
        assert q.summary == {"origin_type": origin}
        assert q.run("usage", "dst." + col)[0]["origin_type"] == origin
    assert not q.run("upstream", "src.price")
    assert q.summary == {"origin_type": "UNKNOWN", "source_only": True}
    assert "private-string" not in q.g.model_dump_json()


def test_unknown_origins_and_values(tmp_path):
    q = sql_query(
        tmp_path,
        """CREATE TABLE dst AS SELECT id AS ambiguous, a.id + id AS uncertain
           FROM a JOIN b ON a.k = b.k;
           INSERT INTO settings (flag, ts) VALUES (1, now()), (0, now())""",
    )
    assert not q.run("upstream", "dst.ambiguous")
    assert q.summary == {"origin_type": "UNKNOWN"}
    assert q.run("upstream", "dst.uncertain")[0]["origin_type"] == "UNKNOWN"
    assert q.run("usage", "settings.flag")[0]["origin_type"] == "CONSTANT"
    assert q.run("usage", "settings.ts")[0]["origin_type"] == "SYSTEM"


def test_origins_merge_across_files_and_recompute_on_delete(tmp_path):
    p = Project(name="x", root=tmp_path)
    (tmp_path / "first.sql").write_text("INSERT INTO dst (id) SELECT id FROM src")
    second = tmp_path / "second.sql"
    second.write_text("INSERT INTO dst (id) SELECT 1")
    (tmp_path / "third.sql").write_text("INSERT INTO report (id) SELECT id FROM dst")
    before = build(p)
    q = Query(before, p.name, 5)
    assert {
        r["origin_type"] for r in q.run("usage", "dst.id") if r["relation"] == "WRITES_COLUMN"
    } == {"DIRECT", "CONSTANT"}
    assert q.summary["origin_types"] == ["CONSTANT", "DIRECT"]
    second.unlink()
    after = build(p, before)
    assert Query(after, p.name, 5).run("columns", "dst")[0]["attrs"]["origin_type"] == "DIRECT"
    assert "origin_types" not in Query(after, p.name, 5).run("columns", "dst")[0]["attrs"]
    assert q.run("columns", "dst")[0]["attrs"]["origin_types"] == ["CONSTANT", "DIRECT"]
