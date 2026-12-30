"""Logging in with a browser: sessions, one-time links, other websites, and the login page."""

import json
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import Mock

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access as uc  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Unauthorized  # noqa: E402
from tyrocraft.application.roles import acting_as  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

SAME = {"origin": "http://127.0.0.1"}


@pytest.fixture
def http(tmp_path: Path) -> Iterator[TestClient]:
    client = TestClient(create_app(tmp_path / "s.sqlite", login=True))
    uc.add_user(_ctx(client), "boss", "super_admin")
    uc.add_user(_ctx(client), "alex", "runner")
    yield client
    _ctx(client).close()


def _ctx(http: TestClient) -> AppContext:
    ctx: AppContext = http.app.state.ctx  # type: ignore[attr-defined]
    return ctx


def _log_in(http: TestClient, name: str = "alex", **limits: Any) -> str:
    """Log in with a new token; its ID."""
    token = uc.create_token(_ctx(http), "browser", name, **limits)
    answer = http.post("/api/session", json={"token": token.token}, headers=SAME)
    assert answer.status_code == 200, answer.text
    return token.token_id


def _who(http: TestClient) -> Any:
    return http.get("/api/session").json()["name"]


def _still_in(http: TestClient) -> bool:
    status = http.get("/api/tokens").status_code
    assert status in (200, 401)
    return status == 200


def test_the_cookie_and_the_headers(http: TestClient) -> None:
    _log_in(http, max_role="viewer")
    answer = http.get("/api/session")
    assert answer.json() == {
        "login": True,
        "name": "alex",
        "role": "viewer",
        "super_admin": False,
        "groups": {"default": "viewer"},
        "limited": True,
        "by_proxy": False,
        "claim_requests": False,
        "runs_of_others": "act",
        "back_up_key": None,
    }
    assert answer.headers["cache-control"] == "no-store"
    page = http.get("/")
    assert page.headers["x-frame-options"] == "DENY" and "nosniff" in str(page.headers)
    token = uc.create_token(_ctx(http), "t", "alex").token
    cookie = http.post("/api/session", json={"token": token}, headers=SAME).headers["set-cookie"]
    for part in ("HttpOnly", "SameSite=strict", "Path=/", f"tyrocraft-{_studio(http)}="):
        assert part in cookie
    assert "Secure" not in cookie
    https = TestClient(http.app, base_url="https://127.0.0.1")
    sent = {"origin": "https://127.0.0.1"}
    cookie = https.post("/api/session", json={"token": token}, headers=sent).headers["set-cookie"]
    assert cookie.startswith("__Host-tyrocraft-") and "Secure" in cookie
    assert _who(https) == "alex"


def _studio(http: TestClient) -> str:
    return _ctx(http).access.studio_id()


def test_what_ends_a_session(http: TestClient) -> None:
    ctx = _ctx(http)
    store = ctx.access.store()
    assert store is not None
    _log_in(http)
    before = dict(http.cookies)
    _log_in(http)  # another session: the one from before isn't valid any more
    assert dict(http.cookies) != before and _still_in(http)
    with pytest.raises(Unauthorized):
        ctx.access.session(next(iter(before.values())))

    def ago(**time: float) -> str:
        return (datetime.now(UTC) - timedelta(**time)).isoformat()

    for change in (
        {"last_used_at": ago(hours=12, minutes=1)},
        {"created_at": ago(days=30, minutes=1)},
        {"token_expires": ago(seconds=1)},
    ):
        _log_in(http)
        assert _still_in(http)
        store.update("sessions", {}, change)
        answer = http.get("/api/runs")
        assert answer.status_code == 401 and "log in again" in answer.json()["error"]
        assert _who(http) is None
    uc.revoke_token(ctx, _log_in(http))
    assert not _still_in(http)
    _log_in(http)
    uc.disable_user(ctx, "alex")
    assert not _still_in(http)
    code = uc.login_link(ctx, "alex").path.rpartition("/")[2]
    uc.disable_user(ctx, "alex")
    uc.enable_user(ctx, "alex")
    assert not _still_in(http)  # nor does an old session or link come back
    with pytest.raises(Unauthorized):
        ctx.access.use_link(code)
    _log_in(http)
    secret = next(iter(http.cookies.values()))
    assert http.delete("/api/session", headers=SAME).status_code == 200
    assert not http.cookies
    with pytest.raises(Unauthorized):  # ended on the server, not only forgotten by the browser
        ctx.access.session(secret)


def test_a_session_cant_confirm_itself(http: TestClient) -> None:
    """Whoever got hold of a super admin's session makes no token, link or user, for nobody."""
    ctx = _ctx(http)
    _log_in(http, "boss")
    token = uc.create_token(ctx, "t", "boss").token
    uc.add_user(ctx, "old", "super_admin")
    uc.add_user(ctx, "off", "runner")
    for name in ("old", "off"):
        uc.disable_user(ctx, name)
    risky: Any = [
        ("POST", "/api/tokens", {"name": "x"}),
        ("POST", "/api/tokens", {"name": "x", "user": "boss"}),
        ("POST", "/api/tokens", {"name": "x", "max_role": "admin", "expires": "never"}),
        ("POST", "/api/tokens", {"name": "x", "only_group": "default"}),
        ("POST", "/api/tokens", {"name": "x", "user": "alex"}),
        ("POST", "/api/login-links", {"name": "alex"}),
        ("POST", "/api/users", {"name": "nina", "role": "creator"}),
        ("POST", "/api/login-links", {"name": "boss"}),
        ("POST", "/api/users", {"name": "eve", "role": "super_admin"}),
        ("PUT", "/api/users/alex/role", {"role": "super_admin"}),
        ("PUT", "/api/users/old/disabled", {"disabled": False}),
        ("PUT", "/api/users/off/disabled", {"disabled": False}),
    ]
    for method, path, body in risky:
        answer = http.request(method, path, json=body, headers=SAME)
        assert (answer.status_code, answer.json().get("confirm")) == (403, True), path
    assert {u.name for u in uc.list_users(ctx).users if u.super_admin and not u.disabled} == {
        "boss"
    }
    assert len(uc.list_users(ctx).users) == 4 and len(uc.list_tokens(ctx, "alex").tokens) == 1
    made = uc.create_token(ctx, "x", "alex")
    alex = TestClient(http.app, headers={"authorization": f"Bearer {made.token}"})
    assert alex.get("/api/runs").status_code == 200
    for method, path, body in risky:
        answer = http.request(method, path, json=body, headers={**SAME, "X-Confirm-Token": token})
        assert answer.status_code in (200, 201), answer.text
    # An earlier token of theirs isn't one of a super admin now
    assert alex.get("/api/runs").status_code == 401


@pytest.mark.parametrize("how", ["token", "session", "link", "code"])
def test_nothing_slips_through_while_somebody_becomes_super_admin(
    http: TestClient, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Each of them is used in the very moment of the promotion."""
    ctx = _ctx(http)
    access = ctx.access
    alex = access.user("alex")
    token = uc.create_token(ctx, "t", "alex").token
    code = uc.login_link(ctx, "alex").path[8:]
    session_id = access.start_session(access.person(alex["user_id"]))
    boss = access.person(access.user("boss")["user_id"])
    promoted, blocked = [], []

    def promote() -> None:
        uc.set_role(ctx, "alex", "super_admin")
        promoted.append(1)

    def meanwhile(method: Any) -> Any:
        def wrapped(*arguments: Any) -> Any:
            if not promoted and not blocked:
                promoting = threading.Thread(target=promote)
                promoting.start()
                promoting.join(1)
                if promoting.is_alive():  # it has to wait for the transaction
                    blocked.append(promoting)
            return method(*arguments)

        return wrapped

    def use() -> Any:
        if how == "token":
            return access.authenticate(token)
        if how == "session":
            return access.session(session_id)
        if how == "code":
            return uc.log_in(ctx, uc.models.LoginRequest(code=code), None)
        with acting_as(replace(boss, confirmed=True)):
            return uc.login_link(ctx, "alex").path[8:]

    place = {"code": "start_session", "link": "add_link"}.get(how, "person")
    monkeypatch.setattr(access, place, meanwhile(getattr(access, place)))
    got = None
    try:
        got = use()
    except (Unauthorized, uc.Forbidden):
        pass
    monkeypatch.undo()
    for thread in blocked:
        thread.join(10)
    assert promoted and (got is None or isinstance(got, str))
    if how == "link" and got is not None:
        with pytest.raises(Unauthorized):
            access.use_link(got)
    if how == "code" and got is not None:
        with pytest.raises(Unauthorized):
            access.session(got)


def test_logging_out_everywhere(http: TestClient) -> None:
    _log_in(http)
    elsewhere = TestClient(http.app)
    token = uc.create_token(_ctx(http), "t", "alex").token
    assert elsewhere.post("/api/session", json={"token": token}, headers=SAME).status_code == 200
    limited = uc.create_token(_ctx(http), "l", "alex", max_role="viewer").token
    refused = http.delete(
        "/api/session?everywhere=1", headers={"authorization": f"Bearer {limited}"}
    )
    assert refused.status_code == 403 and _still_in(elsewhere)
    assert http.delete("/api/session?everywhere=1", headers=SAME).status_code == 200
    assert not _still_in(elsewhere) and not _still_in(http)
    assert (
        elsewhere.post("/api/session", json={"token": token}, headers=SAME).status_code == 200
    )  # it goes on


def test_a_session_survives_a_restart(http: TestClient, tmp_path: Path) -> None:
    _log_in(http)
    _ctx(http).close()
    again = TestClient(create_app(tmp_path / "s.sqlite", login=True), cookies=http.cookies)
    assert _who(again) == "alex"


def test_a_link_works_once(http: TestClient) -> None:
    code = uc.login_link(_ctx(http), "alex").path.rpartition("/")[2]
    assert http.post("/api/session", json={"code": code}, headers=SAME).json()["name"] == "alex"
    again = http.post("/api/session", json={"code": code}, headers=SAME)
    assert again.status_code == 401 and "tyrocraft users link" in again.json()["error"]
    code = uc.login_link(_ctx(http), "alex").path.rpartition("/")[2]
    store = _ctx(http).access.store()
    assert store is not None
    store.update("links", {}, {"expires_at": datetime.now(UTC).isoformat()})
    assert http.post("/api/session", json={"code": code}, headers=SAME).status_code == 401


@pytest.mark.parametrize("body", [{}, {"token": "a", "code": "b"}, {"tokn": "a"}, []])
def test_malformed_logins(http: TestClient, body: Any) -> None:
    assert http.post("/api/session", json=body, headers=SAME).status_code == 400


def test_other_websites_change_nothing(http: TestClient) -> None:
    _log_in(http)

    def cancel(**headers: str) -> int:
        sent = {name.replace("_", "-"): value for name, value in headers.items()}
        answer = http.post("/api/runs/x/cancel", json={"responder": "alex"}, headers=sent)
        return answer.status_code

    assert cancel(sec_fetch_site="same-origin") == 404
    assert cancel(origin="http://127.0.0.1") == 404
    assert cancel() == 403  # nobody says where it comes from
    assert cancel(sec_fetch_site="cross-site") == 403
    assert cancel(sec_fetch_site="same-site", origin="http://127.0.0.1") == 403
    assert cancel(origin="http://127.0.0.1:9999") == cancel(origin="null") == 403
    evil = {"origin": "http://evil.example"}  # logging the visitor in as somebody else
    assert http.post("/api/session", json={"token": "x"}, headers=evil).status_code == 403
    http.cookies.clear()
    assert cancel(origin="http://127.0.0.1") == 401


def test_who_is_logged_in_starts_the_run(http: TestClient) -> None:
    _log_in(http)
    file = "prebuilt:templates/single_task_summary.json"
    given = http.get(f"/api/workflows/{file}").json()["run"]["input"]
    body = {"file": file, "input": given, "dry_run": True}
    run_id = http.post("/api/runs", json=body, headers=SAME).json()["run_id"]
    assert http.get(f"/api/runs/{run_id}").json()["started_by"] == "alex"


def test_starting_the_studio_logs_its_user_in(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    served = Mock()
    monkeypatch.setattr(cli, "_serve", served)
    monkeypatch.setattr("getpass.getuser", lambda: "Jo Doe")
    names = []
    for _ in range(2):
        cli.main(["studio", "--store", str(tmp_path / "s.sqlite")])
        app = served.call_args.args[0]
        [line] = [text for text in capsys.readouterr().out.splitlines() if "#/login/" in text]
        code = line.rpartition("/")[2]
        http = TestClient(app)
        names.append(http.post("/api/session", json={"code": code}, headers=SAME).json())
        assert http.get("/api/users").status_code == 200
        app.state.ctx.close()
    assert [(n["name"], n["super_admin"]) for n in names] == [("jodoe", True)] * 2


@contextmanager
def _two_studios(tmp_path: Path) -> Iterator[Any]:
    apps = [create_app(tmp_path / name / "s.sqlite", login=True) for name in "ab"]
    links = []
    for app in apps:
        uc.add_user(app.state.ctx, "alex", "super_admin")
        links.append([uc.login_link(app.state.ctx, "alex").path for _ in range(3)])
    with _serving(apps[0]) as first, _serving(apps[1]) as second:
        yield apps, (first, second), links


@needs_browser
def test_the_login_in_a_browser(tmp_path: Path) -> None:
    for name in "ab":
        (tmp_path / name).mkdir()
    with _two_studios(tmp_path) as (apps, (url, other), links):
        ctx = apps[0].state.ctx
        token = uc.create_token(ctx, "t", "alex").token
        found = in_browser(
            url,
            f"""
            const other = {json.dumps(other)}, links = {json.dumps(links)}, token = {json.dumps(token)};
            const me = (tab = page) => tab.locator("#me").innerHTML();
            const out = {{}};
            await open(links[0][0]);
            await until(async () => (await me()).includes("alex"));
            out.address = page.url();
            const second = await context.newPage();
            await second.goto(`${{other}}/${{links[1][0]}}`);
            await until(async () => (await me(second)).includes("alex"));
            await page.reload();
            await until(async () => (await me()).includes("alex")); // the other one didn't log it out
            const used = await context.newPage();
            await used.goto(`${{url}}/${{links[0][0]}}`);
            out.used = await used.locator("main [role=alert]").first().innerText();
            // another website (another port is another origin) with the cookie
            out.cross = await second.evaluate((url) => fetch(`${{url}}/api/session`, {{ method: "DELETE", credentials: "include", mode: "no-cors" }}).then((r) => r.type, (e) => "refused"), url);
            await second.evaluate((url) => {{
                const form = document.createElement("form");
                form.method = "post"; form.enctype = "text/plain"; form.action = `${{url}}/api/session`;
                document.body.append(form); form.submit();
            }}, url).catch(() => {{}});
            await second.waitForLoadState();
            await page.reload();
            await until(async () => (await me()).includes("alex"));
            // the session ends while somebody types
            await open("#/create/json");
            const text = page.locator("main textarea").first();
            await text.fill("my text");
            const cookies = await context.cookies();
            await context.addCookies(cookies.map((cookie) => ({{ ...cookie, value: "ended" }})));
            const answer = page.evaluate(() => fetch("api/runs").then((r) => r.status));
            const dialog = page.getByRole("dialog", {{ name: "Your session has ended" }});
            await dialog.waitFor();
            await page.keyboard.press("Escape");
            await page.keyboard.press("Escape");
            await page.keyboard.press("Escape");
            await dialog.waitFor();
            await dialog.getByLabel("Personal token").focus();
            await page.keyboard.type("wrong");
            await page.keyboard.press("Enter");
            await until(async () => (await dialog.getByRole("alert").innerText()).includes("isn't valid"));
            await page.keyboard.type(token);
            await page.keyboard.press("Enter");
            out.answer = await answer;
            out.text = await text.inputValue();
            await page.locator("#me summary").focus();
            await page.keyboard.press("Enter");
            await page.getByRole("button", {{ name: "Log out" }}).click();
            await page.getByRole("heading", {{ name: "Log in" }}).waitFor();
            // logged in again in another tab
            await open(links[0][1]);
            await until(async () => (await me()).includes("alex"));
            await context.addCookies((await context.cookies()).map((cookie) => ({{ ...cookie, value: "ended" }})));
            const waits = page.evaluate(() => fetch("api/runs").then((r) => r.status));
            await dialog.waitFor();
            await used.goto(`${{url}}/${{links[0][2]}}`);
            await until(async () => used.url().endsWith("#/"));
            await page.evaluate(() => window.dispatchEvent(new Event("focus")));
            out.elsewhere = await waits;
            await page.evaluate(() => fetch("api/session", {{ method: "DELETE" }}));
            await open("#/login");
            await page.reload();
            await page.getByLabel("Personal token").fill(token);
            await page.keyboard.press("Enter");
            await until(async () => (await me()).includes("alex"));
            return out;
            """,
        )
    assert found["address"].endswith("/#/")
    assert "was used already" in found["used"]
    assert (found["answer"], found["text"]) == (200, "my text")
    assert found["elsewhere"] == 200


@needs_browser
@pytest.mark.parametrize("where", ["this tab", "another tab"])
def test_a_login_link_in_a_browser_that_is_logged_in(tmp_path: Path, where: str) -> None:
    """As when the Studio is started again: the new session ends the old one, with which other
    requests are still on their way. Nobody is asked for a token then."""
    app = create_app(tmp_path / "s.sqlite", login=True)
    uc.add_user(app.state.ctx, "alex", "super_admin")
    links = [uc.login_link(app.state.ctx, "alex").path for _ in range(2)]
    with _serving(app) as url:
        found = in_browser(
            url,
            f"""
            const links = {json.dumps(links)}, old = page;
            const loggedIn = (tab) => until(async () => (await tab.locator("#me").innerHTML()).includes("alex"));
            await open(links[0]);
            await loggedIn(old);
            const tab = await context.newPage();
            const refused = {{ here: 0, old: 0 }};
            tab.on("response", (r) => {{ if (r.status() === 401) refused.here += 1; }});
            old.on("response", (r) => {{ if (r.status() === 401) refused.old += 1; }});
            // The old session has ended, and the answer with the new cookie is still on its way
            const before = await context.cookies();
            let ended, go;
            const over = new Promise((done) => {{ ended = done; }}), wait = new Promise((done) => {{ go = done; }});
            await tab.route("**/api/session", async (route) => {{
                if (route.request().method() !== "POST") return route.continue();
                const response = await route.fetch(); // takes over the cookie at once
                const after = await context.cookies();
                await context.addCookies(before);
                ended();
                await wait;
                await context.addCookies(after);
                await route.fulfill({{ response }});
            }});
            await tab.goto(`${{url}}/${{links[1]}}`);
            await over;
            const asked = {json.dumps(where)} === "this tab" ? tab : old;
            const answer = asked.evaluate(() => fetch("api/runs").then((r) => r.status));
            await until(() => asked === tab ? refused.here : refused.old);
            await new Promise((done) => setTimeout(done, 200));
            go();
            const status = await Promise.race([answer, new Promise((done) => setTimeout(done, 5000, "asks"))]);
            await loggedIn(tab);
            return {{ status, dialogs: await asked.locator(".login-dialog").count() }};
            """,
        )
    assert found == {"status": 200, "dialogs": 0}


def test_the_studio_needs_a_place_for_users(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    served = Mock()
    monkeypatch.setattr(cli, "_serve", served)
    (tmp_path / "access.sqlite").mkdir()
    with pytest.raises(SystemExit):
        cli.main(["studio", "--store", str(tmp_path / "s.sqlite")])
    assert not served.called and "users can't be kept" in capsys.readouterr().err


@needs_browser
def test_every_page_asks_for_the_login_first(tmp_path: Path) -> None:
    app = create_app(tmp_path / "s.sqlite", login=True)
    token = uc.add_user(app.state.ctx, "vera", "viewer").token.token
    with _serving(app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/workflows");
            await page.getByRole("heading", {{ name: "Log in" }}).waitFor();
            const field = page.getByLabel("Personal token");
            await field.fill({json.dumps(token)});
            await page.keyboard.press("Enter");
            await page.getByRole("heading", {{ name: "Workflows" }}).waitFor(); // the page asked for
            const pages = {{}};
            for (const hash of ["/", "/workflows", "/schedules", "/analytics", "/inbox", "/schemas", "/settings", "/settings/project", "/logs"]) {{
                await open(`#${{hash}}`);
                await page.reload();
                await page.locator("main h1").first().waitFor();
                pages[hash] = await page.locator("main").innerText();
            }}
            return pages;
            """,
        )
    broken = [hash for hash, text in found.items() if "This page can't be shown" in text]
    assert broken == [] and "needs the role creator" in found["/logs"]


@needs_browser
def test_risky_settings_ask_for_the_token_again(tmp_path: Path) -> None:
    (tmp_path / "studio.json").write_text('{"store": "s.sqlite", "assets": "store"}')
    app = create_app(settings_path=tmp_path / "studio.json", login=True)
    token = uc.add_user(app.state.ctx, "sue", "super_admin").token.token
    with _serving(app) as url:
        found = in_browser(
            url,
            f"""
            const token = {json.dumps(token)};
            await open("#/settings/project");
            await page.getByLabel("Personal token").fill(token);
            await page.keyboard.press("Enter");
            const address = page.getByLabel(/^Base URL/);
            await address.fill("http://llm.example/v1");
            const save = page.getByRole("button", {{ name: "Save", exact: true }});
            const dialog = page.getByRole("dialog", {{ name: "Confirm that it is you" }});
            await save.click();
            await dialog.waitFor();
            await page.keyboard.press("Escape");
            const message = page.locator(".settings-save");
            await until(async () => (await message.innerText()).includes("Not saved"));
            await save.click();
            await dialog.getByLabel("Personal token").fill("wrong");
            await page.keyboard.press("Enter");
            await until(async () => (await dialog.getByRole("alert").innerText()).includes("isn't valid"));
            await dialog.getByLabel("Personal token").fill(token);
            await page.keyboard.press("Enter");
            await until(async () => (await message.innerText()).includes("Saved."));
            await until(async () => !(await message.innerText()).includes("Saved")); // drawn anew
            await page.getByLabel("Switch: Runs at a time").check();
            await page.getByLabel(/^Runs at a time/).fill("3");
            await save.click();
            await until(async () => (await message.innerText()).includes("Saved."));
            return [await address.inputValue(), await dialog.count()];
            """,
        )
    assert found == ["http://llm.example/v1", 0]
    assert app.state.ctx.settings.max_jobs == 3
