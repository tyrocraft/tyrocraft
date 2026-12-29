"""``HttpClient`` and ``AsyncHttpClient``: the
:class:`~tyrocraft.interfaces.client.protocol.Client` and
:class:`~tyrocraft.interfaces.client.protocol.AsyncClient` protocols over
the Studio REST API, on :mod:`httpx`."""

import json
import os
import re
from ipaddress import ip_address
from typing import Any, Dict, Generator, Optional, Type, TypeVar
from urllib.parse import unquote

import httpx
from pydantic import BaseModel

from tyrocraft.application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unauthorized,
    Unavailable,
)
from tyrocraft.interfaces.client.protocol import AsyncClient, Call, Client
from tyrocraft.interfaces.client.tokens import LOOPBACK, TOKEN_VARIABLE, kept_token

# Error status -> error class, the inverse of ``interfaces.api.base.ERROR_STATUS``. 409 is both
# ``Conflict`` and ``Unavailable`` there; it comes back as ``Conflict``.
ERRORS: Dict[int, Type[ApplicationError]] = {
    400: BadRequest,
    401: Unauthorized,
    403: Forbidden,
    404: NotFound,
    409: Conflict,
    422: Invalid,
}

#: What to do if the token that the Studio keeps for commands isn't enough
KEPT_IS_LIMITED = (
    ". The token that tyrocraft studio keeps for your commands is an admin's at most: run the "
    f"command on the project itself, without --server, or set {TOKEN_VARIABLE} to a token of a "
    "super admin without limits"
)

M = TypeVar("M", bound=BaseModel)


def _arguments(call: Call[Any]) -> Dict[str, Any]:
    """The :meth:`httpx.Client.request` arguments of ``call`` after method and path."""
    content = json.dumps(call.body) if call.body is not None else call.content
    return {
        "params": {k: v for k, v in (call.params or {}).items() if v is not None},
        "content": None if content is None else content.encode("utf-8"),
        "headers": {"Content-Type": "application/json"} if content is not None else None,
    }


def _result(call: Call[M], response: httpx.Response) -> M:
    """The response body as ``call``'s model, or the error it stands for raised."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.is_success and call.download:  # the file itself, named in Content-Disposition
        found = re.search(
            r"filename\*=UTF-8''([^;]+)", response.headers.get("content-disposition", "")
        )
        name = unquote(found.group(1)) if found else ""
        return call.model.model_validate({"name": name, "content": response.text})
    if response.is_success:
        return call.model.model_validate(data if isinstance(data, dict) else {})
    if not isinstance(data, dict):
        raise ApplicationError(response.text or response.reason_phrase)
    message = str(data.pop("error", response.reason_phrase))
    errors = data.pop("errors", None)
    error = ERRORS.get(response.status_code, ApplicationError)
    if data.get("limited") and _sent_the_kept_token(response.request):
        message += KEPT_IS_LIMITED
    raise error(message, errors=errors, details=data or None)


def _sent_the_kept_token(request: httpx.Request) -> bool:
    kept = kept_token(str(request.url))
    return bool(kept) and request.headers.get("Authorization") == f"Bearer {kept}"


def _unreachable(url: httpx.URL, call: Call[Any], error: httpx.TransportError) -> Unavailable:
    """Why no answer came. A connection that failed carried nothing; after that, what the
    request asked for may have happened."""
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return Unavailable(
            f"No Studio answers at {url}: start it with tyrocraft studio, or check the "
            f"address ({error or type(error).__name__})"
        )
    message = f"The Studio at {url} didn't answer: {error or type(error).__name__}"
    if call.method != "GET":
        message += ". The request may have been carried out: look before you repeat it"
    return Unavailable(message)


def _options(
    base_url: str, timeout: float, token: Optional[str], group: Optional[str]
) -> Dict[str, Any]:
    url = httpx.URL(base_url)
    # By this name, people find it among the programs that use their tokens
    options: Dict[str, Any] = {"timeout": timeout, "headers": {"User-Agent": "tyrocraft"}}
    if token := token or os.environ.get(TOKEN_VARIABLE, "").strip():
        options["headers"]["Authorization"] = f"Bearer {token}"
    elif not url.userinfo:  # else httpx sends that
        url = _address(url)
        options["auth"] = _KeptToken(str(url))
    options["base_url"] = url
    if _on_this_computer(url.host):  # no proxy of the environment gets the token
        options["mounts"] = {f"all://{url.netloc.decode()}": None}
    if group is not None:
        options["params"] = {"group": group}  # sent with every request
    return options


def _on_this_computer(host: str) -> bool:
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


def _address(url: httpx.URL) -> httpx.URL:
    """``url``, with the address of the Studio that keeps a token instead of ``localhost``: at the
    other address of that name, a program of somebody else may listen."""
    if url.host == "localhost" and not kept_token(str(url)):
        for host in LOOPBACK:
            if kept_token(str(there := url.copy_with(host=host))):
                return there
    return url


class _KeptToken(httpx.Auth):
    """Sends the kept token for the Studio at ``url`` as it is with each request: it is renewed
    while a client is open, such as ``tyrocraft mcp --server``."""

    def __init__(self, url: str) -> None:
        self.url = url

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if "Authorization" not in request.headers and (token := kept_token(self.url)):
            request.headers["Authorization"] = f"Bearer {token}"
        yield request


class HttpClient(Client):
    """Every Studio operation, as a request to a running Studio's REST API.

    Args:
        base_url: The Studio's address, e.g. ``http://127.0.0.1:8000``
        http: The :class:`httpx.Client` to send requests with instead (its
            ``base_url`` applies), e.g. Starlette's ``TestClient`` for an
            in-process app; :meth:`close` closes it
        timeout: Seconds to wait for a response, when ``http`` isn't given
        token: The personal token to send, with ``base_url``; default: that of
            ``TYROCRAFT_TOKEN``, else the one that the Studio keeps (:mod:`~.tokens`)
        group: The group whose project to work on, with ``base_url``; default: the server's own

    Raises:
        ValueError: Neither or both of ``base_url`` and ``http`` are given
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        http: Optional[httpx.Client] = None,
        timeout: float = 30.0,
        token: Optional[str] = None,
        group: Optional[str] = None,
    ) -> None:
        if (base_url is None) == (http is None):
            raise ValueError("Give either base_url or http")
        self.http = http or httpx.Client(**_options(base_url or "", timeout, token, group))

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def send(self, call: Call[M]) -> M:
        """The result of ``call``: its response parsed into its model."""
        try:
            response = self.http.request(call.method, call.path, **_arguments(call))
        except httpx.TransportError as e:
            raise _unreachable(self.http.base_url, call, e) from e
        return _result(call, response)


class AsyncHttpClient(AsyncClient):
    """Every Studio operation as a coroutine, a request to a running Studio's REST API.

    Args:
        base_url: The Studio's address, e.g. ``http://127.0.0.1:8000``
        http: The :class:`httpx.AsyncClient` to send requests with instead (its
            ``base_url`` applies), e.g. one on :class:`httpx.ASGITransport` for an
            in-process app; :meth:`close` closes it
        timeout: Seconds to wait for a response, when ``http`` isn't given
        token: The personal token to send, with ``base_url``; default: that of
            ``TYROCRAFT_TOKEN``, else the one that the Studio keeps (:mod:`~.tokens`)
        group: The group whose project to work on, with ``base_url``; default: the server's own

    Raises:
        ValueError: Neither or both of ``base_url`` and ``http`` are given
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        http: Optional[httpx.AsyncClient] = None,
        timeout: float = 30.0,
        token: Optional[str] = None,
        group: Optional[str] = None,
    ) -> None:
        if (base_url is None) == (http is None):
            raise ValueError("Give either base_url or http")
        self.http = http or httpx.AsyncClient(**_options(base_url or "", timeout, token, group))

    async def __aenter__(self) -> "AsyncHttpClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await self.http.aclose()

    async def send(self, call: Call[M]) -> M:
        """The result of ``call``: its response parsed into its model."""
        try:
            response = await self.http.request(call.method, call.path, **_arguments(call))
        except httpx.TransportError as e:
            raise _unreachable(self.http.base_url, call, e) from e
        return _result(call, response)
