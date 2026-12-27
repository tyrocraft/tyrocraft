#!/usr/bin/env bash
# Build the wheel and the source distribution into dist/, install the wheel in a clean
# environment outside the checkout and use it, as a user would.
# Usage: scripts/check_package.sh [wheel]   (a wheel to try instead of building one)
set -euo pipefail
cd "$(dirname "$0")/.."
if [ $# -eq 0 ]; then
  rm -rf dist
  uv build -q
  set -- dist/*.whl
fi
wheel="$(realpath "$1")"
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
uv venv -q "$work/venv"
uv pip install -q -p "$work/venv" "$wheel[studio]" "mypy>=1.11,<3"
cd "$work"
bin="$work/venv/bin"
command="$(ls "$bin" | grep -m1 -x -e tyrocraft)"

"$bin/$command" --version | grep "$work"  # the installed one, not the checkout
cat > use.py <<'PY'
from typing import Any

from tyrocraft.core import WorkflowEngine, WorkflowExecutionResult, open_store
from tyrocraft.studio import create_app


def run(definition: dict[str, Any]) -> WorkflowExecutionResult:
    return WorkflowEngine().execute(definition, {"x": 1})


open_store("runs.sqlite").close()
create_app("runs.sqlite")
PY
"$bin/python" use.py
# Users' type checkers see the types (py.typed)
"$bin/mypy" --strict use.py
echo 'from tyrocraft.core import WorkflowEngine; WorkflowEngine(defalt_model="m")' > wrong.py
if "$bin/mypy" wrong.py >/dev/null; then echo "mypy doesn't see the package's types"; exit 1; fi
echo "The package works: $(basename "$wheel")"
