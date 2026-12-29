"""Tokens that only work from certain addresses (application/addresses.py)."""

from typing import Any, List, Optional

import pytest

pytest.importorskip("starlette")

from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, addresses, uses  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import BadRequest, Unauthorized  # noqa: E402
from tyrocraft.application.models import NewToken  # noqa: E402
from tyrocraft.application.run_tokens import starter  # noqa: E402
from tyrocraft.interfaces.guard import ProxyLogin, TokenGuard  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_login_activity import _from, _seen, _store, ctx  # noqa: E402, F401
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

HOME, AWAY = "192.0.2.7", "203.0.113.9"


def _token(ctx: AppContext, *only_from: str, user: str = "alex") -> NewToken:  # noqa: F811
    return access.create_token(ctx, "t", user, only_from=list(only_from))


def _get(ctx: AppContext, address: str, token: str) -> int:  # noqa: F811
    return _from(ctx, address, token).get("/api/workflows").status_code


@pytest.mark.parametrize(
    "allowed, works, fails",
    [
        ("192.0.2.7", ["192.0.2.7", "::ffff:192.0.2.7"], ["192.0.2.8", "testclient", ""]),
        ("192.0.2.0/24", ["192.0.2.1", "192.0.2.255"], ["192.0.3.1", "2001:db8::1"]),
        ("2001:db8:1::/48", ["2001:db8:1:2::3"], ["2001:db8:2::1", "192.0.2.7"]),
        ("2001:db8::1", ["2001:db8:0::1"], ["2001:db8::2"]),  # not its /64, as in the record
    ],
)
def test_where_it_works(
    ctx: AppContext,  # noqa: F811
    allowed: str,
    works: List[str],
    fails: List[str],
) -> None:
    token = _token(ctx, allowed).token
    assert [_get(ctx, address, token) for address in works] == [200] * len(works)
    assert [_get(ctx, address, token) for address in fails] == [401] * len(fails)


def test_not_without_a_known_place(ctx: AppContext) -> None:  # noqa: F811
    with pytest.raises(Unauthorized):
        ctx.access.authenticate(_token(ctx, HOME).token)


@pytest.mark.parametrize(
    "wrong",
    [
        *([], "192.0.2.7", ["nope"], [""], ["192.0.2.7/24"], ["0.0.0.0/0"], ["::/0"], [7]),
        *(
            ["fe80::1%eth0"],
            ["::ffff:192.0.2.7"],
            [None],
            [HOME, "x"],
            {HOME: 1},
            False,
            [HOME] * 21,
        ),
    ],
    ids=str,
)
def test_what_isnt_understood_is_refused(ctx: AppContext, wrong: Any) -> None:  # noqa: F811
    before = len(access.list_tokens(ctx, "alex").tokens)
    with pytest.raises(BadRequest, match="only_from"):
        access.create_token(ctx, "t", "alex", only_from=wrong)
    boss = _from(ctx, HOME, access.create_token(ctx, "b", "boss").token)
    body = {"name": "t", "user": "alex", "only_from": wrong}
    assert boss.post("/api/tokens", json=body).status_code == 400
    assert len(access.list_tokens(ctx, "alex").tokens) == before


def test_logins_and_confirming_with_it(ctx: AppContext) -> None:  # noqa: F811
    token = _token(ctx, HOME, AWAY).token
    http = _from(ctx, HOME)
    assert http.post("/api/session", json={"token": token}).status_code == 200
    assert http.get("/api/workflows").status_code == 200
    stolen = _from(ctx, "10.6.6.6")
    stolen.cookies.update(http.cookies)
    assert stolen.get("/api/workflows").status_code == 401
    assert _from(ctx, "10.6.6.6").post("/api/session", json={"token": token}).status_code == 401
    other = access.create_token(ctx, "o", "alex", only_from=["10.0.0.1"]).token
    answer = http.post("/api/tokens", json={"name": "x"}, headers={"x-confirm-token": other})
    assert answer.status_code in (401, 403)
    assert http.get("/api/workflows").status_code == 200


def test_what_is_made_with_it_has_no_more_addresses(ctx: AppContext) -> None:  # noqa: F811
    http = _from(ctx, HOME, _token(ctx, "192.0.2.0/24").token)
    made = http.post("/api/tokens", json={"name": "same"}).json()
    assert made["only_from"] == ["192.0.2.0/24"] and _get(ctx, AWAY, made["token"]) == 401
    narrower = http.post("/api/tokens", json={"name": "one", "only_from": [HOME]})
    assert narrower.json()["only_from"] == [HOME]
    for more in ([AWAY], [HOME, AWAY], ["192.0.0.0/16"], ["2001:db8::1"]):
        answer = http.post("/api/tokens", json={"name": "more", "only_from": more})
        assert answer.status_code == 400 and "192.0.2.0/24" in answer.json()["error"], more


def test_a_login_link_made_with_it(ctx: AppContext) -> None:  # noqa: F811
    http = _from(ctx, HOME, _token(ctx, HOME, user="boss").token)
    path = http.post("/api/login-links", json={"name": "boss"}).json()["path"]
    away, code = _from(ctx, AWAY), {"code": path.rpartition("/")[2]}
    token = access.create_token(ctx, "b", "boss").token
    assert away.post("/api/session", json={"token": token}).status_code == 200
    assert away.post("/api/session", json=code).status_code == 401
    assert away.get("/api/workflows").status_code == 200  # the login that was there stays
    assert ["elsewhere"] == [w.kind for w in _seen(ctx, "boss").warnings]
    home = _from(ctx, HOME)
    assert home.post("/api/session", json=code).status_code == 200  # and the link works
    assert home.get("/api/workflows").status_code == 200


def test_a_link_made_by_a_session_and_another_token(ctx: AppContext) -> None:  # noqa: F811
    """The limit holds, though the link belongs to the token that ends first."""
    free = access.create_token(ctx, "f", "boss", expires=2).token
    limited = access.create_token(ctx, "l", "boss", expires=5, only_from=["192.0.2.0/24"]).token
    http = _from(ctx, HOME)
    http.post("/api/session", json={"token": free})
    confirm = {"x-confirm-token": limited}
    link = http.post("/api/login-links", json={"name": "boss"}, headers=confirm).json()["path"]
    code = {"code": link.rpartition("/")[2]}
    assert _from(ctx, AWAY).post("/api/session", json=code).status_code == 401
    assert http.post("/api/session", json=code).status_code == 200
    stolen = _from(ctx, AWAY)
    stolen.cookies.update(http.cookies)
    assert stolen.get("/api/workflows").status_code == 401
    made = http.post("/api/tokens", json={"name": "n"}).json()
    assert made["only_from"] == ["192.0.2.0/24"]


def test_a_try_from_elsewhere_doesnt_hide_what_it_tries(ctx: AppContext) -> None:  # noqa: F811
    """Both addresses are in the same network, so in one record."""
    token = access.create_token(ctx, "t", "alex", max_role="viewer", only_from=["2001:db8::1"])
    assert _get(ctx, "2001:db8::2", token.token) == 401
    for _ in range(5):
        _from(ctx, "2001:db8::1", token.token).get("/api/users")
    warnings = {w.kind: w.text for w in _seen(ctx).warnings}
    assert set(warnings) == {"elsewhere", "refused"} and "tried 5 times" in warnings["refused"]


def test_within() -> None:
    halves = ["192.0.2.0/25", "192.0.2.128/25", "2001:db8::/32"]
    assert addresses.within(["192.0.2.0/24"], halves)
    assert not addresses.within(["192.0.2.0/23"], halves)
    assert addresses.allows(["fe80::1"], "fe80::1%eth0")


def test_a_session_confirmed_with_another_token(ctx: AppContext) -> None:  # noqa: F811
    """The new token gets what both allow, whichever ends first."""
    wide = access.create_token(ctx, "w", "alex", expires=5, only_from=["192.0.2.0/24"]).token
    free = access.create_token(ctx, "f", "alex", expires=2).token
    http = _from(ctx, HOME)
    http.post("/api/session", json={"token": wide})
    made = http.post("/api/tokens", json={"name": "n"}, headers={"x-confirm-token": free})
    assert made.json()["only_from"] == ["192.0.2.0/24"]


@pytest.mark.parametrize(
    "first, second, both",
    [
        (None, None, None),
        (None, [HOME], [HOME]),
        (["192.0.2.0/24"], [HOME, AWAY], [HOME]),
        ([HOME, "2001:db8::/32"], ["192.0.0.0/8", "2001:db8:1::/48"], [HOME, "2001:db8:1::/48"]),
        ([HOME], [AWAY], []),
    ],
)
def test_common(first: Any, second: Any, both: Optional[List[str]]) -> None:
    assert sorted(addresses.common(first, second) or []) == sorted(both or [])
    assert sorted(addresses.common(second, first) or []) == sorted(both or [])
    assert (addresses.common(first, second) is None) == (both is None)
    if both == []:
        assert not addresses.allows(both, HOME)


def test_the_user_is_warned_at_once(ctx: AppContext) -> None:  # noqa: F811
    token = _token(ctx, HOME)
    _get(ctx, HOME, token.token)
    assert _seen(ctx).warnings == []
    assert _get(ctx, AWAY, token.token) == 401
    [warning] = _seen(ctx).warnings
    assert warning.kind == "elsewhere" and warning.token_id == token.token_id
    assert f"{AWAY} with curl" in warning.text
    mine = _from(ctx, "10.0.0.1", access.create_token(ctx, "mine", "alex").token)
    seen = {"until": mine.get("/api/logins").json()["until"]}
    assert mine.post("/api/logins/seen", json=seen).json()["warnings"] == []
    _get(ctx, AWAY, token.token)  # they know of that one
    assert mine.get("/api/logins").json()["warnings"] == []
    _get(ctx, "203.0.113.10", token.token)
    assert "203.0.113.10" in mine.get("/api/logins").json()["warnings"][0]["text"]


def test_behind_a_proxy_and_the_mcp_server(ctx: AppContext) -> None:  # noqa: F811
    token = _token(ctx, HOME).token
    headers = {"authorization": f"Bearer {token}", "x-forwarded-for": f"{AWAY}, {HOME}"}
    app = ProxyLogin(ctx.app, ["10.9.9.9"], "Remote-User")  # type: ignore[attr-defined]
    for peer, status in (("10.9.9.9", 200), ("10.0.0.1", 401)):
        http = TestClient(app, headers=headers, client=(peer, 1))
        assert http.get("/api/workflows").status_code == status
    guard = TokenGuard(PlainTextResponse("ok"), "server", ctx)
    for peer, status in ((HOME, 200), (AWAY, 401)):
        http = TestClient(guard, headers=headers, client=(peer, 1))
        assert http.get("/").status_code == status


def test_runs_go_on_from_the_server(ctx: AppContext) -> None:  # noqa: F811
    token = _token(ctx, HOME).token
    with uses.coming_from(HOME, "curl"):
        by = starter(ctx.access.authenticate(token))
    assert by is not None
    assert ctx.access.person(by["user_id"], by["only_group"], by["max_role"]).name == "alex"


def test_tokens_of_an_earlier_version(ctx: AppContext) -> None:  # noqa: F811
    token = access.create_token(ctx, "old", "alex")
    store = _store(ctx)
    [document] = store.find("tokens", {"token_id": token.token_id})
    store.delete("tokens", {"token_id": token.token_id})
    store.insert("tokens", {k: v for k, v in document.items() if k not in ("only_from", "made_by")})
    http = _from(ctx, AWAY, token.token)
    assert http.get("/api/tokens").json()["tokens"][-1]["only_from"] is None
    assert http.post("/api/tokens", json={"name": "n"}).json()["only_from"] is None


def test_by_command(ctx: AppContext, capsys: Any) -> None:  # noqa: F811
    args = ["--user", "alex", "--settings", str(ctx.settings_path)]
    cli.main(["tokens", "create", "n", "--only-from", HOME, "--only-from", "10.0.0.0/8", *args])
    [token] = [t for t in access.list_tokens(ctx, "alex").tokens if t.name == "n"]
    assert token.only_from == [HOME, "10.0.0.0/8"]
    assert f"only works from {HOME}, 10.0.0.0/8" in capsys.readouterr().out


@needs_browser
def test_the_form(ctx: AppContext) -> None:  # noqa: F811
    link = access.login_link(ctx, "alex").path
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            await page.goto(`${{url}}/{link}`);
            await page.locator("#me summary").waitFor();
            await page.goto(`${{url}}/#/settings`);
            const form = page.locator("form.access-form").first();
            await form.getByLabel("What it is for").fill("nightly");
            await form.getByLabel(/^Only from/).fill("{HOME}, 10.0.0.0/8");
            await form.getByRole("button", {{ name: "Create token" }}).click();
            const row = page.locator("tr[data-id]", {{ hasText: "nightly" }}).first();
            await row.waitFor();
            return await row.textContent();
            """,
        )
    assert f"only from {HOME}, 10.0.0.0/8" in found
