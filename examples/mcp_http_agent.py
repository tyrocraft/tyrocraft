#!/usr/bin/env python3
"""The same workflow as ``mcp_offline_agent.py``, against an MCP server reached over HTTP.

The script starts ``shop_server.py --http`` on a free local port, as if it ran
elsewhere, and configures the engine with its URL:

- ``url`` connects over streamable HTTP instead of starting a subprocess
- ``headers`` sends ``Authorization: Bearer ${SHOP_API_TOKEN}``; the variable is
  read from the environment when the engine connects, so the token stays out of
  the configuration. The server refuses requests without the right token.

It runs the workflow once with the right token, then once with a wrong one, to
show that a server the engine cannot connect to fails the node (a failing tool
call only goes back to the model).

Run it from the repository root (needs the MCP extra: pip install -e ".[mcp]"):

    python examples/mcp_http_agent.py
"""

import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator

from fake_llm import scripted_llm
from mcp_offline_agent import SCRIPT, WORKFLOW, approve

from agent_framework.core import WorkflowEngine

SERVER_TOKEN = "demo-token"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def shop_server_over_http() -> Iterator[str]:
    """Start the shop server over HTTP; yields its MCP endpoint URL."""
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).parent / "shop_server.py"), "--http", str(port)],
        env={**os.environ, "SHOP_API_TOKEN": SERVER_TOKEN},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("The shop server did not start") from None
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(10)


def mcp_config(url: str) -> Dict[str, Any]:
    """What you would put in mcp.json for a remote server."""
    return {
        "mcpServers": {
            "shop": {
                "url": url,
                "headers": {"Authorization": "Bearer ${SHOP_API_TOKEN}"},
                "side_effects": ["open_ticket"],
            }
        }
    }


def run(url: str, token: str) -> None:
    os.environ["SHOP_API_TOKEN"] = token  # in a real setup: from your secret store
    engine = WorkflowEngine(
        llm_client=scripted_llm(*SCRIPT),
        mcp_servers=mcp_config(url),
        tool_approval_handler=approve,
    )
    result = engine.execute(WORKFLOW, {"question": "Where is my order A-100?"})
    print(f"Success: {result.success}")
    if result.success:
        print(f"Output: {json.dumps(result.output)}")
    else:
        print(f"Error: {result.error}")


def main() -> None:
    with shop_server_over_http() as url:
        print(f"Shop server listening at {url}")
        print("MCP configuration:")
        print(json.dumps(mcp_config(url), indent=2))

        print("\nRun 1, with the right token:")
        run(url, SERVER_TOKEN)

        print("\nRun 2, with a wrong token (the server answers 401):")
        run(url, "wrong-token")


if __name__ == "__main__":
    main()
