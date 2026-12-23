import pytest
import yaml

from kettle_ops.config import ConfigError, load
from kettle_ops.graph import GraphStore
from kettle_ops.operations import execute


def test_legacy_and_explicit_graph_config(tmp_path, monkeypatch):
    path = tmp_path / "test.yaml"
    monkeypatch.setenv("KETTLE_NEO4J_URI", "bolt://container:7687")
    db = {"database": "abc", "username": "bob"}
    path.write_text(yaml.safe_dump({"neo4j": db, "projects": []}))
    legacy = load(path)
    assert legacy.neo4j.uri == "bolt://container:7687"
    assert legacy.neo4j.username == "bob"
    cfg = {"graph": {"backend": "neo4j", "options": db}, "projects": []}
    path.write_text(yaml.safe_dump(cfg))
    assert load(path).graph == legacy.graph
    path.write_text(yaml.safe_dump({**cfg, "neo4j": db}))
    with pytest.raises(ConfigError):
        load(path)


def test_plugin_failure_does_not_fall_back_to_neo4j(tmp_path, monkeypatch):
    path = tmp_path / "test.yaml"
    path.write_text("graph: {backend: missing_plugin}\nprojects: []")
    assert execute("projects", path=path)["success"]
    assert "未安装" in execute("init", path=path)["warnings"][0]
    monkeypatch.setattr("kettle_ops.graph.factory.entry_points", lambda **kw: [None, None])
    assert "重复注册" in execute("doctor", path=path)["warnings"][0]
    path.write_text("graph: {backend: os.system}\nprojects: []")
    assert not execute("init", path=path)["success"]


def test_safe_error_and_plugin_cleanup(tmp_path, monkeypatch):
    closed = []

    class BrokenStore(GraphStore):
        def __init__(self, options):
            self.options = options

        def health_check(self):
            raise RuntimeError(self.options["token"])

        def close(self):
            closed.append(True)

        def initialize(self):
            raise AssertionError

        def load(self, project):
            raise AssertionError

        def save(self, project, old, new):
            raise AssertionError

    monkeypatch.setattr("kettle_ops.graph.factory._factory", lambda name: BrokenStore)
    path = tmp_path / "test.yaml"
    path.write_text("graph: {backend: broken, options: {token: secret_token}}\nprojects: []")
    data = execute("doctor", path=path)
    assert not data["success"] and "secret_token" not in str(data)
    assert "RuntimeError" in data["warnings"][0]
    assert closed == [True]
