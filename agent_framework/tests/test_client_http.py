"""``HttpClient`` and ``AsyncHttpClient`` pass the client contract against a Studio app
in-process."""

import asyncio
from typing import Iterator

import httpx
import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework.application.errors import (  # noqa: E402
    ApplicationError,
    Conflict,
    Unavailable,
)
from agent_framework.interfaces.client import (  # noqa: E402
    AsyncClient,
    AsyncHttpClient,
    Client,
    HttpClient,
)
from agent_framework.interfaces.client.protocol import _segment  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.client_contract import (  # noqa: E402
    ClientContract,
    Project,
    Synced,
    synced,
)


class TestHttpClient(ClientContract):
    equivalent_errors = {Unavailable: Conflict}  # both are 409

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        app = create_app(**project.options, schedule_interval_seconds=None)
        with TestClient(app) as http, HttpClient(http=http) as client:
            yield client


class TestAsyncHttpClient(ClientContract):
    equivalent_errors = {Unavailable: Conflict}  # both are 409

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        app = create_app(**project.options, schedule_interval_seconds=None)

        def make() -> AsyncHttpClient:
            transport = httpx.ASGITransport(app=app)
            return AsyncHttpClient(
                http=httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1")
            )

        with TestClient(app), synced(make) as client:  # TestClient runs the app's lifespan
            yield client

    def test_is_an_async_client(self, client: Synced) -> None:
        assert isinstance(client.wrapped, AsyncClient)


def test_needs_either_a_base_url_or_an_http_client() -> None:
    with pytest.raises(ValueError):
        HttpClient()
    with pytest.raises(ValueError):
        HttpClient("http://127.0.0.1:1", http=httpx.Client())
    with HttpClient("http://127.0.0.1:8000") as client:
        assert str(client.http.base_url) == "http://127.0.0.1:8000"


def test_paths_keep_dot_segments_and_escape_the_rest() -> None:
    assert _segment("../a b.json", path=True) == "%2E%2E/a%20b.json"
    assert _segment("a/b") == "a%2Fb"


def test_other_errors_raise_application_error() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/runs":
            return httpx.Response(500, text="boom")
        return httpx.Response(415, json={"error": "JSON only", "hint": "x"})

    http = httpx.Client(base_url="http://studio", transport=httpx.MockTransport(respond))
    with HttpClient(http=http) as client:
        with pytest.raises(ApplicationError, match="boom"):
            client.list_runs()
        with pytest.raises(ApplicationError, match="JSON only") as error:
            client.list_workflows()
        assert type(error.value) is ApplicationError and error.value.details == {"hint": "x"}


def test_async_client_needs_either_a_base_url_or_an_http_client() -> None:
    with pytest.raises(ValueError):
        AsyncHttpClient()
    client = AsyncHttpClient("http://127.0.0.1:8000")
    assert str(client.http.base_url) == "http://127.0.0.1:8000"


async def _async_errors() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(415, json={"error": "JSON only", "hint": "x"})

    http = httpx.AsyncClient(base_url="http://studio", transport=httpx.MockTransport(respond))
    async with AsyncHttpClient(http=http) as client:
        with pytest.raises(ApplicationError, match="JSON only") as error:
            await client.list_workflows()
        assert type(error.value) is ApplicationError and error.value.details == {"hint": "x"}
    assert http.is_closed


def test_async_client_raises_the_errors_of_the_sync_one() -> None:
    asyncio.run(_async_errors())
