"""The login of a trusted proxy (interfaces/guard.py: ProxyLogin)."""

import re
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import Mock

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402

PROXY = "10.0.0.5"
ALEX = {"remote-user": "Alex"}
SAME = {"origin": "http://127.0.0.1"}


@pytest.fixture
def app(tmp_path: Path) -> Any:
    studio = create_app(
        tmp_path / "s.sqlite", login=True, trusted_proxies=[PROXY], user_header="Remote-User"
    )
    access.add_user(studio.state.ctx, "boss", "super_admin")
    access.add_user(studio.state.ctx, "alex", "runner")
    yield studio
    studio.state.ctx.close()


def _from(app: Any, address: str) -> TestClient:
    return TestClient(app, client=(address, 5000))


def test_the_proxys_user_is_logged_in(app: Any) -> None:
    http = _from(app, PROXY)
    assert http.get("/api/runs", headers=ALEX).status_code == 200
    me = http.get("/api/session", headers=ALEX).json()
    assert (me["name"], me["role"], me["by_proxy"]) == ("alex", "runner", True)
    assert http.put("/api/settings", headers={**ALEX, **SAME}, json={}).status_code == 403
    assert http.get("/api/runs").status_code == 401  # nobody is logged in at the proxy
    assert http.get("/api/runs", headers={"remote-user": " "}).status_code == 401
    mapped = _from(app, f"::ffff:{PROXY}")  # how a server on "::" sees it
    assert mapped.get("/api/runs", headers=ALEX).status_code == 200


@pytest.mark.parametrize("path", ["/api/runs", "/api/session", "/mcp", "/", "/health"])
@pytest.mark.parametrize(
    "address, headers",
    [
        ("10.0.0.6", [("remote-user", "alex")]),
        ("127.0.0.1", [("remote-user", "alex")]),
        ("127.0.0.1", [("remote-user", "alex"), ("x-forwarded-for", PROXY)]),
        (PROXY, [("remote-user", "alex"), ("remote-user", "boss")]),
        (PROXY, [("remote-user", "alex"), ("remote_user", "boss")]),
        (PROXY, [("remote_user", "boss")]),
        ("10.0.0.6", [("REMOTE_USER", "boss")]),
        ("testclient", [("remote-user", "alex")]),
    ],
)
def test_a_forged_header_is_refused(
    app: Any, path: str, address: str, headers: List[Tuple[str, str]]
) -> None:
    answer = _from(app, address).get(path, headers=headers)  # type: ignore[arg-type]
    assert answer.status_code == 403 and "only accepted from the proxy" in answer.json()["error"]


def test_who_is_no_user_here_or_disabled_is_out(app: Any) -> None:
    http = _from(app, PROXY)
    for name in ("mallory", "a/b", "é", "x" * 300):
        answer = http.get("/api/runs", headers={"remote-user": name.encode()})
        assert answer.status_code == 403 and "ask an admin" in answer.json()["error"]
    access.disable_user(app.state.ctx, "alex")
    for path in ("/api/runs", "/api/session"):
        assert http.get(path, headers=ALEX).status_code == 403


def test_other_websites_change_nothing_through_the_proxy(app: Any) -> None:
    http = _from(app, PROXY)
    for headers, expected in (
        (SAME, 404),
        ({"origin": "http://evil.example"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({}, 403),
    ):
        answer = http.post("/api/runs/x/cancel", json={}, headers={**ALEX, **headers})
        assert answer.status_code == expected, headers


def test_tokens_go_on_working(app: Any) -> None:
    token = access.create_token(app.state.ctx, "t", "boss").token
    bearer = {"authorization": f"Bearer {token}"}
    for address in (PROXY, "10.0.0.6"):
        assert _from(app, address).get("/api/users", headers=bearer).status_code == 200
    http = _from(app, PROXY)
    assert http.get("/api/users", headers={**bearer, **ALEX}).status_code == 200
    # the proxy's own login, which it passes on, is none of ours
    assert http.get("/api/runs", headers={**ALEX, "authorization": "Basic YTpi"}).status_code == 200
    assert http.post("/mcp", headers=ALEX, json={}).status_code == 401  # /mcp needs a token


def test_risky_settings_need_the_token_also_through_the_proxy(app: Any, tmp_path: Path) -> None:
    app.state.ctx.settings_path = tmp_path / "studio.json"
    http = _from(app, PROXY)
    boss = {"remote-user": "boss", **SAME}
    settings: Dict[str, Any] = http.get("/api/settings", headers=boss).json()["settings"]
    settings["base_url"] = "http://new/v1"
    assert http.put("/api/settings", headers=boss, json=settings).json()["confirm"] is True
    token = access.create_token(app.state.ctx, "t", "boss").token
    confirmed = {**boss, "x-confirm-token": token}
    assert http.put("/api/settings", headers=confirmed, json=settings).status_code == 200


def test_https_before_the_proxy_counts_only_from_it(app: Any) -> None:
    token = access.create_token(app.state.ctx, "t", "alex").token
    for address, secure in ((PROXY, True), ("10.0.0.6", False)):
        answer = _from(app, address).post(
            "/api/session",
            json={"token": token},
            headers={"origin": "https://127.0.0.1", "x-forwarded-proto": "https"},
        )
        assert answer.status_code == 200
        assert ("Secure" in answer.headers["set-cookie"]) == secure


@pytest.mark.parametrize(
    "flags",
    [
        ["--trusted-proxy", PROXY],
        ["--user-header", "Remote-User"],
        *(
            ["--trusted-proxy", address, "--user-header", "Remote-User"]
            for address in ("0.0.0.0", "::", "0.0.0.0/0", "10.0.0.0/8", "*", "proxy.lan", "")
        ),
        ["--trusted-proxy", PROXY, "--user-header", "Remote User"],
        ["--trusted-proxy", PROXY, "--user-header", "Authorization"],
        ["--trusted-proxy", PROXY, "--user-header", "Remote-User", "--no-login"],
    ],
)
def test_wrong_options_stop_the_start(
    tmp_path: Path, monkeypatch: Any, capsys: Any, flags: List[str]
) -> None:
    monkeypatch.setattr(cli, "_serve", lambda *args, **options: pytest.fail("it started"))
    with pytest.raises(SystemExit):
        cli.main(["studio", "--store", str(tmp_path / "s.sqlite"), *flags])
    assert re.search("--(trusted-proxy|user-header|no-login)", capsys.readouterr().err)
    with pytest.raises(ValueError):
        create_app(
            tmp_path / "s.sqlite",
            trusted_proxies=["0.0.0.0"],
            user_header="Remote-User",
            login=True,
        )
    with pytest.raises(ValueError, match="without a login"):
        create_app(
            tmp_path / "s.sqlite", login=False, trusted_proxies=[PROXY], user_header="Remote-User"
        )


def test_the_server_keeps_the_address_of_the_connection(tmp_path: Path, monkeypatch: Any) -> None:
    served = Mock()
    monkeypatch.setattr(cli, "_serve", served)
    monkeypatch.setattr(cli, "_keep_token", Mock())
    store = ["studio", "--store", str(tmp_path / "s.sqlite")]
    cli.main([*store, "--trusted-proxy", PROXY, "--user-header", "Remote-User"])
    assert served.call_args.kwargs["proxy_headers"] is False
    answer = _from(served.call_args.args[0], "10.0.0.6").get("/api/runs", headers=ALEX)
    assert answer.status_code == 403
