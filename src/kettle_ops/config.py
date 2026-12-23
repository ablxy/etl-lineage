import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field
from sqlglot import Dialect

HOME = Path(__file__).resolve().parents[2]


class ConfigError(Exception):
    pass


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[\w.-]+$")
    root: Path
    environment: str = "dev"
    dialect: str = ""
    default_connection: str = "default"
    databases: dict[str, str] = {}
    stream_load_jobs: list[str] = []
    repository_root: str = ""
    sql_datasets: bool = False
    table_columns: dict[str, list[str]] = {}
    include: list[str] = ["**/*.kjb", "**/*.ktr", "**/*.sql", "**/*.properties", "**/*.sh"]
    exclude: list[str] = ["**/.git/**", "**/backup/**", "**/logs/**"]
    properties: list[Path] = []
    log_dir: Path | None = None
    encoding: str = "utf-8-sig"


class GraphConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backend: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    options: dict[str, object] = {}


class Database(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uri: str = Field(default_factory=lambda: f"bolt://127.0.0.1:{os.getenv('NEO4J_PORT', '7687')}")
    username: str = "neo4j"
    password_env: str = "NEO4J_PASSWORD"
    database: str = "neo4j"


class Analysis(BaseModel):
    max_depth: int = Field(default=10, ge=1)
    default_limit: int = Field(default=50, ge=1)


class Settings(BaseModel):
    graph: GraphConfig = GraphConfig(backend="neo4j")

    projects: list[Project]
    analysis: Analysis = Analysis()

    @property
    def neo4j(self) -> Database:
        """Compatibility accessor for existing Neo4j integrations."""
        if self.graph.backend != "neo4j":
            raise ConfigError("当前项目没有使用 Neo4j")
        return Database.model_validate(self.graph.options)

    def select(self, name: str | None) -> Project:
        if name is None and len(self.projects) == 1:
            return self.projects[0]
        for project in self.projects:
            if project.name == name:
                return project
        raise ConfigError("请用 --project 指定已配置的项目")


def load(path: Path | None = None) -> Settings:
    load_dotenv(HOME / ".env", interpolate=False)
    path = path or Path(os.getenv("KETTLE_CONFIG", HOME / "config/application.yaml"))
    data = yaml.safe_load(path.read_text()) or {}
    if "projects" not in data:
        path = path.with_name("projects.yaml")
        data.update(yaml.safe_load(path.read_text()))
    if "graph" in data and "neo4j" in data:
        raise ConfigError("graph 与旧版 neo4j 配置不能同时指定")
    if "graph" not in data:
        data["graph"] = {"backend": "neo4j", "options": data.pop("neo4j", {})}
    settings = Settings.model_validate(data)
    if settings.graph.backend == "neo4j":
        db = settings.neo4j
        if uri := os.getenv("KETTLE_NEO4J_URI"):
            db.uri = uri
        settings.graph.options = db.model_dump()
    if len({p.name for p in settings.projects}) != len(settings.projects):
        raise ConfigError("项目名必须唯一")
    for p in settings.projects:
        p.root = (path.resolve().parent / p.root.expanduser()).resolve()
        Dialect.get_or_raise(p.dialect)
    return settings
