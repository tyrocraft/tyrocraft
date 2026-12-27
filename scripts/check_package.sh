#!/usr/bin/env bash
# Build the wheel and the source distribution into dist/, install the wheel in a clean
# environment outside the checkout and use it, as a user would.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf dist
uv build -q
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
wheel="$(ls "$PWD"/dist/*.whl)"
uv venv -q "$work/venv"
uv pip install -q -p "$work/venv" "$wheel[studio]" "mypy>=1.11,<3"
cd "$work"
bin="$work/venv/bin"
command="$(ls "$bin" | grep -m1 -x -e agent-framework)"

"$bin/$command" --version | grep "$work"  # the installed one, not the checkout
cat > use.py <<'PY'
from typing import Any

from agent_framework.core import WorkflowEngine, WorkflowExecutionResult, open_store
from agent_framework.studio import create_app


def run(definition: dict[str, Any]) -> WorkflowExecutionResult:
    return WorkflowEngine().execute(definition, {"x": 1})


open_store("runs.sqlite").close()
create_app("runs.sqlite")
PY
"$bin/python" use.py
# Users' type checkers see the types (py.typed)
"$bin/mypy" --strict use.py
echo 'from agent_framework.core import WorkflowEngine; WorkflowEngine(defalt_model="m")' > wrong.py
if "$bin/mypy" wrong.py >/dev/null; then echo "mypy doesn't see the package's types"; exit 1; fi
echo "The package works: $(basename "$wheel")"
