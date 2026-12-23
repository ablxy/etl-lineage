"""Standalone adapter example for local POSIX contract tests only."""

import fcntl
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from kettle_ops.graph import GraphError, GraphStore
from kettle_ops.models import Graph, uid


class SnapshotStore(GraphStore):
    def __init__(self, options: dict):
        if set(options) != {"directory"} or not Path(options["directory"]).is_absolute():
            raise GraphError("示例插件需要绝对路径 directory")
        self.root = Path(options["directory"])

    def initialize(self) -> None:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def health_check(self) -> str:
        if not self.root.is_dir() or not os.access(self.root, os.R_OK | os.X_OK):
            raise GraphError("示例目录不可读，请检查配置和 init 状态")
        return "example/1"

    def load(self, project: str) -> Graph:
        self.health_check()
        path = self.root / f"{project}.json"
        return Graph.model_validate_json(path.read_bytes()) if path.exists() else Graph()

    def save(self, project: str, old: Graph, new: Graph) -> None:
        # Lock a stable file, not the snapshot inode replaced by os.replace.
        with (self.root / f"{project}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = self.load(project)
            pid = uid("Project", project)

            def revision(graph):
                return graph.nodes[pid].attrs["revision"] if pid in graph.nodes else None

            if pid not in new.nodes or not revision(new):
                raise GraphError("缺少项目版本")
            if revision(current) == revision(new):
                return
            if revision(current) != revision(old):
                raise GraphError("扫描期间图谱已更新，请重试")
            if any(
                e.source not in new.nodes or e.target not in new.nodes for e in new.edges.values()
            ):
                raise GraphError("关系端点缺失，已回滚")
            with NamedTemporaryFile(dir=self.root, delete=False) as tmp:
                try:
                    tmp.write(new.model_dump_json().encode())
                    tmp.flush()
                    os.replace(tmp.name, self.root / f"{project}.json")
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
