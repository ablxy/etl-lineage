"""Static file inputs, row transforms and explicitly configured JSON loaders."""

import re
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from .columns import Field, Origin, trace_fields, write_field


def get(node, tag, default=""):
    return (node.findtext(tag) or default).strip()


def file_input(ctx, key, node, connection):
    kind = get(node, "type")
    fmt = "CSV" if kind == "CsvInput" else "EXCEL"
    label = f"{fmt}.{Path(ctx.path).stem.upper()}"
    source = ctx.node("Dataset", label, node.sourceline, key, format=fmt)
    ctx.link(key, "READS", source, node.sourceline)
    fields = []
    for item in node.findall("fields/field"):
        name = get(item, "name").upper()
        if not name:
            continue
        col = ctx.column(source, name, item.sourceline)
        ctx.link(key, "READS_COLUMN", col, item.sourceline, role="value")
        fields.append(
            Field(
                name,
                frozenset({col}),
                name,
                item.sourceline,
                traces={col: (f"{item.sourceline} · {fmt}.{name}",)},
                origin_type="DIRECT",
            )
        )
    if not fields:
        ctx.column_warning(key, "输入文件未声明字段")
    ctx.streams[key] = (None, fields)
    return [(source, None)], None


# Recognize simple assignments and named inputs. Ignore literals and comments,
# and never persist the script or evaluate it.
JS_SKIP = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"""
)
IDENTIFIER = re.compile(r"(?<![.\w$])([a-zA-Z_$][\w$]*)\b(?!\s*\()")


def script_sources(node):
    dependencies = defaultdict(set)
    for script in node.findall("jsScripts/jsScript"):
        text = JS_SKIP.sub(" ", get(script, "jsScript_script"))
        # Include the fields controlling conditional assignments as possible inputs.
        conditions = set()
        for line in text.splitlines():
            if re.search(r"\bif\s*\(", line):
                conditions.update(IDENTIFIER.findall(line.split("{", 1)[0]))
            match = re.search(
                r"(?:^|[;{}])\s*(?:var\s+|let\s+|const\s+)?(\w+)\s*=(?!=)([^;]*)", line
            )
            if match:
                dependencies[match[1]].update(IDENTIFIER.findall(match[2]))
                dependencies[match[1]].update(conditions)
            if line.strip() == "}":
                conditions.clear()
    result = defaultdict(set)
    for item in node.findall("fields/field"):
        name = get(item, "name")
        target = get(item, "rename", name).upper()
        stack = [name]
        visited = set()
        while stack:
            var = stack.pop()
            if var in visited:
                continue
            visited.add(var)
            for ref in dependencies[var]:
                if ref in dependencies and ref != var:
                    stack.append(ref)
                else:
                    result[ref.upper()].add(target)
    return result


def generated(ctx, key, node, connection):
    plugin = get(node, "type")
    ctx.streams[key] = (
        None,
        [
            Field(
                get(item, "name").upper(),
                frozenset(),
                plugin,
                item.sourceline,
                origin_type="CONSTANT" if plugin == "Constant" else "SYSTEM",
            )
            for item in node.findall("fields/field")
            if get(item, "name")
        ],
    )
    return [], None


def convert(field, name, operation, line, origin: Origin = "CALCULATED"):
    return replace(
        field,
        name=name,
        expression=operation,
        traces=trace_fields([field], operation, line),
        origin_type="UNKNOWN" if field.origin_type == "UNKNOWN" else origin,
    )


def transform(node, field, scripts):
    name = field.name
    kind = get(node, "type")
    fields = node.findall("fields/field")
    if kind == "GroupBy":
        outputs = {}
        for item in node.findall("group/field"):
            if get(item, "name").upper() == name:
                outputs[name] = field
        for item in fields:
            if get(item, "subject").upper() == name:
                target = get(item, "aggregate").upper()
                operation = get(item, "type")
                outputs[target] = convert(
                    field, target, f"{operation}({name})", item.sourceline, "AGGREGATED"
                )
        return list(outputs.values())
    if kind == "ScriptValueMod":
        targets = scripts.get(name, set())
        results = [
            convert(field, n, f"JavaScript({name} → {n})", node.sourceline, "SCRIPT")
            for n in sorted(targets)
        ]
        if not any(get(f, "rename", get(f, "name")).upper() == name for f in fields):
            results.append(field)
        return results
    if kind == "ReplaceString":
        extra = []
        for item in fields:
            if get(item, "in_stream_name").upper() == name:
                target = get(item, "out_stream_name", name).upper()
                mapped = convert(field, target, f"ReplaceString({name})", item.sourceline)
                if target == name:
                    field = mapped
                else:
                    extra.append(mapped)
        return [field, *extra]
    if kind == "RegexEval" and get(node, "matcher").upper() == name:
        results = {name: field}
        for item in fields:
            target = get(item, "name").upper()
            results[target] = convert(field, target, f"RegexEval({name})", item.sourceline)
        return list(results.values())
    return [field]


def stream_target(ctx, key, node, connection):
    path = ctx.graph.nodes[key].attrs.get("repository_path")
    if not path or path not in ctx.p.stream_load_jobs:
        return None
    params = {get(m, "variable"): m for m in node.findall("parameters/variablemapping")}
    if not {"db_name", "table_name", "json_value"} <= params.keys():
        ctx.column_warning(key, "Stream Load 参数不完整")
        return None
    parts = []
    for param in ("db_name", "table_name"):
        value = get(params[param], "input")
        if get(params[param], "field") or not re.fullmatch(r"[\w]+", value):
            ctx.issue("dynamic-table", node.sourceline, status="dynamic")
            return None
        parts.append(value)
    payload = get(params["json_value"], "field")
    if not payload:
        ctx.column_warning(key, "Stream Load 未指定 JSON 输入字段")
        return None
    ctx.graph.nodes[key].attrs.update(
        payload=payload,
        analysis_notes=["依据 JobExecutor 参数和 JSON 键名推断，未核验被调用作业的列映射"],
    )
    return ctx.table(
        key,
        "WRITES",
        ".".join(parts),
        params["table_name"].sourceline,
        connection,
        status="inferred",
    )


def write_json(ctx, key, previous, table, field, path):
    payload = ctx.graph.nodes[key].attrs["payload"]
    if (
        get(previous, "type") != "JsonOutput"
        or get(previous, "outputValue") != payload
        or get(previous, "operation_type").lower() not in {"outputvalue", "both"}
    ):
        ctx.column_warning(key, "JSON 输出与 JobExecutor 输入不匹配，跳过字段推断")
        return
    for item in previous.findall("fields/field"):
        if get(item, "name").upper() == field.name:
            column = get(item, "element")
            mapped = replace(
                field,
                traces=trace_fields([field], f"JSON({field.name} → {column})", item.sourceline),
            )
            write_field(ctx, key, table, column, mapped, item.sourceline, path, inferred=True)
