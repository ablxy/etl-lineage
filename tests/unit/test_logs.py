from pathlib import Path

import pytest

from kettle_ops.config import HOME, ConfigError, Project, load
from kettle_ops.models import Graph
from kettle_ops.scanner import build
from kettle_ops.services.logs import diagnose, list_logs


def test_sample_log():
    p = load(HOME / "samples/projects.yaml").select("sample_retail")
    name = list_logs(p)[0]["log"]
    g = build(p)
    assert name not in g.model_dump_json()
    data = diagnose(p, g, name, 1)
    row = data["results"][0]
    assert data["truncated"] and data["summary"]["total"] == 3
    assert row["log_line"] == 3 and row["cause_line"] == 4
    assert row["category"] == "duplicate-key" and row["step"] == "写订单"
    assert row["file"] == "trans/load.ktr"
    assert "<step>" in (p.root / row["file"]).read_text().splitlines()[row["line"] - 1]


def test_scope_and_disabled_directory(tmp_path):
    p = Project(name="logs", root=tmp_path)
    with pytest.raises(ConfigError):
        list_logs(p)
    p.log_dir = Path("logs")
    root = tmp_path / p.log_dir
    root.mkdir()
    (tmp_path / "secret.log").write_text("secret")
    (root / "link.log").symlink_to(tmp_path / "secret.log")
    (root / "notes.txt").touch()
    (root / "ok.log").write_text("2026/02/01 00:00:00 - step.0 - Done (E=0)")
    assert [row["log"] for row in list_logs(p)] == ["ok.log"]
    for name in ("../secret.log", "/secret.log", "link.log", "notes.txt", "missing.log"):
        with pytest.raises(ConfigError):
            diagnose(p, Graph(), name, 10)
    data = diagnose(p, Graph(), "ok.log", 10)
    assert not data["results"] and data["warnings"]


def test_duplicate_step_and_redaction(tmp_path):
    p = Project(name="logs", root=tmp_path, log_dir=Path("."))
    for name in ("east.ktr", "west.ktr"):
        (tmp_path / name).write_text(
            "<transformation><step><name>load</name><type>Dummy</type></step></transformation>"
        )
    (tmp_path / "err.log").write_text(
        "2026-01-01 10:10:01 - load.2 - ERROR: ORA-00904 password=secret\n"
        "2026-01-01 10:10:02 - unknown-secret - FATAL access denied\n"
    )
    data = diagnose(p, build(p), "err.log", 10)
    assert "secret" not in str(data)
    assert data["summary"] == {"total": 2, "matched": 0} and data["warnings"]
    first, second = data["results"]
    assert first["candidates"] == 2 and "file" not in first
    assert first["category"] == "missing-column" and second["category"] == "access"
