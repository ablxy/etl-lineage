"""Small, synthetic reproductions of export formats. No private files are required."""

from kettle_ops.config import Project
from kettle_ops.scanner import build
from kettle_ops.services.query import Query


def scan(root, **opts):
    p = Project(name="export", root=root, dialect="doris", sql_datasets=True, **opts)
    return Query(build(p), p.name, 5)


def test_dataset_split_alias_and_constant_branch(tmp_path):
    (tmp_path / "tags.sql").write_text("""SELECT
    CASE item WHEN 'canary-no-echo-9087' THEN 'hidden' ELSE item END AS translation, item AS original
    FROM (SELECT DISTINCT TRIM(item) AS item FROM products,
          UNNEST(SPLIT(tags, ',')) AS u(item) WHERE tags != ''
          UNION SELECT 'other' AS item) t""")
    q = scan(tmp_path)
    assert not q.run("column-issues")
    assert len(q.run("columns", "dataset.tags")) == 2
    for col in ["translation", "original"]:
        rows = q.run("upstream", f"dataset.tags.{col}")
        assert [r["source"] for r in rows] == ["PRODUCTS.TAGS"]
        assert "UNNEST(SPLIT(" in str(rows[0]["transformations"])
    assert "canary-no-echo-9087" not in q.g.model_dump_json()
    assert "hidden" not in q.g.model_dump_json()
    assert not q.run("search", "PRODUCTS.ITEM")
    assert q.run("usage", "dataset.tags")[0]["relation"] == "PRODUCES"
    assert q.run("upstream", "dataset.tags")[0]["source"] == "PRODUCTS"
    q.run("impact", "products.tags")
    assert q.summary["affected_datasets"] == 1 and q.summary["affected_tables"] == 0


def test_template_sources_and_branch_warnings(tmp_path):
    (tmp_path / "report.sql").write_text("""@Link(tableSelector)
WITH base AS (
SELECT a.id, sum(b.cost) AS total
FROM accounts a
LEFT JOIN $chosenTable b ON a.id = b.account
WHERE a.start >= @{fromDate}
#if($filter)
  AND a.id IN (
    #repeat($items $item ',')
    @{item}
    #end
  )
#end
GROUP BY a.id
)
SELECT id AS account_id FROM base
#if($sort)
ORDER BY ${field} ${direction}, id
#else
ORDER BY id
#end""")
    q = scan(tmp_path)
    assert {n.name for n in q.nodes.values() if n.kind == "Table"} == {"ACCOUNTS"}
    assert {i.code for i in q.g.issues} == {
        "template-partial",
        "template-link",
        "dynamic-order",
        "dynamic-table",
    }
    row = q.run("upstream", "DATASET.REPORT.ACCOUNT_ID")[0]
    assert row["source"] == "ACCOUNTS.ID" and row["analysis_notes"]
    assert row["line"] == 16
    assert q.run("column-issues")
    assert q.run("usage", "ACCOUNTS.START")[0]["line"] == 6


def test_dialect_recovery_and_self_reference(tmp_path):
    file = tmp_path / "flow.kjb"
    file.write_text("""<job><name>flow</name><entries>
    <entry><name>snapshot</name><type>SQL</type><sql>INSERT INTO result (state)
    WITH previous AS (SELECT id, state FROM result)
    SELECT COALESCE(LAST_VALUE(s.state IGNORE NULLS) OVER (ORDER BY s.id), p.state)
    FROM src s
    LEFT JOINprevious p ON p.id=s.id
    </sql></entry></entries></job>""")
    original = file.read_bytes()
    q = scan(tmp_path)
    assert file.read_bytes() == original
    assert [i.line for i in q.g.issues if i.code == "sql-recovered"] == [6]
    rows = q.run("upstream", "RESULT.STATE")
    assert any(r["self_reference"] and r["source"] == "RESULT.STATE" for r in rows)
    assert any(r["source"] == "SRC.STATE" and r["analysis_notes"] for r in rows)
    assert not q.truncated
    file.write_text(file.read_text().replace("JOINprevious", "JOINmissing"))
    assert scan(tmp_path).run("status")[0]["failed"] == 1


def test_union_traces_and_missing_target_schema(tmp_path):
    (tmp_path / "metrics.sql").write_text("""
    INSERT INTO costs (total)
    WITH c AS (
      SELECT ROUND(a.amount, 2) AS cost FROM a
      UNION ALL SELECT b.amount * b.rate AS cost FROM b
    ) SELECT SUM(cost) FROM c;
    INSERT INTO facts SELECT x, 'canary-no-echo-9087' AS flag FROM facts
    """)
    q = scan(tmp_path)
    rows = {r["source"]: str(r["transformations"]) for r in q.run("upstream", "COSTS.TOTAL")}
    assert set(rows) == {"A.AMOUNT", "B.AMOUNT", "B.RATE"}
    assert "ROUND" in rows["A.AMOUNT"] and "b.rate" not in rows["A.AMOUNT"]
    assert "b.rate" in rows["B.AMOUNT"] and "ROUND" not in rows["B.AMOUNT"]
    assert all("SUM(cost)" in v for v in rows.values())
    assert q.run("column-issues")[0]["projected_columns"] == ["X", "FLAG"]
    assert not q.run("search", "FACTS.FLAG")
    assert "canary-no-echo-9087" not in q.g.model_dump_json()


def test_repository_entries_variables_and_incremental_repair(tmp_path):
    (tmp_path / "run.kjb").write_text("""<job><name>run</name><entries>
    <entry><name>config</name><type>SET_VARIABLES</type><filename>local.properties</filename></entry>
    <entry><name>init</name><type>EVAL</type><script>
    // parent_job.setVariable('ignore', true)
    var current = parent_job.getVariable('today');
    parent_job.setVariable('flag', "canary-no-echo-9087");
    </script></entry>
    <entry><name>check</name><type>SIMPLE_EVAL</type><valuetype>variable</valuetype>
    <variablename>${flag}</variablename></entry>
    <entry><name>load</name><type>TRANS</type><specification_method>rep_name</specification_method>
    <directory>/shared</directory><transname>load</transname></entry></entries></job>""")
    (tmp_path / "local.properties").touch()
    (tmp_path / "load.ktr").write_text("<transformation/>")
    q = scan(tmp_path)
    assert q.run("references", "local.properties")[0]["step"] == "config"
    assert {r["relation"] for r in q.run("variable", "flag")} == {"SETS_VARIABLE", "USES_VARIABLE"}
    assert q.run("variable", "today")[0]["line"] == 5
    assert "canary-no-echo-9087" not in q.g.model_dump_json() and not q.run("search", "ignore")
    assert not q.run("dependencies", "run.kjb")
    assert q.run("inspect", "broken-references")[0]["detail"] == "/shared/load.ktr"
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared/load.ktr").write_text("<transformation/>")
    p = Project(name="export", root=tmp_path, dialect="doris", sql_datasets=True)
    updated = Query(build(p, q.g), p.name, 5)
    assert updated.run("dependencies", "run.kjb")[0]["related_file"] == "shared/load.ktr"
    assert not updated.run("inspect", "broken-references")


def loader_xml(source="CsvInput", payload="json_value"):
    return f"""<transformation><info><name>import</name></info>
    <step><name>input</name><type>{source}</type><fields>
      <field><name>item-price</name></field><field><name>code</name></field>
    </fields></step>
    <step><name>sort</name><type>SortRows</type></step>
    <step><name>group</name><type>GroupBy</type>
      <group><field><name>code</name></field></group>
      <fields><field><subject>item-price</subject><aggregate>price</aggregate><type>SUM</type></field></fields>
    </step>
    <step><name>convert</name><type>ScriptValueMod</type>
      <jsScripts><jsScript><jsScript_script>
      var v = convert(price, "canary-9048");
      var amt = v.getTime();
      </jsScript_script></jsScript></jsScripts>
      <fields><field><name>amt</name><rename>converted</rename></field></fields>
    </step>
    <step><name>constant</name><type>Constant</type>
      <fields><field><name>flag</name></field></fields>
    </step>
    <step><name>json</name><type>JsonOutput</type>
      <outputValue>json_value</outputValue><operation_type>outputvalue</operation_type>
      <fields><field><name>converted</name><element>TOTAL</element></field>
        <field><name>code</name><element>SKU</element></field>
        <field><name>flag</name><element>MARK</element></field>
      </fields></step>
    <step><name>load</name><type>JobExecutor</type>
      <specification_method>rep_name</specification_method>
      <job_name>loader</job_name><directory_path>/lib</directory_path>
      <parameters>
        <variablemapping><variable>db_name</variable><input>ods</input></variablemapping>
        <variablemapping><variable>table_name</variable><input>orders</input></variablemapping>
        <variablemapping><variable>json_value</variable><field>{payload}</field></variablemapping>
      </parameters></step>
    <order>
      <hop><from>input</from><to>sort</to></hop>
      <hop><from>sort</from><to>group</to></hop>
      <hop><from>group</from><to>convert</to></hop>
      <hop><from>convert</from><to>constant</to></hop>
      <hop><from>constant</from><to>json</to></hop>
      <hop><from>json</from><to>load</to></hop>
    </order></transformation>"""


def test_csv_load_is_opt_in_and_requires_payload(tmp_path):
    path = tmp_path / "sales.ktr"
    path.write_text(loader_xml())
    assert not scan(tmp_path).run("search", "ODS.ORDERS")
    opts = {"stream_load_jobs": ["/lib/loader.kjb"], "repository_root": "export"}
    q = scan(tmp_path, **opts)
    assert not q.run("column-issues")
    assert q.run("inspect", "broken-references")[0]["detail"] == "/lib/loader.kjb"
    assert len(q.run("columns", "ods.orders")) == 3
    r = q.run("upstream", "ODS.ORDERS.TOTAL")[0]
    assert r["origin_type"] == "SCRIPT"
    assert q.run("upstream", "ODS.ORDERS.SKU")[0]["origin_type"] == "RENAME"
    assert r["source"] == "CSV.SALES.ITEM-PRICE"
    assert "SUM(ITEM-PRICE)" in str(r["transformations"]) and "JavaScript" in str(
        r["transformations"]
    )
    assert r["status"] == "inferred" and r["analysis_notes"]
    assert q.run("usage", "ODS.ORDERS.MARK")[0]["expression"] == "Constant"
    assert not q.run("upstream", "ODS.ORDERS.MARK")
    assert q.summary["origin_type"] == "CONSTANT"
    assert "canary-9048" not in q.g.model_dump_json()
    path.write_text(loader_xml(payload="wrong"))
    q = scan(tmp_path, **opts)
    assert q.run("column-issues") and not q.run("columns", "ods.orders")
    path.write_text(loader_xml().replace("<input>orders</input>", "<input>${dynamic}</input>"))
    assert not scan(tmp_path, **opts).run("search", "ODS.ORDERS")


def test_duplicate_recovery_is_strict_and_preserves_lines(tmp_path):
    path = tmp_path / "sales.ktr"
    xml = loader_xml("ExcelInput")
    a = xml.index("<step><name>json")
    prefix = xml[a : xml.index("code</name><element>SKU")]
    bad = prefix + "<field><name>other</name></field></fields></step>\n"
    data = xml[:a] + bad + xml[a:]
    path.write_text(data)
    opts = {"stream_load_jobs": ["/lib/loader.kjb"]}
    q = scan(tmp_path, **opts)
    assert path.read_text() == data
    row = q.run("upstream", "ODS.ORDERS.SKU")[0]
    assert row["source"] == "EXCEL.SALES.CODE"
    assert "XML" in str(row["analysis_notes"])
    assert "SKU" in data.splitlines()[row["line"] - 1]
    assert len([i for i in q.g.issues if i.code == "xml-recovered"]) == 1
    path.write_text(data.replace("TOTAL", "OTHER", 1))
    assert scan(tmp_path, **opts).run("status")[0]["failed"] == 1
