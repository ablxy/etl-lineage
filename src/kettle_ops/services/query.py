from collections import defaultdict, deque
from pathlib import Path

from kettle_ops.config import ConfigError
from kettle_ops.models import Graph, uid


class Query:
    def __init__(self, graph: Graph, project: str, depth: int):
        self.g = graph
        self.nodes = graph.nodes
        self.files = graph.files()
        self.project = project
        self.depth = depth
        self.by_type = defaultdict(list)
        self.warnings = []
        self.summary = {}
        self.truncated = False
        for e in sorted(
            graph.edges.values(), key=lambda e: (e.source_file, e.line_number, e.relation, e.target)
        ):
            self.by_type[e.relation].append(e)
        meta = self.nodes[uid("Project", project)].attrs
        if meta["issues"]:
            self.warnings.append(f"项目有 {meta['issues']} 条异常或不确定项，请用 errors 核对")
        if meta["stale"]:
            self.warnings.append("存在过期文件，结果包含上次有效解析的关系")

    def evidence(self, e, **extra):
        attrs = dict(e.attrs)
        if "via" in attrs:
            attrs["via"] = [self.nodes[x].name for x in attrs["via"]]
        return dict(
            relation=e.relation,
            source=self.nodes[e.source].name,
            target=self.nodes[e.target].name,
            file=e.source_file,
            step=e.step_name,
            line=e.line_number,
            evidence=e.evidence_type,
            status=e.resolution_status,
            **attrs,
            **extra,
        )

    def find(self, kind, value):
        candidates = [n for n in self.nodes.values() if n.kind == kind]
        exact = [n for n in candidates if n.uid == value or (kind == "File" and n.file == value)]
        matches = exact or [n for n in candidates if n.name.casefold() == value.casefold()]
        if not matches:
            self.warnings.append(f"未找到匹配的 {kind}")
        if len(matches) > 1 and kind in {"File", "Table"}:
            raise ConfigError(
                "匹配多个对象，请指定相对路径或 UID。候选为 "
                + ", ".join(n.uid for n in matches[:10])
            )
        return {n.uid for n in matches}

    def walk(self, starts, edges, reverse=False, files=False):
        adjacency = defaultdict(list)
        for e in edges:
            a, b = e.source, e.target
            if files:
                a, b = self.files[e.source_file].uid, self.files[self.nodes[b].file].uid
            if reverse:
                a, b = b, a
            adjacency[a].append((b, e))
        seen = set(starts)
        queue = deque((key, 0) for key in sorted(starts))
        while queue:
            key, level = queue.popleft()
            for target, e in adjacency[key]:
                if level >= self.depth:
                    if target not in seen:
                        self.truncated = True
                    continue
                yield target, e, level + 1
                if target not in seen:
                    seen.add(target)
                    queue.append((target, level + 1))

    def tasks(self, cmd, value):
        roots = self.find("File", value)
        if cmd == "references":
            return [self.evidence(e) for e in self.by_type["REFERENCES"] if e.target in roots]
        calls = self.by_type["CALLS"] + self.by_type["EXECUTES"]
        if cmd == "flow":
            paths = {self.nodes[k].file for k in roots}
            paths.update(self.nodes[k].file for k, _, _ in self.walk(roots, calls, files=True))
            return [
                self.evidence(e)
                for rel in (
                    "HAS_ENTRY",
                    "NEXT",
                    "CALLS",
                    "EXECUTES",
                    "HAS_STEP",
                    "HOP",
                    "REFERENCES",
                    "USES_CONNECTION",
                    "HAS_SQL",
                )
                for e in self.by_type[rel]
                if e.source_file in paths
            ]
        return [
            self.evidence(e, depth=d, related_file=self.nodes[k].file)
            for k, e, d in self.walk(roots, calls, cmd == "callers", files=True)
        ]

    def lineage(self, cmd, value):
        roots = self.find("Table", value)
        reached = set(roots)
        flows = []
        if cmd != "usage":
            for k, e, level in self.walk(roots, self.by_type["FLOWS_TO"], cmd == "upstream"):
                reached.add(k)
                flows.append(self.evidence(e, depth=level, uid=k))
        if cmd in {"upstream", "downstream"}:
            return flows
        used = set()
        sqls = set()
        usage = []
        for rel in ("READS", "WRITES"):
            for e in self.by_type[rel]:
                if e.target not in reached:
                    continue
                used.add(self.files[e.source_file].uid)
                if self.nodes[e.source].kind == "SQL":
                    sqls.add(e.source)
                usage.append(self.evidence(e, uid=e.target))
        if cmd == "usage":
            return usage
        tasks = []
        for key, e, level in self.walk(used, self.by_type["REFERENCES"], True, files=True):
            used.add(key)
            tasks.append(self.evidence(e, depth=level))
        paths = [self.nodes[key].file.lower() for key in used]
        self.summary.update(
            affected_tables=len(reached - roots),
            affected_sqls=len(sqls),
            affected_jobs=sum(p.endswith(".kjb") for p in paths),
            affected_ktrs=sum(p.endswith(".ktr") for p in paths),
        )
        return usage + flows + tasks

    def inspect(self, check):
        checks = {"orphans", "cycles", "multiple-writers", "broken-references"}
        if check not in checks | {"all"}:
            raise ConfigError("未知巡检类型")
        rows = []
        if check in {"orphans", "all"}:
            targets = {e.target for e in self.by_type["REFERENCES"]}
            for n in self.files.values():
                if n.uid not in targets and Path(n.file).suffix.lower() in {".ktr", ".kjb"}:
                    rows.append({"code": "orphan-candidate", "file": n.file})
        if check in {"multiple-writers", "all"}:
            writers = defaultdict(set)
            for e in self.by_type["WRITES"]:
                writers[e.target].add(e.source_file)
            for target, paths in writers.items():
                if len(paths) > 1:
                    rows.append(
                        {
                            "code": "multiple-writers",
                            "table": self.nodes[target].name,
                            "uid": target,
                            "files": sorted(paths),
                        }
                    )
        if check in {"cycles", "all"}:
            calls = self.by_type["CALLS"] + self.by_type["EXECUTES"]
            for path, n in self.files.items():
                if path.lower().endswith(".kjb"):
                    for target, e, level in self.walk({n.uid}, calls, files=True):
                        if target == n.uid:
                            rows.append(self.evidence(e, code="cycle", entry=path, depth=level))
                            break
        rows.extend(
            i.model_dump()
            for i in self.g.issues
            if check == "all" or (check == "broken-references" and i.code == "broken-reference")
        )
        return rows

    def run(self, cmd, value=""):
        if cmd == "status":
            meta = self.nodes[uid("Project", self.project)].attrs
            return [{k: v for k, v in meta.items() if k not in {"config", "revision"}}]
        if cmd in {"errors", "unresolved"}:
            return [
                i.model_dump()
                for i in self.g.issues
                if cmd == "errors" or i.status in {"unresolved", "dynamic", "partial"}
            ]
        if cmd == "search":
            return [
                n.model_dump()
                for n in sorted(self.nodes.values(), key=lambda n: n.uid)
                if n.kind != "Project" and value.casefold() in n.name.casefold()
            ]
        if cmd in {"variable", "connection"}:
            roots = self.find(cmd.title(), value)
            return [
                self.evidence(e) for e in self.by_type["USES_" + cmd.upper()] if e.target in roots
            ]
        if cmd in {"flow", "callers", "dependencies", "references"}:
            return self.tasks(cmd, value)
        if cmd == "inspect":
            return self.inspect(value)
        return self.lineage(cmd, value)
