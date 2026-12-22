"""Read selected, local Kettle log events without persisting or echoing the raw text."""

import os
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from kettle_ops.config import ConfigError, Project
from kettle_ops.models import Graph

HEADER = re.compile(
    r"^(\d{4}[-/]\d\d[-/]\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?)\s+-\s+(.+?)\s+-\s+(.*)"
)
ERROR = re.compile(r"^(?:ERROR\b|FATAL\b|错误|严重)|\bE=[1-9]\d*\b", re.IGNORECASE)
RULES = [
    (
        r"duplicate key|duplicate entry|ORA-00001|unique constraint|23505",
        "duplicate-key",
        "核对唯一键、源数据重复和批次重跑记录",
    ),
    (
        r"ORA-00942|42P01|table or view does not exist|relation .* does not exist|unknown table",
        "missing-table",
        "核对连接、schema、表名与访问权限",
    ),
    (
        r"ORA-00904|42703|unknown column|column .* does not exist|invalid identifier",
        "missing-column",
        "核对字段映射、字段更名和目标表结构",
    ),
    (
        r"ORA-01017|authentication failed|access denied|permission denied",
        "access",
        "核对认证配置、账号状态和访问权限",
    ),
    (
        r"connection refused|timed out|timeout|ORA-125\d+",
        "connection",
        "核对网络、数据库服务和连接超时设置",
    ),
    (r"ORA-01400|not.null constraint|cannot be null", "null-value", "核对非空约束、空值及默认值"),
]


def directory(project: Project):
    if project.log_dir is None:
        raise ConfigError("项目未配置 log_dir")
    root = project.root / project.log_dir
    if not root.is_dir():
        raise ConfigError("日志目录不可访问")
    return root.resolve()


def list_logs(project):
    rows = []
    for path in directory(project).glob("*.log"):
        if path.is_symlink() or not path.is_file():
            continue
        info = path.stat()
        rows.append(
            {
                "log": path.name,
                "bytes": info.st_size,
                "modified": datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
            }
        )
    return sorted(rows, key=lambda r: (r["modified"], r["log"]), reverse=True)


def events(path: Path, encoding):
    # Multi-line database exceptions usually follow a generic step error.
    pending = None

    def open_log(filename, flags):
        return os.open(filename, flags | getattr(os, "O_NOFOLLOW", 0))

    with open(path, encoding=encoding, errors="replace", opener=open_log) as stream:
        for number, line in enumerate(stream, 1):
            header = HEADER.match(line)
            if header:
                if pending:
                    yield pending
                pending = None
                time, component, message = header.groups()
                if ERROR.search(message):
                    pending = {
                        "time": time,
                        "component": component,
                        "log_line": number,
                        "category": "error",
                        "hint": "结合该步骤的首条报错核查运行参数与输入数据",
                    }
            if pending and pending["category"] == "error":
                for pattern, category, hint in RULES:
                    if re.search(pattern, message if header else line, re.IGNORECASE):
                        pending.update(category=category, hint=hint, cause_line=number)
                        break
        if pending:
            yield pending


def diagnose(project: Project, graph: Graph, name: str, limit: int):
    if not name.endswith(".log") or name != Path(name).name or "\\" in name:
        raise ConfigError("请使用 logs 列出的日志文件名")
    path = directory(project) / name
    if path.is_symlink() or not path.is_file():
        raise ConfigError("日志不存在或不可读取")
    index = defaultdict(list)
    for n in graph.nodes.values():
        if n.kind in {"Job", "JobEntry", "Transformation", "Step"}:
            index[n.name].append(n)
    rows = []
    total = matched = 0
    for event in events(path, project.encoding):
        total += 1
        component = event.pop("component")
        matches = index.get(component) or index.get(re.sub(r"\.\d+$", "", component), [])
        if len(matches) == 1:
            matched += 1
        if len(rows) >= limit:
            continue
        event.update(log=name, evidence="runtime_log", candidates=len(matches))
        if len(matches) == 1:
            n = matches[0]
            event.update(file=n.file, line=n.line, step=n.name, source_status=n.status)
        rows.append(event)
    warnings = []
    if not total:
        warnings.append("未识别到错误事件，请核对时间范围、格式和日志完整性")
    if matched < total:
        warnings.append("部分日志组件无法唯一匹配源码，请核对任务版本")
    return {
        "results": rows,
        "summary": {"total": total, "matched": matched},
        "warnings": warnings,
        "truncated": total > limit,
    }
