import json
import logging
from pathlib import Path
from typing import Annotated

import typer

from .operations import empty_result, execute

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


def run_command(cmd, value, project, depth, limit, fmt, path):
    if fmt not in {"json", "markdown"}:
        result = empty_result(cmd, value, project)
        result["warnings"].append("--format 仅支持 json 或 markdown")
    else:
        result = execute(cmd, value, project=project, depth=depth, limit=limit, path=path)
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
        run_command(name, "", project, depth, limit, format, config)

    def query(
        value: str,
        project: ProjectOpt = None,
        depth: DepthOpt = None,
        limit: LimitOpt = None,
        format: FormatOpt = "json",
        config: ConfigOpt = None,
    ):
        run_command(name, value, project, depth, limit, format, config)

    app.command(name, help=description)(query if argument else basic)


for name, desc in {
    "projects": "列出配置中的项目、环境和方言",
    "doctor": "检查 Python、配置与 Neo4j 连接",
    "init": "初始化图约束和索引",
    "scan": "全量扫描项目",
    "update": "增量同步文件及关系",
    "status": "最近一次扫描摘要",
    "logs": "列出项目日志",
    "column-issues": "查看字段追溯缺口",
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
    "diagnose": "按日志文件名定位报错组件和源码",
    "columns": "查看表的已识别字段及 UID",
    "usage": "查看表或字段的直接读写",
    "upstream": "上游来源表或字段",
    "downstream": "下游目标表或字段",
    "impact": "查询表或字段变更影响",
    "variable": "变量引用",
    "connection": "连接引用",
    "inspect": "巡检 all / orphans / cycles / multiple-writers / broken-references",
}.items():
    register(name, desc, True)


def main():
    logging.getLogger("neo4j").setLevel(logging.ERROR)
    app()
