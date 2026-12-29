"""What pyproject.toml declares fits what the package imports and ships."""

import ast
import re
import runpy
import sys
import tomllib
from pathlib import Path

import pytest

from tyrocraft import __version__, cli

PACKAGE = Path(__file__).parents[1]
PYPROJECT = tomllib.loads((PACKAGE.parent / "pyproject.toml").read_text(encoding="utf-8"))


def test_every_imported_package_is_declared() -> None:
    project = PYPROJECT["project"]
    extras = project["optional-dependencies"]
    needed = ("openapi", "studio", "postgres")
    requirements = project["dependencies"] + [r for name in needed for r in extras[name]]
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
    assert "tyrocraft/tests" in wheel["exclude"]


def test_the_wheel_has_the_type_marker_and_one_version() -> None:
    assert (PACKAGE / "py.typed").is_file()
    assert "Typing :: Typed" in PYPROJECT["project"]["classifiers"]
    assert "version" in PYPROJECT["project"]["dynamic"]  # it is only in __init__.py


def test_the_version_option(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as ended:
        cli.main(["--version"])
    assert ended.value.code == 0
    assert (
        capsys.readouterr().out == f"{PACKAGE.name.replace('_', '-')} {__version__} ({PACKAGE})\n"
    )


def test_release_notes_need_a_matching_tag_and_section() -> None:
    script = PACKAGE.parent / "scripts" / "release_notes.py"
    notes = runpy.run_path(str(script))["notes"]
    log = "# Changelog\n\n## Unreleased\n\nlater\n\n## 0.2.0 (2027-01-02)\n\n- new\n\n## 0.1.0\n\n- old\n"
    assert notes("v0.2.0", "0.2.0", log) == "- new"
    for tag, version in (("v0.3.0", "0.2.0"), ("v0.3.0", "0.3.0"), ("0.2.0", "0.2.0")):
        with pytest.raises(ValueError):
            notes(tag, version, log)
