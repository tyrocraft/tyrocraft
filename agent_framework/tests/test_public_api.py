"""The public API of ``agent_framework.core``: ``docs/guide/public-api.md`` lists it, and the docs
and examples use nothing else of ``core``."""

import re
from importlib import import_module
from pathlib import Path
from typing import List, Tuple

import pytest

from agent_framework import core
from agent_framework.scripts.generate_docs import ROOT, doc_files

PAGE = ROOT / "docs" / "guide" / "public-api.md"
#: Modules that are public under their own path
MODULES = {"records", "recommendations", "decisions"}
#: Internal names that ``core`` exported before, and their modules
INTERNAL = {
    "DataRouter": "data_router",
    "DependencyGraph": "dependency_graph",
    "NodeExecutor": "node_executor",
    "ResultAggregator": "result_aggregator",
    "SchemaResolver": "schema_resolver",
}
IMPORT = re.compile(r"from agent_framework\.core(\S*) import (\([^)]*\)|\w+(?:, \w+)*)")


def _imports(path: Path) -> List[Tuple[str, str]]:
    """Submodule of ``core`` (empty: ``core`` itself) and name of each import in a file."""
    return [
        (module.lstrip("."), name.split(" as ")[0].strip())
        for module, names in IMPORT.findall(path.read_text(encoding="utf-8"))
        for name in names.strip("()").split(",")
        if name.strip()
    ]


def test_the_page_lists_the_exported_names() -> None:
    table = [line for line in PAGE.read_text(encoding="utf-8").splitlines() if line[:1] == "|"]
    listed = [name for row in table for name in re.findall(r"`(\w+)`", row)]
    assert sorted(listed) == sorted(core.__all__)
    for name in core.__all__:
        assert getattr(core, name) is not None


@pytest.mark.parametrize("name", INTERNAL)
def test_an_internal_name_is_only_in_its_module(name: str) -> None:
    assert not hasattr(core, name)
    assert hasattr(import_module(f"agent_framework.core.{INTERNAL[name]}"), name)


def test_docs_and_examples_import_only_public_names() -> None:
    files = [*doc_files(), *sorted((ROOT / "examples").rglob("*.py"))]
    found = [(path.name, *used) for path in files for used in _imports(path)]
    assert ("approval_offline.py", "", "EscalationStore") in found
    public = set(core.__all__)
    assert [
        (file, module, name)
        for file, module, name in found
        if module not in MODULES and (module or name not in public)
    ] == []
