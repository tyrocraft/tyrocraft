"""Who may call the servers over HTTP: which ``Host``, which ``Origin``, with which token.

Shared by the Studio (its API, pages and ``/mcp``) and ``tyrocraft mcp --http``.
These checks keep websites out, and the token strangers.
"""

import contextlib
import hmac
import re
from dataclasses import replace
from functools import partial
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Callable, Collection, ContextManager, Optional, Sequence, Union
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..application.context import AppContext
from ..application.errors import ApplicationError, Forbidden, NotFound, Unauthorized, Unavailable
from ..application.logs import logged_for
from ..application.roles import Caller, ConfirmationNeeded, acting_as
from ..application.run_tokens import NO_RUN_TOKEN, RUN_TOKEN_PREFIX, run_caller
from ..application.uses import TOKEN, coming_from, used_by

#: The environment variable with the token that ``mcp --http`` asks for
MCP_TOKEN_VARIABLE = "TYROCRAFT_MCP_TOKEN"

#: Pages that may call an MCP server: only those of this computer. A browser names a request's
#: page in ``Origin``, other clients send none, so a website can't reach a server through
#: its visitor's browser, whatever host name the server has.
ALLOWED_ORIGINS = [
    f"http://{host}{port}" for host in ("127.0.0.1", "localhost", "[::1]") for port in ("", ":*")
]


IPAddress = Union[IPv4Address, IPv6Address]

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
#: In a request's scope: the project of the group it names
PROJECT = "tyrocraft.project"
#: In a request's scope: the address that the trusted proxy says it comes from
_PROXIED_ADDRESS = "tyrocraft.proxied_address"
#: In a request's scope: the user's name, from a trusted proxy (:class:`ProxyLogin`)
PROXY_USER = "tyrocraft.proxy_user"

HOW_TO_LOG_IN = (
    "Log in to the Studio, or send a personal token as Authorization: Bearer TOKEN "
    "(tyrocraft tokens create makes one; the commands take it from TYROCRAFT_TOKEN)"
)


class ProxyLogin:
    """Accepts the login of a proxy in front of the Studio: the user's name in ``header``, if the
    connection itself comes from one of ``proxies``. From anybody else the header is refused, not
    ignored, as is one that is there twice or in another spelling. So the server must not replace
    the address of the connection by what ``X-Forwarded-For`` says, as uvicorn does by default.

    Raises:
        ValueError: One without the other, or something else than single addresses
    """

    def __init__(self, app: ASGIApp, proxies: Sequence[str], header: Optional[str]) -> None:
        self.app, self.header = app, (header or "").strip().lower()
        if bool(proxies) != bool(self.header):
            raise ValueError("--trusted-proxy and --user-header need each other")
        if self.header and not re.fullmatch(r"[a-z0-9-]+", self.header):
            raise ValueError(f"--user-header: {header!r} is no name of a header")
        if self.header in ("authorization", "cookie", "host", "origin", CONFIRM_HEADER):
            raise ValueError(f"--user-header: {header} has another meaning")
        self.proxies = {_single_address(proxy) for proxy in proxies}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.header:
            await self.app(scope, receive, send)
            return
        sent = [
            (name.decode("latin-1").lower(), value)
            for name, value in scope["headers"]
            if name.decode("latin-1").lower().replace("_", "-") == self.header
        ]
        peer = scope.get("client")
        trusted = peer is not None and _is_one_of(peer[0], self.proxies)
        if sent and (not trusted or len(sent) > 1 or sent[0][0] != self.header):
            error = f"The header {self.header} is only accepted from the proxy, and once"
            await _refuse(Forbidden(error))(scope, receive, send)
            return
        if trusted:
            forwarded = Headers(scope=scope).get("x-forwarded-proto", "")
            if forwarded.strip().lower() == "https":  # for the cookie's name and flags
                scope = {**scope, "scheme": "https"}
            scope = {**scope, _PROXIED_ADDRESS: _forwarded_address(scope)}
            if sent and (name := sent[0][1].decode("utf-8", "replace").strip()):
                scope = {**scope, PROXY_USER: name}
        await self.app(scope, receive, send)


def _forwarded_address(scope: Scope) -> Optional[str]:
    """The address that a trusted proxy adds last to ``X-Forwarded-For``: what is before it, the
    client may have sent. None without one."""
    last = ",".join(Headers(scope=scope).getlist("x-forwarded-for")).rpartition(",")[2]
    try:
        return str(_plain(ip_address(last.strip())))
    except ValueError:
        return None


def _place(scope: Scope) -> ContextManager[None]:
    """Where the request comes from (:func:`~tyrocraft.application.uses.coming_from`): the address
    of the connection, or for a trusted proxy what it says."""
    peer = scope.get("client")
    address = scope.get(_PROXIED_ADDRESS)
    if address is None and peer is not None:
        with contextlib.suppress(ValueError):
            address = str(_plain(ip_address(peer[0])))
    return coming_from(address, Headers(scope=scope).get("user-agent"))


def _single_address(text: str) -> IPAddress:
    try:
        address = ip_address(text.strip())
    except ValueError:
        raise ValueError(
            f"--trusted-proxy: {text!r} is not the address of one computer, such as 10.0.0.5"
        ) from None
    if address.is_unspecified or address.is_multicast:
        raise ValueError(f"--trusted-proxy: {text} doesn't name one computer")
    return _plain(address)


def _plain(address: IPAddress) -> IPAddress:
    """An IPv4 address that came as an IPv6 one, as IPv4."""
    return getattr(address, "ipv4_mapped", None) or address


def _is_one_of(host: str, addresses: Collection[IPAddress]) -> bool:
    try:
        return _plain(ip_address(host)) in addresses
    except ValueError:
        return False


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
        with _place(scope) if scope["type"] == "http" else contextlib.nullcontext():
            await self._answer(scope, receive, send)

    async def _answer(self, scope: Scope, receive: Receive, send: Send) -> None:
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
            with_cookie = find is not None and getattr(find, "func", None) != self._bearer
            if changes and (with_cookie or (own and by_page)) and from_another_site(request):
                error = "Another website can't change anything here"
                await _refuse(Forbidden(error))(scope, receive, send)
                return
            if find is None:
                raise Unauthorized(HOW_TO_LOG_IN)
            again = partial(self._confirmed, find, request)
            person = replace(await run_in_threadpool(again), again=again)
            await run_in_threadpool(self._note, person)
            ctx = await run_in_threadpool(self._project, request, person)
        except ConfirmationNeeded as e:
            await _refuse(e)(scope, receive, send)
            return
        except (Unauthorized, NotFound, Forbidden, Unavailable) as e:
            if own and not isinstance(e, Forbidden):
                await self.app(scope, receive, send)
            else:
                await _refuse(e)(scope, receive, send)
            return
        scope[CALLER], scope[FIND_CALLER], scope[PROJECT] = person, find, ctx
        with acting_as(person), logged_for(ctx), used_by(self.ctx.access.uses, person):
            await self.app(scope, receive, send)

    def _note(self, person: Caller) -> None:
        """Keep where they come from, once for each request."""
        self.ctx.access.uses.of(person)
        if person.confirmed_with is not None and person.user_id is not None:
            self.ctx.access.uses.note(TOKEN, person.confirmed_with, person.user_id)

    def _group(self, request: Request) -> Optional[str]:
        """The ID of the group that the request's address names; None if it names none.

        Raises:
            NotFound: No such group, or several
        """
        named = request.query_params.getlist("group")
        if len(named) > 1:
            raise NotFound("Not found")
        return self.ctx.groups.find(named[0]) if named else None

    def _project(self, request: Request, person: Optional[Caller]) -> AppContext:
        """The project of that group, else the server's own.

        Raises:
            NotFound: No such group, or the person has no role in it: the same answer
            Unavailable: It can't be opened
        """
        group_id = self._group(request)
        if group_id is None:
            return self.ctx
        if person is not None and person.role_in(group_id) is None and person.run_id is None:
            raise NotFound("Not found")
        return self.ctx.groups.open(group_id)

    def _confirmed(self, find: Callable[[], Caller], request: Request) -> Caller:
        """Whom ``find`` finds, confirmed if a token is sent besides, which has to be theirs and
        not limited."""
        person = find()
        if CONFIRM_HEADER not in request.headers:
            return person
        try:
            token = self.ctx.access.authenticate(request.headers[CONFIRM_HEADER].strip())
        except Unauthorized as e:
            raise ConfirmationNeeded(e.message) from e
        if token.user_id != person.user_id or token.limited:
            raise ConfirmationNeeded("This isn't a token of yours without limits")
        return replace(person, confirmed=True, confirmed_with=token.token_id)

    def _without_login(self, request: Request, mcp: bool) -> ASGIApp:
        """What answers with the login switched off: the app for this machine, and for the calls
        of runs, whose starter's rights count as ever; a worker may be on another machine."""
        header = request.headers.get("authorization", "")
        if mcp and header.partition(" ")[2].strip().startswith(RUN_TOKEN_PREFIX):

            async def as_starter(scope: Scope, receive: Receive, send: Send) -> None:
                again = partial(self._bearer, request, header, True)
                try:
                    person = replace(await run_in_threadpool(again), again=again)
                    ctx = await run_in_threadpool(self._project, request, person)
                except (Unauthorized, NotFound, Unavailable) as e:
                    await _refuse(e)(scope, receive, send)
                    return
                scope[PROJECT] = ctx
                with acting_as(person), logged_for(ctx):
                    await self.app(scope, receive, send)

            return as_starter
        # nginx passes requests on with HTTP/1.0 unless told otherwise; no browser uses it
        if not is_local(request) or request.scope.get("http_version") == "1.0":
            error = "This Studio runs without a login (--no-login): only for this machine"
            return _refuse(Forbidden(error))

        async def in_project(scope: Scope, receive: Receive, send: Send) -> None:
            try:
                ctx = await run_in_threadpool(self._project, request, None)
            except (NotFound, Unavailable) as e:
                await _refuse(e)(scope, receive, send)
                return
            scope[PROJECT] = ctx
            with logged_for(ctx):
                await self.app(scope, receive, send)

        return in_project

    def _how(self, request: Request, mcp: bool) -> Optional[Callable[[], Caller]]:
        """How to find out who sent the request; None if it doesn't say."""
        by_proxy = None if mcp else request.scope.get(PROXY_USER)
        header = request.headers.get("authorization")
        # Next to the proxy's header, another scheme than ours is the proxy's own login
        if header is not None and (by_proxy is None or header.lower().startswith("bearer ")):
            return partial(self._bearer, request, header, mcp)
        if mcp:
            return None
        if by_proxy is not None:
            return partial(self.ctx.access.by_name, by_proxy)
        session_id = session_cookie(request, self.ctx.access.studio_id())
        return partial(self.ctx.access.session, session_id) if session_id else None

    def _bearer(self, request: Request, header: str, mcp: bool) -> Caller:
        """:func:`bearer` for the request's group. Without a valid token, the answer is the same
        whether there is such a group or not."""
        if not mcp:
            return bearer(self.ctx, header)
        if header.partition(" ")[2].strip().startswith(RUN_TOKEN_PREFIX):
            try:  # the group's own store has the tokens of its runs
                group_id = self._group(request)
                ctx = self.ctx.groups.open(group_id) if group_id else self.ctx
            except (NotFound, Unavailable) as e:
                raise Unauthorized(NO_RUN_TOKEN) from e
            return bearer(ctx, header, mcp)
        person = bearer(self.ctx, header)
        person.check("list_workflows", self._group(request) or self.ctx.group)
        return replace(person, mcp=True)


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
    status = {NotFound: 404, Unavailable: 503}.get(type(error), 403)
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
        with _place(scope):
            await self._answer(scope, receive, send)

    async def _answer(self, scope: Scope, receive: Receive, send: Send) -> None:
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
            again = partial(bearer, self.ctx, header, True)
            person = replace(await run_in_threadpool(again), again=again)
            await run_in_threadpool(self.ctx.access.uses.of, person)
        except (Unauthorized, NotFound) as e:
            await _refuse(e)(scope, receive, send)
            return
        with acting_as(person), used_by(self.ctx.access.uses, person):
            await self.app(scope, receive, send)
