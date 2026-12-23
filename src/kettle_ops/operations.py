"""Shared CLI and MCP operations. Return data without writing to stdout."""

import platform
from pathlib import Path

import yaml
from pydantic import ValidationError

from . import config
from .graph import GraphError, GraphQuery, open_store
from .models import Graph, uid
from .scanner import build
from .services.logs import diagnose, list_logs
from .services.query import Query


def empty_result(cmd: str, value: str, project: str | None):
    return {
        "success": False,
        "command": cmd,
        "query": value,
        "project": project,
        "summary": {},
        "results": [],
        "warnings": [],
        "truncated": False,
    }


def check_snapshot(graph: Graph, project: str) -> None:
    if not isinstance(graph, Graph):
        raise GraphError("图适配器返回值必须为 Graph")
    if graph.nodes or graph.edges or graph.issues:
        node = graph.nodes.get(uid("Project", project))
        if (
            not node
            or node.kind != "Project"
            or node.name != project
            or not node.attrs.get("revision")
        ):
            raise GraphError("图适配器返回的项目或快照版本不正确")


def execute(
    cmd: str,
    value: str = "",
    *,
    project: str | None = None,
    depth: int | None = None,
    limit: int | None = None,
    path: Path | None = None,
):
    result = empty_result(cmd, value, project)
    try:
        settings = config.load(path)
        depth = depth or min(5, settings.analysis.max_depth)
        if depth > settings.analysis.max_depth:
            raise config.ConfigError(f"--depth 超出最大深度 {settings.analysis.max_depth}")
        limit = limit or settings.analysis.default_limit
        if cmd in {"projects", "logs"}:
            if cmd == "projects":
                rows = [
                    {"name": p.name, "environment": p.environment, "dialect": p.dialect}
                    for p in settings.projects
                ]
            else:
                p = settings.select(project)
                result["project"] = p.name
                rows = list_logs(p)
            result.update(
                success=True,
                results=rows[:limit],
                summary={"total": len(rows)},
                truncated=len(rows) > limit,
            )
            return result
        if cmd in {"doctor", "init"}:
            with open_store(settings.graph) as store:
                if cmd == "doctor":
                    result["results"] = [
                        {
                            "python": platform.python_version(),
                            "backend": settings.graph.backend,
                            "server": store.health_check(),
                            "projects": [p.name for p in settings.projects],
                        }
                    ]
                    if any(not p.root.is_dir() for p in settings.projects):
                        raise config.ConfigError("存在不可访问的项目目录")
                else:
                    store.initialize()
                    result["results"] = [{"schema": "ready", "backend": settings.graph.backend}]
        else:
            p = settings.select(project)
            result["project"] = p.name
            with open_store(settings.graph) as store:
                if cmd in {"scan", "update"}:
                    old = store.load(p.name)
                    check_snapshot(old, p.name)
                    graph = build(p, old, full=cmd == "scan")
                    store.save(p.name, old, graph)
                else:
                    graph = store.query(p.name, GraphQuery(cmd, value, depth))
                    check_snapshot(graph, p.name)
            if not graph.nodes:
                raise config.ConfigError("项目尚未扫描，请先执行 scan")
            meta = graph.nodes[uid("Project", p.name)].attrs
            if meta["root"] != str(p.root) or meta["environment"] != p.environment:
                raise config.ConfigError("图谱的根目录或环境与配置不一致，请核对项目并更新")
            if cmd == "diagnose":
                result.update(success=True, **diagnose(p, graph, value, limit))
                return result
            service = Query(graph, p.name, depth)
            rows = service.run("status" if cmd in {"scan", "update"} else cmd, value)
            result.update(
                summary={"total": len(rows), **service.summary},
                results=rows[:limit],
                warnings=service.warnings,
                truncated=service.truncated or len(rows) > limit,
            )
        result["success"] = True
    except (config.ConfigError, GraphError) as exc:
        result["warnings"].append(str(exc))
    except (OSError, yaml.YAMLError, ValidationError, ValueError, LookupError, TypeError) as exc:
        result["warnings"].append(f"{type(exc).__name__}，请检查配置、方言、项目文件和编码")
    return result
