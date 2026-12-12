"""A small MCP server for the examples: an online shop's order and ticket tools.

``get_order`` reads data; ``open_ticket`` changes something (a side effect), so the
engine asks its approval handler before every call to it.

Failing tools raise ``ToolError``: only its message reaches the model, which can
then correct the call. Any other exception reaches the model as a bare
"Error executing tool <name>".

Use it in-process (``build_server``) or run it as a standalone server over stdio,
which is how ``mcp.json`` starts it:

    SHOP_API_TOKEN=demo-token python examples/shop_server.py

Standalone, it needs ``SHOP_API_TOKEN`` (a stand-in for the credentials a real
server would use to reach its backend), so the configuration has to pass it on.
"""

import os
import sys
from typing import Any, Dict, List

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

ORDERS: Dict[str, Dict[str, Any]] = {
    "A-100": {"status": "shipped", "carrier": "DHL", "eta_days": 2},
    "A-101": {"status": "processing", "carrier": None, "eta_days": 5},
}


def build_server(tickets: List[str]) -> MCPServer:
    """The shop server; ``open_ticket`` appends to ``tickets``."""
    # MCPServer configures the root logger; at its default level (INFO) every
    # status event of the workflow engine would be printed too
    server = MCPServer("shop", log_level="WARNING")

    @server.tool()
    def get_order(order_id: str) -> Dict[str, Any]:
        """Look up an order's shipping status by its id (e.g. A-100)."""
        if order_id not in ORDERS:
            raise ToolError(f"no order '{order_id}'; order ids look like A-100")
        return ORDERS[order_id]

    @server.tool()
    def open_ticket(order_id: str, summary: str) -> str:
        """Open a support ticket about an order. Returns the ticket id."""
        tickets.append(f"{order_id}: {summary}")
        return f"T-{len(tickets)}"

    return server


def main() -> None:
    if not os.environ.get("SHOP_API_TOKEN"):
        sys.exit("shop_server: SHOP_API_TOKEN is not set")
    build_server([]).run()  # stdio


if __name__ == "__main__":
    main()
