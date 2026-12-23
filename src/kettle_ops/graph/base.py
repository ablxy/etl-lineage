"""Public graph adapter contract (kettle_ops.graph_stores.v1)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from kettle_ops.models import Graph


class GraphError(Exception):
    """A safe, user-facing backend error. Do not include credentials or queries."""


@dataclass(frozen=True)
class GraphQuery:
    command: str
    value: str
    depth: int


class GraphStore(ABC):
    """One instance per operation. A plugin factory receives graph.options."""

    @abstractmethod
    def health_check(self) -> str:
        """Return a public server identifier without modifying the store."""

    @abstractmethod
    def initialize(self) -> None:
        """Idempotently prepare schema and indexes."""

    @abstractmethod
    def load(self, project: str) -> Graph:
        """Read a consistent, complete project snapshot or an empty Graph."""

    @abstractmethod
    def save(self, project: str, old: Graph, new: Graph) -> None:
        """Atomically publish new, checking old's revision under a write lock."""

    def query(self, project: str, request: GraphQuery) -> Graph:
        """Return the subgraph needed by Query, including the Project node.

        Override to push traversal into the database. A full snapshot always works.
        """
        return self.load(project)

    def close(self) -> None:
        """Release resources, including after a failed operation."""
