"""Resolve SQL projections by scope and position without querying business databases."""

from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Literal

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from .base import Context

type Origin = Literal[
    "DIRECT", "RENAME", "CALCULATED", "AGGREGATED", "CONSTANT", "SYSTEM", "SCRIPT", "UNKNOWN"
]


@dataclass(frozen=True)
class Field:
    name: str
    sources: frozenset[str]
    expression: str
    line: int
    unnested: bool = False
    traces: dict[str, tuple[str, ...]] = dataclass_field(default_factory=dict)
    origin_type: Origin = "UNKNOWN"

    def origin_as(self, name: str) -> Origin:
        # A final alias or JSON mapping must preserve an earlier computation.
        if self.origin_type == "DIRECT" and name.upper() != self.name.upper():
            return "RENAME"
        return self.origin_type


def sql_origin(expr, name: str, refs: list[Field | None]) -> Origin:
    expr = expr.unnest()
    if any(ref is None or ref.origin_type == "UNKNOWN" for ref in refs):
        return "UNKNOWN"
    if isinstance(expr, exp.Column):
        return refs[0].origin_as(name) if refs and refs[0] else "UNKNOWN"
    if expr.find(exp.AggFunc):
        return "AGGREGATED"
    if isinstance(expr, (exp.Literal, exp.Boolean, exp.Null, exp.HexString, exp.RawString)):
        return "UNKNOWN" if "__KETTLE_VAR_" in expr.name.upper() else "CONSTANT"
    if isinstance(expr, exp.Neg) and isinstance(expr.this, exp.Literal):
        return "CONSTANT"
    if isinstance(expr, (exp.CurrentTimestamp, exp.CurrentDate, exp.CurrentTime, exp.CurrentUser)):
        return "SYSTEM"
    if isinstance(expr, exp.Anonymous) and not expr.expressions:
        return "SYSTEM" if expr.name.upper() in {"NOW", "GETDATE", "SYSDATE"} else "UNKNOWN"
    if expr.find(exp.Placeholder, exp.Parameter):
        return "UNKNOWN"
    return "CALCULATED"


def union_origin(left: Field, right: Field) -> Origin:
    origins = {left.origin_type, right.origin_as(left.name)}
    if "UNKNOWN" in origins:
        return "UNKNOWN"
    if len(origins) == 1:
        return left.origin_type
    if origins == {"DIRECT", "RENAME"}:
        return "RENAME"
    return "CALCULATED"


def trace_fields(refs, expression, line):
    # Keep each source's own conversion steps through nested SELECTs and UNION.
    # A single combined path would attribute both branches to every source.
    result = {}
    for ref in refs:
        if ref is None:
            continue
        for key in ref.sources:
            steps = result.setdefault(key, {})
            steps.update(dict.fromkeys(ref.traces.get(key, ())))
    if expression:
        for steps in result.values():
            steps[f"{line} · {expression}" if line else expression] = None
    return {key: tuple(steps) for key, steps in result.items()}


def render(expression):
    """Keep expression structure, discarding literal values, comments and embedded queries."""

    def mask(node):
        if isinstance(
            node,
            (
                exp.Literal,
                exp.RawString,
                exp.HexString,
                exp.ByteString,
                exp.National,
                exp.Heredoc,
                exp.UnicodeString,
                exp.BitString,
                exp.Subquery,
            ),
        ):
            return exp.Placeholder()
        return node

    return expression.transform(mask).sql(comments=False)[:500]


def write_field(ctx, owner, table, name, field, line, via, *, inferred=False):
    if not name or "__KETTLE_VAR_" in name.upper():
        ctx.column_warning(owner, "目标列名无法确定")
        return
    target = ctx.column(table, name, line)
    attrs = {
        "expression": field.expression,
        "via": via,
        "source_line": field.line,
        "origin_type": field.origin_as(name),
    }
    ctx.link(owner, "WRITES_COLUMN", target, line, "inferred" if inferred else "resolved", **attrs)
    for source in sorted(field.sources):
        ctx.link(
            target,
            "DERIVED_FROM",
            source,
            line,
            "inferred",
            self_reference=target == source,
            transformations=list(field.traces.get(source, ())),
            **attrs,
        )


class SQLColumns:
    def __init__(self, ctx: Context, sql: str, table_ids: dict[int, str], line: int):
        self.ctx = ctx
        self.sql = sql
        self.table_ids = table_ids
        self.line = line
        self.projections = {}

    def warn(self, reason):
        self.ctx.column_warning(self.sql, reason)

    def position(self, node):
        return (
            self.line
            - 1
            + min((n.meta["line"] for n in node.walk() if "line" in n.meta), default=1)
        )

    def physical(self, table, name, line, role):
        key = self.ctx.column(table, name, line)
        self.ctx.link(self.sql, "READS_COLUMN", key, line, role=role)
        return Field(
            name,
            frozenset([key]),
            name,
            line,
            traces={key: (f"{line} · {self.ctx.graph.nodes[key].name}",)},
            origin_type="DIRECT",
        )

    def resolve(self, col, sources, role):
        name = col.name.upper()
        if "__KETTLE_VAR_" in name or not name:
            self.warn("动态字段名无法确定")
            return None
        candidates = []
        for alias, src in sources.items():
            if col.table and col.table.upper() != alias:
                continue
            if isinstance(src, str):
                schema = self.ctx.schema(src)
                if not schema or name in schema:
                    candidates.append(src)
            elif src is None:
                candidates.append(None)
            else:
                candidates.extend(f for f in src if f.name == name)
        # An explicit lateral alias identifies the generated column even when
        # the input table has no catalog. A known conflicting column stays ambiguous.
        if any(isinstance(c, Field) and c.unnested for c in candidates):
            candidates = [c for c in candidates if not isinstance(c, str) or self.ctx.schema(c)]
        if candidates == [None] and self.ctx.graph.nodes[self.sql].attrs.get("analysis_notes"):
            self.warn(f"无法展开来源 {col.table or '动态子查询'} 的字段")
            return None
        if len(candidates) != 1 or candidates[0] is None:
            self.warn(f"字段 {name} 的来源缺失或不唯一")
            return None
        source = candidates[0]
        if isinstance(source, str):
            return self.physical(source, name, self.position(col), role)
        return source

    def expression(self, expr, name, sources):
        line = self.position(expr)
        if expr.find(exp.Subquery):
            self.warn("标量子查询需人工核对")
            return Field(name, frozenset(), "?", line)
        refs = [
            self.resolve(c, sources, "value") for c in expr.find_all(exp.Column) if not c.is_star
        ]
        origins = frozenset(key for ref in refs if ref for key in ref.sources)
        calculation = render(expr)
        if isinstance(expr, exp.Column) and refs and refs[0]:
            calculation = refs[0].expression
        step = "" if isinstance(expr, exp.Column) else calculation
        return Field(
            name,
            origins,
            calculation,
            line,
            traces=trace_fields(refs, step, line),
            origin_type=sql_origin(expr, name, refs),
        )

    def expand(self, star, sources):
        selected = (
            [src for alias, src in sources.items() if not star.table or alias == star.table.upper()]
            if isinstance(star, exp.Column)
            else list(sources.values())
        )
        token = star.this if isinstance(star, exp.Column) else star
        if not selected or any(token.args.values()):
            self.warn("通配符投影无法展开")
            return None
        fields = []
        for src in selected:
            if isinstance(src, str):
                names = self.ctx.schema(src)
                if not names:
                    self.warn("展开 * 需要 table_columns 表结构")
                    return None
                fields.extend(self.physical(src, n, self.position(star), "value") for n in names)
            elif src is None:
                self.warn("通配符来源无法确定")
                return None
            else:
                fields.extend(src)
        return fields

    def source(self, src):
        if isinstance(src, Scope):
            return self.projections.get(id(src.expression))
        return self.table_ids.get(id(src))

    def unnest(self, scope):
        node = scope.expression
        sources = {
            k.upper(): self.source(src)
            for k, src in scope.sources.items()
            if k not in scope.cte_sources
        }
        names = scope.outer_columns or [node.alias or "unnest"]
        if len(node.expressions) != len(names) or node.args.get("offset"):
            self.warn("UNNEST 输出列数量或偏移列需人工核对")
            return None
        fields = []
        for name, expr in zip(names, node.expressions, strict=True):
            field = self.expression(expr, name.upper(), sources)
            calculation = f"UNNEST({field.expression})"
            fields.append(
                replace(
                    field,
                    unnested=True,
                    origin_type="UNKNOWN" if field.origin_type == "UNKNOWN" else "CALCULATED",
                    expression=calculation,
                    traces=trace_fields([field], calculation, field.line),
                )
            )
        return fields

    def select(self, scope):
        sources = {
            alias.upper(): self.source(src) for alias, (_, src) in scope.selected_sources.items()
        }
        # Preserve predicate reads even when SELECT * has no schema.
        aliases = {p.alias.upper() for p in scope.expression.selects if p.alias}
        for col in scope.columns:
            if col.find_ancestor(exp.Select) is not scope.expression:
                continue
            clause = col.find_ancestor(
                exp.Where, exp.Join, exp.Group, exp.Having, exp.Order, exp.Qualify
            )
            if not clause or clause.find_ancestor(exp.Select) is not scope.expression:
                continue
            if col.find_ancestor(exp.Window):
                if col.find_ancestor(exp.Qualify):
                    self.resolve(col, sources, "qualify")
                continue
            if (
                not col.table
                and col.name.upper() in aliases
                and isinstance(clause, (exp.Group, exp.Having, exp.Order, exp.Qualify))
            ):
                continue
            self.resolve(col, sources, clause.key)
        fields = []
        joins = scope.expression.args.get("joins", [])
        for join in joins:
            keys = join.args.get("using") or []
            if keys and len(sources) != 2:
                self.warn("多表 USING 关联键需人工核对")
            elif keys:
                for key in keys:
                    for alias, source in sources.items():
                        self.resolve(exp.Column(this=key.copy()), {alias: source}, "join")
        merged_keys = any(j.args.get("using") or j.method == "NATURAL" for j in joins)
        for projection in scope.expression.selects:
            if projection.is_star:
                if merged_keys and isinstance(projection, exp.Star):
                    self.warn("USING 或 NATURAL JOIN 后的 * 存在合并列，需显式列清单")
                    return None
                expanded = self.expand(projection, sources)
                if expanded is None:
                    return None
                fields.extend(expanded)
                continue
            expr = projection.unalias()
            name = projection.alias or (expr.name if isinstance(expr, exp.Column) else "")
            fields.append(self.expression(expr, name.upper(), sources))
        return fields

    def project(self, stmt):
        for scope in traverse_scope(stmt):
            node = scope.expression
            if isinstance(node, exp.Select):
                fields = self.select(scope)
            elif isinstance(node, exp.Unnest):
                fields = self.unnest(scope)
            elif isinstance(node, exp.Union) and not node.args.get("by_name"):
                left = self.projections.get(id(node.left.unnest()))
                right = self.projections.get(id(node.right.unnest()))
                if not left or not right or len(left) != len(right):
                    self.warn("UNION 各分支的字段无法按位置对齐")
                    continue
                fields = [
                    replace(
                        a,
                        sources=a.sources | b.sources,
                        expression="UNION",
                        origin_type=union_origin(a, b),
                        unnested=False,
                        traces=trace_fields(
                            [a, b],
                            "UNION ALL" if node.args.get("distinct") is False else "UNION",
                            None,
                        ),
                    )
                    for a, b in zip(left, right, strict=True)
                ]
            else:
                continue
            if fields is not None:
                for i, alias in enumerate(scope.outer_columns[: len(fields)]):
                    fields[i] = replace(
                        fields[i], name=alias.upper(), origin_type=fields[i].origin_as(alias)
                    )
                self.projections[id(node)] = fields

    def dataset(self, stmt, index, number):
        name = "DATASET." + Path(self.ctx.path).stem.upper()
        if index != 1:
            name += f"_{index}"
        target = self.ctx.node("Dataset", name, number, str(index))
        self.ctx.link(self.sql, "PRODUCES", target, number)
        fields = self.projections.get(id(stmt.unnest()))
        if fields is None:
            self.warn("无法确定数据集输出列")
        else:
            for field in fields:
                write_field(self.ctx, self.sql, target, field.name, field, field.line, [self.sql])
        return target

    def mutations(self, stmt, target):
        sources = {stmt.this.alias_or_name.upper(): target}
        ctes = {
            c.alias_or_name.upper(): self.projections.get(id(c.this.unnest()))
            for c in (stmt.args["with_"].expressions if stmt.args.get("with_") else [])
        }
        for table in stmt.find_all(exp.Table):
            if table is not stmt.this and not table.find_ancestor(exp.Select, exp.CTE):
                sources[table.alias_or_name.upper()] = self.table_ids.get(
                    id(table), ctes.get(table.name.upper())
                )
        for derived in stmt.find_all(exp.Subquery):
            if derived.alias and not derived.find_ancestor(exp.Select, exp.CTE):
                sources[derived.alias.upper()] = self.projections.get(id(derived.unnest()))
        for clause in (stmt.args.get("where"), stmt.args.get("on")):
            if clause is not None:
                for col in clause.find_all(exp.Column):
                    if not col.find_ancestor(exp.Select):
                        self.resolve(col, sources, "condition")
        actions = [stmt]
        if isinstance(stmt, exp.Merge):
            actions = [w.args["then"] for w in stmt.args["whens"].expressions]
        for action in actions:
            if isinstance(action, exp.Update):
                pairs = [
                    (a.this.name, a.expression) for a in action.expressions if isinstance(a, exp.EQ)
                ]
            elif (
                isinstance(action, exp.Insert)
                and isinstance(action.this, exp.Tuple)
                and isinstance(action.expression, exp.Tuple)
            ):
                pairs = [
                    (c.name, v)
                    for c, v in zip(
                        action.this.expressions, action.expression.expressions, strict=True
                    )
                ]
            else:
                continue
            for name, expr in pairs:
                field = self.expression(expr, name, sources)
                write_field(self.ctx, self.sql, target, name, field, field.line, [self.sql])

    def analyze(self, stmt, owner, writes):
        self.project(stmt)
        if isinstance(stmt, exp.Query):
            fields = self.projections.get(id(stmt.unnest()))
            if (
                fields is not None
                and self.ctx.graph.nodes.get(owner)
                and self.ctx.graph.nodes[owner].kind == "Step"
            ):
                self.ctx.streams[owner] = (self.sql, fields)
            return
        if len(writes) != 1:
            return
        target = writes[0]
        if isinstance(stmt, (exp.Update, exp.Merge, exp.Delete)):
            self.mutations(stmt, target)
            return
        if not isinstance(stmt, (exp.Create, exp.Insert)):
            return
        if isinstance(stmt.this, exp.Schema):
            names = [c.name for c in stmt.this.expressions]
        else:
            names = self.ctx.schema(target)
        if isinstance(stmt.expression, exp.Values):
            rows = stmt.expression.expressions
            for index, name in enumerate(names):
                kinds = {
                    sql_origin(row.expressions[index], name, [])
                    if index < len(row.expressions)
                    else "UNKNOWN"
                    for row in rows
                }
                origin = kinds.pop() if len(kinds) == 1 else "UNKNOWN"
                field = Field(name, frozenset(), "VALUES", self.position(stmt), origin_type=origin)
                write_field(self.ctx, self.sql, target, name, field, field.line, [self.sql])
            return
        if not isinstance(stmt.expression, exp.Query):
            return
        fields = self.projections.get(id(stmt.expression.unnest()))
        if fields is None:
            self.warn("无法确定查询输出列")
            return
        if isinstance(stmt, exp.Create) and not isinstance(stmt.this, exp.Schema):
            names = [f.name for f in fields]
        if not names or len(names) != len(fields):
            self.ctx.graph.nodes[self.sql].attrs["projected_columns"] = [f.name for f in fields]
            self.warn("写入列缺失或数量不一致，请提供目标列清单或 table_columns")
            return
        for name, field in zip(names, fields, strict=True):
            write_field(self.ctx, self.sql, target, name, field, field.line, [self.sql])
