import itertools
import re
from collections import defaultdict, deque

from lxml import etree

from kettle_ops.models import digest

from . import streams
from .base import DYNAMIC, Context
from .columns import write_field
from .sql import parse_sql
from .streams import get


def flag(node, tag, default="Y"):
    return get(node, tag, default).upper() in {"Y", "1", "TRUE"}


def line_of(node, tag):
    child = node.find(tag)
    return node.sourceline if child is None else child.sourceline


def connection_name(ctx, owner, node):
    raw = get(node, "connection")
    if not raw:
        return ctx.p.default_connection
    line = line_of(node, "connection")
    name = ctx.resolve(raw, owner, line)
    if name not in ctx.connections:
        if name not in ctx.databases:
            ctx.issue("unknown-connection", line, raw)
        ctx.connections[name] = ctx.node("Connection", name, line, name, external=True)
    ctx.link(owner, "USES_CONNECTION", ctx.connections[name], line, expression=raw)
    return name


def definitions(ctx, root, owner):
    for param in root.findall("parameters/parameter") + root.findall("info/parameters/parameter"):
        key = get(param, "name")
        ctx.local.add(key)
        ctx.values[key] = (get(param, "default_value"), ctx.path)
        ctx.link(owner, "DEFINES", ctx.variable(key), param.sourceline)
    for conn in root.findall("connection"):
        name = get(conn, "name")
        key = ctx.node("Connection", name, conn.sourceline, name, db_type=get(conn, "type"))
        ctx.connections[name] = key
        ctx.link(owner, "DEFINES", key, conn.sourceline)
        # Use only endpoint identity, never persist URLs or connection credentials.
        parts = [
            ctx.resolve(get(conn, k), key, line_of(conn, k)) for k in ("server", "port", "database")
        ]
        if name not in ctx.databases and (parts[0] or parts[2]):
            if any(DYNAMIC.search(x) for x in parts):
                ctx.databases[name] = f"unknown/{ctx.path}/{name}"
                ctx.issue("dynamic-connection", conn.sourceline, name, "dynamic")
            else:
                ctx.databases[name] = "endpoint/" + digest(repr(parts).encode())[:20]


def sql_step(ctx, key, node, connection):
    text = node.findtext("sql") or ""
    if text.strip():
        return parse_sql(ctx, key, text, line_of(node, "sql"), connection), None
    ctx.issue("missing-sql", node.sourceline)
    return [], None


def mapping_names(mapping):
    name = get(mapping, "name")
    if mapping.tag == "key":
        return name, get(mapping, "field", name)
    if mapping.tag == "value":
        return get(mapping, "rename", name), name
    return get(mapping, "stream_name"), get(mapping, "column_name")


def output_step(ctx, key, node, connection):
    base = "lookup/" if node.find("lookup/table") is not None else ""
    raw = ".".join(x for x in (get(node, base + "schema"), get(node, base + "table")) if x)
    line = line_of(node, base + "table")
    name = ctx.resolve(raw, key, line)
    fields = []
    for field in node.xpath("fields/field|lookup/key|lookup/value|key|value"):
        left, right = mapping_names(field)
        fields.append(f"{field.tag}:{left}->{right}")
    ctx.graph.nodes[key].attrs["fields"] = fields
    if flag(node, "tablename_in_field", "N"):
        ctx.issue("dynamic-table", line, status="dynamic")
        return [], None
    return [], ctx.table(key, "WRITES", name, line, connection, raw)


def select_values(ctx, key, node, connection):
    ctx.graph.nodes[key].attrs["fields"] = [
        get(f, "name") + "->" + get(f, "rename", get(f, "name"))
        for f in node.findall("fields/field")
    ]
    return [], None


STEPS = {
    "TableInput": sql_step,
    "CsvInput": streams.file_input,
    "ExcelInput": streams.file_input,
    "Constant": streams.generated,
    "SystemInfo": streams.generated,
    "ExecSQL": sql_step,
    "DBJoin": sql_step,
    "SelectValues": select_values,
    **dict.fromkeys(("TableOutput", "InsertUpdate", "Update", "Delete"), output_step),
}


# Only extract literal variable names. Never evaluate or persist the JavaScript.
JS_VARIABLE = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"""
    r"""|\bparent_job\s*\.\s*(get|set)Variable\s*\(\s*(['"])([\w.-]+)\2\s*(?=[,)])"""
)


def variable_entry(ctx, key, node, kind):
    if kind == "SET_VARIABLES":
        if filename := get(node, "filename"):
            ctx.reference(key, filename, line_of(node, "filename"))
        for field in node.findall("fields/field"):
            name = get(field, "variable_name")
            if name:
                ctx.link(key, "SETS_VARIABLE", ctx.variable(name), field.sourceline, "dynamic")
            else:
                ctx.issue("dynamic-variable", field.sourceline, status="dynamic")
        return
    if kind == "SIMPLE_EVAL":
        if get(node, "valuetype").lower() == "variable":
            raw = get(node, "variablename")
            name = raw[2:-1] if raw.startswith("${") and raw.endswith("}") else raw
            if re.fullmatch(r"[\w.-]+", name):
                ctx.link(
                    key,
                    "USES_VARIABLE",
                    ctx.variable(name),
                    line_of(node, "variablename"),
                    "dynamic",
                    origin="runtime",
                )
                return
        ctx.issue("dynamic-condition", node.sourceline, status="dynamic")
        return
    script = node.findtext("script") or ""
    line = line_of(node, "script")
    for match in JS_VARIABLE.finditer(script):
        if action := match[1]:
            ctx.link(
                key,
                "SETS_VARIABLE" if action == "set" else "USES_VARIABLE",
                ctx.variable(match[3]),
                line + script.count("\n", 0, match.start()),
                "dynamic",
                origin="runtime",
            )
    ctx.issue("runtime-script", line, "仅提取变量读写，未执行脚本", "partial")


def task_reference(ctx, key, node, kind, params):
    relation = "EXECUTES" if kind == "TRANS" else "CALLS"
    if get(node, "specification_method").lower() != "rep_name":
        ctx.reference(
            key, get(node, "filename"), line_of(node, "filename"), relation, parameters=params
        )
        return
    # Repository paths are rooted at the export, never at the host filesystem.
    tag, suffix = ("transname", ".ktr") if kind == "TRANS" else ("jobname", ".kjb")
    executor = kind == "JobExecutor"
    if executor:
        tag = "job_name"
    line = line_of(node, tag)
    name = get(node, tag)
    directory = get(node, "directory_path" if executor else "directory").strip("/")
    if not name or DYNAMIC.search(name + directory) or ".." in directory.split("/") or "/" in name:
        ctx.issue("dynamic-reference", line, status="dynamic")
        return
    if not name.lower().endswith(suffix):
        name += suffix
    relative = "/".join(filter(None, (directory, name)))
    ctx.graph.nodes[key].attrs["repository_path"] = "/" + relative
    export_path = "/".join(filter(None, (ctx.p.repository_root.strip("/"), relative)))
    if export_path not in ctx.files:
        ctx.issue("broken-reference", line, "/" + relative)
        return
    ctx.reference(key, str(ctx.p.root / export_path), line, relation, parameters=params)


def entry(ctx, key, node, kind, connection):
    params = []
    for p in node.findall("parameters/parameter"):
        params.append(get(p, "name"))
        ctx.resolve(get(p, "value"), key, p.sourceline)
    if kind in {"TRANS", "JOB"}:
        task_reference(ctx, key, node, kind, params)
    elif kind in {"SET_VARIABLES", "SIMPLE_EVAL", "EVAL"}:
        variable_entry(ctx, key, node, kind)
    elif kind == "SQL":
        tag = "sqlfilename" if get(node, "sqlfilename") else "filename"
        filename = get(node, tag)
        # Kettle can retain both editor fields when the source mode changes.
        if flag(node, "sqlfromfile", "Y" if filename else "N"):
            ctx.reference(key, filename, line_of(node, tag))
        else:
            sql_step(ctx, key, node, connection)
    elif kind == "SHELL":
        if get(node, "filename"):
            ctx.reference(key, get(node, "filename"), line_of(node, "filename"))
        ctx.shell(key, get(node, "script"), line_of(node, "script"))
    elif kind not in {"SPECIAL", "SUCCESS", "ABORT", "DUMMY", "START"}:
        ctx.issue("unsupported-entry", node.sourceline, kind, "partial")


def infer_paths(ctx, adjacency, inputs, outputs):
    for start, sources in inputs.items():
        queue = deque([(start, [start])])
        seen = {start}
        while queue:
            end, path = queue.popleft()
            if end in outputs:
                ctx.step = ctx.graph.nodes[end].name
                for source, sql in sources:
                    ctx.link(
                        source,
                        "FLOWS_TO",
                        outputs[end],
                        ctx.graph.nodes[end].line,
                        "inferred",
                        via=[sql, *path] if sql else path,
                    )
            for target in adjacency[end]:
                if target not in seen:
                    seen.add(target)
                    queue.append((target, [*path, target]))


def select_names(node, name):
    selected = node.findall("fields/field")
    names = [get(f, "rename", name).upper() for f in selected if get(f, "name").upper() == name]
    if not names and (
        not selected
        or flag(node, "fields/select_unspecified", get(node, "select_unspecified", "N"))
    ):
        names = [name]
    removed = {get(f, "name").upper() for f in node.findall("fields/remove")}
    renames = {
        get(f, "name").upper(): get(f, "rename", get(f, "name")).upper()
        for f in node.findall("fields/meta")
    }
    return [renames.get(n, n) for n in names if n not in removed]


def map_output(ctx, key, node, table, field, via):
    plugin = get(node, "type")
    if plugin == "TableOutput":
        mappings = node.findall("fields/field")
        if not flag(node, "specify_fields", "Y" if mappings else "N"):
            write_field(ctx, key, table, field.name, field, node.sourceline, via)
            return
        if not mappings:
            ctx.column_warning(key, "已启用显式映射但未提供字段清单")
        for mapping in mappings:
            if get(mapping, "stream_name").upper() == field.name:
                write_field(
                    ctx, key, table, get(mapping, "column_name"), field, mapping.sourceline, via
                )
        return
    for mapping in node.xpath("lookup/key|lookup/value|key|value"):
        stream, target = mapping_names(mapping)
        if stream.upper() != field.name or not target:
            continue
        if mapping.tag == "key":
            column = ctx.column(table, target, mapping.sourceline)
            ctx.link(key, "READS_COLUMN", column, mapping.sourceline, role="match")
            continue
        if plugin != "Delete":
            write_field(ctx, key, table, target, field, mapping.sourceline, via)


def infer_columns(ctx, adjacency, nodes, outputs):
    # Identify traversal states by step and stream field. Reconverging branches
    # can carry different names for the same physical input column.
    received = defaultdict(set)
    scripts = {
        k: streams.script_sources(n) for k, n in nodes.items() if get(n, "type") == "ScriptValueMod"
    }
    for start, (sql, fields) in ctx.streams.items():
        if sql and get(nodes[start], "type") not in {"TableInput", "DBJoin"}:
            continue
        for field in fields:
            if not field.name:
                ctx.column_warning(start, "输入表达式缺少字段别名")
                continue
            seen = set()
            queue = deque([(start, field, [sql, start] if sql else [start])])
            while queue:
                key, current, path = queue.popleft()
                name = current.name
                if (key, name) in seen:
                    continue
                seen.add((key, name))
                node = nodes[key]
                kind = get(node, "type")
                ctx.step = get(node, "name")
                if key in outputs:
                    received[key].add(name)
                    if kind == "JobExecutor":
                        streams.write_json(ctx, key, nodes[path[-2]], outputs[key], current, path)
                        continue
                    map_output(ctx, key, node, outputs[key], current, path)
                if kind == "SelectValues":
                    mapped = [
                        streams.convert(
                            current,
                            n,
                            f"SelectValues({name} → {n})",
                            node.sourceline,
                            current.origin_as(n),
                        )
                        if name != n
                        else current
                        for n in select_names(node, name)
                    ]
                elif kind in ROW_STEPS:
                    mapped = streams.transform(node, current, scripts.get(key, {}))
                elif key == start or kind in {
                    "Dummy",
                    "DBJoin",
                    "TableOutput",
                    "InsertUpdate",
                    "Update",
                    "Delete",
                }:
                    mapped = [current]
                else:
                    ctx.column_warning(key, "步骤字段转换规则未知，追溯在此停止")
                    continue
                for target in adjacency[key]:
                    if kind == "JsonOutput" and get(nodes[target], "type") != "JobExecutor":
                        ctx.column_warning(key, "JSON 打包后仅追溯直连的 Stream Load 作业")
                        continue
                    for output in mapped:
                        queue.append((target, output, [*path, target]))

    for key, names in received.items():
        node = nodes[key]
        if get(node, "type") == "JobExecutor":
            for parent, targets in adjacency.items():
                if key in targets and get(nodes[parent], "type") == "JsonOutput":
                    for f in nodes[parent].findall("fields/field"):
                        if get(f, "name").upper() not in names:
                            ctx.column_warning(key, f"JSON 映射缺少输入字段 {get(f, 'name')}")
            continue
        if get(node, "type") == "TableOutput" and not flag(node, "specify_fields"):
            continue
        for mapping in node.xpath("fields/field|lookup/key|lookup/value|key|value"):
            stream, _ = mapping_names(mapping)
            if stream.upper() not in names:
                ctx.column_warning(key, f"输出映射缺少输入字段 {stream}")


ROW_STEPS = {
    "GroupBy",
    "SortRows",
    "SwitchCase",
    "ReplaceString",
    "RegexEval",
    "ScriptValueMod",
    "SystemInfo",
    "Constant",
    "JsonOutput",
}


def strict_xml(data):
    return etree.fromstring(
        data, etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    )


def recover_duplicate(data):
    """Skip only a corrupt JsonOutput prefix duplicated by the adjacent, complete step."""
    steps = list(re.finditer(rb"<step>.*?</step>", data, re.DOTALL))
    for first, second in itertools.pairwise(steps):
        if data[first.end() : second.start()].strip():
            continue
        prefix = re.search(rb"<name>\s*<field>", first.group())
        if not prefix or b"<type>JsonOutput</type>" not in first.group()[: prefix.start()]:
            continue
        if (
            not second.group().startswith(first.group()[: prefix.start()])
            or b"</field>" not in first.group()[: prefix.start()]
        ):
            continue
        try:
            strict_xml(first.group())
        except etree.XMLSyntaxError:
            number = 1 + data.count(b"\n", 0, first.start() + prefix.start())
            return data[: first.start()] + b"\n" * first.group().count(b"\n") + data[
                first.end() :
            ], number
    return None


def parse_xml(ctx: Context, data: bytes):
    job = ctx.path.lower().endswith(".kjb")
    note = ""
    try:
        root = strict_xml(data)
    except etree.XMLSyntaxError:
        repair = None if job or b"<!DOCTYPE" in data else recover_duplicate(data)
        if not repair:
            raise
        patched, line = repair
        root = strict_xml(patched)
        note = f"第 {line} 行 XML 损坏，跳过重复的 JsonOutput 残段，采用紧邻的完整步骤"
        ctx.issue("xml-recovered", line, note, "partial")
    if root.getroottree().docinfo.doctype or root.tag != ("job" if job else "transformation"):
        raise ValueError("Unexpected XML")
    name = get(root, "name" if job else "info/name", ctx.path)
    owner = ctx.node("Job" if job else "Transformation", name, root.sourceline)
    if note:
        ctx.graph.nodes[owner].attrs["analysis_notes"] = [note]
    ctx.link(ctx.file_id, "DEFINES", owner, root.sourceline)
    definitions(ctx, root, owner)
    items, inputs, outputs = {}, {}, {}
    nodes = {}
    for node in root.findall("entries/entry" if job else "step"):
        ctx.step = get(node, "name")
        kind = get(node, "type")
        copy = get(node, "nr", "0") if job else "0"
        if not ctx.step or (ctx.step, copy) in items:
            raise ValueError("Missing or duplicate step")
        key = ctx.node(
            "JobEntry" if job else "Step", ctx.step, node.sourceline, ctx.step, copy, plugin=kind
        )
        items[ctx.step, copy] = key
        nodes[key] = node
        ctx.link(owner, "HAS_ENTRY" if job else "HAS_STEP", key, node.sourceline)
        connection = connection_name(ctx, key, node)
        if job:
            entry(ctx, key, node, kind, connection)
        elif handler := STEPS.get(kind):
            reads, target = handler(ctx, key, node, connection)
            if reads:
                inputs[key] = reads
            if target:
                outputs[key] = target
        elif kind == "JobExecutor":
            params = [get(m, "variable") for m in node.findall("parameters/variablemapping")]
            task_reference(ctx, key, node, kind, params)
            if target := streams.stream_target(ctx, key, node, connection):
                outputs[key] = target
        elif kind == "ScriptValueMod":
            ctx.issue(
                "runtime-script", node.sourceline, "按脚本赋值和条件推断字段，未执行脚本", "partial"
            )
            ctx.graph.nodes[key].attrs["analysis_notes"] = [
                "JavaScript 步骤仅静态识别简单赋值和条件"
            ]
        elif kind not in ROW_STEPS and kind != "Dummy":
            ctx.issue("unsupported-step", node.sourceline, kind, "partial")
    adjacency = defaultdict(list)
    for hop in root.findall("hops/hop" if job else "order/hop"):
        ctx.step = get(hop, "from")
        src = items.get((ctx.step, get(hop, "from_nr", "0")))
        dst = items.get((get(hop, "to"), get(hop, "to_nr", "0")))
        if not src or not dst:
            ctx.issue("broken-hop", hop.sourceline)
            continue
        enabled = flag(hop, "enabled")
        branch = "always"
        if job and not flag(hop, "unconditional", "N"):
            branch = "success" if flag(hop, "evaluation") else "failure"
        ctx.link(src, "NEXT" if job else "HOP", dst, hop.sourceline, enabled=enabled, branch=branch)
        if enabled:
            adjacency[src].append(dst)
    infer_paths(ctx, adjacency, inputs, outputs)
    infer_columns(ctx, adjacency, nodes, outputs)
