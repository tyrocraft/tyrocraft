"""Run the offline example scripts in examples/ and check what they print."""

import os
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

#: Script -> lines its output must contain
EXPECTED_OUTPUT = {
    "mcp_offline_agent.py": [
        "tool   -> Error: Error executing tool get_order: no order 'A-1OO'",
        "approve? shop.open_ticket",
        "Success: True",
        "Tickets opened on the server: ['A-100: Customer asked for status']",
        "shop.get_order: failed (tool_error)",
        "shop.open_ticket: succeeded",
    ],
    "mcp_stdio_agent.py": [
        "Running the workflow with the servers in mcp.json:",
        "tool   -> Error: Error executing tool get_order: no order 'A-1OO'",
        "approve? shop.open_ticket",
        "Success: True",
    ],
    "mcp_http_agent.py": [
        '"Authorization": "Bearer ${SHOP_API_TOKEN}"',
        "Run 1, with the right token:\n  model  -> calls shop__get_order",
        "  tool   -> T-1",
        "Run 2, with a wrong token (the server answers 401):\nSuccess: False\n"
        "Error: Node 'answer_customer' failed",
        "Cannot connect to MCP server 'shop'",
    ],
}


def _run(script: str, *args: str) -> str:
    env = dict(os.environ)
    # As in an activated virtual environment: mcp.json starts servers with "python"
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
    env.pop("SHOP_API_TOKEN", None)
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES / script), *args],
        cwd=EXAMPLES.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed.stdout


@pytest.mark.parametrize("script", sorted(EXPECTED_OUTPUT))
def test_example_script(script: str) -> None:
    output = _run(script)
    missing: List[str] = [line for line in EXPECTED_OUTPUT[script] if line not in output]
    assert not missing, f"missing {missing} in:\n{output}"
