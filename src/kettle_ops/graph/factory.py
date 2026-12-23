"""Select one trusted installed adapter. Never import a path supplied in YAML."""

from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import entry_points

from kettle_ops.config import ConfigError, GraphConfig

from .base import GraphError, GraphStore

GROUP = "kettle_ops.graph_stores.v1"


def _factory(name: str):
    if name == "neo4j":
        try:
            from .adapters.neo4j import Neo4jStore
        except ModuleNotFoundError as exc:
            if exc.name == "neo4j":
                raise GraphError("缺少 Neo4j 驱动，请安装 kettle-ops-skill[neo4j]") from exc
            raise
        return Neo4jStore
    matches = list(entry_points(group=GROUP, name=name))
    if not matches:
        raise GraphError(f"图适配器 {name} 未安装，请检查 graph.backend 和插件环境")
    if len(matches) != 1:
        raise GraphError(f"图适配器 {name} 重复注册，请检查已安装的插件")
    return matches[0].load()


@contextmanager
def open_store(config: GraphConfig) -> Iterator[GraphStore]:
    try:
        store = _factory(config.backend)(config.options.copy())
        if not isinstance(store, GraphStore):
            raise GraphError("图适配器工厂必须返回 GraphStore 实例")
        try:
            yield store
        finally:
            store.close()
    except (ConfigError, GraphError):
        raise
    except Exception as exc:
        # A driver error may contain connection strings, query text or project data.
        raise GraphError(f"图适配器 {config.backend} 操作失败 ({type(exc).__name__})") from exc
