"""Users, roles and personal tokens (application/access.py, application/roles.py)."""

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, List

import pytest

from tyrocraft.application import access as uc
from tyrocraft.application import roles
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    NotFound,
    Unauthorized,
)
from tyrocraft.application.roles import Caller, ConfirmationNeeded, acting_as
from tyrocraft.interfaces.client.protocol import Operation, Operations


@pytest.fixture
def ctx(tmp_path: Path) -> Any:
    context = AppContext.from_store(tmp_path / "runs.sqlite")
    yield context
    context.close()


def _as(ctx: AppContext, name: str) -> Any:
    return acting_as(ctx.access.person(ctx.access.user(name)["user_id"]))


def _refused(kind: type, call: Callable[..., Any], *args: Any, **kwargs: Any) -> str:
    with pytest.raises(kind) as raised:
        call(*args, **kwargs)
    assert isinstance(raised.value, ApplicationError)
    return raised.value.message


def test_a_token_is_shown_once_and_only_its_hash_is_kept(ctx: AppContext, tmp_path: Path) -> None:
    token = uc.add_user(ctx, "Alex", "runner").token.token
    assert token.startswith(uc.TOKEN_PREFIX)
    person = ctx.access.authenticate(token)
    assert (person.name, person.role_in("default")) == ("alex", "runner")
    assert ctx.access.authenticate(token)  # not only once
    ctx.close()
    for file in tmp_path.iterdir():
        assert token.encode() not in file.read_bytes(), file
    assert os.stat(tmp_path / uc.ACCESS_FILE).st_mode & 0o077 == 0


def test_expired_revoked_and_disabled(ctx: AppContext) -> None:
    uc.add_user(ctx, "boss", "super_admin")
    first = uc.add_user(ctx, "alex", "runner", expires="never").token
    assert first.expires_at is None
    second = uc.create_token(ctx, "laptop", "alex", expires=1)
    assert second.expires_at is not None
    until = datetime.fromisoformat(second.expires_at)
    assert until.utcoffset() == timedelta(0)
    store = ctx.access.store()
    assert store is not None
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    store.update_one("tokens", {"token_id": second.token_id}, {"expires_at": past})
    assert "expired" in _refused(Unauthorized, ctx.access.authenticate, second.token)

    uc.disable_user(ctx, "alex")
    _refused(Unauthorized, ctx.access.authenticate, first.token)
    uc.enable_user(ctx, "alex")
    ctx.access.authenticate(first.token)
    uc.revoke_token(ctx, first.token_id)
    _refused(Unauthorized, ctx.access.authenticate, first.token)
    third = uc.create_token(ctx, "again", "alex").token
    uc.remove_user(ctx, "alex")
    uc.add_user(ctx, "alex", "admin")  # somebody else of that name
    _refused(Unauthorized, ctx.access.authenticate, third)
    _refused(Unauthorized, ctx.access.authenticate, "")


def test_a_limited_token_does_no_more_than_its_limit_nor_its_user(ctx: AppContext) -> None:
    uc.add_user(ctx, "boss", "super_admin")
    uc.add_user(ctx, "alex", "creator")

    def role(token: str) -> Any:
        return ctx.access.authenticate(token).role_in("default")

    limited = uc.create_token(ctx, "client", "alex", max_role="runner").token
    grouped = uc.create_token(ctx, "client", "alex", only_group="default").token
    assert (role(limited), role(grouped)) == ("runner", "creator")
    assert ctx.access.authenticate(grouped).role_in("sales") is None
    uc.set_role(ctx, "alex", "viewer")
    assert (role(limited), role(grouped)) == ("viewer", "viewer")
    uc.set_role(ctx, "alex", "admin")
    assert (role(limited), role(grouped)) == ("runner", "admin")
    uc.set_role(ctx, "alex", "super_admin")
    assert (role(limited), role(grouped)) == ("runner", "admin")  # never super admin
    with acting_as(ctx.access.authenticate(grouped)):
        for call in (
            lambda: uc.create_token(ctx, "more"),
            lambda: uc.list_tokens(ctx),
            lambda: uc.add_user(ctx, "eve", "admin"),
            lambda: uc.set_role(ctx, "alex", "viewer"),
            lambda: uc.revoke_token(ctx, "x"),
        ):
            assert "limited" in _refused(Forbidden, call)


def test_limits_that_make_no_sense_are_refused(ctx: AppContext) -> None:
    uc.add_user(ctx, "alex", "runner")
    uc.add_user(ctx, "nobody")
    for user, limit in (
        ("alex", {"max_role": "creator"}),
        ("alex", {"max_role": "super_admin"}),
        ("alex", {"max_role": "runer"}),
        ("alex", {"only_group": "sales"}),
        ("nobody", {"only_group": "default"}),
        ("alex", {"expires": "0"}),
        ("alex", {"expires": "soon"}),
        ("alex", {"expires": True}),
        ("alex", {"expires": 10**12}),
    ):
        _refused(BadRequest, uc.create_token, ctx, "client", user, **limit)
    assert len(uc.list_tokens(ctx, "alex").tokens) == 1


def test_names_and_roles(ctx: AppContext) -> None:
    for name in ("", "a b", "../x", "ä", "a" * 101, None, "-a"):
        _refused(BadRequest, uc.add_user, ctx, name)
    assert "runer" in _refused(BadRequest, uc.add_user, ctx, "alex", "runer")
    assert uc.list_users(ctx).users == []
    uc.add_user(ctx, "Alex@example.org")
    _refused(Conflict, uc.add_user, ctx, "alex@EXAMPLE.org")
    _refused(BadRequest, uc.set_role, ctx, "alex@example.org", None)
    _refused(NotFound, uc.set_role, ctx, "bo", "runner")


def test_the_last_super_admin_stays(ctx: AppContext) -> None:
    uc.add_user(ctx, "boss", "super_admin")
    uc.add_user(ctx, "second", "super_admin")
    uc.disable_user(ctx, "second")
    for call in (uc.disable_user, uc.remove_user):
        assert "last super admin" in _refused(Conflict, call, ctx, "boss")
    for role in ("admin", "none"):
        _refused(Conflict, uc.set_role, ctx, "boss", role)
    uc.enable_user(ctx, "second")
    assert uc.set_role(ctx, "boss", "admin").groups == {"default": "admin"}


def test_a_group_admin_manages_the_members_of_the_group_only(ctx: AppContext) -> None:
    for name, role in (("boss", "super_admin"), ("ann", "admin"), ("alex", "runner")):
        uc.add_user(ctx, name, role)
    with _as(ctx, "ann"):
        assert uc.set_role(ctx, "alex", "admin").groups == {"default": "admin"}
        _refused(Forbidden, uc.set_role, ctx, "alex", "super_admin")
        _refused(Forbidden, uc.set_role, ctx, "boss", "viewer")
        _refused(Forbidden, uc.create_token, ctx, "client", "alex")
        ctx.group = "sales"  # where Ann is nobody
        _refused(Forbidden, uc.set_role, ctx, "alex", "viewer")
        ctx.group = "default"
        _refused(ConfirmationNeeded, uc.create_token, ctx, "mine")
    with acting_as(replace(ctx.access.person(ctx.access.user("ann")["user_id"]), confirmed=True)):
        token = uc.create_token(ctx, "mine")
        assert [t.name for t in uc.list_tokens(ctx).tokens] == ["first token", "mine"]
    with _as(ctx, "alex"):
        _refused(NotFound, uc.revoke_token, ctx, token.token_id)
    changes = uc.access_changes(ctx, limit=2)
    assert changes.total == 5 and len(changes.changes) == 2
    assert changes.changes[0].by == "ann" and token.token not in changes.changes[0].change


def test_checking_an_operation() -> None:
    runner = Caller("r", "1", groups={"default": "runner"})
    runner.check("start_run", "default")
    assert "creator" in _refused(Forbidden, runner.check, "save_workflow", "default")
    _refused(NotFound, runner.check, "list_runs", "sales")
    runner.check("list_tokens", "sales")
    _refused(Forbidden, Caller("a", "2", groups={"default": "admin"}).check, "new", "default")
    Caller("s", "3", super_admin=True).check("new", "default")


def test_every_operation_and_route_has_a_role() -> None:
    pytest.importorskip("starlette")
    from tyrocraft.interfaces.api import ROUTERS

    declared = {n for n, value in vars(Operations).items() if isinstance(value, Operation)}
    routes: List[str] = [r.name for router in ROUTERS for r in router.routes]
    kinds = {"take_over_claim", "server_log"}  # of act_on_escalation, and of logs
    assert declared | set(routes) - roles.WITHOUT_LOGIN == set(roles.OPERATIONS) - kinds


def test_without_users_nothing_is_created(ctx: AppContext, tmp_path: Path) -> None:
    assert uc.list_users(ctx).users == [] and uc.list_tokens(ctx).tokens == []
    assert uc.access_changes(ctx).total == 0
    _refused(Unauthorized, ctx.access.authenticate, "tyro_x")
    _refused(NotFound, uc.disable_user, ctx, "alex")
    assert not (tmp_path / uc.ACCESS_FILE).exists()


def test_a_store_that_was_deleted_meanwhile_is_not_used_any_more(
    ctx: AppContext, tmp_path: Path
) -> None:
    token = uc.add_user(ctx, "alex", "runner").token.token
    for file in tmp_path.glob("access.sqlite*"):
        file.unlink()
    _refused(Unauthorized, ctx.access.authenticate, token)
    uc.add_user(ctx, "alex", "runner")


def test_a_store_replaced_during_a_change_blocks_nobody(ctx: AppContext, tmp_path: Path) -> None:
    uc.add_user(ctx, "alex", "runner")
    store = ctx.access.store()
    assert store is not None
    with store.transaction():
        for file in tmp_path.glob("access.sqlite*"):
            file.unlink()
        other = threading.Thread(target=ctx.access.users, daemon=True)
        other.start()
        time.sleep(0.2)  # it closes the old store, which waits for this transaction
        assert ctx.access._guard.acquire(timeout=5)
        ctx.access._guard.release()
    other.join(5)
    assert not other.is_alive()


def test_token_names(ctx: AppContext) -> None:
    uc.add_user(ctx, "alex")
    for name in ("", " ", "\ud800", "a\nb", "a" * 101, None, 5):
        _refused(BadRequest, uc.create_token, ctx, name, "alex")


def test_the_command_line(tmp_path: Path) -> None:
    def run(*args: str, code: int = 0) -> str:
        command = [sys.executable, "-m", "tyrocraft.cli", *args]
        done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=60)
        assert done.returncode == code, done.stderr
        return done.stdout + done.stderr

    run("init")
    shown = run("users", "add", "alex", "--role", "runner")
    [token] = [w for w in shown.split() if w.startswith(uc.TOKEN_PREFIX)]
    assert "runner in default" in run("users", "list")
    later = run("tokens", "list", "--json") + run("users", "changes")
    assert token not in later and "added the user alex as runner" in later
    limited = run("tokens", "create", "laptop", "--user", "alex", "--max-role", "viewer", "--json")
    assert json.loads(limited)["max_role"] == "viewer"
    run("tokens", "create", "laptop", "--user", "alex", "--max-role", "admin", code=2)
    run("users", "set-role", "alex", "none")
    run("users", "disable", "alex")
    run("users", "remove", "alex")
    run("users", "remove", "alex", code=3)


def test_the_api_answers_this_machine_only(tmp_path: Path) -> None:
    pytest.importorskip("starlette")
    from starlette.testclient import TestClient

    from tyrocraft.studio import create_app

    http = TestClient(create_app(tmp_path / "runs.sqlite"))
    made = http.post("/api/users", json={"name": "alex", "role": "runner"})
    assert made.status_code == 201 and made.json()["token"]["token"]
    assert http.post("/api/users", json={"name": "bo", "rolle": "admin"}).status_code == 400
    assert "token" not in http.get("/api/tokens").json()["tokens"][0]
    far = {"x-forwarded-for": "10.0.0.9"}
    assert http.get("/api/users", headers=far).status_code == 403
    assert http.post("/api/tokens", headers=far, json={"name": "x"}).status_code == 403
