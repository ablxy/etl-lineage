"""Shared CLI and MCP operations. Return data without writing to stdout."""

import platform
from pathlib import Path

import yaml
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import ValidationError

from . import config
from .graph import repository
from .models import uid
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
        db = settings.neo4j
        with repository.connect(db) as driver, driver.session(database=db.database) as session:
            if cmd == "doctor":
                info = driver.get_server_info()
                result["results"] = [
                    {
                        "python": platform.python_version(),
                        "server": info.agent,
                        "projects": [p.name for p in settings.projects],
                    }
                ]
                if any(not p.root.is_dir() for p in settings.projects):
                    raise config.ConfigError("存在不可访问的项目目录")
            elif cmd == "init":
                repository.initialize(session)
                result["results"] = [{"schema": "ready"}]
            else:
                p = settings.select(project)
                result["project"] = p.name
                graph = session.execute_read(repository.load, p.name, cmd)
                if cmd in {"scan", "update"}:
                    new = build(p, graph, full=cmd == "scan")
                    session.execute_write(repository.save, p.name, graph, new)
                    graph = new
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
    except config.ConfigError as exc:
        result["warnings"].append(str(exc))
    except (DriverError, Neo4jError) as exc:
        result["warnings"].append(f"Neo4j {type(exc).__name__}，请检查服务、认证和 init 状态")
    except (OSError, yaml.YAMLError, ValidationError, ValueError, LookupError, TypeError) as exc:
        result["warnings"].append(f"{type(exc).__name__}，请检查配置、方言、项目文件和编码")
    return result
