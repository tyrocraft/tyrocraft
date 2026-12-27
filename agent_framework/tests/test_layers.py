"""The layers of ADR 0001: ``core`` is the library and knows nothing of what is built on it."""

import ast
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

PACKAGE = Path(__file__).parents[1]
#: Modules of the package that a layer may import, besides itself
ALLOWED = {
    # the placeholder model client, which imports nothing of the package, and a constant
    "core": {"dry_run", "__version__"},
    "runtime": {"core"},
}


def _imports(layer: str = "") -> Iterator[Tuple[str, List[str]]]:
    """File and imported name, by its parts, of each import from the package in the layer
    (empty: the whole package), lazy ones too."""
    for path in sorted((PACKAGE / layer).rglob("*.py")):
        package = ".".join(path.relative_to(PACKAGE.parent).parent.parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = resolve_name("." * node.level + (node.module or ""), package)
                names = [f"{module}.{alias.name}" for alias in node.names]
            else:
                continue
            for name in names:
                root, _, rest = name.partition(".")
                if root == PACKAGE.name:
                    yield path.relative_to(PACKAGE).as_posix(), rest.split(".")


@pytest.mark.parametrize("layer", ALLOWED)
def test_a_layer_imports_only_what_is_below_it(layer: str) -> None:
    found = list(_imports(layer))
    assert found
    assert [(file, name) for file, name in found if name[0] not in {layer, *ALLOWED[layer]}] == []


def test_private_names_of_core_stay_in_core() -> None:
    """Unit tests may import those of the module that they test."""
    found = [
        (file, name)
        for file, name in _imports()
        if name[0] == "core" and not file.startswith(("core/", "tests/"))
    ]
    assert found
    assert [(file, name) for file, name in found if any(n.startswith("_") for n in name)] == []


def test_the_engine_does_not_load_the_statistics() -> None:
    """Recommendations and analytics load on first use; ``workflow_analytics`` stays exported."""
    code = (
        "import sys\n"
        "from agent_framework.core import WorkflowEngine\n"
        "loaded = {m for m in sys.modules if m.startswith('agent_framework.')}\n"
        "print(*sorted(m.split('.')[1] for m in loaded if m.split('.')[1] != 'core'),\n"
        "      *(m for m in ('analytics', 'recommendations')\n"
        "        if f'agent_framework.core.{m}' in loaded))\n"
        "from agent_framework.core import workflow_analytics\n"
        "from agent_framework.core.analytics import workflow_analytics as same\n"
        "assert workflow_analytics is same\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["dry_run"]
