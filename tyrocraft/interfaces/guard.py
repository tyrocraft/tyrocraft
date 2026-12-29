"""Who may call the servers over HTTP: which ``Host``, which ``Origin``, with which token.

Shared by the Studio (its API, pages and ``/mcp``) and ``tyrocraft mcp --http``.
These checks keep websites out, and the token strangers.
"""

import hmac
from dataclasses import replace
from functools import partial
from ipaddress import ip_address
from typing import Callable, Collection, Optional, Sequence
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..application.context import AppContext
from ..application.errors import ApplicationError, Forbidden, NotFound, Unauthorized
from ..application.roles import Caller, ConfirmationNeeded, acting_as
from ..application.run_tokens import RUN_TOKEN_PREFIX, run_caller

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


#: The header with a personal token that confirms a change (:func:`~..application.roles.confirm`)
CONFIRM_HEADER = "x-confirm-token"
#: The login page's own requests, which need no login
_LOGIN_PATH = "/api/session"

#: In a request's scope: who sent it, as :class:`LoginGuard` found out, and how to find out again
CALLER, FIND_CALLER = "tyrocraft.caller", "tyrocraft.find_caller"

HOW_TO_LOG_IN = (
    "Log in to the Studio, or send a personal token as Authorization: Bearer TOKEN "
    "(tyrocraft tokens create makes one; the commands take it from TYROCRAFT_TOKEN)"
)


class LoginGuard:
    """Finds out who calls the API and the MCP server, for whom the use cases then act
    (:func:`~tyrocraft.application.roles.acting_as`): by the session of a browser (not for MCP) or
    a bearer token. What they may do, the API's routes and the MCP server's client check.

    Refuses requests without a login (401), those that another website's page sends to change
    something with a session (403), and with ``login`` off everything that doesn't surely come
    from this machine (403). The pages' files, the login itself and ``/health`` need none.
    Adds headers that keep the pages out of frames and answers out of caches.
    """

    def __init__(self, app: ASGIApp, ctx: AppContext) -> None:
        self.app, self.ctx = app, ctx

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return  # there are no websockets
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        send = _safely(send, no_store=path.startswith("/api/"))
        mcp = path == "/mcp"
        if not (mcp or path.startswith("/api/") or path == "/openapi.json"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if not self.ctx.login:
            await self._without_login(request, mcp)(scope, receive, send)
            return
        own = path == _LOGIN_PATH
        try:
            find = await run_in_threadpool(self._how, request, mcp)
            changes = scope["method"] not in ("GET", "HEAD", "OPTIONS")
            by_page = "origin" in request.headers or "sec-fetch-site" in request.headers
            with_cookie = find is not None and "authorization" not in request.headers
            if changes and (with_cookie or (own and by_page)) and from_another_site(request):
                error = "Another website can't change anything here"
                await _refuse(Forbidden(error))(scope, receive, send)
                return
            if find is None:
                raise Unauthorized(HOW_TO_LOG_IN)
            person = await run_in_threadpool(find)
            if CONFIRM_HEADER in request.headers:
                person = await run_in_threadpool(self._confirmed, person, request)
        except ConfirmationNeeded as e:
            await _refuse(e)(scope, receive, send)
            return
        except (Unauthorized, NotFound) as e:
            if own:
                await self.app(scope, receive, send)
            else:
                await _refuse(e)(scope, receive, send)
            return
        scope[CALLER], scope[FIND_CALLER] = person, find
        with acting_as(person):
            await self.app(scope, receive, send)

    def _confirmed(self, person: Caller, request: Request) -> Caller:
        """The person, if the token sent besides is theirs and not limited."""
        try:
            token = self.ctx.access.authenticate(request.headers[CONFIRM_HEADER].strip())
        except Unauthorized as e:
            raise ConfirmationNeeded(e.message) from e
        if token.user_id != person.user_id or token.limited:
            raise ConfirmationNeeded("This isn't a token of yours without limits")
        return replace(person, confirmed=True)

    def _without_login(self, request: Request, mcp: bool) -> ASGIApp:
        """What answers with the login switched off: the app for this machine, and for the calls
        of runs, whose starter's rights count as ever; a worker may be on another machine."""
        header = request.headers.get("authorization", "")
        if mcp and header.partition(" ")[2].strip().startswith(RUN_TOKEN_PREFIX):

            async def as_starter(scope: Scope, receive: Receive, send: Send) -> None:
                try:
                    person = await run_in_threadpool(bearer, self.ctx, header, True)
                except Unauthorized as e:
                    await _refuse(e)(scope, receive, send)
                    return
                with acting_as(person):
                    await self.app(scope, receive, send)

            return as_starter
        # nginx passes requests on with HTTP/1.0 unless told otherwise; no browser uses it
        if not is_local(request) or request.scope.get("http_version") == "1.0":
            error = "This Studio runs without a login (--no-login): only for this machine"
            return _refuse(Forbidden(error))
        return self.app

    def _how(self, request: Request, mcp: bool) -> Optional[Callable[[], Caller]]:
        """How to find out who sent the request; None if it doesn't say."""
        if "authorization" in request.headers:
            return partial(bearer, self.ctx, request.headers["authorization"], mcp)
        if mcp:
            return None
        session_id = session_cookie(request, self.ctx.access.studio_id())
        return partial(self.ctx.access.session, session_id) if session_id else None


def bearer(ctx: AppContext, header: str, mcp: bool = False) -> Caller:
    """The caller by the ``Authorization`` header: whose personal token it is, or for the MCP
    server also whose run's. Raises ``Unauthorized``; for the MCP server also ``NotFound`` without
    a role in the group, as already its list of tools names workflows."""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        raise Unauthorized(HOW_TO_LOG_IN)
    if mcp and token.strip().startswith(RUN_TOKEN_PREFIX):
        return replace(run_caller(ctx, token.strip()), mcp=True)
    person = replace(ctx.access.authenticate(token.strip()), mcp=mcp, confirmed=True)
    if mcp:
        person.check("list_workflows", ctx.group)
    return person


def _refuse(error: ApplicationError) -> JSONResponse:
    if isinstance(error, Unauthorized):
        return JSONResponse({"error": error.message}, 401, {"WWW-Authenticate": "Bearer"})
    status = 404 if isinstance(error, NotFound) else 403
    return JSONResponse({"error": error.message, **(error.details or {})}, status)


def _safely(send: Send, no_store: bool) -> Send:
    async def send_safely(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            headers.setdefault("X-Frame-Options", "DENY")
            headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
            headers.setdefault("X-Content-Type-Options", "nosniff")
            headers.setdefault("Referrer-Policy", "no-referrer")
            if no_store:
                headers.setdefault("Cache-Control", "no-store")
        await send(message)

    return send_safely


class TokenGuard:
    """Refuses (401) requests of MCP clients without ``Authorization: Bearer <token>``: the
    server's ``token``, with which the caller may do everything, or with ``ctx`` a personal token
    or a run's. ``open_to_all``: nobody needs one."""

    def __init__(
        self,
        app: ASGIApp,
        token: Optional[str],
        ctx: Optional[AppContext] = None,
        open_to_all: bool = False,
    ) -> None:
        self.app, self.token, self.ctx, self.open_to_all = app, token, ctx, open_to_all

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.open_to_all:
            await self.app(scope, receive, send)
            return
        header = Headers(scope=scope).get("authorization", "")
        scheme, _, sent = header.partition(" ")
        if (
            self.token
            and scheme.lower() == "bearer"
            and hmac.compare_digest(sent.strip().encode("latin-1"), self.token.encode())
        ):
            await self.app(scope, receive, send)
            return
        tokens = f"the server's {MCP_TOKEN_VARIABLE}"
        if self.ctx is not None:
            tokens = f"a personal one (tyrocraft tokens create) or {tokens}"
        try:
            if self.ctx is None or not header:
                raise Unauthorized(f"A bearer token is needed: {tokens}")
            person = await run_in_threadpool(bearer, self.ctx, header, True)
        except (Unauthorized, NotFound) as e:
            await _refuse(e)(scope, receive, send)
            return
        with acting_as(person):
            await self.app(scope, receive, send)
