import json
from hashlib import sha256
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, Field


def uid(kind: str, *parts: str) -> str:
    return ":".join([kind.lower(), *(quote(x, safe="/.") for x in parts)])


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


type Status = Literal["resolved", "partial", "unresolved", "dynamic", "inferred", "stale", "failed"]
type Props = dict[str, str | int | bool | list[str]]


class Node(BaseModel):
    uid: str
    kind: Literal[
        "Project",
        "File",
        "Job",
        "Transformation",
        "JobEntry",
        "Step",
        "SQL",
        "Table",
        "Column",
        "Dataset",
        "Variable",
        "Connection",
        "Script",
    ]
    name: str
    file: str = ""
    line: int = 1
    status: Status = "resolved"
    attrs: Props = {}


class Edge(BaseModel):
    source: str
    relation: Literal[
        "CONTAINS",
        "DEFINES",
        "HAS_ENTRY",
        "CALLS",
        "EXECUTES",
        "NEXT",
        "HAS_STEP",
        "HOP",
        "HAS_SQL",
        "READS",
        "WRITES",
        "PRODUCES",
        "USES_CONNECTION",
        "USES_VARIABLE",
        "SETS_VARIABLE",
        "REFERENCES",
        "FLOWS_TO",
        "HAS_COLUMN",
        "READS_COLUMN",
        "WRITES_COLUMN",
        "DERIVED_FROM",
    ]
    target: str
    source_file: str
    line_number: int
    step_name: str = ""
    resolution_status: Status = "resolved"
    evidence_type: Literal["static_parse", "inferred"] = "static_parse"
    attrs: Props = {}

    @property
    def key(self) -> str:
        return digest(json.dumps(self.model_dump(), sort_keys=True).encode())


class Issue(BaseModel):
    file: str
    line: int
    code: str
    status: Status
    step: str = ""
    detail: str = ""


class Graph(BaseModel):
    nodes: dict[str, Node] = Field(default_factory=dict)
    edges: dict[str, Edge] = Field(default_factory=dict)
    issues: list[Issue] = Field(default_factory=list)

    def add(self, node: Node) -> str:
        self.nodes[node.uid] = node
        return node.uid

    def link(self, edge: Edge):
        self.edges[edge.key] = edge

    def files(self):
        return {n.file: n for n in self.nodes.values() if n.kind == "File"}
