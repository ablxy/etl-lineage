"""Stable public API for third-party graph stores."""

from .base import GraphError, GraphQuery, GraphStore
from .factory import open_store

__all__ = ["GraphError", "GraphQuery", "GraphStore", "open_store"]
