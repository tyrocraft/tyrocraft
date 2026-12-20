"""The response models: every JSON response is described in OpenAPI, and the
bodies the API really sends (the client contract over HTTP) match them."""

import json
from typing import Any, Callable, Dict, Iterator, Optional, Type

import pytest

pytest.importorskip("fastapi")

from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from agent_framework.application.errors import Conflict, Unavailable  # noqa: E402
from agent_framework.interfaces.api import ROUTERS  # noqa: E402
from agent_framework.interfaces.client import Client, HttpClient  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.client_contract import ClientContract, Project  # noqa: E402

STREAMS = {"/api/events", "/api/runs/{run_id}/events"}


def response_model(route: APIRoute, status: int) -> Optional[Type[BaseModel]]:
    """The model documenting the route's ``status`` response, if any."""
    model = route.responses.get(status, {}).get("model") or route.response_model
    return model if isinstance(model, type) and issubclass(model, BaseModel) else None


def test_openapi_describes_every_json_response(tmp_path):
    app = create_app(tmp_path / "status.json", schedule_interval_seconds=None)
    spec = TestClient(app).get("/openapi.json").json()
    schemas = spec["components"]["schemas"]
    for router in ROUTERS:
        for route in router.routes:
            if not isinstance(route, APIRoute) or route.path in STREAMS:
                continue
            path = route.path_format.replace(":path", "")
            for method in route.methods:
                responses = spec["paths"][path][method.lower()]["responses"]
                status = str(route.status_code or 200)
                schema = responses[status]["content"]["application/json"]["schema"]
                name = schema["$ref"].rsplit("/", 1)[-1]
                assert schemas[name]["properties"], (method, path)


def checking(app: Callable[..., Any]) -> Callable[..., Any]:
    """``app`` validating each successful JSON body against its route's response model."""

    async def wrapper(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        status, body = 0, bytearray()

        async def recording(message: Dict[str, Any]) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
            await send(message)

        await app(scope, receive, recording)
        route = scope.get("route")
        if scope["type"] != "http" or not isinstance(route, APIRoute) or route.path in STREAMS:
            return
        if 200 <= status < 300 and route.path.startswith("/api"):
            model = response_model(route, status)
            assert model is not None, f"no response model for {route.path} {status}"
            model.model_validate(json.loads(body))

    return wrapper


class TestResponsesMatchTheirModels(ClientContract):
    """The client contract over HTTP, every response body checked against its model."""

    equivalent_errors = {Unavailable: Conflict}

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        app = create_app(**project.options, schedule_interval_seconds=None)
        with TestClient(checking(app)) as http, HttpClient(http=http) as client:
            yield client
