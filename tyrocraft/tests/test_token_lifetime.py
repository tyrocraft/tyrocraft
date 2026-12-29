"""How long tokens give access: confirmed by whoever makes one, no longer than the token they were
made with, and no longer than the server allows."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, groups  # noqa: E402
from tyrocraft.application import settings as settings_uc  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import BadRequest, Forbidden, Invalid, Unauthorized  # noqa: E402
from tyrocraft.application.roles import acting_as  # noqa: E402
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

    http, unused = _browser(ctx, code=link()), link()
    made = _make(http, expires="never")  # not asked for a token, as after every link
    assert (made["made_with"], made["expires_at"]) == (boss.token_id, boss.expires_at)
    access.revoke_token(ctx, boss.token_id)
    assert http.get("/api/tokens").status_code == 401 and not _works(ctx, made["token"])
    late = TestClient(ctx.app, headers=SAME)  # type: ignore[attr-defined]
    assert late.post("/api/session", json={"code": unused}).status_code == 401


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
            const note = await section.getByText("You logged in with a token").textContent();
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
    assert "with the token you logged in with" in found["shown"]
    assert "made with phone" in found["row"]
    assert "laptop" in found["asked"][0]
    assert "It works until" in found["free"] and "logged in with" not in found["free"]
