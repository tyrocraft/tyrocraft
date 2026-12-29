"""Who may call the servers over HTTP: which ``Host``, which ``Origin``, with which token.

Shared by the Studio (its API, pages and ``/mcp``) and ``tyrocraft mcp --http``.
These checks keep websites out, and the token strangers.
"""

import hmac
from contextlib import nullcontext
from ipaddress import ip_address
from typing import Collection, Optional, Sequence
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..application.access import Access
from ..application.errors import Unauthorized
from ..application.roles import Caller, acting_as

#: The environment variable with the token that ``mcp --http`` asks for
MCP_TOKEN_VARIABLE = "TYROCRAFT_MCP_TOKEN"

#: Pages that may call an MCP server: only those of this computer. A browser names a request's
#: page in ``Origin``, other clients send none, so a website can't reach a server through
#: its visitor's browser, whatever host name the server has.
ALLOWED_ORIGINS = [
    f"http://{host}{port}" for host in ("127.0.0.1", "localhost", "[::1]") for port in ("", ":*")
]


_PROXY_HEADERS = ("forwarded", "via", "x-real-ip")

#: In a request's scope: the server is called by names given to it, so perhaps through a proxy
_NAMED = "tyrocraft.named_host"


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


def cookie_name(request: HTTPConnection, studio: str) -> str:
    """The name of the session cookie of the Studio with the ID ``studio``: browsers share
    cookies between the ports of a host. Over HTTPS no other host of the domain can set it."""
    return f"{'__Host-' if request.url.scheme == 'https' else ''}tyrocraft-{studio}"


def session_cookie(request: HTTPConnection, studio: str) -> Optional[str]:
    """The secret of the browser's session, if it sent one."""
    return request.cookies.get(cookie_name(request, studio)) if studio else None


def from_another_site(request: HTTPConnection) -> bool:
    """Whether a page of another site makes the browser send this request, or may. Browsers
    say so in ``Sec-Fetch-Site``, over plain HTTP perhaps only in ``Origin``."""
    site, origin = request.headers.get("sec-fetch-site"), request.headers.get("origin")
    if site is not None:
        return site != "same-origin"
    return origin is None or urlsplit(origin).netloc != request.headers.get("host")


#: Paths that work with an ended session: the login page's own requests
_LOGIN_PATH = "/api/session"


class LoginGuard:
    """Finds out who calls the API: the user of the browser's session, for whom the use cases
    then act (:func:`~tyrocraft.application.roles.acting_as`). Without a session, a request goes
    on as before.

    Refuses requests with a session that has ended (401), and those with one that would change
    something for another website's page (403). Adds headers that keep the pages out of frames
    and answers out of caches.
    """

    def __init__(self, app: ASGIApp, access: Access) -> None:
        self.app, self.access = app, access

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_safely(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                if scope["path"].startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        request = HTTPConnection(scope)
        own = scope["path"] == _LOGIN_PATH
        person: Optional[Caller] = None
        changes = scope["method"] not in ("GET", "HEAD", "OPTIONS")
        if scope["path"].startswith("/api/"):
            studio = await run_in_threadpool(self.access.studio_id)
            secret = session_cookie(request, studio)
            sent_by_browser = "origin" in request.headers or "sec-fetch-site" in request.headers
            if changes and (secret or (own and sent_by_browser)) and from_another_site(request):
                error = {"error": "Another website can't change anything here"}
                await JSONResponse(error, 403)(scope, receive, send_safely)
                return
            if secret:
                try:
                    person = await run_in_threadpool(self.access.session, secret)
                except Unauthorized as e:
                    if not own:
                        await JSONResponse({"error": e.message}, 401)(scope, receive, send_safely)
                        return
        with acting_as(person) if person else nullcontext():
            await self.app(scope, receive, send_safely)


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
