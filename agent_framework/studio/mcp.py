"""The framework's MCP server at ``/mcp`` of the Studio (streamable HTTP).

The tools of :mod:`agent_framework.mcp_server` on the Studio's own context. Runs that
name the server ``agent-framework`` (see the bundled ``mcp.json``) connect to it like
any other MCP client. The setting ``mcp_server`` switches it off, at once.
"""

import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional

from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from ..application.context import AppContext
from ..interfaces.client import AsyncLocalClient

logger = logging.getLogger(__name__)

#: Pages that may call the server: only those of this computer. A browser names a request's
#: page in ``Origin``, other clients send none, so a website can't reach a Studio through
#: its visitor's browser, whatever host name the Studio has.
ALLOWED_ORIGINS = [
    f"http://{host}{port}" for host in ("127.0.0.1", "localhost", "[::1]") for port in ("", ":*")
]


class McpEndpoint:
    """The ASGI app at ``/mcp``: 404 while switched off, or outside :meth:`running`."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._sessions: Optional[Any] = None

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Serve while the app runs (it may start again: a server's sessions run once)."""
        try:
            from mcp.server.transport_security import TransportSecuritySettings

            from ..mcp_server import build_server
        except ImportError as e:
            logger.warning('No MCP server: %s. It needs pip install "agent-framework[mcp]"', e)
            yield
            return
        server = build_server(AsyncLocalClient(self.ctx))
        # Stateless: a client goes on after a restart, and none keeps a connection open
        server.streamable_http_app(
            stateless_http=True,
            transport_security=TransportSecuritySettings(
                validate_host=False, allowed_origins=ALLOWED_ORIGINS
            ),
        )
        async with server.session_manager.run():
            self._sessions = server.session_manager
            try:
                yield
            finally:
                self._sessions = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._sessions is None or not self.ctx.settings.serves_mcp:
            error = {"error": "The MCP server is switched off (setting mcp_server)"}
            await JSONResponse(error, status_code=404)(scope, receive, send)
            return
        await self._sessions.handle_request(scope, receive, send)
