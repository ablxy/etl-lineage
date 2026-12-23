"""Read static SQL from report templates and recover narrowly defined syntax gaps."""

import itertools
import re

import sqlglot
from sqlglot.errors import ParseError

LINK = re.compile(r"@Link\(([\w.-]+)\)\s*;?", re.IGNORECASE)
DIRECTIVE = re.compile(r"#(if|repeat|else|end)\b", re.IGNORECASE)


def template(ctx, text, line):
    """Keep the first branch and one loop body, without evaluating any expression."""
    lines = text.split("\n")
    if not any(LINK.fullmatch(s.strip()) for s in lines) and not (
        "@{" in text and any(DIRECTIVE.match(s.strip()) for s in lines)
    ):
        return text, []
    stack = []
    active = True
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        link = LINK.fullmatch(stripped)
        directive = DIRECTIVE.match(stripped)
        if link:
            if active:
                ctx.issue("template-link", line + i, link[1], "dynamic")
        elif directive:
            kind = directive[1].lower()
            if kind in {"if", "repeat"}:
                stack.append((kind, active))
            elif kind == "else" and stack and stack[-1][0] == "if":
                active = False
            elif kind == "end" and stack:
                _, active = stack.pop()
            else:
                raise ValueError("Unbalanced template")
        elif active:
            # A value placeholder is never a physical source. Leave $table macros
            # intact so they are reported separately as unresolved inputs.
            raw = re.sub(r"@\{[\w.]+\}", "?", raw)
            if re.match(r"\s*ORDER\s+BY\b", raw, re.IGNORECASE) and "${" in raw:
                raw = re.sub(r"\$\{[\w.]+\}", "", raw)
                raw = re.sub(r"(?i)(ORDER\s+BY)\s*(?=,|$)", r"\1 NULL", raw)
                ctx.issue("dynamic-order", line + i, status="dynamic")
            lines[i] = raw
            continue
        lines[i] = ""
    if stack:
        raise ValueError("Unbalanced template")
    note = "模板仅分析 #if 首分支和 #repeat 一次展开，未执行链接或参数"
    ctx.issue("template-partial", line, note, "partial")
    return "\n".join(lines), [note]


def split_join(text, dialect):
    # Only repair JOINname after a join modifier when name is a declared CTE.
    # Token offsets avoid changing comments and string literals.
    tokens = sqlglot.tokenize(text, read=dialect)
    names = {
        t.text.upper()
        for i, t in enumerate(tokens[:-2])
        if tokens[i + 1].text.upper() == "AS" and tokens[i + 2].text == "("
    }
    fixes = []
    for prev, token in itertools.pairwise(tokens):
        if prev.text.upper() not in {"LEFT", "RIGHT", "INNER", "FULL", "OUTER", "CROSS"}:
            continue
        word = token.text.upper()
        if (
            word.startswith("JOIN")
            and word[4:] in names
            and text[token.start : token.end + 1] == token.text
        ):
            fixes.append(token)
    for token in reversed(fixes):
        pos = token.start + 4
        text = text[:pos] + " " + text[pos:]
    return text, fixes


def statements(ctx, text, line, notes):
    dialect = ctx.p.dialect
    try:
        return sqlglot.parse(text, read=dialect)
    except ParseError:
        if dialect not in {"doris", "starrocks", "mysql", ""}:
            raise
        text, fixes = split_join(text, dialect)
        candidates = [dialect] if fixes else []
        if dialect in {"", "mysql"} and "`" in text:
            candidates.append("doris")
        if re.search(r"\bIGNORE\s+NULLS\b", text, re.IGNORECASE):
            candidates.append("starrocks")
        for read in dict.fromkeys(candidates):
            try:
                parsed = sqlglot.parse(text, read=read)
            except ParseError:
                continue
            if read != dialect:
                note = f"使用 {read} 兼容解析，未验证数据库执行"
                ctx.issue("dialect-fallback", line, note, "partial")
                notes.append(note)
            for token in fixes:
                number = line + token.line - 1
                note = f"第 {number} 行按 JOIN {token.text[4:]} 推断，原文缺少空格"
                ctx.issue("sql-recovered", number, note, "partial")
                notes.append(note)
            return parsed
        raise
