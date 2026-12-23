import re
from urllib.parse import unquote, urlsplit

from kettle_ops.config import Project
from kettle_ops.models import Edge, Graph, Issue, Node, uid

VAR = re.compile(r"\$\{([\w.-]+)\}|%%([\w.-]+)%%")
SECRET = re.compile(r"pass(word|wd)?|pwd|secret|token|credential|api[_.-]?key", re.IGNORECASE)
DYNAMIC = re.compile(r"\$|%%|\?|#\{|@\{")
type Variables = dict[str, tuple[str, str]]


def properties(text: str):
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("#", "!")):
            continue
        match = re.match(r"\s*([^\s=:]+)(?:\s*[=:]\s*|\s+)(.*)", line)
        if match:
            yield number, match[1], match[2].strip()


class Context:
    def __init__(self, project: Project, path: str, variables: Variables, files: set[str]):
        self.p, self.path, self.files = project, path, files
        self.graph = Graph()
        self.file_id = uid("File", project.name, path)
        self.values = variables.copy()
        self.local = set()
        self.connections = {}
        self.databases = dict(project.databases)
        self.step = ""
        self.sql_line = 1
        self.streams = {}
        self.schemas = {
            key.upper(): [col.upper() for col in cols]
            for key, cols in project.table_columns.items()
        }
        directory = str((project.root / path).parent)
        for key in (
            "Internal.Job.Filename.Directory",
            "Internal.Transformation.Filename.Directory",
            "Internal.Entry.Current.Directory",
        ):
            self.values[key] = (directory, "internal")

    def node(self, kind, name, line, *keys, **attrs):
        key = uid(kind, self.p.name, self.path, *keys)
        return self.graph.add(
            Node(uid=key, kind=kind, name=name, file=self.path, line=line, attrs=attrs)
        )

    def link(self, source, relation, target, line, status="resolved", **attrs):
        self.graph.link(
            Edge(
                source=source,
                relation=relation,
                target=target,
                source_file=self.path,
                line_number=line,
                step_name=self.step,
                resolution_status=status,
                evidence_type="inferred" if status == "inferred" else "static_parse",
                attrs=attrs,
            )
        )

    def issue(self, code, line, detail="", status="unresolved"):
        self.graph.issues.append(
            Issue(
                file=self.path, line=line, step=self.step, code=code, status=status, detail=detail
            )
        )

    def column_warning(self, owner, reason):
        warnings = self.graph.nodes[owner].attrs.setdefault("column_warnings", [])
        if reason not in warnings:
            warnings.append(reason)

    def schema(self, table):
        node = self.graph.nodes[table]
        qualified = f"{node.attrs['database']}:{node.name}".upper()
        return self.schemas.get(qualified, self.schemas.get(node.name, []))

    def column(self, table, name, line):
        parent = self.graph.nodes[table]
        name = name.upper()
        key = uid("Column", table, name)
        if key in self.graph.nodes:
            return key
        self.graph.add(
            Node(
                uid=key,
                kind="Column",
                name=f"{parent.name}.{name}",
                attrs={"table_uid": table, "column": name, **parent.attrs},
            )
        )
        self.link(table, "HAS_COLUMN", key, line)
        return key

    def variable(self, key):
        if key in self.local:
            return self.node("Variable", key, 1, key, scope=self.path)
        return self.graph.add(
            Node(uid=uid("Variable", self.p.name, key), kind="Variable", name=key)
        )

    def resolve(self, text, owner, line, stack=()):
        def replace(m):
            key = m[1] or m[2]
            value, origin = self.values.get(key, ("", ""))
            if key in stack or len(stack) >= 12 or SECRET.search(key) or not value:
                self.issue("unresolved-variable", line, key)
                result = m[0]
            else:
                result = self.resolve(value, owner, line, (*stack, key))
            self.link(
                owner,
                "USES_VARIABLE",
                self.variable(key),
                line,
                "unresolved" if VAR.search(result) else "resolved",
                expression=m[0],
                origin=origin,
            )
            return result

        return VAR.sub(replace, text)

    def reference(self, owner, raw, line, relation=None, **attrs):
        value = self.resolve(raw, owner, line).replace("\\", "/")
        if value.startswith("file:///"):
            value = unquote(urlsplit(value).path)
        if not value or DYNAMIC.search(value) or "://" in value or "@" in value or "=" in value:
            self.issue("dynamic-reference", line, status="dynamic")
            return
        base = (self.p.root / self.path).parent
        candidates = [(base / value).resolve(), (self.p.root / value).resolve()]
        for candidate in candidates:
            if candidate.is_relative_to(self.p.root):
                target = candidate.relative_to(self.p.root).as_posix()
                if target in self.files:
                    self.link(
                        owner,
                        "REFERENCES",
                        uid("File", self.p.name, target),
                        line,
                        expression=raw,
                        **attrs,
                    )
                    if relation:
                        kind = "Job" if relation == "CALLS" else "Transformation"
                        self.link(
                            owner,
                            relation,
                            uid(kind, self.p.name, target),
                            line,
                            expression=raw,
                            **attrs,
                        )
                    return
        self.issue("broken-reference", line, raw)

    def table(self, owner, relation, name, line, connection, expression="", status="resolved"):
        if not name or DYNAMIC.search(name) or DYNAMIC.search(connection):
            self.issue("dynamic-table", line, status="dynamic")
            return None
        database = self.databases.get(connection, connection)
        name = name.upper()
        key = uid("Table", self.p.name, self.p.environment, database, name)
        self.graph.add(
            Node(
                uid=key,
                kind="Table",
                name=name,
                attrs={"database": database, "environment": self.p.environment},
            )
        )
        self.link(
            owner, relation, key, line, status, expression=expression or name, connection=connection
        )
        return key

    def shell(self, owner, text, line):
        for i, command in enumerate(text.splitlines(), line):
            # A comment starts at a word boundary outside quoted/escaped text.
            for part in re.finditer(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?<!\S)#""", command):
                if part[0] == "#":
                    command = command[: part.start()]
                    break
            for match in re.finditer(
                r"""(?:^|[\s='":<])([^\s='"<>:;|&]+\.(?:ktr|kjb|sql|sh))(?=$|[\s'";|&])""",
                command,
                re.IGNORECASE,
            ):
                prefix = command[: match.start(1)].rstrip("'\"= :").rstrip()
                if prefix and SECRET.search(prefix.split()[-1]):
                    continue
                if match[1].rsplit("/", 1)[-1].lower() in {"pan.sh", "kitchen.sh"}:
                    continue
                self.reference(owner, match[1], i)
            for m in VAR.finditer(command):
                self.resolve(m[0], owner, i)
