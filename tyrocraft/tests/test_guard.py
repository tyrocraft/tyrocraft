"""Who may call the servers over HTTP, and which settings a request may change (#634, #607, #589)."""

from pathlib import Path
from typing import Any, Dict, Iterator, List
from unittest.mock import Mock

import pytest

pytest.importorskip("fastapi")

from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import context as context_module  # noqa: E402
from tyrocraft.application.access import add_user  # noqa: E402
from tyrocraft.application.project_settings import (  # noqa: E402
    StudioSettings,
    load_settings,
    save_settings,
)
from tyrocraft.interfaces.guard import HostGuard, TokenGuard, is_loopback  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402

KEY = "secret-key"


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """``(base_url, key)`` of every client the Studio builds."""
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("OTHER_SECRET", "other")
    built: List[Any] = []
    monkeypatch.setattr(context_module, "openai_client", lambda *a: built.append(a) or Mock())
    return built


@pytest.fixture
def settings_file(tmp_path: Path) -> Path:
    path = tmp_path / "studio.json"
    save_settings(path, StudioSettings(store="status.json", base_url="http://llm/v1"))
    (tmp_path / "mcp.json").write_text('{"mcpServers": {}}')
    return path


@pytest.fixture
def app(keys: List[Any], settings_file: Path) -> Any:
    return create_app(settings_path=settings_file, run_worker=False, login=True)


def _logged_in(app: Any) -> Dict[str, str]:
    """The headers of a super admin."""
    access = app.state.ctx.access
    name = f"boss{len(access.users())}"
    return {"authorization": f"Bearer {add_user(app.state.ctx, name, 'super_admin').token.token}"}


@pytest.fixture
def local(app: Any) -> Iterator[TestClient]:
    with TestClient(app, headers=_logged_in(app)) as client:
        yield client


@pytest.fixture
def remote(app: Any) -> TestClient:
    return TestClient(
        app,
        base_url="http://192.168.1.5:8765",
        client=("192.168.1.9", 5000),
        headers=_logged_in(app),
    )


def _put(client: TestClient, query: str = "", headers: Any = None, **changes: Any) -> Any:
    document: Dict[str, Any] = {**client.get("/api/settings").json()["settings"], **changes}
    return client.put(f"/api/settings{query}", json=document, headers=headers)


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "LocalHost:1", "[::1]:8765", "10.0.0.7"])
def test_known_hosts_are_served(local: TestClient, host: str) -> None:
    for path in ("/api/settings", "/"):
        assert local.get(path, headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8765", "localhost.evil.example", ""]
)
def test_a_foreign_host_is_refused(local: TestClient, host: str) -> None:
    for path in ("/api/settings", "/", "/openapi.json"):
        assert local.get(path, headers={"host": host}).status_code == 421


def test_no_request_makes_the_studio_read_another_variable(
    local: TestClient, remote: TestClient, keys: List[Any], settings_file: Path
) -> None:
    for client in (local, remote):
        response = _put(
            client, "?send_key=1", api_key_env="OTHER_SECRET", base_url="http://evil/v1"
        )
        assert response.status_code == 422 and set(response.json()["errors"]) == {"api_key_env"}
    assert keys == [("http://llm/v1", KEY)]
    assert load_settings(settings_file).api_key_env == "OPENAI_API_KEY"


def test_approvals_and_mcp_servers_change_only_on_the_machine(
    local: TestClient, remote: TestClient, settings_file: Path
) -> None:
    changes = {"unattended_tools": ["ledger/book"], "mcp": "mcp.json", "model_registry": "r.db"}
    (settings_file.parent / "r.db").write_text("{}")
    refused = _put(remote, **changes)
    assert refused.status_code == 422 and set(refused.json()["errors"]) == set(changes)
    for header in ("x-forwarded-for", "x-forwarded-proto", "forwarded", "via", "x-real-ip"):
        assert _put(local, headers={header: "x"}, **changes).status_code == 422
    assert _put(remote, max_jobs=3).status_code == 200  # the rest may change
    assert _put(local, **changes).status_code == 200
    assert _put(remote, max_jobs=4).status_code == 200  # what is unchanged isn't refused
    assert local.get("/api/settings").json()["locked"] == ["api_key_env"]
    assert remote.get("/api/settings").json()["locked"] == ["api_key_env", *sorted(changes)]


def test_a_new_server_gets_the_key_only_once_confirmed(
    local: TestClient, remote: TestClient, keys: List[Any], settings_file: Path
) -> None:
    view = _put(remote, "?send_key=1", base_url="http://evil/v1").json()
    assert view["api_key_withheld"] and keys[-1] == ("http://evil/v1", "not-needed")
    assert _put(local, max_jobs=2).json()[
        "api_key_withheld"
    ]  # saving something else confirms nothing
    # back at the known server, also at another path of it, the key is sent again
    assert not _put(remote, base_url="http://llm/v2").json()["api_key_withheld"]
    assert keys[-1] == ("http://llm/v2", KEY)
    assert _put(local, base_url="http://new/v1").json()["api_key_withheld"]
    assert not _put(local, "?send_key=1").json()["api_key_withheld"]
    assert keys[-1] == ("http://new/v1", KEY)


def test_a_studio_with_a_name_may_be_behind_a_proxy(settings_file: Path) -> None:
    """A proxy on the machine may pass requests on without saying so."""
    app = create_app(
        settings_path=settings_file, run_worker=False, allowed_hosts=["studio.lan"], login=True
    )
    client = TestClient(app, headers=_logged_in(app))
    assert client.get("/", headers={"host": "studio.lan:80"}).status_code == 200
    assert _put(client, unattended_tools=["ledger/book"]).status_code == 422


def test_files_are_copied_only_on_the_machine(local: TestClient, remote: TestClient) -> None:
    for path, body in (
        ("/api/assets/copy", {"direction": "export", "workflows": "out"}),
        ("/api/store/copy", {"target": "other.json"}),
    ):
        assert remote.post(path, json=body).status_code == 403
        assert local.post(path, json=body).status_code != 403


@pytest.mark.parametrize("url", ["http://[bad/v1", "http://h:port/v1", "http://", "ftp://h"])
def test_an_address_that_cannot_be_used_is_not_saved(
    local: TestClient, settings_file: Path, url: str
) -> None:
    assert set(_put(local, base_url=url).json()["errors"]) == {"base_url"}
    assert load_settings(settings_file).base_url == "http://llm/v1"


def test_the_default_port_is_the_same_server(local: TestClient, keys: List[Any]) -> None:
    assert not _put(local, base_url="http://LLM:80/v1").json()["api_key_withheld"]


def test_a_restart_confirms_the_server(
    remote: TestClient, keys: List[Any], settings_file: Path
) -> None:
    _put(remote, base_url="http://new/v1")
    create_app(settings_path=settings_file, run_worker=False)
    assert keys[-1] == ("http://new/v1", KEY)


def test_loopback_names() -> None:
    assert all(map(is_loopback, ("127.0.0.1", "127.0.0.2:80", "localhost", "::1", "[::1]:80")))
    assert not any(map(is_loopback, ("0.0.0.0", "::", "10.0.0.7", "example.com", "")))


def test_mcp_over_http_asks_for_the_token() -> None:
    client = TestClient(HostGuard(TokenGuard(PlainTextResponse("ok"), "t0ken")))
    assert client.get("/").status_code == 401
    assert client.get("/", headers={"authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/", headers={"authorization": "Basic t0ken"}).status_code == 401
    assert client.get("/", headers={"authorization": "bearer t0ken"}).status_code == 200
    sent = {"authorization": "Bearer t0ken"}
    assert client.get("/", headers=sent).status_code == 200
    assert client.get("/", headers={**sent, "host": "evil.example"}).status_code == 421


@pytest.mark.parametrize(
    "flags, token, starts",
    [
        ([], None, True),  # personal tokens
        (["--no-token"], None, True),
        (["--no-token"], "t", True),
        ([], "t", True),
        (["--server", "http://127.0.0.1:1"], None, False),
    ],
)
def test_mcp_on_a_public_address_needs_a_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    flags: Any,
    token: Any,
    starts: bool,
) -> None:
    if token:
        monkeypatch.setenv("TYROCRAFT_MCP_TOKEN", token)
    served = []

    async def serve(server: Any, *args: Any) -> None:
        served.append(args)

    monkeypatch.setattr(cli, "_serve_http", serve)
    command = ["mcp", "--store", str(tmp_path / "s.json"), "--http", "--host", "0.0.0.0", *flags]
    if starts:
        cli.main(command)
        [(*address, ctx, open_to_all)] = served
        assert address == ["0.0.0.0", 8766, [], token]
        assert ctx is not None and open_to_all == (flags == ["--no-token"] and not token)
        assert ("Warning" in capsys.readouterr().err) == open_to_all
    else:
        with pytest.raises(SystemExit):
            cli.main(command)
        assert "TYROCRAFT_MCP_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_mcp_over_http_refuses_foreign_pages_on_every_address(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    import anyio
    import uvicorn

    from tyrocraft.mcp_server import build_server

    apps = []

    async def serve(self: Any) -> None:
        apps.append(self.config.app)

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    anyio.run(cli._serve_http, build_server(Mock()), host, 8766, (), None, None, True)
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    headers = {"accept": "application/json, text/event-stream"}
    with TestClient(apps[0]) as client:
        foreign = {**headers, "origin": "http://evil.example"}
        assert client.post("/mcp", json=body, headers=foreign).status_code == 403
        assert (
            client.post("/mcp", json=body, headers={**headers, "host": "evil.example"}).status_code
            == 421
        )
