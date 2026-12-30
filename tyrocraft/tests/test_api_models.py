"""The response models: every JSON route validates its response against a model,
which OpenAPI describes, and the client contract over HTTP reaches every JSON
route with bodies that match their models."""

import json
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Type

import pytest

pytest.importorskip("fastapi")

from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from tyrocraft import cli
from tyrocraft.application.access import add_user, login_link  # noqa: E402
from tyrocraft.application.errors import Conflict, Unavailable  # noqa: E402
from tyrocraft.interfaces.api import ROUTERS  # noqa: E402
from tyrocraft.interfaces.client import Client, HttpClient  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.client_contract import ClientContract, Project  # noqa: E402
from tyrocraft.tests.test_evaluation import Model

#: Routes that answer with something else than a JSON model: event streams and a download
STREAMS = {"/api/events", "/api/runs/{run_id}/events", "/api/workflows/{file:path}/export"}


#: The JSON routes the client contract reached over HTTP
REACHED: Set[str] = set()


def json_routes() -> List[APIRoute]:
    """Every route with a JSON response (not the event streams)."""
    return [
        route
        for router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute) and route.path not in STREAMS
    ]


def response_model(route: APIRoute) -> Optional[Type[BaseModel]]:
    """The model the route validates its response against, if any."""
    model = route.response_model
    return model if isinstance(model, type) and issubclass(model, BaseModel) else None


def test_every_json_route_validates_its_response() -> None:
    for route in json_routes():
        assert response_model(route) is not None, route.path
        assert route.response_model_exclude_unset, route.path  # bodies keep their keys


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


def test_openapi_describes_every_request_body_with_a_model(tmp_path):
    """#304: every operation that takes a body names its request model in OpenAPI."""
    app = create_app(tmp_path / "status.json", schedule_interval_seconds=None)
    spec = TestClient(app).get("/openapi.json").json()
    for route in json_routes():
        path = route.path_format.replace(":path", "")
        for method in route.methods - {"GET", "DELETE"}:
            body = spec["paths"][path][method.lower()]["requestBody"]
            schema = body["content"]["application/json"]["schema"]
            for each in schema.get("anyOf", [schema]):
                assert each["title"].endswith(("Request", "Document")), (method, path)


@pytest.mark.parametrize(
    "path, document, status, error",
    [
        ("/api/runs/r1/cancel", {"responder": 5}, 422, "A responder name is required"),
        ("/api/runs/r1/cancel", [], 422, "A responder name is required"),
        ("/api/runs/r1/resume", [], 400, "The request is not valid"),
        ("/api/schedules", {"cron": "* * * * *", "x": 1}, 400, "Send a JSON object with some"),
        ("/api/schedules", [], 400, "Send a JSON object with some"),
        ("/api/escalations/e1/claim", [], 400, "The request is not valid"),
        ("/api/recommendations/w/dismiss", {"responder": "a"}, 400, "The request is not valid"),
        ("/api/recommendations/w/acknowledge", {"responder": 1}, 422, "A responder name"),
        ("/api/recommendations/w/other", {}, 404, "Unknown action 'other'"),
        ("/api/runs", {"file": 1}, 400, 'Send {"file"'),
    ],
)
def test_a_refused_body_keeps_its_error(tmp_path, path, document, status, error):
    app = create_app(tmp_path / "status.json", schedule_interval_seconds=None)
    response = TestClient(app).post(path, json=document)
    assert (response.status_code, response.json()["error"][: len(error)]) == (status, error)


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
            model = response_model(route)
            assert model is not None, f"no response model for {route.path} {status}"
            model.model_validate(json.loads(body))
            REACHED.add(f"{scope['method']} {route.path}")

    return wrapper


@pytest.mark.xdist_group("api_models")  # the fixture below needs the whole class
class TestResponsesMatchTheirModels(ClientContract):
    """The client contract over HTTP, every response body checked against its model."""

    equivalent_errors = {Unavailable: Conflict}

    @pytest.fixture(scope="class", autouse=True)
    @classmethod
    def every_json_route_is_reached(cls, request: pytest.FixtureRequest) -> Iterator[None]:
        """After the last test, if all of the class ran: they called every JSON route."""
        yield
        ran = {i.originalname for i in request.session.items if i.cls is cls}
        if ran == {name for name in dir(cls) if name.startswith("test_")}:
            routes = {f"{m} {route.path}" for route in json_routes() for m in route.methods}
            assert routes - REACHED == set()

    def test_a_browser_logs_in_and_out(self, tmp_path: Path) -> None:
        app = create_app(tmp_path / "s.sqlite", login=True)
        code = login_link(app.state.ctx, add_user(app.state.ctx, "alex").user.name).path[8:]
        http = TestClient(checking(app), headers={"origin": "http://127.0.0.1"})
        assert http.post("/api/session", json={"code": code}).json()["name"] == "alex"
        assert http.get("/api/session").json()["name"] == "alex"
        asked = {"claim_requests": True}
        assert http.put("/api/session", json=asked).json()["claim_requests"] is True
        until = http.get("/api/logins").json()["until"]
        assert http.post("/api/logins/seen", json={"until": until}).json()["logins"][0]["here"]
        assert http.delete("/api/session").json()["name"] is None
        code = login_link(app.state.ctx, "alex").path[8:]
        http.post("/api/session", json={"code": code})
        [login] = http.get("/api/logins").json()["logins"]
        assert http.delete(f"/api/logins/{login['login_id']}").json()["deleted"]

    def test_an_evaluation_is_started_and_deleted(self, tmp_path: Path) -> None:
        app = create_app(
            tmp_path / "s.sqlite", llm_client=Model(), default_model="m", run_worker=False
        )
        http, path = TestClient(checking(app)), "/api/analytics/evaluations"
        asked = {"runs": 32, "cases": ["support_ticket"], "repeat": 1}
        refused = http.post(path, json={**asked, "dry_run": True})
        assert refused.status_code == 400
        made = http.post(path, json=asked)
        assert made.status_code == 201
        one = f"{path}/{made.json()['evaluation_id']}"
        assert http.post(f"{one}/cancel", json={}).json()["status"] == "cancelled"
        assert http.get(one).json()["report"] is None
        assert http.post(f"{one}/continue", json={}).status_code == 400
        assert http.post(f"{one}/continue", json={"runs": 32}).json()["status"] == "queued"
        assert http.post(f"{one}/cancel", json={}).json()["status"] == "cancelled"
        assert http.delete(one).json() == {"deleted": True}
        assert http.get(path).json()["evaluations"] == []

    def test_groups_are_made_and_deleted(self, tmp_path: Path) -> None:
        pytest.importorskip("sqlcipher3")
        cli.main(["init", "--served", str(tmp_path / "p")])
        app = create_app(settings_path=tmp_path / "p" / "studio.json")
        http = TestClient(checking(app))
        made = http.post("/api/groups", json={"name": "hr"})
        assert made.status_code == 201 and made.json()["name"] == "hr"
        copy = {"file": "prebuilt:clarify_task.json", "to_group": "hr"}
        assert http.post("/api/workflow-copies", json=copy).json()["valid"]
        renamed = http.put("/api/groups/hr", json={"name": "people"}).json()
        assert renamed["group_id"] == made.json()["group_id"]
        confirm = {"confirm": "people"}
        assert http.post("/api/groups/people/delete", json=confirm).json()["deleted"]
        assert [g["name"] for g in http.get("/api/groups").json()["groups"]] == ["default"]
        app.state.ctx.close()

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        app = create_app(**project.options, schedule_interval_seconds=None)
        with TestClient(checking(app)) as http, HttpClient(http=http) as client:
            yield client
