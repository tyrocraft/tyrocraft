"""What pyproject.toml declares fits what the package imports and ships."""

import ast
import re
import sys
import tomllib
from pathlib import Path

PACKAGE = Path(__file__).parents[1]
PYPROJECT = tomllib.loads((PACKAGE.parent / "pyproject.toml").read_text(encoding="utf-8"))


def test_every_imported_package_is_declared() -> None:
    project = PYPROJECT["project"]
    extras = project["optional-dependencies"]
    requirements = project["dependencies"] + extras["mcp"] + extras["openapi"] + extras["studio"]
    declared = {re.split(r"[<>=!~\[; ]", r)[0].replace("-", "_") for r in requirements}

    imported = {}
    for path in PACKAGE.rglob("*.py"):
        if PACKAGE / "tests" in path.parents:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            imported.update({name.split(".")[0]: str(path) for name in names})

    known = declared | sys.stdlib_module_names | {PACKAGE.name}
    assert {name: path for name, path in imported.items() if name not in known} == {}


def test_the_wheel_leaves_the_tests_out() -> None:
    wheel = PYPROJECT["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "agent_framework/tests" in wheel["exclude"]
