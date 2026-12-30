"""How long tokens give access: confirmed by whoever makes one, no longer than the token they were
made with, and no longer than the server allows."""

import json
import re
import shutil
from contextlib import contextmanager
from contextvars import Context
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pytest

pytest.importorskip("starlette")

from starlette.requests import Request  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, context, groups, workflows  # noqa: E402
from tyrocraft.application import settings as settings_uc  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import (  # noqa: E402
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unauthorized,
    Unavailable,
)
from tyrocraft.application.project_settings import SettingsError  # noqa: E402
from tyrocraft.application.roles import OPERATIONS, WITHOUT_LOGIN, acting_as  # noqa: E402
from tyrocraft.core.nosql_engine import open_store, same_store  # noqa: E402
from tyrocraft.interfaces.api import base  # noqa: E402
from tyrocraft.interfaces.client import LocalClient  # noqa: E402
from tyrocraft.interfaces.client.protocol import Operations  # noqa: E402
from tyrocraft.interfaces.commands import RENDER  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

SAME = {"origin": "http://127.0.0.1"}


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    """A served project with a super admin, a runner and the group sales."""
    cli.main(["init", "--served", str(tmp_path / "p")])
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    context: AppContext = app.state.ctx
    context.app = app  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    access.add_user(context, "alex", "runner")
    groups.create_group(context, "sales")
    yield context
    context.close()


def _bearer(ctx: AppContext, token: str) -> TestClient:
    return TestClient(ctx.app, headers={"authorization": f"Bearer {token}"})  # type: ignore[attr-defined]


def _browser(ctx: AppContext, **login: str) -> TestClient:
    http = TestClient(ctx.app, headers=SAME)  # type: ignore[attr-defined]
    answer = http.post("/api/session", json=login)
    assert answer.status_code == 200, answer.text
    return http


def _make(http: TestClient, confirm: Optional[str] = None, **body: Any) -> Dict[str, Any]:
    headers = {"x-confirm-token": confirm} if confirm else {}
    answer = http.post("/api/tokens", json={"name": "made", **body}, headers=headers)
    assert answer.status_code == 201, answer.text
    made: Dict[str, Any] = answer.json()
    return made


def _works(ctx: AppContext, token: str) -> bool:
    try:
        return bool(ctx.access.authenticate(token))
    except Unauthorized:
        return False


def _days(made: Any) -> float:
    ends = made["expires_at"] if isinstance(made, dict) else made.expires_at
    return (datetime.fromisoformat(ends) - datetime.now(UTC)) / timedelta(days=1)


def _limit(ctx: AppContext, days: Optional[int]) -> None:
    settings_uc.import_settings(ctx, {"max_token_days": days})


# ---------------------------------------------------------------------- confirming


@pytest.mark.parametrize("limits", [{}, {"max_role": "viewer"}, {"only_group": "default"}])
def test_a_session_alone_makes_no_token(ctx: AppContext, limits: Dict[str, str]) -> None:
    own = access.create_token(ctx, "own", "alex").token
    other = access.create_token(ctx, "other", "boss").token
    narrow = access.create_token(ctx, "narrow", "alex", max_role="viewer").token
    http = _browser(ctx, token=own)
    for confirm in (None, "wrong", other, narrow):
        headers = {"x-confirm-token": confirm} if confirm else {}
        answer = http.post("/api/tokens", json={"name": "x", **limits}, headers=headers)
        assert (answer.status_code, answer.json().get("confirm")) == (403, True), confirm
    assert len(access.list_tokens(ctx, "alex").tokens) == 3
    assert _make(http, own, **limits)["user"] == "alex"


def test_right_after_a_link_nothing_asks_for_a_token(ctx: AppContext) -> None:
    http = _browser(ctx, code=access.login_link(ctx, "alex").path[8:])
    made = _make(http, expires="never")
    assert (made["expires_at"], made["made_with"]) == (None, None)  # a new start
    store = ctx.access.store()
    assert store is not None
    before = (datetime.now(UTC) - access.LINK_LASTS - timedelta(seconds=1)).isoformat()
    store.update("sessions", {}, {"created_at": before})
    assert http.post("/api/tokens", json={"name": "x"}).json()["confirm"] is True


def test_a_session_of_an_earlier_version_goes_on(ctx: AppContext) -> None:
    http = _browser(ctx, code=access.login_link(ctx, "alex").path[8:])
    store = ctx.access.store()
    assert store is not None
    [session] = store.find("sessions")
    kept = {k: v for k, v in session.items() if k != "by_link" and not k.startswith("_")}
    store.delete("sessions", {})
    store.insert("sessions", kept)
    assert _make(http)["made_with"] is None


def test_the_token_that_confirms_counts_like_the_login(ctx: AppContext) -> None:
    """An old session and a token for a day give no lasting access."""
    http = _browser(ctx, code=access.login_link(ctx, "boss").path[8:])
    short = access.create_token(ctx, "short", "boss", expires=1)
    made = _make(http, short.token, expires="never")
    assert (made["made_with"], made["expires_at"]) == (short.token_id, short.expires_at)
    long = access.create_token(ctx, "long", "boss", expires=9)
    for login, confirm in ((long, short), (short, long)):  # what ends first
        made = _make(_browser(ctx, token=login.token), confirm.token, expires="never")
        assert made["made_with"] == short.token_id
    headers = {"x-confirm-token": short.token}
    link = http.post("/api/login-links", json={"name": "boss"}, headers=headers).json()
    assert _make(_browser(ctx, code=link["path"][8:]))["made_with"] == short.token_id


def test_who_comes_through_a_proxy(tmp_path: Path) -> None:
    """They may have no token to confirm it with; super admins make one on the server."""
    app = create_app(
        tmp_path / "s.sqlite", login=True, trusted_proxies=["10.0.0.5"], user_header="Remote-User"
    )
    ctx = app.state.ctx
    try:
        access.add_user(ctx, "boss", "super_admin")
        access.add_user(ctx, "alex", "runner")
        http = TestClient(app, client=("10.0.0.5", 5000))
        alex, boss = ({"remote-user": name, **SAME} for name in ("alex", "boss"))
        made = http.post("/api/tokens", json={"name": "x"}, headers=alex)
        assert made.status_code == 201 and made.json()["made_with"] is None
        for path, body in (
            ("/api/tokens", {"name": "x", "max_role": "admin"}),
            ("/api/tokens", {"name": "x", "user": "alex"}),
            ("/api/users", {"name": "nina"}),
            ("/api/login-links", {"name": "alex"}),
        ):
            answer = http.post(path, json=body, headers=boss)
            assert (answer.status_code, answer.json().get("confirm")) == (403, True), path
            token = access.create_token(ctx, "t", "boss").token
            confirmed = http.post(path, json=body, headers={**boss, "x-confirm-token": token})
            assert confirmed.status_code in (200, 201), confirmed.text
    finally:
        ctx.close()


# ---------------------------------------------------------------------- made with another one


def test_a_token_ends_with_the_one_it_was_made_with(ctx: AppContext) -> None:
    first = access.create_token(ctx, "first", "alex", expires=5)
    apart = access.create_token(ctx, "apart", "alex").token
    children = [
        _make(_bearer(ctx, first.token), expires=asked) for asked in (None, 90, "never", "5", 2)
    ]
    children.append(_make(_browser(ctx, token=first.token), first.token, expires="never"))
    assert {c["made_with"] for c in children} == {first.token_id}
    assert [c["expires_at"] for c in children if _days(c) > 3] == [first.expires_at] * 5
    grandchild = _make(_bearer(ctx, children[1]["token"]), expires="never", max_role="viewer")
    assert grandchild["expires_at"] == first.expires_at
    made = [c["token"] for c in [*children, grandchild]]
    assert all(_works(ctx, t) for t in made)

    access.revoke_token(ctx, first.token_id)
    assert not any(_works(ctx, t) for t in [first.token, *made]) and _works(ctx, apart)
    assert access.access_changes(ctx, 1).changes[0].change.endswith("and 7 made with it")


def test_revoking_one_leaves_what_it_was_made_with(ctx: AppContext) -> None:
    first = access.create_token(ctx, "first", "alex", expires="never")
    child = _make(_bearer(ctx, first.token), expires="never")
    beside = _make(_bearer(ctx, first.token))
    assert child["expires_at"] is None
    access.revoke_token(ctx, child["token_id"])
    assert _works(ctx, first.token) and _works(ctx, beside["token"])
    assert not _works(ctx, child["token"])


def test_a_long_chain_ends(ctx: AppContext) -> None:
    """However many somebody made one with the other: revoking the first must not fail."""
    first = access.create_token(ctx, "first", "alex")
    store = ctx.access.store()
    assert store is not None
    with store.transaction():
        last, user = first, ctx.access.user("alex")
        for _ in range(1500):
            last = ctx.access.add_token(store, user, "x", None, made_with=last.token_id)
    access.revoke_token(ctx, first.token_id)
    assert not _works(ctx, last.token)


def test_what_a_super_admin_makes_for_others_stays(ctx: AppContext) -> None:
    boss = access.create_token(ctx, "t", "boss", expires=5)
    http = _bearer(ctx, boss.token)
    made = _make(http, user="alex", expires="never")
    nina = http.post("/api/users", json={"name": "nina", "role": "runner"}).json()["token"]
    link = http.post("/api/login-links", json={"name": "alex"}).json()["path"][8:]
    assert (made["made_with"], made["expires_at"], nina["made_with"]) == (None, None, None)
    access.revoke_token(ctx, boss.token_id)
    assert _works(ctx, made["token"]) and _works(ctx, nina["token"])
    assert _browser(ctx, code=link).get("/api/runs").status_code == 200


def test_a_link_for_oneself_is_no_way_out(ctx: AppContext) -> None:
    boss = access.create_token(ctx, "t", "boss", expires=5)

    def link() -> str:
        answer = _bearer(ctx, boss.token).post("/api/login-links", json={"name": "Boss"})
        path: str = answer.json()["path"]
        return path[8:]

    shown = _bearer(ctx, boss.token).post("/api/login-links", json={"name": "boss"}).json()
    assert f"made with ({boss.token_id})" in RENDER["login_link"](shown)
    http, unused = _browser(ctx, code=link()), link()
    made = _make(http, expires="never")  # not asked for a token, as after every link
    assert (made["made_with"], made["expires_at"]) == (boss.token_id, boss.expires_at)
    access.revoke_token(ctx, boss.token_id)
    assert http.get("/api/tokens").status_code == 401 and not _works(ctx, made["token"])
    late = TestClient(ctx.app, headers=SAME)  # type: ignore[attr-defined]
    assert late.post("/api/session", json={"code": unused}).status_code == 401


def test_becoming_super_admin_ends_what_was_made_with_the_tokens_that_end(ctx: AppContext) -> None:
    first = access.create_token(ctx, "first", "alex")
    made = _make(_bearer(ctx, first.token), max_role="runner")
    apart = access.create_token(ctx, "apart", "alex", max_role="runner").token
    access.set_role(ctx, "alex", "super_admin")
    assert not _works(ctx, made["token"]) and _works(ctx, apart)


HELD: List[Any] = [
    ("POST", "/api/tokens", {"name": "x", "expires": "never"}),
    ("POST", "/api/tokens", {"name": "x", "user": "sue", "expires": "never"}),
    ("POST", "/api/users", {"name": "eve", "role": "super_admin"}),
    ("POST", "/api/login-links", {"name": "sue"}),
    ("PUT", "/api/users/sue/role", {"role": "admin"}),
    ("PUT", "/api/users/off/disabled", {"disabled": False}),
    ("PUT", "/api/users/sue/disabled", {"disabled": True}),
]


def _held(monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[], Any]) -> None:
    """Something happens after the login was checked, before the body has arrived."""
    read = base.json_body

    async def later(request: Any) -> Any:
        document = await read(request)
        try:
            Context().run(meanwhile)  # by somebody on the server, not by who sent the request
        except ApplicationError as e:
            raise AssertionError("It didn't happen") from e
        return document

    monkeypatch.setattr(base, "json_body", later)


@pytest.mark.parametrize("method, path, body", HELD)
@pytest.mark.parametrize("ends", ["revoked", "disabled", "demoted", "logged out", "confirming"])
def test_a_request_that_was_held_back_changes_nothing(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch, method: str, path: str, body: Any, ends: str
) -> None:
    access.add_user(ctx, "sue", "super_admin")
    access.add_user(ctx, "off", "runner")
    access.disable_user(ctx, "off")
    token = access.create_token(ctx, "t", "boss")
    if ends in ("logged out", "confirming"):
        http = _browser(ctx, code=access.login_link(ctx, "boss").path[8:])
        if ends == "confirming":
            http.headers["x-confirm-token"] = token.token
    else:
        http = _bearer(ctx, token.token)

    def end() -> None:
        if ends in ("revoked", "confirming"):
            access.revoke_token(ctx, token.token_id)
        elif ends == "disabled":
            access.disable_user(ctx, "boss")
        elif ends == "demoted":
            access.set_role(ctx, "boss", "none")
        else:
            store = ctx.access.store()
            assert store is not None
            access._end_logins(store, ctx.access.user("boss")["user_id"])

    _held(monkeypatch, end)
    before = access.list_users(ctx).users
    answer = http.request(method, path, json=body)
    if ends == "demoted" and path == "/api/tokens" and "user" not in body:
        assert answer.status_code == 201  # still theirs, but nothing of a super admin's
        assert not ctx.access.authenticate(answer.json()["token"]).super_admin
        return
    assert answer.status_code in (401, 403, 404), answer.text
    changed = {u.name for u in access.list_users(ctx).users if u not in before}
    assert changed <= {"boss"}
    assert "x" not in [t.name for t in access.list_tokens(ctx).tokens]


def _slowly(monkeypatch: pytest.MonkeyPatch, meanwhile: Callable[[], Any]) -> None:
    """As :func:`_held`, but before the server has read any of the body."""
    stream = Request.stream

    async def later(request: Request) -> Any:
        Context().run(meanwhile)
        async for chunk in stream(request):
            yield chunk

    monkeypatch.setattr(Request, "stream", later)


def _routes_with_a_body(ctx: AppContext) -> List[Any]:
    paths = ctx.app.openapi()["paths"]  # type: ignore[attr-defined]
    return [
        (method.upper(), path)
        for path, methods in paths.items()
        for method, route in methods.items()
        if "requestBody" in route and (method, path) != ("post", "/api/session")  # the login
    ]


def test_no_route_acts_for_a_login_that_ended_before_the_body_came(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = _routes_with_a_body(ctx)
    assert len(routes) > 25 and ("PUT", "/api/settings") in routes
    answers = {}
    for method, path in routes:
        token = access.create_token(ctx, "t", "boss")
        with monkeypatch.context() as patch:
            _slowly(patch, lambda token=token: access.revoke_token(ctx, token.token_id))
            http = _bearer(ctx, token.token)
            path = path.replace("{verb}", "apply")  # it looks at that one first
            answer = http.request(method, re.sub(r"{\w+}", "x", path), json={})
        answers[method, path] = answer.status_code
    assert {route: code for route, code in answers.items() if code != 401} == {}


def test_a_login_needs_no_earlier_one(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """The old session of the browser may end while the new login is on its way."""
    old, new = (access.create_token(ctx, name, "boss") for name in ("old", "new"))
    http = _browser(ctx, token=old.token)
    _slowly(monkeypatch, lambda: access.revoke_token(ctx, old.token_id))
    assert http.post("/api/session", json={"token": new.token}).status_code == 200


@pytest.mark.parametrize("login", [True, False])
@pytest.mark.parametrize(
    "method, path, body",
    [
        ("POST", "/api/users", {"name": "eve", "role": "viewer"}),
        ("PUT", "/api/users/alex/role", {"role": "viewer"}),
        ("PUT", "/api/settings", {}),
    ],
)
def test_nothing_changes_in_a_group_that_was_deleted_meanwhile(
    ctx: AppContext,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    body: Any,
    login: bool,
) -> None:
    ctx, http = _server(ctx, request, login)
    before = access.list_users(ctx).users
    _slowly(monkeypatch, lambda: groups.delete_group(ctx, "sales", "sales"))
    answer = http.request(method, f"{path}?group=sales", json=body)
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text
    assert access.list_users(ctx).users == before


def _server(
    ctx: AppContext, request: pytest.FixtureRequest, login: bool
) -> Tuple[AppContext, TestClient]:
    """The server and a client of the super admin, or of nobody without a login."""
    if login:
        return ctx, _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    app = create_app(settings_path=ctx.settings_path, login=False)
    request.addfinalizer(app.state.ctx.close)
    return app.state.ctx, TestClient(app)


@pytest.mark.parametrize("login", [True, False])
@pytest.mark.parametrize(
    "method, path, body",
    [
        ("POST", "/api/users", {"name": "eve", "role": "viewer"}),
        ("PUT", "/api/users/alex/role", {"role": "viewer"}),
        ("PUT", "/api/settings", {}),
    ],
)
def test_nor_in_one_that_is_deleted_while_the_request_is_carried_out(
    ctx: AppContext,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    body: Any,
    login: bool,
) -> None:
    """After the last look at the group, before the use case."""
    ctx, http = _server(ctx, request, login)
    before = access.list_users(ctx).users
    folder = ctx.groups.folder() / ctx.groups.find("sales")
    _held(monkeypatch, lambda: groups.delete_group(ctx, "sales", "sales"))
    answer = http.request(method, f"{path}?group=sales", json=body)
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text
    store = ctx.access.store()
    assert store is not None and not any(
        u["groups"].keys() - {"default"} for u in store.find("users")
    )
    assert access.list_users(ctx).users == before and not folder.exists()


def _deleted_once_opened(monkeypatch: pytest.MonkeyPatch, ctx: AppContext) -> None:
    """The group sales is deleted right after the server found it for a request."""
    find = ctx.groups.open

    def open_and_delete(group_id: str) -> AppContext:
        project = find(group_id)
        monkeypatch.setattr(ctx.groups, "open", find)
        Context().run(groups.delete_group, ctx, "sales", "sales")
        return project

    monkeypatch.setattr(ctx.groups, "open", open_and_delete)


@pytest.mark.parametrize("login", [True, False])
def test_a_request_without_a_body_gets_a_404_too(
    ctx: AppContext, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, login: bool
) -> None:
    ctx, http = _server(ctx, request, login)
    _deleted_once_opened(monkeypatch, ctx)
    answer = http.get("/api/runs?group=sales")
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text


def test_an_error_in_a_group_that_is_there_stays_one(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any) -> None:
        raise KeyError("a bug")

    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    monkeypatch.setattr(access, "list_users", broken)
    with pytest.raises(KeyError):
        http.get("/api/users?group=sales")
    with pytest.raises(KeyError), groups.acting_in(ctx.groups.open(ctx.groups.find("sales"))):
        broken()


@pytest.mark.parametrize("login", [True, False])
def test_the_mcp_server_says_that_the_group_was_deleted(
    ctx: AppContext, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, login: bool
) -> None:
    pytest.importorskip("mcp")
    ctx, http = _server(ctx, request, login)
    call = {"name": "get_workflows", "arguments": {}}
    with TestClient(http.app, headers=http.headers) as served:
        _deleted_once_opened(monkeypatch, ctx)
        answer = served.post(
            "/mcp?tools=all&group=sales",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={"accept": "application/json, text/event-stream"},
        )
    # With a login, their role is looked up first: who has none there doesn't learn of a group
    assert ("or there is no such group" if login else "deleted meanwhile") in answer.text, (
        answer.text
    )


def test_what_breaks_as_the_group_goes_is_not_found(ctx: AppContext) -> None:
    with pytest.raises(NotFound, match="deleted meanwhile"):
        with groups.acting_in(ctx.groups.open(ctx.groups.find("sales"))):
            groups.delete_group(ctx, "sales", "sales")
            raise KeyError("its data is gone")


def _deleted_before(
    monkeypatch: pytest.MonkeyPatch, ctx: AppContext, where: Any, name: str
) -> None:
    """The group sales is deleted right before the first call of ``where.name``."""
    known = getattr(where, name)

    def later(*args: Any, **options: Any) -> Any:
        monkeypatch.setattr(where, name, known)
        Context().run(groups.delete_group, ctx, "sales", "sales")
        return known(*args, **options)

    monkeypatch.setattr(where, name, later)


@pytest.mark.parametrize("assets", ["store", "files"])
@pytest.mark.parametrize("last", ["_save", "keep_settings"])
def test_saved_settings_do_not_bring_the_folder_back(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch, assets: str, last: str
) -> None:
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    folder = ctx.groups.folder() / ctx.groups.find("sales")
    if assets == "files":
        for name in ("workflows", "schemas", "prompts"):
            (folder / name).mkdir(exist_ok=True)
        saved = http.put("/api/settings?group=sales", json={"assets": "files"})
        assert saved.status_code == 200, saved.text
    if (assets, last) == ("store", "keep_settings"):
        # In this process, deleting waits for the transaction; in another one, files can go
        keep = settings_uc.keep_settings

        def without_folder(*args: Any) -> None:
            shutil.rmtree(folder)
            keep(*args)

        monkeypatch.setattr(settings_uc, "keep_settings", without_folder)
        with pytest.raises(OSError):
            http.put("/api/settings?group=sales", json={"assets": assets})
    else:
        _deleted_before(monkeypatch, ctx, settings_uc, last)
        answer = http.put("/api/settings?group=sales", json={"assets": assets})
        assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text
    if assets == "files":  # loading schemas and prompts makes their folders
        ctx.groups.sync()
    assert not folder.exists()


def test_a_copy_to_a_group_that_is_deleted_meanwhile(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    _deleted_before(monkeypatch, ctx, workflows, "save_workflow")
    asked = {"file": "prebuilt:templates/single_task_summary.json", "to_group": "sales"}
    answer = http.post("/api/workflow-copies", json=asked)
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text


@pytest.fixture
def elsewhere(ctx: AppContext) -> Iterator[AppContext]:
    """The same server in another process: it doesn't close what ``ctx`` has open."""
    other = AppContext.from_settings(settings_path=ctx.settings_path)
    yield other
    other.close()


def _deleted_elsewhere(
    monkeypatch: pytest.MonkeyPatch, ctx: AppContext, other: AppContext, where: Any, name: str
) -> None:
    """Another process deletes the group sales right before ``where.name``, which succeeds, as
    writing to a deleted file does."""
    project = ctx.groups.open(ctx.groups.find("sales"))
    known = getattr(where, name)

    def later(*args: Any, **options: Any) -> Any:
        assert args[0] is project
        monkeypatch.setattr(where, name, known)
        Context().run(groups.delete_group, other, "sales", "sales")
        return known(*args, **options)

    monkeypatch.setattr(where, name, later)


def test_a_copy_to_a_group_that_another_process_deletes(
    ctx: AppContext, elsewhere: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    _deleted_elsewhere(monkeypatch, ctx, elsewhere, workflows, "save_workflow")
    asked = {"file": "prebuilt:templates/single_task_summary.json", "to_group": "sales"}
    answer = http.post("/api/workflow-copies", json=asked)
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text


@pytest.mark.parametrize("login", [True, False])
def test_a_change_to_a_group_that_another_process_deletes(
    ctx: AppContext,
    elsewhere: AppContext,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    login: bool,
) -> None:
    ctx, http = _server(ctx, request, login)
    template = http.get("/api/workflows/prebuilt:templates/single_task_summary.json/export")
    _deleted_elsewhere(monkeypatch, ctx, elsewhere, workflows, "save_workflow")
    answer = http.post("/api/workflows/w.json?group=sales", json=template.json())
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text


@pytest.mark.parametrize("login", [True, False])
def test_a_change_over_mcp_to_a_group_that_another_process_deletes(
    ctx: AppContext,
    elsewhere: AppContext,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    login: bool,
) -> None:
    pytest.importorskip("mcp")
    ctx, http = _server(ctx, request, login)
    template = http.get("/api/workflows/prebuilt:templates/single_task_summary.json/export")
    given = {"file": "w.json", "workflow": template.json()}
    call = {"name": "save_workflow", "arguments": given}
    with TestClient(http.app, headers=http.headers) as served:
        _deleted_elsewhere(monkeypatch, ctx, elsewhere, workflows, "save_workflow")
        answer = served.post(
            "/mcp?tools=all&group=sales",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={"accept": "application/json, text/event-stream"},
        )
    assert "deleted meanwhile" in answer.text, answer.text


def test_what_is_not_in_the_group_stays_done(ctx: AppContext) -> None:
    """Deleting a group on its own page, above all."""
    known = {*OPERATIONS, *WITHOUT_LOGIN}
    assert groups.NOT_IN_GROUP <= known
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    answer = http.post("/api/groups/sales/delete?group=sales", json={"confirm": "sales"})
    assert (answer.status_code, answer.json()) == (200, {"deleted": True}), answer.text
    groups.create_group(ctx, "sales")
    client = LocalClient(ctx.groups.open(ctx.groups.find("sales")))
    assert client.delete_group("sales", "sales").deleted


def test_a_new_token_is_shown_although_the_group_goes(
    ctx: AppContext, elsewhere: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    _deleted_elsewhere(monkeypatch, ctx, elsewhere, access, "create_token")
    answer = http.post("/api/tokens?group=sales", json={"name": "x"})
    assert answer.status_code == 201 and _works(ctx, answer.json()["token"]), answer.text


def test_a_copy_does_not_bring_the_folder_back(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of a group with files, also if another process deleted it."""
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    folder = ctx.groups.folder() / ctx.groups.find("sales")
    for name in ("workflows", "schemas", "prompts"):
        (folder / name).mkdir()
    assert http.put("/api/settings?group=sales", json={"assets": "files"}).status_code == 200
    _deleted_before(monkeypatch, ctx, workflows, "_save_path")
    asked = {"file": "prebuilt:templates/single_task_summary.json", "to_group": "sales"}
    answer = http.post("/api/workflow-copies", json=asked)
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text
    assert not list(folder.glob("workflows/*"))


def test_a_folder_that_is_put_back_later_stays(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = ctx.groups.folder() / ctx.groups.find("sales")
    groups.delete_group(ctx, "sales", "sales")
    folder.mkdir()
    ctx.groups.sync()
    assert not folder.exists()
    monkeypatch.setattr(groups, "LATE_SECONDS", 0.0)
    folder.mkdir()
    ctx.groups.sync()
    assert folder.exists()


def test_a_conflict_is_one_as_long_as_the_group_is_there(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any) -> None:
        raise Conflict("not now")

    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    project = ctx.groups.open(ctx.groups.find("sales"))
    monkeypatch.setattr(access, "list_users", refuse)
    assert http.get("/api/users?group=sales").status_code == 409
    with pytest.raises(Conflict), groups.acting_in(project):
        refuse()
    with pytest.raises(NotFound, match="deleted meanwhile"), groups.acting_in(project):
        groups.delete_group(ctx, "sales", "sales")
        refuse()


def test_a_conflict_in_a_group_that_was_deleted_is_a_404(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any) -> None:
        Context().run(groups.delete_group, ctx, "sales", "sales")
        raise Conflict("its data is gone")

    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    monkeypatch.setattr(access, "list_users", refuse)
    answer = http.get("/api/users?group=sales")
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text


def test_a_deleted_group_gets_no_new_name(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    _deleted_before(monkeypatch, ctx, ctx.groups, "_check_name")
    answer = http.put("/api/groups/sales", json={"name": "s2"})
    assert (answer.status_code, "deleted meanwhile" in answer.text) == (404, True), answer.text
    assert not any("renamed" in c.change for c in access.access_changes(ctx).changes)


def test_no_session_for_a_token_that_ends_meanwhile(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = access.create_token(ctx, "t", "boss", only_group="sales").token
    _deleted_before(monkeypatch, ctx, ctx.access, "start_session")
    http = TestClient(ctx.app, headers=SAME)  # type: ignore[attr-defined]
    assert http.post("/api/session", json={"token": token}).status_code == 401
    store = ctx.access.store()
    assert store is not None and store.find("sessions") == []


def test_no_token_for_a_group_that_is_deleted_meanwhile(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    changing = access._changing

    def later(*args: Any) -> Any:
        groups.delete_group(ctx, "sales", "sales")
        return changing(*args)

    monkeypatch.setattr(access, "_changing", later)
    with pytest.raises(BadRequest, match="no group 'sales'"):
        access.create_token(ctx, "t", "boss", only_group="sales")
    monkeypatch.undo()
    assert [t.name for t in access.list_tokens(ctx, "boss").tokens] == ["first token"]


@pytest.mark.parametrize(
    "path, body",
    [("/api/settings/import", {"max_token_days": None}), ("/api/groups", {"name": "g"})],
)
def test_settings_and_groups_stay_as_they_are_too(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch, path: str, body: Any
) -> None:
    _limit(ctx, 30)
    access.add_user(ctx, "sue", "super_admin")
    http = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    _slowly(monkeypatch, lambda: access.set_role(ctx, "boss", "admin"))
    assert http.post(path, json=body).status_code == 403
    assert ctx.settings.max_token_days == 30 and "g" not in ctx.groups.names().values()


def test_an_admin_who_is_none_any_more_gives_no_role(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    access.add_user(ctx, "ada", "admin")
    http = _bearer(ctx, access.create_token(ctx, "t", "ada").token)
    _held(monkeypatch, lambda: access.set_role(ctx, "ada", "viewer"))
    assert http.put("/api/users/alex/role", json={"role": "viewer"}).status_code == 403
    alex = next(u for u in access.list_users(ctx).users if u.name == "alex")
    assert alex.groups == {"default": "runner"}


def test_who_is_no_super_admin_any_more_revokes_only_their_own(ctx: AppContext) -> None:
    access.add_user(ctx, "sue", "super_admin")
    other = access.create_token(ctx, "t", "alex")
    boss = ctx.access.authenticate(access.create_token(ctx, "t", "boss").token)
    now = replace(boss, super_admin=False)
    with acting_as(replace(boss, again=lambda: now)), pytest.raises(NotFound):
        access.revoke_token(ctx, other.token_id)
    assert _works(ctx, other.token)


@pytest.mark.parametrize("by", ["link", "token"])
def test_nobody_waits_for_a_promotion(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The token that a session made for a runner is not one of the super admin they become."""
    token = access.create_token(ctx, "t", "alex").token
    http = (
        _bearer(ctx, token)
        if by == "token"
        else _browser(ctx, code=access.login_link(ctx, "alex").path[8:])
    )
    _held(monkeypatch, lambda: access.set_role(ctx, "alex", "super_admin"))
    assert http.post("/api/tokens", json={"name": "x"}).status_code == 401
    assert access.list_tokens(ctx, "alex").tokens == []


def test_nothing_is_made_with_a_token_that_was_just_revoked(ctx: AppContext) -> None:
    first = access.create_token(ctx, "first", "alex")
    person = ctx.access.authenticate(first.token)
    access.revoke_token(ctx, first.token_id)
    with acting_as(replace(person, confirmed=True)), pytest.raises(Unauthorized):
        access.create_token(ctx, "late")
    assert [t.name for t in access.list_tokens(ctx, "alex").tokens] == ["first token"]


def test_tokens_of_an_earlier_version_go_on(ctx: AppContext) -> None:
    old = access.create_token(ctx, "old", "alex", expires="never")
    store = ctx.access.store()
    assert store is not None
    kept = {
        k: v
        for k, v in store.find("tokens", {"token_id": old.token_id})[0].items()
        if k not in ("made_with", "local") and not k.startswith("_")
    }
    store.delete("tokens", {"token_id": old.token_id})
    store.insert("tokens", kept)
    http = _bearer(ctx, old.token)
    listed = http.get("/api/tokens").json()["tokens"]
    assert {t["name"]: t["made_with"] for t in listed} == {"first token": None, "old": None}
    assert _make(http)["made_with"] == old.token_id


# ---------------------------------------------------------------------- max_token_days


def test_the_longest_time_for_all_tokens(ctx: AppContext) -> None:
    before = access.create_token(ctx, "before", "alex", expires="never")
    _limit(ctx, 30)
    for expires in ("never", 31, "31", 10**12):
        with pytest.raises(BadRequest):
            access.create_token(ctx, "x", "alex", expires=expires)
        with pytest.raises(BadRequest):
            access.add_user(ctx, "nina", "runner", expires)
    assert _days(access.create_token(ctx, "x", "alex")) == pytest.approx(30, abs=0.01)
    assert _days(access.create_token(ctx, "x", "alex", expires=30)) == pytest.approx(30, abs=0.01)
    assert _days(access.add_user(ctx, "nina").token) == pytest.approx(30, abs=0.01)
    assert _works(ctx, before.token)  # it keeps its end
    _limit(ctx, 365)
    assert _days(access.create_token(ctx, "x", "alex")) == pytest.approx(90, abs=0.01)
    _limit(ctx, None)
    assert access.create_token(ctx, "x", "alex", expires="never").expires_at is None


def test_it_counts_in_every_group_and_is_set_in_one_place(ctx: AppContext) -> None:
    sales = ctx.groups.open(ctx.groups.find("sales"))
    assert settings_uc.get_settings(sales).locked == ["max_token_days"]
    assert settings_uc.get_settings(ctx).locked == []
    with pytest.raises(Invalid, match="group default"):
        _limit(sales, 5)
    _limit(sales, None)  # says nothing
    _limit(ctx, 30)
    with pytest.raises(BadRequest, match="max_token_days"):
        access.create_token(sales, "x", "alex", expires=31)
    exported = settings_uc.export_settings(ctx).settings
    assert "max_token_days" not in exported
    settings_uc.import_settings(sales, exported)


def test_another_process_sets_it(ctx: AppContext) -> None:
    other = AppContext.from_settings(settings_path=ctx.settings_path)
    try:
        assert access.create_token(ctx, "x", "alex", expires="never")
        _limit(other, 30)
        with pytest.raises(BadRequest):  # at once, not a second later
            access.create_token(ctx, "x", "alex", expires="never")
    finally:
        other.close()


def test_a_project_with_files_reads_it_again(tmp_path: Path) -> None:
    cli.main(["init", str(tmp_path / "f")])
    path = tmp_path / "f" / "studio.json"
    ctx = AppContext.from_settings(settings_path=path)
    try:
        access.add_user(ctx, "alex", "runner", "never")
        path.write_text(json.dumps({**json.loads(path.read_text()), "max_token_days": 7}))
        with pytest.raises(BadRequest, match="max_token_days"):
            access.create_token(ctx, "x", "alex", expires="never")
        path.write_text("{")  # nobody knows the limit: no new ones, but the list to revoke from
        with pytest.raises(Unavailable) as refused:
            access.create_token(ctx, "x", "alex")
        assert str(tmp_path) not in str(refused.value)  # everybody may see that
        assert len(access.list_tokens(ctx, "alex").tokens) == 1
    finally:
        ctx.close()


def test_no_save_lifts_a_limit_that_another_process_set(tmp_path: Path) -> None:
    cli.main(["init", str(tmp_path / "f")])
    path = tmp_path / "f" / "studio.json"
    ctx = AppContext.from_settings(settings_path=path)
    try:
        for days, save in ((7, settings_uc.import_settings), (8, settings_uc.save_settings)):
            old = settings_uc.get_settings(ctx)
            path.write_text(json.dumps({**json.loads(path.read_text()), "max_token_days": days}))
            with pytest.raises(Conflict):  # what the page shows, with the old limit
                settings_uc.save_settings(
                    ctx, old.settings.to_dict(), replaces=old.settings.version()
                )
            assert settings_uc.get_settings(ctx).settings.max_token_days == days
            document = {} if save is settings_uc.import_settings else old.settings.to_dict()
            document.pop("max_token_days", None)
            save(ctx, {**document, "max_jobs": days})
            assert json.loads(path.read_text())["max_token_days"] == days
        # Another process moved them to the store: this one keeps to what it knows
        path.write_text(json.dumps({"store": ctx.settings.store, "assets": "store"}))
        access.add_user(ctx, "alex", "runner", 5)
        with pytest.raises(BadRequest, match="max_token_days"):
            access.create_token(ctx, "x", "alex", expires="never")
    finally:
        ctx.close()


def test_a_process_with_folders_of_its_own_keeps_to_the_limit(ctx: AppContext) -> None:
    """``--workflows`` makes it read no settings from the store."""
    path = ctx.settings_path
    assert path is not None
    (folder := path.parent / "own").mkdir()
    own = AppContext.from_settings(settings_path=path, workflows_dir=folder)
    try:
        assert own.settings.assets == "files"
        _limit(ctx, 5)
        with pytest.raises(BadRequest, match="max_token_days"):
            access.create_token(own, "x", "alex", expires="never")
        settings_uc.import_settings(own, {"max_jobs": 3})
        assert json.loads(path.read_text())["max_token_days"] == 5
    finally:
        own.close()


@contextmanager
def _opened(path: Path) -> Iterator[AppContext]:
    opened = AppContext.from_settings(settings_path=path)
    try:
        yield opened
    finally:
        opened.close()


@pytest.mark.parametrize("folders", [True, False])
def test_a_process_with_another_store_keeps_to_the_limit(ctx: AppContext, folders: bool) -> None:
    """``--store other``, also with ``--workflows own``: it has the users of the server."""
    path = ctx.settings_path
    assert path is not None
    (folder := path.parent / "own").mkdir()
    other = AppContext.from_settings(
        f"sqlcipher:///{path.parent / 'other.sqlite'}",
        workflows_dir=folder if folders else None,
        settings_path=path,
    )
    try:
        assert access.create_token(other, "x", "alex", expires="never")
        for days in (5, 3):
            _limit(ctx, days)
            with pytest.raises(BadRequest, match=f"at most {days} days"):
                access.create_token(other, "x", "alex", expires="never")
        assert access.list_tokens(other, "alex").max_days == 3
        _limit(ctx, None)
        assert access.create_token(other, "x", "alex", expires="never")
        _limit(ctx, 3)
        # Its save makes its store that of the project: the limit goes along
        settings_uc.import_settings(other, {"max_jobs": 3})
        with _opened(path) as again:
            assert again.settings.max_token_days == 3
    finally:
        other.close()


def test_a_process_that_goes_on_while_the_project_moves_keeps_to_the_limit(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    _limit(ctx, 30)
    with _opened(path) as mover:
        document = {**mover.settings.to_dict(), "store": "sqlcipher:///new.sqlite"}
        settings_uc.save_settings(mover, document)
    with _opened(path) as moved:
        assert not same_store(moved.store, ctx.store)
        _limit(moved, 5)
    with pytest.raises(BadRequest, match="at most 5 days"):
        access.create_token(ctx, "x", "alex", expires="never")


def test_a_named_store_that_is_gone_or_cant_be_read(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    _limit(ctx, 5)
    named = path.parent / "named.sqlite"
    path.write_text(json.dumps({"store": f"sqlcipher:///{named.name}", "assets": "store"}))
    with pytest.raises(Unavailable):  # nobody knows the limit, as if a volume isn't mounted
        access.create_token(ctx, "x", "alex")
    assert len(access.list_tokens(ctx, "alex").tokens) == 1
    assert not named.exists()
    named.write_bytes(b"no store" * 1000)
    before = path.read_text()
    with pytest.raises(Unavailable) as refused:
        access.create_token(ctx, "x", "alex")
    assert str(path.parent) not in str(refused.value)
    assert len(access.list_tokens(ctx, "alex").tokens) == 1  # the list to revoke from
    with pytest.raises(Invalid) as unsaved:  # it would abandon the limit
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert str(path.parent) not in str(unsaved.value.errors)
    assert path.read_text() == before


@pytest.mark.parametrize(
    "store",
    ["postgresql://h/db?schema=a&x=1", "a\0b", "~no-such-user/x", "sqlcipher:///bad.sqlite"],
)
def test_a_named_store_with_a_bad_location_or_content(ctx: AppContext, store: str) -> None:
    path = ctx.settings_path
    assert path is not None
    with open_store(f"sqlcipher:///{path.parent / 'bad.sqlite'}") as bad:
        bad.insert("project_settings", {"settings": "{bad", "send_key": False, "in_file": False})
    path.write_text(json.dumps({"store": store, "assets": "store"}))
    with pytest.raises(Unavailable):
        access.create_token(ctx, "x", "alex")
    assert len(access.list_tokens(ctx, "alex").tokens) == 1
    with pytest.raises(Invalid):
        settings_uc.import_settings(ctx, {"max_jobs": 3})


def test_no_save_gives_up_a_limit_in_a_store_that_is_missing(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    named = path.read_text()
    path.write_text(json.dumps({"store": "sqlcipher:///gone.sqlite", "assets": "store"}))
    before = path.read_text()
    shown = settings_uc.get_settings(ctx).settings.to_dict()  # with the limit null
    for save, document in (
        (settings_uc.import_settings, {"max_jobs": 3}),
        (settings_uc.import_settings, {"max_token_days": None}),
        (settings_uc.save_settings, {**shown, "max_jobs": 3}),
    ):
        with pytest.raises(Invalid) as refused:
            save(ctx, document)
        assert "put the file right" in str(refused.value.errors)
        assert path.read_text() == before
    path.write_text(named)
    assert settings_uc.import_settings(ctx, {"max_jobs": 3}).settings.max_jobs == 3


def test_another_store_doesnt_take_the_settings_out_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    document = {"store": "real.sqlite", "assets": "store", "max_token_days": 5, "max_jobs": 2}
    path.write_text(json.dumps(document))
    before = path.read_text()
    other = AppContext.from_settings(tmp_path / "other.sqlite", settings_path=path)
    try:
        assert path.read_text() == before
        assert (other.settings.max_token_days, other.settings.max_jobs) == (5, 2)
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.add_user(other, "alex", "runner", "never")
    finally:
        other.close()
    with _opened(path) as real:
        assert (real.settings.max_token_days, real.settings.max_jobs) == (5, 2)
        assert "max_token_days" not in path.read_text()  # its own store takes them


def test_another_settings_file_beside_it_keeps_to_the_limit(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    mine = path.with_name("mine.json")
    mine.write_text(json.dumps({"store": "sqlcipher:///mine.sqlite", "assets": "store"}))
    with _opened(mine) as other:
        assert access.create_token(other, "x", "alex", expires="never")
        _limit(ctx, 5)
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.create_token(other, "x", "alex", expires="never")
        _limit(other, 3)  # the lower one counts
        with pytest.raises(BadRequest, match="at most 3 days"):
            access.create_token(other, "x", "alex", expires=4)
        _limit(other, 30)
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.create_token(other, "x", "alex", expires=6)


@pytest.fixture
def prod(tmp_path: Path) -> Iterator[AppContext]:
    """A project whose settings file isn't called studio.json, with a user and no limit yet."""
    path = tmp_path / "prod.json"
    path.write_text(json.dumps({"store": "prod.sqlite", "assets": "store"}))
    with _opened(path) as ctx:
        access.add_user(ctx, "alex", "runner")
        yield ctx


@pytest.mark.parametrize("name", ["studio.json", "third.json"])
def test_a_limit_counts_whatever_the_files_are_called(prod: AppContext, name: str) -> None:
    assert prod.settings_path is not None
    file = prod.settings_path.with_name(name)
    file.write_text(json.dumps({"store": "other.sqlite", "assets": "store"}))
    with _opened(file) as other:
        assert access.create_token(other, "x", "alex", expires="never")
        _limit(prod, 5)
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.create_token(other, "x", "alex", expires="never")
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.add_user(other, "nina", "runner", 6)
        assert access.list_tokens(other, "alex").max_days == 5
        _limit(prod, None)
        _limit(other, 3)  # the other way round
        with pytest.raises(BadRequest, match="at most 3 days"):
            access.create_token(prod, "x", "alex", expires="never")


def test_a_server_that_only_checks_logins_is_known_too(prod: AppContext) -> None:
    """As with users that an earlier version made, which noted no files."""
    assert prod.settings_path is not None
    token = access.create_token(prod, "x", "alex").token
    _limit(prod, 5)
    store = prod.access.store()
    assert store is not None
    store.delete("settings_files", {})
    with _opened(prod.settings_path) as again:
        assert _works(again, token)
    file = prod.settings_path.with_name("third.json")
    file.write_text(json.dumps({"store": "other.sqlite", "assets": "store"}))
    with _opened(file) as other, pytest.raises(BadRequest, match="at most 5 days"):
        access.create_token(other, "x", "alex", expires="never")


def test_a_file_whose_store_isnt_there_yet_blocks_no_tokens(prod: AppContext) -> None:
    assert prod.settings_path is not None
    file = prod.settings_path.with_name("third.json")
    file.write_text(json.dumps({"store": "third.sqlite", "assets": "store"}))
    looks = AppContext.from_settings(settings_path=file, reads=True)
    assert access.list_users(looks).users
    looks.close()
    assert not file.with_name("third.sqlite").exists()
    assert access.create_token(prod, "x", "alex", expires="never")
    with _opened(file) as other:
        _limit(other, 5)
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.create_token(prod, "x", "alex", expires="never")


def test_the_limit_can_be_changed_after_a_move_before_the_restart(prod: AppContext) -> None:
    _limit(prod, 5)
    settings_uc.save_settings(prod, {**prod.settings.to_dict(), "store": "new.sqlite"})
    _limit(prod, 30)
    _limit(prod, None)
    assert prod.settings_path is not None
    with _opened(prod.settings_path) as again:
        assert again.settings.max_token_days is None


def test_a_group_is_told_to_choose_another_store(ctx: AppContext, tmp_path: Path) -> None:
    """It can't save a limit, so that is no advice."""
    path = tmp_path / "elsewhere.json"
    path.write_text(json.dumps({"store": "sqlcipher:///elsewhere.sqlite", "assets": "store"}))
    with _opened(path) as other:
        _limit(other, 5)
        taken = other.store
    sales = ctx.groups.open(ctx.groups.find("sales"))
    with pytest.raises(Invalid) as refused:
        settings_uc.save_settings(sales, {**sales.settings.to_dict(), "store": taken})
    assert list(refused.value.errors) == ["store"]
    assert "another store" in refused.value.errors["store"]
    with _opened(path) as other:
        assert other.settings.max_token_days == 5


def test_a_file_that_has_other_users_now_doesnt_count(prod: AppContext) -> None:
    assert prod.settings_path is not None
    file = prod.settings_path.with_name("third.json")
    file.write_text(json.dumps({"store": "prod.sqlite", "max_token_days": 5}))
    with _opened(file) as other:
        assert access.list_tokens(other, "alex").max_days == 5
    moved = {"store": "postgresql://u@127.0.0.1:1/none?schema=s", "assets": "store"}
    file.write_text(json.dumps(moved))
    assert access.create_token(prod, "x", "alex", expires="never")


def test_a_deleted_settings_file_blocks_no_tokens(prod: AppContext) -> None:
    assert prod.settings_path is not None
    file = prod.settings_path.with_name("third.json")
    file.write_text(json.dumps({"store": "prod.sqlite", "max_token_days": 5}))
    with _opened(file) as other:
        assert access.list_tokens(other, "alex").max_days == 5
    with pytest.raises(BadRequest, match="at most 5 days"):
        access.create_token(prod, "x", "alex", expires="never")
    file.write_text("{")
    with pytest.raises(Unavailable, match="third.json"):  # nobody knows its limit
        access.create_token(prod, "x", "alex")
    file.unlink()
    assert access.create_token(prod, "x", "alex", expires="never")


def test_who_is_refused_learns_which_file_to_put_right(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    mine = path.with_name("mine.json")
    mine.write_text(json.dumps({"store": "sqlcipher:///mine.sqlite", "assets": "store"}))
    with _opened(mine) as other:
        path.write_text("{")
        with pytest.raises(Unavailable, match="studio.json") as refused:
            access.create_token(other, "x", "alex")
        assert str(path.parent) not in str(refused.value)


@pytest.mark.parametrize("damaged", ["{bad", "null", None, 5])
def test_damaged_settings_in_its_own_store_dont_hide_the_tokens(
    ctx: AppContext, damaged: Any
) -> None:
    made = access.create_token(ctx, "x", "boss")
    http = _bearer(ctx, made.token)
    ctx.run_store().update("project_settings", {}, {"settings": damaged})
    ctx._settings_checked = 0.0
    with pytest.raises(Unavailable):
        access.create_token(ctx, "y", "alex")
    assert len(access.list_tokens(ctx, "alex").tokens) == 1
    with pytest.raises(Invalid):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    ctx._settings_checked = 0.0
    assert http.get("/api/tokens").status_code == 200
    assert http.get("/api/settings").status_code == 200
    with pytest.raises(SettingsError):
        AppContext.from_settings(settings_path=ctx.settings_path)


def test_a_limit_in_the_file_counts_until_it_is_in_the_store(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    document = {"store": "sqlcipher:///named.sqlite", "assets": "store", "max_token_days": 5}
    path.write_text(json.dumps(document))
    with pytest.raises(BadRequest, match="at most 5 days"):
        access.create_token(ctx, "x", "alex", expires="never")


def test_no_save_gives_up_settings_in_the_store_that_cant_be_read(ctx: AppContext) -> None:
    path = ctx.settings_path
    assert path is not None
    (folder := path.parent / "own").mkdir()
    _limit(ctx, 5)
    kept = json.dumps({**ctx.settings.to_dict(), "of_a_newer_version": 1})
    ctx.run_store().update("project_settings", {}, {"settings": kept})
    before = path.read_text()
    own = AppContext.from_settings(settings_path=path, workflows_dir=folder)
    try:
        with pytest.raises(Invalid):
            settings_uc.import_settings(own, {"max_jobs": 3})
        assert path.read_text() == before
    finally:
        own.close()


def _full_disk(*_: Any) -> None:
    raise OSError("No space left on device")


def test_taking_over_a_limit_confirms_no_server_for_the_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    # What stands in for the client: whether it got the key
    monkeypatch.setattr(context, "_openai_client", lambda settings, send_key: send_key)
    cli.main(["init", str(tmp_path / "f")])
    path = tmp_path / "f" / "studio.json"
    ctx = AppContext.from_settings(settings_path=path)
    try:
        access.add_user(ctx, "boss", "super_admin")
        boss = ctx.access.authenticate(access.create_token(ctx, "t", "boss").token)
        with acting_as(replace(boss, confirmed=True)):

            def save(send_key: bool = False, **changed: Any) -> Any:
                document = {**settings_uc.get_settings(ctx).settings.to_dict(), **changed}
                return settings_uc.save_settings(ctx, document, send_key)

            new = {"base_url": "http://new.example/v1", "model": "m"}
            assert save(**new).api_key_withheld
            path.write_text(json.dumps({**json.loads(path.read_text()), "max_token_days": 7}))
            assert settings_uc.import_settings(ctx, {"max_jobs": 3}).api_key_withheld
            with monkeypatch.context() as patch, pytest.raises(OSError):
                patch.setattr(settings_uc, "keep_settings", _full_disk)
                save(max_jobs=4)
            assert settings_uc.get_settings(ctx).api_key_withheld
            save(base_url="http://other.example/v1")
            assert save(**new).api_key_withheld and ctx.llm_client is False
            assert not save(send_key=True).api_key_withheld and ctx.llm_client is True
    finally:
        ctx.close()


def test_who_doesnt_know_the_limit_doesnt_lift_it(ctx: AppContext) -> None:
    _limit(ctx, 30)
    document = settings_uc.get_settings(ctx).settings.to_dict()
    del document["max_token_days"]
    assert settings_uc.save_settings(ctx, document).settings.max_token_days == 30
    document["max_token_days"] = None
    assert settings_uc.save_settings(ctx, document).settings.max_token_days is None


def test_only_super_admins_set_it(ctx: AppContext) -> None:
    ann = access.add_user(ctx, "ann", "admin").token
    http = _bearer(ctx, ann.token)
    view = http.get("/api/settings").json()
    assert "max_token_days" in view["locked"]
    _limit(ctx, 30)
    changed = {**view["settings"], "max_jobs": 2}  # they don't see it, and don't reset it
    assert http.put("/api/settings", json=changed).status_code == 200
    assert ctx.settings.max_token_days == 30
    answer = http.put("/api/settings", json={**changed, "max_token_days": 900})
    assert answer.status_code == 403
    with acting_as(ctx.access.authenticate(ann.token)), pytest.raises(Forbidden):
        _limit(ctx, 900)


# ---------------------------------------------------------------------- who asks


def test_what_a_client_sends() -> None:
    """A Studio of an earlier version takes no null as the expiry."""
    sent: List[Any] = []
    for expires in ({}, {"expires": "30"}, {"expires": ""}):
        sent += [
            Operations.create_token("x", **expires).body,
            Operations.add_user("x", **expires).body,
        ]
    assert [body.get("expires", "none") for body in sent] == ["none", "none", "30", "30", "", ""]


def test_what_is_shown(ctx: AppContext) -> None:
    first = access.create_token(ctx, "first", "alex", expires=5)
    http = _bearer(ctx, first.token)
    made = _make(http)
    assert f"made with ({first.token_id})" in RENDER["create_token"](made)
    assert "made with" not in RENDER["create_token"](first.model_dump())
    listed = http.get("/api/tokens").json()
    assert (listed["max_days"], listed["login_ends_at"]) == (None, first.expires_at)
    assert "max_days" not in RENDER["list_tokens"](listed)
    _limit(ctx, 30)
    assert http.get("/api/tokens").json()["max_days"] == 30
    of_others = _bearer(ctx, access.create_token(ctx, "t", "boss").token)
    assert of_others.get("/api/tokens?user=alex").json()["login_ends_at"] is None


@needs_browser
def test_the_page_offers_what_is_possible(ctx: AppContext) -> None:
    _limit(ctx, 60)
    token = access.create_token(ctx, "phone", "alex", 20).token
    link = access.login_link(ctx, "alex").path
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            const token = {json.dumps(token)};
            await open("#/settings");
            await page.getByLabel("Personal token").fill(token);
            await page.keyboard.press("Enter");
            const section = page.getByRole("region", {{ name: "Your tokens" }});
            const expires = section.getByLabel("Expires after");
            const offered = await until(async () => {{
              const all = await expires.locator("option").allTextContents();
              return all.includes("60 days") && all;
            }});
            const chosen = await expires.inputValue();
            const note = await section.getByText("Your login depends on a token").textContent();
            await section.getByLabel("What it is for").fill("laptop");
            await section.getByRole("button", {{ name: "Create token" }}).click();
            const dialog = page.getByRole("dialog", {{ name: "Confirm that it is you" }});
            await dialog.getByLabel("Personal token").fill(token);
            await page.keyboard.press("Enter");
            const shown = await section.locator(".new-token").textContent();
            const row = await section.locator("tbody tr", {{ hasText: "laptop" }}).textContent();
            const asked = [];
            page.removeAllListeners("dialog");
            page.on("dialog", (d) => {{ asked.push(d.message()); d.dismiss(); }});
            await section.getByRole("button", {{ name: "Revoke phone" }}).click();
            // With a link there is nothing that they end with
            const other = await (await browser.newContext()).newPage();
            await other.goto(`${{url}}/{link}`); await other.locator("#me summary").waitFor();
            await other.goto(`${{url}}/#/settings`);
            await other.getByLabel("What it is for").fill("desk");
            await other.getByRole("button", {{ name: "Create token" }}).click();
            const free = await other.locator(".new-token").textContent();
            return {{ offered, chosen, note, shown, row, asked, free }};
            """,
        )
    assert found["offered"] == ["30 days", "60 days"] and found["chosen"] == "60"
    assert "login link" in found["note"]
    assert "with the token you made it with" in found["shown"]
    assert "made with phone" in found["row"]
    assert "laptop" in found["asked"][0]
    assert "It works until" in found["free"] and "made it with" not in found["free"]


@needs_browser
def test_a_new_login_in_another_tab_changes_what_the_form_says(ctx: AppContext) -> None:
    token = access.create_token(ctx, "phone", "alex", 20).token
    link = access.login_link(ctx, "alex").path
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            await open("#/settings");
            await page.getByLabel("Personal token").fill({json.dumps(token)});
            await page.keyboard.press("Enter");
            const section = page.getByRole("region", {{ name: "Your tokens" }});
            const note = section.getByText("Your login depends on a token");
            await note.waitFor();
            const name = section.getByLabel("What it is for");
            const expires = section.getByLabel("Expires after");
            await expires.selectOption("30");
            await name.fill("half typed");
            await name.evaluate((field) => field.setSelectionRange(2, 4));
            const back = () => page.evaluate(() => window.dispatchEvent(new Event("focus")));
            const state = async () => [await note.count(), await expires.locator("option").count(), await expires.inputValue(), await name.inputValue(),
              await name.evaluate((field) => [field === document.activeElement, field.selectionStart, field.selectionEnd])];

            // While the server can't be reached, what is shown stays
            await page.route("**/api/tokens", (route) => route.abort());
            const refused = page.waitForEvent("requestfailed");
            await back(); await refused; await page.waitForTimeout(100);
            const offline = await state();
            await page.unroute("**/api/tokens");

            // Nothing changed: nothing is drawn again, under a click for example
            const button = await section.getByRole("button", {{ name: "Revoke phone" }}).elementHandle();
            const same = page.waitForResponse("**/api/tokens");
            await back(); await same; await page.waitForTimeout(100);
            const kept = await button.evaluate((node) => node.isConnected);

            const other = await context.newPage();
            await open({json.dumps(link)}, other); await other.waitForURL(/#\/$/); // logged in anew, not still by the old cookie
            await page.route("**/api/tokens", async (route) => {{ // the server's longest time, set meanwhile
              const response = await route.fetch();
              await route.fulfill({{ response, json: {{ ...await response.json(), max_days: 60 }} }});
            }});
            await back();
            await note.waitFor({{ state: "detached" }});
            return {{ offline, kept, after: await state() }};
            """,
        )
    field = ["half typed", [True, 2, 4]]
    assert found["offline"] == [1, 4, "30", *field]
    assert found["kept"]
    assert found["after"] == [0, 2, "30", *field]


@needs_browser
@pytest.mark.parametrize("other_tab", [False, True])
def test_so_does_a_login_after_the_session_ended(ctx: AppContext, other_tab: bool) -> None:
    """In the dialog that asks for it, or in another tab while the dialog is open."""
    token = access.create_token(ctx, "phone", "alex", 20).token
    lasting = access.create_token(ctx, "lasting", "alex", "never").token
    link = access.login_link(ctx, "alex").path
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            await open("#/settings");
            await page.getByLabel("Personal token").fill({json.dumps(token)});
            await page.keyboard.press("Enter");
            const section = page.getByRole("region", {{ name: "Your tokens" }});
            const note = section.getByText("Your login depends on a token");
            await note.waitFor();
            await section.getByLabel("What it is for").fill("half typed");
            await context.clearCookies();
            await page.evaluate(() => loadSession());
            const dialog = page.locator("dialog.login-dialog");
            await dialog.waitFor();
            if ({json.dumps(other_tab)}) {{
              const other = await context.newPage();
              await open({json.dumps(link)}, other); await other.locator("#me summary").waitFor();
              await page.evaluate(() => window.dispatchEvent(new Event("focus")));
            }} else {{
              await dialog.getByLabel("Personal token").fill({json.dumps(lasting)});
              await dialog.getByRole("button", {{ name: "Log in" }}).click();
            }}
            await dialog.waitFor({{ state: "detached" }});
            await note.waitFor({{ state: "detached" }});
            return section.getByLabel("What it is for").inputValue();
            """,
        )
    assert found == "half typed"


@needs_browser
@pytest.mark.parametrize("by_proxy", [False, True])
def test_the_dialog_says_what_helps(ctx: AppContext, by_proxy: bool) -> None:
    """A login link doesn't help somebody whom the proxy logs in: its login goes first."""
    token = access.create_token(ctx, "t", "alex").token
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        said = in_browser(
            url,
            f"""
            await page.route("**/api/session", async (route) => {{
              const response = await route.fetch();
              await route.fulfill({{ response, json: {{ ...await response.json(), by_proxy: {json.dumps(by_proxy)} }} }});
            }});
            await open("#/settings");
            await page.getByLabel("Personal token").fill({json.dumps(token)});
            await page.keyboard.press("Enter");
            await page.getByLabel("What it is for").fill("laptop");
            await page.getByRole("button", {{ name: "Create token" }}).click();
            const said = await page.locator("#confirm-hint").textContent();
            await page.unrouteAll({{ behavior: "ignoreErrors" }}); // the page asks now and then
            return said;
            """,
        )
    assert ("tyrocraft tokens create NAME --user alex" in said) == by_proxy
    assert ("tyrocraft users link alex" in said) != by_proxy
