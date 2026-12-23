"""Project-scoped Neo4j storage. Only validated labels and types enter query text."""

import logging
import os
from collections import defaultdict
from itertools import batched
from pathlib import Path

from neo4j import GraphDatabase

from kettle_ops.config import HOME, ConfigError, Database
from kettle_ops.graph.base import GraphQuery, GraphStore
from kettle_ops.models import Edge, Graph, Issue, Node, uid


class Neo4jStore(GraphStore):
    def __init__(self, options: dict):
        config = Database.model_validate(options)
        self.driver = connect(config)
        self.database = config.database

    def health_check(self) -> str:
        return self.driver.get_server_info().agent

    def initialize(self) -> None:
        with self.driver.session(database=self.database) as session:
            initialize(session)

    def load(self, project: str) -> Graph:
        with self.driver.session(database=self.database) as session:
            return session.execute_read(load, project)

    def save(self, project: str, old: Graph, new: Graph) -> None:
        with self.driver.session(database=self.database) as session:
            session.execute_write(save, project, old, new)

    def query(self, project: str, request: GraphQuery) -> Graph:
        with self.driver.session(database=self.database) as session:
            if request.command in {"upstream", "downstream"}:
                return session.execute_read(lineage, project, request)
            return session.execute_read(load, project, request.command)

    def close(self) -> None:
        self.driver.close()


def connect(config: Database):
    logging.getLogger("neo4j").setLevel(logging.ERROR)
    password = os.getenv(config.password_env)
    if not password:
        raise ConfigError("缺少 Neo4j 密码环境变量，请检查 .env")
    return GraphDatabase.driver(
        config.uri,
        auth=(config.username, password),
        connection_timeout=5,
        max_transaction_retry_time=5,
    )


def initialize(session):
    schema = Path(__file__).parent.parent / "init.cypher"
    if not schema.exists():
        schema = HOME / "cypher/init.cypher"
    for statement in schema.read_text().split(";"):
        if statement.strip():
            session.run(statement).consume()


def unpack(model, props):
    props.pop("project")
    attrs = {k: props.pop(k) for k in list(props) if k not in model.model_fields}
    return model(**props, attrs=attrs)


def revision(tx, project):
    row = tx.run(
        "MATCH (p:KettleEntity {uid:$id}) RETURN p.revision AS revision", id=uid("Project", project)
    ).single()
    return row["revision"] if row else None


def load(tx, project, command="scan"):
    graph = Graph()
    initial = revision(tx, project)
    if initial is None:
        return graph
    label = ":Project" if command == "status" else ""
    for row in tx.run(
        f"MATCH (n:KettleEntity{label} {{project:$p}}) RETURN properties(n) AS props", p=project
    ):
        props = row["props"]
        if props["kind"] == "File":
            graph.issues.extend(Issue.model_validate_json(i) for i in props.pop("issues", []))
        graph.add(unpack(Node, props))
    if command not in {
        "diagnose",
        "status",
        "search",
        "errors",
        "unresolved",
        "columns",
        "column-issues",
    }:
        for row in tx.run(
            """MATCH (:KettleEntity {project:$p})-[r {project:$p}]->(:KettleEntity {project:$p})
               RETURN properties(r) AS props""",
            p=project,
        ):
            props = row["props"]
            key = props.pop("key")
            graph.edges[key] = unpack(Edge, props)
    if revision(tx, project) != initial:
        raise ConfigError("读取期间图谱已更新，请重试")
    return graph


def records(graph, project):
    issues = defaultdict(list)
    for issue in graph.issues:
        issues[issue.file].append(issue.model_dump_json())
    return {
        k: {
            "project": project,
            **n.model_dump(exclude={"attrs"}),
            **n.attrs,
            **({"issues": issues[n.file]} if n.kind == "File" else {}),
        }
        for k, n in graph.nodes.items()
    }


def save(tx, project, old, new):
    pid = uid("Project", project)
    # Acquire the project write lock before comparing revisions.
    row = tx.run(
        """MERGE (p:KettleEntity {uid:$id})
                    SET p.locked = true
                    RETURN p.revision AS revision""",
        id=pid,
    ).single()
    if row["revision"] and row["revision"] == new.nodes[pid].attrs["revision"]:
        tx.run("MATCH (p:KettleEntity {uid:$id}) REMOVE p.locked", id=pid).consume()
        return
    expected = old.nodes[pid].attrs["revision"] if pid in old.nodes else None
    if row["revision"] != expected:
        raise ConfigError("扫描期间图谱已更新，请重试")
    removed = old.edges.keys() - new.edges.keys()
    if removed:
        tx.run(
            """MATCH (:KettleEntity {project:$p})-[r {project:$p}]->()
                  WHERE r.key IN $keys DELETE r""",
            p=project,
            keys=list(removed),
        ).consume()
    deleted = old.nodes.keys() - new.nodes.keys()
    if deleted:
        tx.run(
            """UNWIND $ids AS id MATCH (n:KettleEntity {uid:id,project:$p}) DELETE n""",
            ids=list(deleted),
            p=project,
        ).consume()
    before = records(old, project)
    nodes = defaultdict(list)
    for key, props in records(new, project).items():
        if before.get(key) != props:
            nodes[new.nodes[key].kind].append(props)
    for label, group in nodes.items():
        for batch in batched(group, 500):
            tx.run(
                f"""UNWIND $batch AS props
                       MERGE (n:KettleEntity {{uid:props.uid}})
                       SET n = props, n:{label}""",
                batch=list(batch),
            ).consume()
    edges = defaultdict(list)
    for key in new.edges.keys() - old.edges.keys():
        e = new.edges[key]
        edges[e.relation].append(
            {"project": project, "key": key, **e.model_dump(exclude={"attrs"}), **e.attrs}
        )
    for rel, group in edges.items():
        for batch in batched(group, 500):
            written = tx.run(
                f"""UNWIND $batch AS props
                        MATCH (a:KettleEntity {{uid:props.source,project:$p}})
                        MATCH (b:KettleEntity {{uid:props.target,project:$p}})
                        CREATE (a)-[r:{rel}]->(b) SET r=props RETURN count(r) AS count""",
                batch=list(batch),
                p=project,
            ).single()["count"]
            if written != len(batch):
                raise ConfigError("关系端点缺失，已回滚")


def lineage(tx, project: str, request: GraphQuery) -> Graph:
    """Expand one frontier per hop, keeping parallel evidence and cycle edges."""
    graph = Graph()
    initial = revision(tx, project)
    if initial is None:
        return graph

    # Include the table prefix to distinguish unknown columns from unknown tables.
    # Python casefold also handles names for which Cypher toLower is insufficient.
    value = request.value
    for row in tx.run(
        """MATCH (n:KettleEntity {project:$p})
           WHERE n.kind = 'Project' OR (n.kind IN ['Table','Dataset','Column']
             AND (n.uid = $value OR toLower(n.name) IN $names OR n.name =~ '.*[^ -~].*'))
           RETURN properties(n) AS props""",
        p=project,
        value=value,
        names=[value.casefold(), value.rpartition(".")[0].casefold()],
    ):
        graph.add(unpack(Node, row["props"]))

    roots = [
        n
        for n in graph.nodes.values()
        if n.kind != "Project" and (n.uid == value or n.name.casefold() == value.casefold())
    ]
    column = not any(n.kind in {"Table", "Dataset"} for n in roots)
    frontier = {n.uid for n in roots if (n.kind == "Column") == column}
    seen = set()
    via = set()
    files = set()
    relation = "DERIVED_FROM" if column else "FLOWS_TO"
    incoming = (request.command == "upstream") != column
    arrow = f"<-[r:{relation}]-" if incoming else f"-[r:{relation}]->"
    # One extra hop is required for the shared depth/truncated calculation.
    for _ in range(request.depth + 1):
        if not frontier:
            break
        seen.update(frontier)
        targets = set()
        for row in tx.run(
            f"""UNWIND $ids AS id
                MATCH (a:KettleEntity {{uid:id}}){arrow}(b:KettleEntity)
                WHERE a.project=$p AND r.project=$p AND b.project=$p
                RETURN properties(r) AS edge, properties(b) AS node""",
            ids=sorted(frontier),
            p=project,
        ):
            props = row["edge"]
            key = props.pop("key")
            edge = unpack(Edge, props)
            graph.edges[key] = edge
            targets.add(graph.add(unpack(Node, row["node"])))
            via.update(edge.attrs.get("via", []))
            files.add(edge.source_file)
        frontier = targets - seen

    if files:
        for row in tx.run(
            """MATCH (n:KettleEntity {project:$p})
               WHERE n.uid IN $via OR (n.kind = 'Transformation' AND n.file IN $files)
               RETURN properties(n) AS props""",
            p=project,
            via=list(via),
            files=list(files),
        ):
            graph.add(unpack(Node, row["props"]))
    if revision(tx, project) != initial:
        raise ConfigError("读取期间图谱已更新，请重试")
    return graph
