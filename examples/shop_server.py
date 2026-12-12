"""A small MCP server for the examples: an online shop's order and ticket tools.

``get_order`` reads data; ``open_ticket`` changes something (a side effect), so the
engine asks its approval handler before every call to it.

Failing tools raise ``ToolError``: only its message reaches the model, which can
then correct the call. Any other exception reaches the model as a bare
"Error executing tool <name>".

Use it in-process (``build_server``) or run it as a standalone server:

    SHOP_API_TOKEN=demo-token python examples/shop_server.py              # stdio
    SHOP_API_TOKEN=demo-token python examples/shop_server.py --http 8765  # HTTP

Standalone, it needs ``SHOP_API_TOKEN``. Over stdio it stands in for the
credentials a real server would use to reach its backend, so the configuration
has to pass it on (``env``). Over HTTP, clients must send it as a bearer token
(``headers``); other requests are refused with 401.
"""

import argparse
import hmac
import os
import sys
from typing import Any, Dict, List, Optional

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

ORDERS: Dict[str, Dict[str, Any]] = {
    "A-100": {"status": "shipped", "carrier": "DHL", "eta_days": 2},
    "A-101": {"status": "processing", "carrier": None, "eta_days": 5},
}


class StaticTokenVerifier:
    """Accepts one bearer token (a real server would ask its identity provider)."""

    def __init__(self, token: str) -> None:
        self._token = token

    async def verify_token(self, token: str) -> Optional[AccessToken]:
        if hmac.compare_digest(token.encode(), self._token.encode()):
            return AccessToken(token=token, client_id="shop-example", scopes=[])
        return None


def build_server(tickets: List[str], bearer_token: Optional[str] = None) -> MCPServer:
    """The shop server; ``open_ticket`` appends to ``tickets``.

    With ``bearer_token``, HTTP requests must carry it (no effect over stdio or in-process).
    """
    auth: Dict[str, Any] = {}
    if bearer_token:
        auth = {
            "token_verifier": StaticTokenVerifier(bearer_token),
            "auth": AuthSettings(issuer_url="http://127.0.0.1", resource_server_url=None),
        }
    # MCPServer configures the root logger; at its default level (INFO) every
    # status event of the workflow engine would be printed too
    server = MCPServer("shop", log_level="WARNING", **auth)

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
    parser = argparse.ArgumentParser(description="The examples' shop MCP server")
    parser.add_argument("--http", type=int, metavar="PORT", help="serve HTTP on 127.0.0.1:PORT")
    args = parser.parse_args()
    token = os.environ.get("SHOP_API_TOKEN")
    if not token:
        sys.exit("shop_server: SHOP_API_TOKEN is not set")
    if args.http:
        # Streamable HTTP at http://127.0.0.1:PORT/mcp
        build_server([], bearer_token=token).run(
            "streamable-http", host="127.0.0.1", port=args.http
        )
    else:
        build_server([]).run()  # stdio


if __name__ == "__main__":
    main()
