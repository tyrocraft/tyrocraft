"""A small MCP server for the tests: in-process, over stdio, or over streamable HTTP.

python -m agent_framework.tests.mcp_test_server              # stdio
python -m agent_framework.tests.mcp_test_server --http 8765  # http://127.0.0.1:8765/mcp
"""

import argparse
import os
from typing import Any, Dict, List

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

#: Data the ``lookup`` tool retrieves
RECORDS: Dict[str, Dict[str, Any]] = {
    "acme": {"customer": "ACME Corp", "plan": "enterprise", "open_tickets": 3},
    "globex": {"customer": "Globex", "plan": "starter", "open_tickets": 0},
}


def build_server(notes: List[str]) -> MCPServer:
    """A server whose ``write_note`` tool appends to ``notes``."""
    server = MCPServer("agent-framework-test-tools")

    @server.tool()
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    @server.tool()
    def lookup(key: str) -> Dict[str, Any]:
        """Look up a customer record by key (data retrieval)."""
        if key not in RECORDS:
            # ToolError: the message reaches the model, so it can correct the key
            raise ToolError(f"no record '{key}' (known keys: {', '.join(sorted(RECORDS))})")
        return RECORDS[key]

    @server.tool()
    def divide(a: int, b: int) -> float:
        """Divide a by b (b = 0 crashes the tool with an unexpected error)."""
        return a / b

    @server.tool()
    def write_note(text: str) -> str:
        """Store a note (a tool with side effects)."""
        notes.append(text)
        return f"stored note {len(notes)}"

    @server.tool()
    def long_text(chars: int) -> str:
        """Return a text of the given length."""
        return "x" * chars

    @server.tool()
    def env_value(name: str) -> str:
        """The value of an environment variable of the server process."""
        return os.environ.get(name, "")

    @server.tool()
    def crash() -> str:
        """Exit the server process (a lost connection)."""
        os._exit(1)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http", type=int, metavar="PORT", help="serve streamable HTTP")
    args = parser.parse_args()
    server = build_server([])
    if args.http:
        server.run("streamable-http", host="127.0.0.1", port=args.http)
    else:
        server.run()


if __name__ == "__main__":
    main()
