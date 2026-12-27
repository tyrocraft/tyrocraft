"""Who may call the servers over HTTP: which ``Host``, which ``Origin``, with which token.

Shared by the Studio (its API, pages and ``/mcp``) and ``agent-framework mcp --http``.
There are no logins; these checks keep websites out, and the token strangers.
"""

import hmac
from ipaddress import ip_address
from typing import Collection, Optional, Sequence

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

#: The environment variable with the token that ``mcp --http`` asks for
MCP_TOKEN_VARIABLE = "AGENT_FRAMEWORK_MCP_TOKEN"

#: Pages that may call an MCP server: only those of this computer. A browser names a request's
#: page in ``Origin``, other clients send none, so a website can't reach a server through
#: its visitor's browser, whatever host name the server has.
ALLOWED_ORIGINS = [
    f"http://{host}{port}" for host in ("127.0.0.1", "localhost", "[::1]") for port in ("", ":*")
]


_PROXY_HEADERS = ("forwarded", "via", "x-real-ip")

#: In a request's scope: the server is called by names given to it, so perhaps through a proxy
_NAMED = "agent_framework.named_host"


def _address(host: str) -> str:
    """``host`` (a ``Host`` header, or an address to bind) without port and brackets, lower case."""
    if host.startswith("["):
        return host[1:].partition("]")[0].lower()
    return (host if host.count(":") > 1 else host.partition(":")[0]).lower()


def is_loopback(host: str) -> bool:
    """Whether ``host`` names this computer only."""
    address = _address(host)
    try:
        return address == "localhost" or ip_address(address).is_loopback
    except ValueError:
        return False


def is_local(request: Request) -> bool:
    """Whether the request comes from this machine: its sender and the host it names are
    loopback ones, and nothing speaks for a proxy that passes it on for somebody else
    (its headers, or ``names`` of :class:`HostGuard`)."""
    headers = request.headers
    return (
        request.client is not None
        and is_loopback(request.client.host)
        and is_loopback(headers.get("host", ""))
        and not request.scope.get(_NAMED)
        and not any(h.startswith("x-forwarded-") or h in _PROXY_HEADERS for h in headers)
    )


class HostGuard:
    """Refuses (421) requests for a host name nobody configured.

    A website can point its own name at this computer and then call the server as its own
    origin (DNS rebinding), but the browser still sends that name as ``Host``. IP addresses
    can't be pointed elsewhere, so they are always fine, like ``localhost``; ``names`` are
    further ones. ``exempt`` paths check their callers themselves.
    """

    def __init__(self, app: ASGIApp, names: Sequence[str] = (), exempt: Collection[str] = ()):
        self.app, self.exempt = app, exempt
        self.names = {"localhost", *(_address(name) for name in names)}

    def allows(self, host: str) -> bool:
        address = _address(host)
        try:
            return address in self.names or bool(ip_address(address))
        except ValueError:
            return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] not in self.exempt:
            hosts = Headers(scope=scope).getlist("host")
            if len(hosts) != 1 or not self.allows(hosts[0]):
                error = "Unknown host name: allow it with --allowed-host when starting the server"
                await JSONResponse({"error": error}, status_code=421)(scope, receive, send)
                return
        if len(self.names) > 1:
            scope = {**scope, _NAMED: True}
        await self.app(scope, receive, send)


class TokenGuard:
    """Refuses (401) requests without ``Authorization: Bearer <token>``; no ``token``: none needed."""

    def __init__(self, app: ASGIApp, token: Optional[str]):
        self.app, self.token = app, token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self.token:
            scheme, _, sent = Headers(scope=scope).get("authorization", "").partition(" ")
            matches = hmac.compare_digest(sent.strip().encode("latin-1"), self.token.encode())
            if scheme.lower() != "bearer" or not matches:
                error = f"A bearer token is needed: the server's {MCP_TOKEN_VARIABLE}"
                headers = {"WWW-Authenticate": "Bearer"}
                await JSONResponse({"error": error}, 401, headers)(scope, receive, send)
                return
        await self.app(scope, receive, send)
