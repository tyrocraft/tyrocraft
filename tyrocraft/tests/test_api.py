"""The FastAPI app: OpenAPI description, error shape, request models."""

import asyncio
import json

import pytest

pytest.importorskip("fastapi")

from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tyrocraft.application.models import StartRunRequest  # noqa: E402
from tyrocraft.interfaces.api import ROUTERS  # noqa: E402
from tyrocraft.interfaces.api.base import validation_error  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "status.json", schedule_interval_seconds=None)


def test_openapi_describes_every_route(app):
    paths = TestClient(app).get("/openapi.json").json()["paths"]
    routes = [r for router in ROUTERS for r in router.routes if isinstance(r, APIRoute)]
    assert (
        len(routes) == 86
    )  # those of the Starlette app it replaced, 2 streams, 3 logs, models, tools, MCP servers, decisions, extra checks, 2 for BPMN, 5 for groups, 15 for users, tokens and the login, 2 to move settings
    for route in routes:
        path = route.path_format.replace(":path", "")
        for method in route.methods:
            operation = paths[path][method.lower()]
            assert operation["summary"] and operation["description"], route.path
            if method in ("POST", "PUT"):
                assert "application/json" in operation["requestBody"]["content"], route.path


def test_openapi_documents_request_and_response_models(app):
    paths = TestClient(app).get("/openapi.json").json()["paths"]
    start = paths["/api/runs"]["post"]
    schema = start["requestBody"]["content"]["application/json"]["schema"]
    assert {"file", "definition", "dry_run"} <= set(schema["properties"])
    assert "202" in start["responses"]


def test_start_run_request_is_strict():
    assert StartRunRequest.model_validate({"file": "a.json"}).input == {}
    for wrong in ({"file": 1}, {"file": "a.json", "dry_run": "yes"}, {"file": "a", "input": None}):
        with pytest.raises(ValueError):
            StartRunRequest.model_validate(wrong)


def test_request_validation_errors_use_the_error_shape():
    error = RequestValidationError([{"loc": ("query", "x"), "msg": "Field required"}])
    response = asyncio.run(validation_error(None, error))  # type: ignore[arg-type]
    assert response.status_code == 400
    assert json.loads(response.body) == {
        "error": "The request is not valid",
        "errors": ["query.x: Field required"],
    }
