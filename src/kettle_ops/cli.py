import json
import logging
import platform
from pathlib import Path
from typing import Annotated

import typer
import yaml
from neo4j.exceptions import DriverError, Neo4jError
from pydantic import ValidationError

from . import config
from .graph import repository
from .models import uid
from .scanner import build
from .services.query import Query

app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_show_locals=False)
ProjectOpt = Annotated[str | None, typer.Option("--project", "-p", help="项目名")]
DepthOpt = Annotated[int | None, typer.Option("--depth", min=1)]
LimitOpt = Annotated[int | None, typer.Option("--limit", min=1)]
FormatOpt = Annotated[str, typer.Option("--format", help="json | markdown")]
ConfigOpt = Annotated[Path | None, typer.Option("--config", envvar="KETTLE_CONFIG")]


def emit(result, fmt):
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if fmt == "markdown":
        lines = [f"## {result['command']}", ""]
        for key, val in result["summary"].items():
            lines.append(f"- {key}  **{val}**")
        for warning in result["warnings"]:
            lines.append(f"> {warning}")
        if result["truncated"]:
            lines.append("> 结果已截断")
        for row in result["results"]:
            lines.append("- " + " · ".join(f"{k} `{v}`" for k, v in row.items() if v != ""))
        text = "\n".join(lines)
    typer.echo(text)


def execute(cmd, value, project, depth, limit, fmt, path):
    result = {
        "success": False,
        "command": cmd,
        "query": value,
        "project": project,
        "summary": {},
        "results": [],
        "warnings": [],
        "truncated": False,
    }
    try:
        if fmt not in {"json", "markdown"}:
            raise config.ConfigError("--format 仅支持 json 或 markdown")
        settings = config.load(path)
        depth = depth or min(5, settings.analysis.max_depth)
        if depth > settings.analysis.max_depth:
            raise config.ConfigError(f"--depth 超出最大深度 {settings.analysis.max_depth}")
        limit = limit or settings.analysis.default_limit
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
    emit(result, fmt)
    if not result["success"]:
        raise typer.Exit(1)


def register(name, description, argument):
    def basic(
        project: ProjectOpt = None,
        depth: DepthOpt = None,
        limit: LimitOpt = None,
        format: FormatOpt = "json",
        config: ConfigOpt = None,
    ):
        execute(name, "", project, depth, limit, format, config)

    def query(
        value: str,
        project: ProjectOpt = None,
        depth: DepthOpt = None,
        limit: LimitOpt = None,
        format: FormatOpt = "json",
        config: ConfigOpt = None,
    ):
        execute(name, value, project, depth, limit, format, config)

    app.command(name, help=description)(query if argument else basic)


for name, desc in {
    "doctor": "检查 Python、配置与 Neo4j 连接",
    "init": "初始化图约束和索引",
    "scan": "全量扫描项目",
    "update": "增量同步文件及关系",
    "status": "最近一次扫描摘要",
    "errors": "所有解析异常和警告",
    "unresolved": "未解析、动态或部分解析项",
}.items():
    register(name, desc, False)

for name, desc in {
    "search": "按名称搜索对象",
    "flow": "查看任务分支和步骤连线",
    "callers": "递归查询调用方",
    "dependencies": "递归查询下级任务",
    "references": "查询文件引用方",
    "usage": "查看表的直接读写",
    "upstream": "上游来源表",
    "downstream": "下游目标表",
    "impact": "查询读写、下游表和引用任务",
    "variable": "变量引用",
    "connection": "连接引用",
    "inspect": "巡检 all / orphans / cycles / multiple-writers / broken-references",
}.items():
    register(name, desc, True)


def main():
    logging.getLogger("neo4j").setLevel(logging.ERROR)
    app()
