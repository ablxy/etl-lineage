import shutil

import pytest

from kettle_ops.config import HOME, Project


@pytest.fixture
def demo(tmp_path):
    root = tmp_path / "etl"
    shutil.copytree(HOME / "tests/fixtures/erp", root)
    return Project(
        name="erp",
        root=root,
        dialect="oracle",
        environment="demo",
        default_connection="ERP",
        databases={"ERP": "oracle01/ERP"},
        properties=["kettle.properties"],
    )


@pytest.fixture
def example_plugin(tmp_path, monkeypatch):
    """Expose the example's real entry point to pytest and spawned MCP servers."""
    import os
    import tomllib

    root = HOME / "examples/graph-adapter"
    group = "kettle_ops.graph_stores.v1"
    entries = tomllib.loads((root / "pyproject.toml").read_text())["project"]["entry-points"]
    info = tmp_path / "kettle_example_adapter-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: kettle-example-adapter\nVersion: 0.1.0\n")
    (info / "entry_points.txt").write_text(f"[{group}]\nexample = {entries[group]['example']}\n")
    monkeypatch.syspath_prepend(str(root / "src"))
    monkeypatch.syspath_prepend(str(tmp_path))
    return os.pathsep.join([str(tmp_path), str(root / "src")])
