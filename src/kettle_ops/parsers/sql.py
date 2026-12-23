"""Extract physical reads and writes per statement. Never persist SQL literals."""

import logging

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from . import sql_input
from .base import VAR, Context
from .columns import SQLColumns

# SQLGlot's unsupported-command warnings contain fragments of the source.
logging.getLogger("sqlglot").setLevel(logging.ERROR)


class InvalidSQL(ValueError):
    pass


def tables(stmt):
    writes = []
    if isinstance(stmt, exp.TruncateTable):
        writes = stmt.expressions
    elif isinstance(stmt, (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create)):
        target = stmt.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table):
            writes = [target]
        else:
            raise InvalidSQL
    elif not isinstance(stmt, exp.Query):
        raise InvalidSQL
    skip = {id(t) for t in writes}
    for scope in traverse_scope(stmt):
        for table in scope.tables:
            if not table.db and isinstance(scope.sources.get(table.alias_or_name), Scope):
                skip.add(id(table))
    # DML FROM/USING references may lack a SELECT scope.
    clause = stmt.args.get("with_")
    ctes = {c.alias_or_name.casefold() for c in clause.expressions} if clause else set()
    for t in stmt.find_all(exp.Table):
        if id(t) in skip:
            continue
        if not t.db and t.name.casefold() in ctes and not t.find_ancestor(exp.CTE):
            continue
        yield "READS", t
    for t in writes:
        yield "WRITES", t


def parse_sql(ctx: Context, owner, text, line, connection):
    # Substitute identifier tokens after parsing to retain the original expressions.
    ctx.sql_line = line
    replacements = {}

    def marker(match):
        key = f"__kettle_var_{len(replacements)}__"
        replacements[key] = (
            match[0],
            ctx.resolve(match[0], owner, line + text.count("\n", 0, match.start())),
        )
        return key

    text, notes = sql_input.template(ctx, text, line)
    prepared = VAR.sub(marker, text)
    statements = sql_input.statements(ctx, prepared, line, notes)
    inputs = []
    for index, stmt in enumerate(statements, 1):
        if stmt is None or isinstance(stmt, exp.Semicolon):
            continue
        start = min((n.meta["line"] for n in stmt.walk() if "line" in n.meta), default=1)
        number = line + start - 1
        ctx.sql_line = number
        sql = ctx.node(
            "SQL", f"{stmt.key.upper()} #{index}", number, owner, str(index), step=ctx.step
        )
        if notes:
            ctx.graph.nodes[sql].attrs["analysis_notes"] = notes
        ctx.link(owner, "DEFINES" if owner == ctx.file_id else "HAS_SQL", sql, number)
        reads, writes = [], []
        table_ids = {}
        for rel, table in tables(stmt):
            if not isinstance(table.this, exp.Identifier):
                ctx.issue("dynamic-table", number, status="dynamic")
                continue
            raw = resolved = ".".join(p.name for p in table.parts)
            for key, (expression, value) in replacements.items():
                raw = raw.replace(key, expression)
                resolved = resolved.replace(key, value)
            lineno = line + table.this.meta.get("line", start) - 1
            if resolved.startswith("$") and resolved[1:].isidentifier():
                ctx.issue("dynamic-table", lineno, resolved, "dynamic")
                ctx.column_warning(sql, f"{resolved} 由模板决定，相关列无法定位到物理表")
                continue
            key = ctx.table(sql, rel, resolved, lineno, connection, raw)
            if key:
                table_ids[id(table)] = key
                (reads if rel == "READS" else writes).append(key)
        try:
            analyzer = SQLColumns(ctx, sql, table_ids, line)
            analyzer.analyze(stmt, owner, writes)
            if ctx.p.sql_datasets and owner == ctx.file_id and isinstance(stmt, exp.Query):
                writes.append(analyzer.dataset(stmt, index, number))
        except (
            SqlglotError,
            ValueError,
            LookupError,
            RecursionError,
            TypeError,
            AttributeError,
        ) as exc:
            ctx.column_warning(sql, f"字段解析不完整 ({type(exc).__name__})")
        for source in reads:
            for target in writes:
                ctx.link(source, "FLOWS_TO", target, number, "inferred", via=[sql])
        if isinstance(stmt, exp.Query):
            inputs.extend((source, sql) for source in reads)
    return inputs
