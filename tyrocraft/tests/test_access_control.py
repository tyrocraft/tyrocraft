"""Every way into the Studio asks who it is and what they may do: each route, each tool of the
MCP server, live streams, and the servers without a login."""

import json
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx
import pytest

pytest.importorskip("starlette")

from fastapi.routing import APIRoute  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, roles, run_tokens, runs  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.dry_run import full_instance  # noqa: E402
from tyrocraft.interfaces.api import ROUTERS  # noqa: E402
from tyrocraft.interfaces.api import events as events_api  # noqa: E402
from tyrocraft.interfaces.client import HttpClient, tokens  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_run_starters import SUMMARY  # noqa: E402
from tyrocraft.tests.test_studio_mcp import HEADERS, INITIALIZE, serving  # noqa: E402

ROUTES: List[Tuple[str, str, str]] = [
    (method, re.sub(r"\{[^}]+\}", "x", route.path), route.name)
    for router in ROUTERS
    for route in router.routes
    if isinstance(route, APIRoute)
    for method in route.methods
    if route.name not in roles.WITHOUT_LOGIN
]
WORKFLOW = "prebuilt:templates/single_task_summary.json"


@pytest.fixture
def app(tmp_path: Path, monkeypatch: Any) -> Iterator[Any]:
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 0.0)
    (tmp_path / "workflows").mkdir()
    (tmp_path / "studio.json").write_text('{"store": "s.sqlite", "workflows": "workflows"}')
    studio = create_app(settings_path=tmp_path / "studio.json", login=True)
    access.add_user(studio.state.ctx, "boss", "super_admin")
    yield studio
    studio.state.ctx.close()


def _headers(app: Any, role: str, **limits: Any) -> Dict[str, str]:
    """The headers of a new user with ``role`` in the group (``none``: without one)."""
    ctx: AppContext = app.state.ctx
    name = f"{role}{len(ctx.access.users())}"
    access.add_user(ctx, name, None if role == "none" else role)
    token = access.create_token(ctx, "t", name, **limits).token
    return {"authorization": f"Bearer {token}"}


def test_every_route_asks_for_a_login_and_a_role(app: Any) -> None:
    http = TestClient(app, raise_server_exceptions=False)
    by_role = {role: _headers(app, role) for role in ("none", *roles.GROUP_ROLES, "super_admin")}
    ranks = list(by_role)
    for method, path, name in ROUTES:
        needed = roles.needed_role(name)
        assert http.request(method, path, json={}).status_code == 401, path
        wrong = {"authorization": "Bearer tyro_wrong"}
        assert http.request(method, path, json={}, headers=wrong).status_code == 401, path
        for role, headers in by_role.items():
            if name in ("browse", "copy_store") and role == "super_admin":
                continue  # works on this machine's files
            answer = http.request(method, path, json={}, headers=headers)
            text = answer.text if "event-stream" not in str(answer.headers) else ""
            if needed == roles.ANYONE or ranks.index(role) >= ranks.index(needed):
                assert answer.status_code != 401 and "needs the role" not in text, (role, path)
            elif role == "none":
                assert (answer.status_code, answer.json()) == (404, {"error": "Not found"}), path
            else:
                assert answer.status_code == 403 and needed in text, (role, path)


def test_what_needs_no_login(app: Any) -> None:
    http = TestClient(app)
    for path in ("/", "/app.js", "/health", "/api/session"):
        assert http.get(path).status_code == 200, path
    refused = http.get("/openapi.json")
    assert refused.status_code == 401 and refused.headers["www-authenticate"] == "Bearer"
    assert "TYROCRAFT_TOKEN" in refused.json()["error"]
    for path in ("//api/runs", "/api/../api/runs", "/API/runs", "/api%2fruns", "/x/../api/runs"):
        assert "runs" not in http.get(path).text or http.get(path).status_code != 200, path


def test_a_mounted_studio_asks_too(app: Any) -> None:
    from starlette.applications import Starlette
    from starlette.routing import Mount

    http = TestClient(Starlette(routes=[Mount("/studio", app)]))
    assert http.get("/studio/api/runs").status_code == 401
    assert http.get("/studio/openapi.json").status_code == 401


def _tool_calls(url: str, headers: Dict[str, str]) -> Dict[str, Tuple[bool, bool, str]]:
    """What each tool of ``/mcp?tools=all`` answers, called with made up arguments:
    whether it only reads, whether it failed, and its text."""

    def ask(method: str, params: Any) -> Any:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        sent = {**HEADERS, **headers}
        answer = httpx.post(f"{url}/mcp?tools=all", json=body, headers=sent, timeout=60)
        assert answer.status_code == 200, answer.text
        data = answer.text.partition("data: ")[2] or answer.text
        return json.loads(data)["result"]

    found = {}
    for tool in ask("tools/list", {})["tools"]:
        given = full_instance(tool["inputSchema"])
        result = ask("tools/call", {"name": tool["name"], "arguments": given})
        reads = tool["annotations"]["readOnlyHint"]
        text = " ".join(part.get("text", "") for part in result["content"])
        found[tool["name"]] = reads, bool(result.get("isError")), text
    return found


def test_every_mcp_tool_asks_for_a_role(app: Any, monkeypatch: Any) -> None:
    with serving(app, monkeypatch) as url:

        def status(headers: Dict[str, str]) -> int:
            sent = {**HEADERS, **headers}
            return httpx.post(f"{url}/mcp", json=INITIALIZE, headers=sent).status_code

        assert status({}) == 401
        assert status({"authorization": "Bearer tyro_x"}) == 401
        assert status(_headers(app, "none")) == 404
        viewer = _tool_calls(url, _headers(app, "viewer"))
        limited = _tool_calls(url, _headers(app, "super_admin", max_role="viewer"))
    assert len(viewer) > 15 and set(viewer) == set(limited)
    for found in (viewer, limited):
        for name, (reads, failed, _) in found.items():
            if not reads:  # a validation error comes before, so only that nothing was done
                assert failed, name
        refused = {name for name, (_, _, text) in found.items() if "needs the role" in text}
        assert {"save_workflow", "execute_workflow", "cancel_execution"} <= refused


def test_a_viewer_reads_every_page_and_changes_nothing(app: Any) -> None:
    http = TestClient(app, headers=_headers(app, "viewer"))
    for path in ("runs", "workflows", "schedules", "analytics/workflows", "escalations", "schemas"):
        assert http.get(f"/api/{path}").status_code == 200, path
    assert http.get("/api/settings").status_code == 200
    assert http.get("/api/events").status_code == 200
    assert http.put("/api/settings", json={}).status_code == 403
    assert "creator" in http.get("/api/logs").json()["error"]


def test_an_open_stream_ends_with_the_role(app: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 60.0)
    monkeypatch.setattr(events_api, "RECHECK_SECONDS", 0.3)
    headers = _headers(app, "viewer")
    [name] = [u["name"] for u in app.state.ctx.access.users() if u["name"].startswith("viewer")]
    with serving(app, monkeypatch) as url:
        with httpx.stream("GET", f"{url}/api/events", headers=headers, timeout=20) as stream:
            lines = stream.iter_lines()
            assert next(lines).startswith("retry")
            started = time.monotonic()
            access.set_role(app.state.ctx, name, "none")
            assert not [line for line in lines if line]
            assert time.monotonic() - started < 10
        assert httpx.get(f"{url}/api/events", headers=headers).status_code == 404


def test_names_come_from_the_login(app: Any) -> None:
    http = TestClient(app, headers=_headers(app, "creator"))
    me = http.get("/api/session").json()["name"]
    given = http.get(f"/api/workflows/{WORKFLOW}").json()["run"]["input"]
    http.post("/api/runs", json={"file": WORKFLOW, "input": given, "dry_run": True})

    def dismiss(responder: Any) -> Any:
        body = {"workflow_id": "w", "about": "a", "kind": "k", "source": "rules"}
        return http.post("/api/decisions/show-again", json={**body, "responder": responder})

    for other in ("boss", "mcp", "mcp:claude"):
        refused = dismiss(other)
        assert refused.status_code == 403 and me in refused.json()["error"]
    for own in (me, me.upper(), "", None):
        assert dismiss(own).status_code != 403, own
    ctx: AppContext = app.state.ctx
    person = ctx.access.person(ctx.access.user(me)["user_id"])
    with roles.acting_as(replace(person, mcp=True)):
        assert roles.signed("mcp") == me
        assert roles.signed("mcp:claude", proposal=True) == "mcp:claude"
        assert roles.signed(None) == me


@pytest.mark.parametrize(
    "flags",
    [
        ["--no-login", "--host", "0.0.0.0"],
        ["--no-login", "--allowed-host", "studio.lan"],
        ["--no-logn"],
        ["--no-login=yes"],
    ],
)
def test_a_wrong_no_login_starts_nothing(tmp_path: Path, monkeypatch: Any, flags: Any) -> None:
    monkeypatch.setattr("uvicorn.run", lambda *args, **options: pytest.fail("it started"))
    with pytest.raises(SystemExit) as ended:
        cli.main(["studio", "--store", str(tmp_path / "s.sqlite"), *flags])
    assert ended.value.code == 2


def test_no_login_after_the_command_only(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--no-login", "studio"])


def test_without_a_login_only_this_machine_is_served(tmp_path: Path) -> None:
    app = create_app(tmp_path / "s.sqlite", login=False)
    assert TestClient(app).get("/api/users").status_code == 200
    for headers in ({"x-forwarded-for": "10.0.0.9"}, {"host": "10.0.0.1:8765"}, {"via": "1.1 x"}):
        refused = TestClient(app).get("/api/runs", headers=headers)
        assert refused.status_code == 403 and "--no-login" in refused.json()["error"]
    far = TestClient(app, client=("10.0.0.9", 1))
    assert far.get("/api/runs").status_code == 403


def test_nginx_without_forwarded_headers_is_noticed(tmp_path: Path, monkeypatch: Any) -> None:
    """Its default: HTTP/1.0, the upstream's name as host, and no word about the client."""
    import socket
    from urllib.parse import urlsplit

    app = create_app(tmp_path / "s.sqlite", login=False)
    with serving(app, monkeypatch) as url:
        address = urlsplit(url)
        with socket.create_connection((address.hostname, address.port), 5) as raw:  # type: ignore[arg-type]
            raw.sendall(f"GET /api/runs HTTP/1.0\r\nHost: {address.netloc}\r\n\r\n".encode())
            assert b" 403 " in raw.recv(200)


def test_without_a_login_mcp_is_for_this_machine_and_runs(tmp_path: Path, monkeypatch: Any) -> None:
    app = create_app(tmp_path / "s.sqlite", login=False)
    ctx: AppContext = app.state.ctx
    access.add_user(ctx, "vera", "viewer")
    ctx.run_worker = False
    with roles.acting_as(ctx.access.person(ctx.access.user("vera")["user_id"])):
        run_id = runs.start_run(ctx, WORKFLOW, SUMMARY, dry_run=True)
    job = ctx.run_store().find_one("jobs", {"run_id": run_id})
    assert job is not None
    monkeypatch.setattr(app.state.ctx, "worker", lambda: None)  # it stays queued
    token = {
        "authorization": f"Bearer {run_tokens.issue(ctx, run_id, job['spec']['starter'])}",
        "x-forwarded-for": "10.0.0.9",  # a worker of another machine
    }
    with serving(app, monkeypatch) as url:

        def status(**headers: str) -> int:
            sent = {**HEADERS, **headers}
            return httpx.post(f"{url}/mcp", json=INITIALIZE, headers=sent).status_code

        assert status() == 200
        assert status(**{"x-forwarded-for": "8.8.8.8"}) == status(host="evil.example") == 403
        assert status(**token) == 200
        assert status(authorization="Bearer tyrorun_wrong") == 401
        refused = _tool_calls(url, token)["save_workflow"]
    assert refused[1] and "needs the role creator, and vera" in refused[2]


def _expiry(ctx: AppContext, token: str, hours: Optional[float] = None) -> Any:
    """When the token expires, or for comparison the time in some hours."""
    if hours is not None:
        return access.now() + timedelta(hours=hours)
    store = ctx.access.store()
    assert store is not None
    found = store.find_one("tokens", {"hash": access.digest(token)})
    assert found is not None
    return datetime.fromisoformat(found["expires_at"])


def test_commands_find_their_token(app: Any, tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(tokens.TOKEN_VARIABLE, raising=False)
    ctx = app.state.ctx
    with serving(app, monkeypatch) as url:
        with HttpClient(url) as client, pytest.raises(Exception, match="TYROCRAFT_TOKEN"):
            client.list_runs()
        tokens.keep_token(url, access.renew_local_token(ctx, url))
        [file] = (tmp_path / "config").rglob("*.json")
        assert file.stat().st_mode & 0o077 == 0 and file.parent.stat().st_mode & 0o077 == 0
        with HttpClient(url.replace("127.0.0.1", "localhost")) as client:
            assert client.list_users().users
        monkeypatch.setenv(tokens.TOKEN_VARIABLE, _headers(app, "viewer")["authorization"][7:])
        with HttpClient(url) as client, pytest.raises(Exception, match="super_admin"):
            client.list_users()
    monkeypatch.delenv(tokens.TOKEN_VARIABLE)
    assert tokens.token_for("http://elsewhere.example:8765") is None
    assert tokens.token_for(url.replace("http://", "https://")) is None
    kept = tokens.token_for(url)
    access.renew_local_token(ctx, "http://127.0.0.1:1")  # another Studio of the project
    assert _expiry(ctx, kept) > _expiry(ctx, kept, hours=48)
    access.renew_local_token(ctx, url)
    assert _expiry(ctx, kept) < _expiry(ctx, kept, hours=2)
    assert ctx.access.authenticate(kept).super_admin  # a command may still be using it


def test_mcp_over_http_takes_personal_tokens(app: Any) -> None:
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    from tyrocraft.interfaces.guard import TokenGuard

    async def who(scope: Any, receive: Any, send: Any) -> None:
        assert Request(scope)
        await JSONResponse(roles.caller().name)(scope, receive, send)

    http = TestClient(TokenGuard(who, "server", app.state.ctx))
    assert http.get("/").status_code == 401
    assert http.get("/", headers=_headers(app, "none")).status_code == 404
    assert http.get("/", headers=_headers(app, "viewer")).json().startswith("viewer")
    assert http.get("/", headers={"authorization": "Bearer server"}).status_code == 200
    assert TestClient(TokenGuard(who, None, app.state.ctx)).get("/").status_code == 401
    assert TestClient(TokenGuard(who, None, None, open_to_all=True)).get("/").status_code == 200
