"""The framework's MCP server at ``/mcp`` of the Studio (streamable HTTP).

The tools of :mod:`tyrocraft.mcp_server` on the Studio's own context. Runs that
name the server ``tyrocraft`` (see the bundled ``mcp.json``) connect to it like
any other MCP client. The setting ``mcp_server`` switches it off, at once; ``mcp_tools`` and
``mcp_workflows`` say what it offers. At ``/mcp?tools=all`` it offers every tool whatever they say:
the bundled ``mcp.json`` uses that address, so that the scheduled improvement keeps working.
"""

import os
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from typing import Any, AsyncIterator, Optional

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from ..application.context import MCP_URL_VARIABLE, AppContext
from ..application.errors import Unauthorized
from ..application.roles import Caller, acting_as
from ..application.run_tokens import RUN_TOKEN_PREFIX, run_caller
from ..interfaces.client import AsyncLocalClient
from ..interfaces.guard import ALLOWED_ORIGINS

#: Whether the request being answered asked for every tool
_all_tools: ContextVar[bool] = ContextVar("all_tools", default=False)


class McpEndpoint:
    """The ASGI app at ``/mcp``: 404 while switched off, or outside :meth:`running`."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._sessions: Optional[Any] = None

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Serve while the app runs (it may start again: a server's sessions run once)."""
        from mcp.server.transport_security import TransportSecuritySettings

        from ..mcp_server import Offer, build_server

        def offer() -> Offer:
            settings = self.ctx.settings
            sets = () if _all_tools.get() else settings.mcp_tools
            return Offer(sets, settings.mcp_workflows)

        address = os.environ.get(MCP_URL_VARIABLE)  # tyrocraft studio sets it
        studio = address.removesuffix("/mcp") if address else None
        server = build_server(AsyncLocalClient(self.ctx), studio, offer)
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

    def _caller(self, headers: Headers) -> Optional[Caller]:
        """The person for whom a run calls, by its token; None for other requests."""
        scheme, _, token = headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and token.strip().startswith(RUN_TOKEN_PREFIX):
            return run_caller(self.ctx, token.strip())
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._sessions is None or not self.ctx.settings.serves_mcp:
            error = {"error": "The MCP server is switched off (setting mcp_server)"}
            await JSONResponse(error, status_code=404)(scope, receive, send)
            return
        try:
            person = await run_in_threadpool(self._caller, Headers(scope=scope))
        except Unauthorized as e:
            headers = {"WWW-Authenticate": "Bearer"}
            await JSONResponse({"error": e.message}, 401, headers)(scope, receive, send)
            return
        token = _all_tools.set(b"tools=all" in scope.get("query_string", b"").split(b"&"))
        try:
            with acting_as(person) if person else nullcontext():
                await self._sessions.handle_request(scope, receive, send)
        finally:
            _all_tools.reset(token)
