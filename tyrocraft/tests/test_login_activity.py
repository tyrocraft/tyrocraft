"""Where tokens and logins are used, and what people are warned of (application/uses.py,
application/activity.py)."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import Mock

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, activity, events, groups, run_tokens, uses  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import BadRequest, Forbidden, NotFound  # noqa: E402
from tyrocraft.application.models import LoginActivity  # noqa: E402
from tyrocraft.application.roles import acting_as  # noqa: E402
from tyrocraft.interfaces.guard import ProxyLogin, TokenGuard  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_studio_mcp import HEADERS, INITIALIZE, serving  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[AppContext]:
    monkeypatch.setattr(uses, "REFUSAL_EVERY", 0.0)
    cli.main(["init", "--served", str(tmp_path / "p")])
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    context: AppContext = app.state.ctx
    context.app = app  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    access.add_user(context, "alex", "runner")
    yield context
    context.close()


def _from(
    ctx: AppContext, address: str, token: Optional[str] = None, agent: str = "curl/8.1"
) -> TestClient:
    headers = {"user-agent": agent, "origin": "http://127.0.0.1"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    return TestClient(ctx.app, headers=headers, client=(address, 5))  # type: ignore[attr-defined]


def _seen(ctx: AppContext, user: str = "alex") -> LoginActivity:
    return activity.login_activity(ctx, user)


def _places(ctx: AppContext) -> List[Any]:
    return sorted((p.address, p.program, p.kind, p.refused) for p in _seen(ctx).places)


def _store(ctx: AppContext) -> Any:
    return ctx.access.store()


def test_one_record_for_each_place(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    for _ in range(3):
        assert _from(ctx, "10.0.0.1", token.token).get("/api/workflows").status_code == 200
    _from(ctx, "10.0.0.1", token.token, FIREFOX).get("/api/workflows")
    _from(ctx, "2001:db8:1:2:3:4:5:6", token.token).get("/api/workflows")
    _from(ctx, "2001:db8:1:2:9:9:9:9", token.token).get("/api/workflows")
    assert _places(ctx) == [
        ("10.0.0.1", "Firefox on Windows", "token", 0),
        ("10.0.0.1", "curl", "token", 0),
        ("2001:db8:1:2::/64", "curl", "token", 0),
    ]
    assert {p.name for p in _seen(ctx).places} == {"t"}
    assert _seen(ctx, "boss").places == []


def test_nothing_is_written_for_each_request(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = access.create_token(ctx, "t", "alex")
    written: List[Any] = []
    real = uses.Uses._keep
    monkeypatch.setattr(
        uses.Uses, "_keep", staticmethod(lambda *a: (written.append(a), real(*a))[1])
    )
    http = _from(ctx, "10.0.0.1", token.token)
    for _ in range(5):
        http.get("/api/workflows")
    assert len(written) == 1
    monkeypatch.setattr(uses, "REFUSAL_EVERY", 100.0)
    for _ in range(5):
        assert http.get("/api/users").status_code == 403
    assert len(written) == 2
    assert _places(ctx)[0][3] == 5  # those that wait are there when somebody looks


def test_a_browsers_login_and_the_token_it_began_with(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    http = _from(ctx, "10.0.0.2", agent=FIREFOX)
    assert http.post("/api/session", json={"token": token.token}).status_code == 200
    http.get("/api/workflows")
    found = http.get("/api/logins").json()
    assert sorted(p["kind"] for p in found["places"]) == ["login", "token"]
    assert [(login["here"], login["token"]) for login in found["logins"]] == [(True, "t")]
    assert found["address"] == found["logins"][0]["address"] == "10.0.0.2"
    assert found["logins"][0]["program"] == "Firefox on Windows"
    text = json.dumps(found)
    assert token.token not in text and not any(c.value in text for c in http.cookies.jar)


def test_ending_one_login(ctx: AppContext) -> None:
    code = access.login_link(ctx, "alex").path.rpartition("/")[2]
    other, mine = _from(ctx, "10.0.0.3"), _from(ctx, "10.0.0.4")
    assert other.post("/api/session", json={"code": code}).status_code == 200
    token = access.create_token(ctx, "t", "alex").token
    assert mine.post("/api/session", json={"token": token}).status_code == 200
    there = next(x for x in mine.get("/api/logins").json()["logins"] if not x["here"])
    access.add_user(ctx, "sam", "admin")
    sam = _from(ctx, "10.0.0.5", access.create_token(ctx, "s", "sam").token)
    assert sam.delete(f"/api/logins/{there['login_id']}").status_code == 404
    assert other.get("/api/workflows").status_code == 200
    assert mine.delete(f"/api/logins/{there['login_id']}").status_code == 200
    assert other.get("/api/workflows").status_code == 401
    assert mine.get("/api/workflows").status_code == 200
    assert access.token_changes(ctx, "alex").changes[0].change == "ended a login of alex"
    assert [p.ended for p in _seen(ctx).places if p.address == "10.0.0.3"] == [True]
    with pytest.raises(NotFound):
        activity.end_login(ctx, there["login_id"])


def test_what_the_role_doesnt_allow_counts_as_refused(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex", max_role="viewer")
    http = _from(ctx, "10.0.0.1", token.token)
    http.get("/api/users")
    http.post("/api/tokens", json={"name": "more"})  # checked in the use case
    http.get("/api/runs/nope")  # not found is no refusal
    assert _places(ctx) == [("10.0.0.1", "curl", "token", 2)]
    assert _seen(ctx).warnings == []  # twice may be a mistake
    for _ in range(3):
        http.get("/api/users")
    [warning] = _seen(ctx).warnings
    assert (warning.kind, warning.token_id) == ("refused", token.token_id)
    assert "5 times" in warning.text and "10.0.0.1 with curl" in warning.text


def test_asking_for_the_token_again_is_no_refusal(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex").token
    other = access.create_token(ctx, "other", "alex")
    http = _from(ctx, "10.0.0.1")
    http.post("/api/session", json={"token": token})
    assert http.post("/api/tokens", json={"name": "x"}).json()["confirm"]
    assert [p.refused for p in _seen(ctx).places] == [0, 0]
    confirm = {"x-confirm-token": other.token}
    assert http.post("/api/tokens", json={"name": "x"}, headers=confirm).status_code == 201
    assert "other" in {p.name for p in _seen(ctx).places}  # it was used, too


def test_refused_through_mcp(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """The answer to such a call is a 200."""
    token = access.create_token(ctx, "t", "alex", max_role="viewer").token
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "execute_workflow",
            "arguments": {"file": "x.json", "workflow_input": {}},
        },
    }
    import httpx

    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        headers = {**HEADERS, "authorization": f"Bearer {token}"}
        assert httpx.post(f"{url}/mcp", json=INITIALIZE, headers=headers).status_code == 200
        answer = httpx.post(f"{url}/mcp", json=call, headers=headers)
    assert answer.status_code == 200 and "needs the role" in answer.text
    assert [p.refused for p in _seen(ctx).places] == [1]


def test_the_mcp_server_of_its_own_notes_it_too(ctx: AppContext) -> None:
    from starlette.responses import PlainTextResponse

    token = access.create_token(ctx, "t", "alex").token
    guard = TokenGuard(PlainTextResponse("ok"), "server", ctx)
    for sent in (token, "server"):
        headers = {"authorization": f"Bearer {sent}", "user-agent": "claude-code/2.0"}
        http = TestClient(guard, headers=headers, client=("10.0.0.9", 1))
        assert http.get("/").status_code == 200
    assert _places(ctx) == [("10.0.0.9", "claude-code", "token", 0)]


@pytest.mark.parametrize("end", ["revoke", "expire"])
def test_a_token_that_is_tried_after_its_end(ctx: AppContext, end: str) -> None:
    token = access.create_token(ctx, "old", "alex")
    http = _from(ctx, "10.0.0.7", token.token)
    http.get("/api/workflows")
    if end == "revoke":
        access.revoke_token(ctx, token.token_id)
    else:
        past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        _store(ctx).update("tokens", {"token_id": token.token_id}, {"expires_at": past})
    assert _seen(ctx).warnings == []
    answer = http.get("/api/workflows")
    assert answer.status_code == 401
    assert end == "expire" or answer.json()["error"].startswith("This token isn't valid")
    [warning] = _seen(ctx).warnings
    assert warning.kind == "ended" and "old" in warning.text and "10.0.0.7" in warning.text
    _from(ctx, "10.0.0.8", "tyro_guessed").get("/api/workflows")  # nobody's
    _from(ctx, "10.0.0.8").post("/api/session", json={"token": token.token})  # at the login page
    assert {p.address for p in _seen(ctx).places} == {"10.0.0.7", "10.0.0.8"}


def test_the_studios_own_token_warns_of_nothing(ctx: AppContext) -> None:
    """Each start of the Studio makes one: a command that still has the last one is no sign."""
    token = access.create_token(ctx, "Studio", "alex")
    _store(ctx).update("tokens", {"token_id": token.token_id}, {"local": True})
    http = _from(ctx, "127.0.0.1", token.token)
    http.get("/api/workflows")
    assert _seen(ctx).total == 1
    access.revoke_local_tokens(ctx, [token.token])
    http.get("/api/workflows")
    assert (_seen(ctx).total, _seen(ctx).warnings) == (0, [])


def test_a_token_that_somebody_made(ctx: AppContext) -> None:
    leaked = access.create_token(ctx, "leaked", "alex").token  # on the server: no warning
    mine = access.create_token(ctx, "mine", "alex").token
    thief, own = _from(ctx, "203.0.113.9", leaked), _from(ctx, "10.0.0.1", mine)
    assert thief.post("/api/tokens", json={"name": "backdoor"}).status_code == 201
    assert own.post("/api/tokens", json={"name": "laptop"}).status_code == 201
    [warning] = own.get("/api/logins").json()["warnings"]
    assert warning["kind"] == "created" and "backdoor" in warning["text"]
    assert "203.0.113.9 with curl" in warning["text"]
    boss = _from(ctx, "10.0.0.2", access.create_token(ctx, "b", "boss").token)
    assert boss.post("/api/tokens", json={"name": "given", "user": "alex"}).status_code == 201
    [given, _] = own.get("/api/logins").json()["warnings"]
    assert given["text"] == "The token given was made for you by boss"  # not from where


def test_knowing_about_it_hides_the_warnings_until_then_only(ctx: AppContext) -> None:
    narrow = access.create_token(ctx, "narrow", "alex", max_role="viewer").token
    mine = _from(ctx, "10.0.0.1", access.create_token(ctx, "mine", "alex").token)
    other = _from(ctx, "10.0.0.6", narrow)
    for _ in range(5):
        other.get("/api/users")
    seen = mine.get("/api/logins").json()
    assert len(seen["warnings"]) == 1
    gone = access.create_token(ctx, "gone", "alex")
    access.revoke_token(ctx, gone.token_id)
    _from(ctx, "10.0.0.7", gone.token).get("/api/workflows")  # after they looked
    left = mine.post("/api/logins/seen", json={"until": seen["until"]}).json()
    assert [w["kind"] for w in left["warnings"]] == ["ended"]
    assert left["total"] == 3  # the records stay
    assert "know the warnings" in access.token_changes(ctx, "alex").changes[0].change
    other.get("/api/users")
    assert len(mine.get("/api/logins").json()["warnings"]) == 1  # one more is no "often"
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    for wrong in ("yesterday", "2026-01-01T00:00:00", later):
        answer = mine.post("/api/logins/seen", json={"until": wrong})
        assert answer.status_code == 400, wrong


def test_only_ones_own_and_not_with_a_limited_token(ctx: AppContext) -> None:
    limited = access.create_token(ctx, "l", "alex", only_group="default").token
    with acting_as(ctx.access.authenticate(limited)):
        for call in (
            activity.login_activity,
            lambda c: activity.end_login(c, "x"),
            lambda c: activity.activity_seen(c, datetime.now(UTC).isoformat()),
        ):
            with pytest.raises(Forbidden):
                call(ctx)
    with acting_as(ctx.access.authenticate(access.create_token(ctx, "a", "alex").token)):
        with pytest.raises(Forbidden):
            activity.login_activity(ctx, "boss")
    with pytest.raises(BadRequest):  # on the server itself, one has to say whose
        activity.login_activity(ctx)


def test_many_places_are_counted_together_and_a_list_says_what_it_leaves_out(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uses, "MOST_PLACES", 3)
    monkeypatch.setattr(uses, "USE_EVERY", 0.0)  # not all at once
    token = access.create_token(ctx, "t", "alex", max_role="viewer").token
    for n in range(6):
        _from(ctx, f"10.0.1.{n}", token).get("/api/users")
    found = _seen(ctx)
    assert found.total == 4 and [p.program for p in found.places if p.more] == ["other places"]
    assert {p.address for p in found.places if not p.more} == {f"10.0.1.{n}" for n in (3, 4, 5)}
    assert sum(p.refused for p in found.places) == 6
    some = activity.login_activity(ctx, "alex", limit=1)
    assert (len(some.places), some.total) == (1, 4)


def test_new_names_dont_make_it_write_each_time(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uses, "REFUSAL_EVERY", 100.0)
    monkeypatch.setattr(uses, "MOST_PLACES", 5)
    token = access.create_token(ctx, "t", "alex")
    access.revoke_token(ctx, token.token_id)
    written: List[Any] = []
    real = uses.Uses._keep
    monkeypatch.setattr(
        uses.Uses, "_keep", staticmethod(lambda *a: (written.append(a), real(*a))[1])
    )
    for n in range(40):
        _from(ctx, "10.0.0.1", token.token, f"a{chr(65 + n % 26)}{n}").get("/api/workflows")
    assert len(written) == 6
    found = _seen(ctx)
    assert sum(p.refused for p in found.places) == 40
    [warning] = found.warnings  # not one for each
    assert "and 5 more" in warning.text


def test_a_new_name_each_time_doesnt_hide_refusals(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex", max_role="viewer").token
    for name in ("a", "b", "c", "d", "e"):
        _from(ctx, "10.0.0.1", token, name).get("/api/users")
    assert [w.kind for w in _seen(ctx).warnings] == ["refused"]


def test_whoever_has_a_token_cant_silence_its_warnings(ctx: AppContext) -> None:
    leaked = access.create_token(ctx, "leaked", "alex").token
    second = access.create_token(ctx, "leaked, too", "alex").token
    thief = _from(ctx, "203.0.113.9", leaked)
    backdoor = thief.post("/api/tokens", json={"name": "backdoor"}).json()["token"]
    for token in (leaked, second, backdoor):
        http = _from(ctx, "203.0.113.9", token)
        until = http.get("/api/logins").json()["until"]
        assert not http.post("/api/logins/seen", json={"until": until}).json()["warnings"]
    changes = access.token_changes(ctx, "alex").changes
    assert "from 203.0.113.9 with curl" in changes[0].change
    mine = _from(ctx, "10.0.0.1", second)
    found = mine.get("/api/logins").json()
    assert [w["kind"] for w in found["warnings"]] == ["created"]
    seen = {"until": found["until"]}
    assert not mine.post("/api/logins/seen", json=seen).json()["warnings"]
    assert mine.get("/api/logins").json()["warnings"] == []


def test_refusals_that_go_on(ctx: AppContext) -> None:
    """They can be dismissed while the program goes on, and warn again when there are far more."""
    token = access.create_token(ctx, "n", "alex", max_role="viewer").token
    narrow = _from(ctx, "10.0.0.6", token)
    mine = _from(ctx, "10.0.0.1", access.create_token(ctx, "mine", "alex").token)

    def tries(times: int) -> List[str]:
        for _ in range(times):
            narrow.get("/api/users")
        return [w["text"] for w in mine.get("/api/logins").json()["warnings"]]

    assert "6 times" in tries(6)[0]
    until = mine.get("/api/logins").json()["until"]
    tries(1)
    assert not mine.post("/api/logins/seen", json={"until": until}).json()["warnings"]
    assert tries(42) == []
    assert "50 times" in tries(1)[0]
    until = mine.get("/api/logins").json()["until"]
    assert not mine.post("/api/logins/seen", json={"until": until}).json()["warnings"]
    narrow = _from(ctx, "203.0.113.9", token)  # from elsewhere, five are enough
    assert (tries(4), "203.0.113.9" in tries(1)[0]) == ([], True)


def test_one_of_many_places_that_comes_back_is_no_news(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uses, "MOST_PLACES", 3)
    monkeypatch.setattr(uses, "USE_EVERY", 0.0)
    gone = access.create_token(ctx, "gone", "alex")
    access.revoke_token(ctx, gone.token_id)
    mine = _from(ctx, "10.0.0.1", access.create_token(ctx, "mine", "alex").token)
    for n in range(5):
        _from(ctx, f"10.0.1.{n}", gone.token).get("/api/workflows")
    until = mine.get("/api/logins").json()["until"]
    assert mine.post("/api/logins/seen", json={"until": until}).json()["warnings"] == []
    _from(ctx, "10.0.1.0", gone.token).get("/api/workflows")
    assert mine.get("/api/logins").json()["warnings"] == []
    _from(ctx, "203.0.113.9", gone.token).get("/api/workflows")  # that one was never there
    assert "203.0.113.9" in mine.get("/api/logins").json()["warnings"][0]["text"]


def test_a_forgotten_program_warns_once(ctx: AppContext) -> None:
    gone = access.create_token(ctx, "gone", "alex")
    access.revoke_token(ctx, gone.token_id)
    mine = _from(ctx, "10.0.0.1", access.create_token(ctx, "mine", "alex").token)
    _from(ctx, "10.0.0.7", gone.token).get("/api/workflows")
    until = mine.get("/api/logins").json()["until"]
    _from(ctx, "10.0.0.7", gone.token).get("/api/workflows")
    assert mine.post("/api/logins/seen", json={"until": until}).json()["warnings"] == []
    _from(ctx, "10.0.0.7", gone.token).get("/api/workflows")
    assert mine.get("/api/logins").json()["warnings"] == []
    _from(ctx, "203.0.113.9", gone.token).get("/api/workflows")
    assert "203.0.113.9" in mine.get("/api/logins").json()["warnings"][0]["text"]


def test_ones_own_token_is_no_news_at_the_next_login(ctx: AppContext) -> None:
    for n in range(2):
        http = _from(ctx, "10.0.0.2", agent=FIREFOX)
        code = access.login_link(ctx, "alex").path.rpartition("/")[2]
        http.post("/api/session", json={"code": code})
        assert http.get("/api/logins").json()["warnings"] == []
        assert n or http.post("/api/tokens", json={"name": "laptop"}).status_code == 201


def test_a_token_that_is_only_tried_out_is_noted(ctx: AppContext) -> None:
    groups.create_group(ctx, "sales")
    token = access.create_token(ctx, "t", "alex").token
    _from(ctx, "203.0.113.1", token).post("/mcp?group=nope", json={})
    wrong = {"x-confirm-token": "tyro_wrong"}
    _from(ctx, "203.0.113.2", token).get("/api/workflows", headers=wrong)
    _from(ctx, "203.0.113.3", token).get("/api/workflows?group=sales")
    assert {p.address for p in _seen(ctx).places} == {f"203.0.113.{n}" for n in (1, 2, 3)}


def test_ones_own_ipv6_network(ctx: AppContext) -> None:
    http = _from(ctx, "2001:db8:1:2:3::4", access.create_token(ctx, "t", "alex").token)
    found = http.get("/api/logins").json()
    assert found["address"] == "2001:db8:1:2:3::4" and found["places"][0]["here"]


def test_new_addresses(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex").token
    _from(ctx, "10.0.0.1", token).get("/api/workflows")
    assert not any(p.new for p in _seen(ctx).places)  # at first, everything is
    long_ago = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    _store(ctx).update(uses.USES, {}, {"first_at": long_ago})
    _from(ctx, "10.0.0.2", token).get("/api/workflows")
    _from(ctx, "10.0.0.1", token, "wget/1").get("/api/workflows")
    assert {p.address for p in _seen(ctx).places if p.new} == {"10.0.0.2"}


def test_what_is_kept_ends(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    token = access.create_token(ctx, "t", "alex")
    _from(ctx, "10.0.0.1", token.token).get("/api/workflows")
    access.revoke_token(ctx, token.token_id)
    old = (datetime.now(UTC) - uses.KEPT - timedelta(days=1)).isoformat()
    _store(ctx).update(uses.USES, {}, {"last_at": old})
    _store(ctx).update(uses.ENDED, {}, {"ended_at": old})
    assert _seen(ctx).places == []
    real, broken = ctx.access.store, Mock(side_effect=OSError("locked"))
    monkeypatch.setattr(ctx.access, "store", broken)
    assert events.prune_events_due(ctx, every=0) == 0  # the rest is pruned all the same
    monkeypatch.setattr(ctx.access, "store", real)
    events.prune_events_due(ctx, every=0)
    assert _store(ctx).count(uses.USES) == _store(ctx).count(uses.ENDED) == 0


def test_removing_a_user_forgets_it(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex").token
    access.revoke_token(ctx, access.create_token(ctx, "u", "alex").token_id)
    http = _from(ctx, "10.0.0.1", token)
    http.get("/api/workflows")
    person = ctx.access.authenticate(token)
    access.remove_user(ctx, "alex")
    with uses.coming_from("10.0.0.2", "late"):
        ctx.access.uses.of(person)  # a request that was still being answered
    assert _store(ctx).count(uses.USES) == _store(ctx).count(uses.ENDED) == 0


def test_a_request_is_answered_if_nothing_can_be_noted(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = access.create_token(ctx, "t", "alex").token

    def full(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(uses.Uses, "_keep", staticmethod(full))
    assert _from(ctx, "10.0.0.1", token).get("/api/workflows").status_code == 200


def test_runs_arent_noted(ctx: AppContext) -> None:
    person = replace(ctx.access.person(ctx.access.user("alex")["user_id"]), token_id="t")
    with uses.coming_from("127.0.0.1", "x"):
        ctx.access.uses.of(replace(person, run_id="r"))
    assert _seen(ctx).places == [] and run_tokens.RUN_TOKEN_PREFIX


def _proxied(ctx: AppContext, peer: str, **headers: str) -> Dict[str, Any]:
    app = ProxyLogin(ctx.app, ["10.9.9.9"], "Remote-User")  # type: ignore[attr-defined]
    sent = [(k.replace("_", "-"), v) for k, v in headers.items()]
    http = TestClient(app, client=(peer, 1))
    answer = http.get("/api/logins", headers=sent)
    assert answer.status_code == 200, answer.text
    found: Dict[str, Any] = answer.json()
    return found


def test_behind_a_proxy(ctx: AppContext) -> None:
    alex = {"remote_user": "alex"}
    found = _proxied(ctx, "10.9.9.9", **alex, x_forwarded_for="1.1.1.1, 192.0.2.7")
    assert found["address"] == "192.0.2.7"  # what is before it, the client sent
    assert [(p["kind"], p["address"], p["ended"]) for p in found["places"]] == [
        ("proxy", "192.0.2.7", False)
    ]
    assert _proxied(ctx, "10.9.9.9", **alex)["address"] == "10.9.9.9"
    assert _proxied(ctx, "10.9.9.9", **alex, x_forwarded_for="me")["address"] == "10.9.9.9"
    token = access.create_token(ctx, "t", "alex").token
    spoofed = _proxied(ctx, "10.0.0.1", authorization=f"Bearer {token}", x_forwarded_for="8.8.8.8")
    assert spoofed["address"] == "10.0.0.1"


@pytest.mark.parametrize(
    "agent, name",
    [
        (FIREFOX, "Firefox on Windows"),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like "
            "Gecko) Chrome/140.0.0.0 Safari/537.36 Edg/140.0",
            "Edge on macOS",
        ),
        ("Mozilla/5.0", "a browser"),
        ("python-httpx/0.28.1", "python-httpx"),
        ("<script>alert(1)</script>", "scriptalert1"),
        ("x" * 500, "x" * 40),
        ("other places", "other"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_programs(agent: Optional[str], name: str) -> None:
    assert uses.program(agent) == name


def test_a_group_that_is_deleted(ctx: AppContext) -> None:
    group_id = groups.create_group(ctx, "sales")
    access.set_role(ctx.groups.open(ctx.groups.find("sales")), "alex", "runner")
    token = access.create_token(ctx, "t", "alex", only_group="sales")
    groups.delete_group(ctx, "sales", "sales")
    _from(ctx, "10.0.0.1", token.token).get("/api/workflows")
    assert [w.kind for w in _seen(ctx).warnings] == ["ended"] and group_id


def test_by_command(ctx: AppContext, capsys: Any) -> None:
    token = access.create_token(ctx, "t", "alex").token
    _from(ctx, "10.0.0.1", token).get("/api/workflows")
    capsys.readouterr()
    cli.main(["logins", "list", "--user", "alex", "--settings", str(ctx.settings_path)])
    out = capsys.readouterr().out
    assert "10.0.0.1" in out and "curl" in out


@needs_browser
def test_the_page(ctx: AppContext) -> None:
    gone = access.create_token(ctx, "gone", "alex")
    access.revoke_token(ctx, gone.token_id)
    _from(ctx, "203.0.113.9", gone.token).get("/api/workflows")
    code = access.login_link(ctx, "alex").path.rpartition("/")[2]
    _from(ctx, "10.0.0.3", agent=FIREFOX).post("/api/session", json={"code": code})
    link = access.login_link(ctx, "alex").path
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            await page.goto(`${{url}}/{link}`);
            const person = page.locator("#me summary");
            await person.locator(".mark-dot").waitFor();
            const label = await person.getAttribute("aria-label");
            await page.goto(`${{url}}/#/settings`);
            const card = page.locator('section[aria-label="Where you are logged in"]');
            await card.getByText("Firefox on Windows").first().waitFor();
            const text = await card.textContent();
            await card.getByRole("button", {{ name: /^Log out Firefox on Windows/ }}).click();
            await until(async () => (await card.getByRole("button", {{ name: /^Log out/ }}).count()) === 0);
            // It was asked for again meanwhile: what isn't shown here isn't known either
            await page.evaluate(() => {{ activity = {{ ...activity, until: "2099-01-01T00:00:00+00:00" }}; }});
            await card.getByRole("button", {{ name: "I know about this" }}).click();
            await person.locator(".mark-dot").waitFor({{ state: "detached" }});
            const focused = await card.evaluate((node) => node.contains(document.activeElement));
            return {{ focused, label, text, after: await card.textContent() }};
            """,
        )
    assert "look at your logins" in found["label"] and found["focused"]
    assert "still tried from 203.0.113.9 with curl" in found["text"] and "this one" in found["text"]
    assert "still tried" not in found["after"] and "203.0.113.9" in found["after"]
