"""``HttpClient`` passes the client contract against a Studio app in-process."""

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
from agent_framework.interfaces.client import Client, HttpClient  # noqa: E402
from agent_framework.interfaces.client.http import _segment  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.client_contract import ClientContract, Project  # noqa: E402


class TestHttpClient(ClientContract):
    equivalent_errors = {Unavailable: Conflict}  # both are 409

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        app = create_app(**project.options, schedule_interval_seconds=None)
        with TestClient(app) as http, HttpClient(http=http) as client:
            yield client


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
