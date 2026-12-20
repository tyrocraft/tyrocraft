"""The :class:`Client` protocol and its async twin :class:`AsyncClient`;
:class:`LocalClient` / :class:`AsyncLocalClient` run the use cases in-process,
:class:`HttpClient` / :class:`AsyncHttpClient` call a running Studio's REST API."""

from typing import TYPE_CHECKING, Tuple

from agent_framework.interfaces.client.http import AsyncHttpClient, HttpClient
from agent_framework.interfaces.client.local import AsyncLocalClient, LocalClient
from agent_framework.interfaces.client.protocol import AsyncClient, Client, Record

__all__ = [
    "AsyncClient",
    "AsyncHttpClient",
    "AsyncLocalClient",
    "Client",
    "HttpClient",
    "LocalClient",
    "Record",
]

if TYPE_CHECKING:  # mypy checks that each client implements its protocol

    def _implements(
        local: LocalClient,
        http: HttpClient,
        async_local: AsyncLocalClient,
        async_http: AsyncHttpClient,
    ) -> Tuple[Client, Client, AsyncClient, AsyncClient]:
        return local, http, async_local, async_http
