#!/usr/bin/env python3
"""The same workflow as ``mcp_offline_agent.py``, with its MCP server started from ``mcp.json``.

The workflow names only the server and its tools (``{"server": "shop", ...}``), so
it runs unchanged against another setup. Here the engine reads ``examples/mcp.json``:

- ``command``/``args`` start ``shop_server.py`` as a subprocess and talk to it over stdio
- ``env`` passes ``SHOP_API_TOKEN`` to it; ``${SHOP_API_TOKEN}`` is read from the
  environment when the server is started, so the secret stays out of the file.
  Without ``env`` the server only gets basic variables such as PATH and HOME (and
  this one fails to start); with it, it gets this process's environment plus ``env``.
- ``side_effects`` makes every ``open_ticket`` call go through the approval handler

The server is started when the node first uses it and stopped when the run ends.

Run it from the repository root, in the virtual environment with the MCP extra
(``mcp.json`` starts the server with ``python``):

    SHOP_API_TOKEN=demo-token python examples/mcp_stdio_agent.py
"""

import json
import os
from pathlib import Path

from fake_llm import scripted_llm
from mcp_offline_agent import SCRIPT, WORKFLOW, approve

from agent_framework.core import WorkflowEngine

MCP_CONFIG = Path(__file__).parent / "mcp.json"


def main() -> None:
    if "SHOP_API_TOKEN" not in os.environ:
        # In a real setup it comes from your secret store; the engine fails the
        # node if a ${...} variable in the configuration is not set
        print("SHOP_API_TOKEN is not set; using a demo token")
        os.environ["SHOP_API_TOKEN"] = "demo-token"

    engine = WorkflowEngine(
        llm_client=scripted_llm(*SCRIPT),
        mcp_servers=MCP_CONFIG,  # a path, or the same content as a dict
        tool_approval_handler=approve,
    )

    print(f"Running the workflow with the servers in {MCP_CONFIG.name}:")
    result = engine.execute(WORKFLOW, {"question": "Where is my order A-100?"})

    print(f"\nSuccess: {result.success}")
    print(f"Output: {json.dumps(result.output)}")
    if not result.success:
        raise SystemExit(f"Workflow failed: {result.error}")


if __name__ == "__main__":
    main()
