"""Project-scoped Neo4j storage. Only validated labels and types enter query text."""

import os
from collections import defaultdict
from itertools import batched
from pathlib import Path

from neo4j import GraphDatabase

from kettle_ops.config import HOME, ConfigError, Database
from kettle_ops.models import Edge, Graph, Issue, Node, uid


def connect(config: Database):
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
    schema = Path(__file__).with_name("init.cypher")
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
