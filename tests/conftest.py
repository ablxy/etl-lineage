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
