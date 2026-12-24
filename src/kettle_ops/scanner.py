"""Build a consistent project graph, reusing unchanged file subgraphs."""

import os
import subprocess
from collections import defaultdict
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from uuid import uuid4

from lxml import etree
from sqlglot.errors import SqlglotError

from .config import ConfigError, Project
from .models import Edge, Graph, Issue, Node, digest, uid
from .parsers.base import Context, properties
from .parsers.kettle import parse_xml
from .parsers.sql import parse_sql


def matches(parts, pattern):
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(matches(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatchcase(parts[0], pattern[0]) and matches(parts[1:], pattern[1:])


def discover(project):
    include, exclude = [
        [tuple(p.casefold().split("/")) for p in patterns]
        for patterns in (project.include, project.exclude)
    ]

    def selected(path, patterns):
        parts = tuple(path.casefold().split("/"))
        return any(matches(parts, p) for p in patterns)

    def fail(exc):
        raise exc

    for directory, dirs, files in os.walk(project.root, onerror=fail):
        base = Path(directory)
        dirs[:] = [
            d
            for d in dirs
            if not selected((base / d).relative_to(project.root).as_posix(), exclude)
        ]
        for name in files:
            path = base / name
            key = path.relative_to(project.root).as_posix()
            if (
                selected(key, include)
                and not selected(key, exclude)
                and not path.is_symlink()
                and path.is_file()
            ):
                yield key, path


def git_head(root):
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if not result.returncode:
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def parse_file(ctx, data):
    suffix = Path(ctx.path).suffix.lower()
    if suffix in {".kjb", ".ktr"}:
        parse_xml(ctx, data)
    elif suffix == ".sql":
        parse_sql(ctx, ctx.file_id, data.decode(ctx.p.encoding), 1, ctx.p.default_connection)
    elif suffix == ".properties":
        for line, key, _ in properties(data.decode(ctx.p.encoding)):
            ctx.link(ctx.file_id, "DEFINES", ctx.variable(key), line)
    elif suffix == ".sh":
        script = ctx.node("Script", ctx.path, 1)
        ctx.link(ctx.file_id, "DEFINES", script, 1)
        ctx.shell(script, data.decode(ctx.p.encoding), 1)
    else:
        ctx.issue("unsupported-file", 1, status="partial")


def index_previous(old):
    groups = defaultdict(Graph)
    for n in old.nodes.values():
        if n.file and n.kind != "File":
            groups[n.file].add(n)
    for e in old.edges.values():
        if e.relation == "CONTAINS":
            continue
        group = groups[e.source_file]
        group.link(e)
        for key in (e.source, e.target):
            if not old.nodes[key].file:
                group.add(old.nodes[key])
    for issue in old.issues:
        groups[issue.file].issues.append(issue)
    return groups


def annotate_origins(graph: Graph):
    # A shared Column can be read and written by multiple files. Recompute after
    # merging, without mutating nodes reused from the previous snapshot.
    writers = defaultdict(set)
    for edge in graph.edges.values():
        if edge.relation == "WRITES_COLUMN":
            writers[edge.target].add(edge.attrs.get("origin_type", "UNKNOWN"))
    for key, node in graph.nodes.items():
        if node.kind != "Column":
            continue
        attrs = node.attrs.copy()
        attrs.pop("origin_types", None)
        attrs.pop("source_only", None)
        types = sorted(writers[key])
        if not types:
            attrs["source_only"] = True
            attrs["origin_type"] = (
                "DIRECT" if attrs.get("format") in {"CSV", "EXCEL"} else "UNKNOWN"
            )
        elif len(types) == 1:
            attrs["origin_type"] = types[0]
        else:
            attrs["origin_type"] = "UNKNOWN"
            attrs["origin_types"] = types
        graph.nodes[key] = node.model_copy(update={"attrs": attrs})


def build(project: Project, old: Graph | None = None, *, full=False):
    old = old or Graph()
    if not project.root.is_dir():
        raise ConfigError("项目根目录不存在")
    paths = dict(discover(project))
    variables, configs = {}, {}
    for location in project.properties:
        path = (project.root / location).resolve()
        raw = path.read_bytes()
        source = (
            path.relative_to(project.root).as_posix()
            if path.is_relative_to(project.root)
            else str(path)
        )
        configs[source] = digest(raw)
        paths[source] = path
        for _, key, value in properties(raw.decode(project.encoding)):
            variables[key] = (value, source)
    signature = digest(("v5" + project.model_dump_json() + repr(configs)).encode())
    pid = uid("Project", project.name)
    previous = old.nodes.get(pid)
    if previous and previous.attrs.get("root") != str(project.root):
        raise ConfigError("同名项目已绑定其他路径，请改用不同项目名")
    full = full or not previous or previous.attrs.get("config") != signature
    files = old.files()
    groups = index_previous(old)
    inventory = set(paths)
    changed_paths = inventory != set(files)
    failed_targets = {n.uid for n in files.values() if n.status == "failed"}
    stats = {
        "files": len(paths),
        "deleted": len(files.keys() - inventory),
        "parsed": 0,
        "skipped": 0,
        "failed": 0,
        "stale": 0,
    }
    graph = Graph()
    for path, physical in sorted(paths.items()):
        prior = files.get(path)
        group = groups[path]
        node = Node(uid=uid("File", project.name, path), kind="File", name=physical.name, file=path)
        ctx = Context(project, path, variables, inventory)
        try:
            data = physical.read_bytes()
            checksum = digest(data)
            node.attrs["hash"] = checksum
            if path in configs and configs[path] != checksum:
                raise ConfigError("配置在扫描期间变化，请重新扫描")
            relink = (
                changed_paths and any(i.code == "broken-reference" for i in group.issues)
            ) or any(
                e.relation == "REFERENCES" and (changed_paths or e.target in failed_targets)
                for e in group.edges.values()
            )
            if (
                not full
                and prior
                and prior.status not in {"failed", "stale"}
                and prior.attrs["hash"] == checksum
                and not relink
            ):
                stats["skipped"] += 1
            else:
                parse_file(ctx, data)
                group = ctx.graph
                stats["parsed"] += 1
            if group.issues:
                node.status = "partial"
        except (etree.XMLSyntaxError, SqlglotError, ValueError, OSError, RecursionError) as exc:
            node.status = "stale" if prior and prior.status != "failed" else "failed"
            stats[node.status] += 1
            line = getattr(exc, "lineno", None) or ctx.sql_line
            if isinstance(exc, SqlglotError) and getattr(exc, "errors", None):
                line += exc.errors[0].get("line", 1) - 1
            group.issues = [
                Issue(
                    file=path, line=line, code=type(exc).__name__, step=ctx.step, status=node.status
                )
            ]
            group.nodes = {
                k: n.model_copy(update={"status": "stale"}) if n.file else n
                for k, n in group.nodes.items()
            }
            stale = [
                e.model_copy(update={"resolution_status": "stale"}) for e in group.edges.values()
            ]
            group.edges = {e.key: e for e in stale}
        graph.add(node)
        graph.link(
            Edge(source=pid, relation="CONTAINS", target=node.uid, source_file=path, line_number=1)
        )
        graph.nodes.update(group.nodes)
        graph.edges.update(group.edges)
        graph.issues.extend(group.issues)
    # A file can exist while its Job/Transformation failed to parse.
    for key, e in list(graph.edges.items()):
        if e.target not in graph.nodes or e.source not in graph.nodes and e.source != pid:
            del graph.edges[key]
            graph.issues.append(
                Issue(
                    file=e.source_file,
                    line=e.line_number,
                    step=e.step_name,
                    code="broken-reference",
                    status="unresolved",
                )
            )
            source_file = graph.nodes[uid("File", project.name, e.source_file)]
            if source_file.status == "resolved":
                source_file.status = "partial"
    annotate_origins(graph)
    stats.update(
        columns=sum(n.kind == "Column" for n in graph.nodes.values()),
        column_links=sum(e.relation == "DERIVED_FROM" for e in graph.edges.values()),
        column_issue_count=sum(
            len(n.attrs.get("column_warnings", [])) for n in graph.nodes.values()
        ),
        issues=len(graph.issues),
        nodes=len(graph.nodes) + 1,
        relationships=len(graph.edges),
    )
    graph.add(
        Node(
            uid=pid,
            kind="Project",
            name=project.name,
            attrs={
                **stats,
                "root": str(project.root),
                "environment": project.environment,
                "config": signature,
                "revision": uuid4().hex,
                "scanned_at": datetime.now(UTC).isoformat(),
                "commit": git_head(project.root),
            },
        )
    )
    return graph
