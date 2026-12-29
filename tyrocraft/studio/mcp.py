"""The framework's MCP server at ``/mcp`` of the Studio (streamable HTTP).

The tools of :mod:`tyrocraft.mcp_server` on the Studio's own context. Runs that
name the server ``tyrocraft`` (see the bundled ``mcp.json``) connect to it like
any other MCP client. The setting ``mcp_server`` switches it off, at once; ``mcp_tools`` and
``mcp_workflows`` say what it offers. At ``/mcp?tools=all`` it offers every tool whatever they say:
the bundled ``mcp.json`` uses that address, so that the scheduled improvement keeps working.
"""

import os
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Callable, Optional

import anyio
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from ..application.context import MCP_URL_VARIABLE, AppContext
from ..application.roles import Caller, acting_as
from ..interfaces.client import AsyncLocalClient
from ..interfaces.client.protocol import Call, M
from ..interfaces.guard import ALLOWED_ORIGINS, CALLER, FIND_CALLER, HOW_TO_LOG_IN, PROJECT

#: Whether the request being answered asked for every tool
_all_tools: ContextVar[bool] = ContextVar("all_tools", default=False)


#: The project of the group whose address the request being answered came to
_project: ContextVar[Optional[AppContext]] = ContextVar("mcp_project", default=None)


#: How to find out again who sent the request being answered; None without a login
_find: ContextVar[Optional[Callable[[], Caller]]] = ContextVar("mcp_find", default=None)


class _GroupClient(AsyncLocalClient):
    """Every operation on the project of the group that the request names, with the rights that
    whoever sent it has now: a tool may wait for a run while their role is taken."""

    async def send(self, call: Call[M]) -> M:
        client, find = AsyncLocalClient(_project.get() or self.ctx), _find.get()
        if find is None:
            return await client.send(call)
        with acting_as(await anyio.to_thread.run_sync(find)):
            return await client.send(call)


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
            settings = (_project.get() or self.ctx).settings
            sets = () if _all_tools.get() else settings.mcp_tools
            return Offer(sets, settings.mcp_workflows)

        address = os.environ.get(MCP_URL_VARIABLE)  # tyrocraft studio sets it
        studio = address.removesuffix("/mcp") if address else None
        server = build_server(_GroupClient(self.ctx), studio, offer)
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
        ctx: AppContext = scope.get(PROJECT) or self.ctx
        if self._sessions is None or not ctx.settings.serves_mcp:
            error = {"error": "The MCP server is switched off (setting mcp_server)"}
            await JSONResponse(error, status_code=404)(scope, receive, send)
            return
        if self.ctx.login and CALLER not in scope:  # LoginGuard lets nobody else through
            await JSONResponse({"error": HOW_TO_LOG_IN}, 401)(scope, receive, send)
            return
        project = _project.set(ctx)
        find = _find.set(scope.get(FIND_CALLER))
        token = _all_tools.set(b"tools=all" in scope.get("query_string", b"").split(b"&"))
        try:
            await self._sessions.handle_request(scope, receive, send)
        finally:
            _all_tools.reset(token)
            _project.reset(project)
            _find.reset(find)
