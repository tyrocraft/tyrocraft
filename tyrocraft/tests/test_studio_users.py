"""The Studio's pages for users, groups and tokens, and what each role is offered, in a browser."""

import json
import os
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("sqlcipher3")
pytest.importorskip("fastapi")

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, groups, runs, schedules  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_groups import _as, _in, _waiting  # noqa: E402
from tyrocraft.tests.test_studio_access import AXE  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

SUMMARY = "prebuilt:templates/single_task_summary.json"
APPROVAL = "prebuilt:templates/expense_approval.json"


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    """A Studio with the groups sales and support, one person of each role in sales, and something
    on every page of it."""
    cli.main(["init", "--served", str(tmp_path / "p")])
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    context: AppContext = app.state.ctx
    context.app = app  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    for name in ("sales", "support"):
        groups.create_group(context, name)
    sales = _in(context, "sales")
    for role in ("viewer", "runner", "creator", "admin"):
        access.add_user(sales, role, role)
    yield context
    context.close()


def _login(ctx: AppContext, name: str) -> str:
    return json.dumps(access.login_link(ctx, name).path)


def _old_token(ctx: AppContext, name: str, user: str, days: int) -> None:
    """A token made long ago that ends in ``days``."""
    made = access.create_token(ctx, name, user, days)
    store = ctx.access.store()
    assert store is not None
    long_ago = (access.now() - timedelta(days=80)).isoformat()
    store.update("tokens", {"token_id": made.token_id}, {"created_at": long_ago})


def _pages(ctx: AppContext) -> Any:
    sales = _in(ctx, "sales")
    given = json.loads(json.dumps(runs_input(sales, SUMMARY)))
    with _as(ctx, "runner"):
        done = runs.start_run(sales, SUMMARY, given, dry_run=True)
        asked = runs.start_run(sales, APPROVAL, runs_input(sales, APPROVAL))
    schedule = schedules.create_schedule(
        sales, {"workflow_file": SUMMARY, "cron": "0 9 * * *", "input": given}
    )
    waiting = _waiting(sales)
    deadline = time.monotonic() + 20
    while runs.get_run(sales, done).status != "succeeded":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return [
        "/",
        f"/runs/{done}",
        f"/runs/{asked}",
        "/workflows",
        f"/workflows/{SUMMARY}",
        "/create?start",
        "/create",
        "/create/templates",
        "/create/json",
        "/create/bpmn",
        "/inbox",
        f"/escalations/{waiting.escalation_id}",
        "/analytics",
        "/analytics/single_task_summary",
        "/schedules",
        "/schedules/new",
        f"/schedules/{schedule.schedule_id}",
        "/schemas",
        "/logs",
        "/settings",
        "/settings/project",
        "/members",
        "/users",
        "/learning",
    ]


def runs_input(ctx: AppContext, file: str) -> Any:
    from tyrocraft.application.workflows import get_workflow

    detail = get_workflow(ctx, file).model_dump()
    return detail["run"]["input"]


@needs_browser
@pytest.mark.parametrize("role", ["viewer", "runner", "creator", "admin"])
def test_nothing_is_offered_that_the_role_may_not_do(ctx: AppContext, role: str) -> None:
    """Opens every page and presses everything on it: the server refuses none of it, and each can
    be shown."""
    pages = _pages(ctx)
    link = _login(ctx, role)
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            const refused = [], pressed = [], broken = [];
            let doing = "";
            context.on("response", (r) => {{ if (r.status() === 403) refused.push(`${{doing}}: ${{r.request().method()}} ${{r.url()}}`); }});
            await open({link}); await page.locator("#me summary").waitFor();
            let tab = page;
            const settled = () => tab.waitForLoadState("networkidle", {{ timeout: 700 }}).catch(() => {{}});
            // Afresh: another hash alone would leave the page before on screen for a moment
            const visit = async (hash) => {{
              // A tab of its own: one with a half-filled form asks before it goes elsewhere
              const next = await context.newPage();
              await tab.close();
              tab = next;
              await tab.goto(`${{url}}/?group=sales#${{hash}}`);
              await tab.locator("main h1, main .draft-name").first().waitFor();
            }};
            const things = "main button:not([aria-disabled]):not([disabled]):visible, main input[type=checkbox]:not([aria-disabled]):not([disabled]):visible";
            for (const hash of {json.dumps(pages)}) {{
              doing = hash;
              await visit(hash);
              await settled();
              const text = await tab.locator("main").textContent(); // the schedule was deleted by pressing Delete before
              if (text.includes("can't be shown") && !text.includes("may have been deleted")) broken.push(hash);
              const names = await tab.locator(things).evaluateAll((all) => all.map((e) => e.textContent.trim() || e.getAttribute("aria-label") || e.closest("label")?.textContent.trim() || e.title));
              for (const [i, name] of names.entries()) {{
                // Not what only ends the test's own login, and the same thing of each row once
                if (/Log out|Revoke|^Copy|^Zoom|^Fit/.test(name) || (name && names.indexOf(name) !== i)) continue;
                if (!tab.url().endsWith(hash)) {{ await visit(hash); await settled(); }}
                const target = tab.locator(things).nth(i);
                doing = `${{hash}} ${{name}}`;
                pressed.push(doing);
                await target.click({{ timeout: 400, force: true, noWaitAfter: true }}).catch(() => {{}});
                await tab.waitForTimeout(40);
                await tab.keyboard.press("Escape");
              }}
              await settled();
            }}
            return {{ refused, pressed, broken }};
            """,
        )
    assert found["refused"] == [] and found["broken"] == []
    assert len(found["pressed"]) > 25


@needs_browser
def test_a_viewer_is_told_what_it_takes_before_they_begin(ctx: AppContext) -> None:
    pages = _pages(ctx)
    asked, workflow, request = pages[2], pages[4], pages[11]
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        said = in_browser(
            url,
            f"""
            await open({_login(ctx, "viewer")}); await page.locator("#me summary").waitFor();
            const group = async (hash) => {{ await page.goto("about:blank"); await page.goto(`${{url}}/?group=sales#${{hash}}`); await page.locator("main h1").waitFor(); }};
            const hint = page.locator("#denied-hint");
            const at = () => page.evaluate(() => location.hash);
            const said = {{}};
            await group({json.dumps(workflow)});
            said.panel = await page.locator(".run-panel").textContent();
            said.fields = await page.locator(".run-panel :is(input, textarea, select, button)").count();
            const edit = page.getByRole("button", {{ name: "Edit a copy" }});
            await edit.focus(); await page.keyboard.press("Enter"); await hint.waitFor();
            said.edit = [await edit.getAttribute("title"), await page.locator("#announce").textContent(), await hint.textContent(), await at()];
            // A link in a row that opens the workflow when it is clicked
            await group("/workflows");
            // The list is drawn again with the runs' figures: a forced click doesn't try again then
            await page.locator('main tbody a[href^="#/runs/"]').first().waitFor();
            const run = page.locator("main tbody").getByRole("link", {{ name: "Run", exact: true }}).first();
            await run.click({{ force: true }}); await hint.waitFor();
            said.run = [await hint.textContent(), await at()];
            await page.reload(); await run.focus(); await page.keyboard.press("Enter"); await hint.waitFor();
            said.key = await at();
            await group("/schedules");
            const on = page.getByRole("switch").first(), before = await on.isChecked();
            await on.click({{ force: true }}); await hint.waitFor();
            said.toggle = [await hint.textContent(), (await on.isChecked()) === before];
            await group("/"); said.start = await page.getByRole("link", {{ name: "Start a run" }}).getAttribute("title");
            await group({json.dumps(asked)}); said.again = await page.getByRole("link", {{ name: "Re-run" }}).getAttribute("title");
            await group({json.dumps(request)}); said.claim = await page.getByRole("button", {{ name: "Claim" }}).getAttribute("title");
            await group("/settings"); said.tab = await page.locator(".subtabs").getByText("Project").getAttribute("title");
            for (const hash of ["/schedules/new", "/settings/project", "/create", "/create/json"]) {{ await group(hash); said[hash] = await page.locator("main").textContent(); }}
            said.logs = await page.locator('header [data-section="logs"]').evaluate((e) => e.hidden);
            return said;
            """,
        )
    runner, creator, admin = (
        f"This needs the role {role}; yours is viewer" for role in ("runner", "creator", "admin")
    )
    assert runner in said["panel"] and said["fields"] == 0
    assert said["edit"][:3] == [creator] * 3 and said["edit"][3].startswith("#/workflows/")
    assert said["run"] == [runner, "#/workflows"] and said["key"] == "#/workflows"
    assert said["toggle"] == [creator, True]
    assert said["start"] == said["again"] == said["claim"] == runner and said["tab"] == admin
    assert creator in said["/schedules/new"] and admin in said["/settings/project"]
    assert creator in said["/create"] and creator in said["/create/json"]
    assert said["logs"] is True


@needs_browser
def test_a_runner_runs_workflows_but_does_not_begin_one(ctx: AppContext) -> None:
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        said = in_browser(
            url,
            f"""
            await open({_login(ctx, "runner")}); await page.locator("#me summary").waitFor();
            const group = async (hash) => {{ await page.goto("about:blank"); await page.goto(`${{url}}/?group=sales#${{hash}}`); await page.locator("main h1").waitFor(); }};
            const needs = "This needs the role creator; yours is runner";
            await group("/workflows/{SUMMARY}");
            const cta = await page.locator(".run-cta").isEnabled();
            const edit = await page.getByRole("button", {{ name: "Edit a copy" }}).getAttribute("title");
            await group("/workflows/prebuilt:clarify_and_build.json");
            const builder = await page.locator(".run-panel").textContent();
            await group("/workflows"); const fresh = await page.getByRole("link", {{ name: "New workflow" }}).getAttribute("title");
            await group("/create?start"); const create = await page.locator("main").textContent();
            return [cta, edit === needs, builder.includes(needs), fresh === needs, create.includes(needs)];
            """,
        )
    assert said == [True] * 5


@needs_browser
def test_a_viewer_reads_a_chat_and_a_proposed_lesson_without_a_box_to_type_in(
    ctx: AppContext,
) -> None:
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            await open({_login(ctx, "viewer")});
            await page.waitForURL(/group=/); // the login leads on to the group, on a new page
            await page.locator("#me summary").waitFor();
            return page.evaluate(() => {{
              const drawn = () => {{
                const open = {{ escalation_id: "e1", title: "Chat", message: "What?", status: "open", presentation: "chat", created_at: "2026-01-01T00:00:00Z", context: {{}},
                  actions: [{{ id: "send", label: "Send", response_schema: {{ required: ["text"], properties: {{ text: {{ type: "string" }} }} }} }}] }};
                const run = {{ run_id: "r1", status: "suspended", escalations: [open] }};
                const lesson = {{ lesson_id: "l1", status: "proposed", lesson: "Be brief", text: "Be brief", workflow_id: "w", node_id: "n",
                  proposed_change: {{ status: "open", change_id: "c1", action: "reword", text: "Be short", reason: "why", duplicates: [], proposed_at: "2026-01-01T00:00:00Z" }} }};
                const [chat, card] = [chatPanel(run, [open], open), lessonCard(lesson, () => {{}})];
                return [chat, card].map((e) => [e.querySelectorAll("textarea").length, e.textContent]);
              }};
              const viewer = drawn();
              session.role = "creator";
              return [viewer, drawn()];
            }});
            """,
        )
    (chat, lesson), (chat_box, lesson_boxes) = found
    assert chat[0] == lesson[0] == 0 and "This needs the role runner; yours is viewer" in chat[1]
    assert "Be brief" in lesson[1] and "Be short" in lesson[1]
    assert chat_box[0] == 1 and lesson_boxes[0] == 2


@needs_browser
def test_groups_users_and_tokens(ctx: AppContext) -> None:
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            await context.grantPermissions(["clipboard-read", "clipboard-write"]);
            await open({_login(ctx, "boss")}); await page.locator("#me summary").waitFor();
            await page.goto(`${{url}}/?group=sales#/users`);
            const users = page.locator("form.access-form").first();
            await users.getByLabel("Name", {{ exact: true }}).fill("dana");
            await users.getByLabel("Role", {{ exact: true }}).selectOption("creator");
            await users.getByLabel("Group", {{ exact: true }}).selectOption("support");
            await users.getByRole("button", {{ name: "Add user" }}).click();
            const shown = page.locator(".new-token");
            await shown.waitFor();
            const token = await shown.locator("code").textContent();
            await shown.getByRole("button", {{ name: "Copy" }}).click();
            const copied = await until(() => page.evaluate(() => navigator.clipboard.readText()));
            await page.reload(); await page.locator("h1").waitFor();
            const again = await page.locator(".new-token").count();
            const row = await page.locator('tr[data-id="user dana"]').textContent();
            const forms = page.locator("form.access-form");
            await forms.nth(1).getByLabel("Name", {{ exact: true }}).fill("hr");
            await forms.nth(1).getByRole("button").click();
            await page.locator('tr[data-id="group hr"]').waitFor();
            // Members, by exact name
            await page.goto(`${{url}}/?group=hr#/members`); await page.locator("form.access-form").waitFor();
            const name = page.getByLabel("Name, exactly as they log in");
            await name.fill("dan"); await page.getByRole("button", {{ name: "Add" }}).click();
            const wrong = await page.locator("main .error").textContent();
            await name.fill("dana"); await page.getByRole("button", {{ name: "Add" }}).click();
            const member = page.locator('tr[data-id="dana"]');
            await member.waitFor();
            await member.locator("select").selectOption("admin");
            await until(async () => (await page.evaluate(() => fetch("api/members").then((r) => r.json()))).members[0]?.role === "admin");
            // The new user logs in with the token, and makes one of their own
            const other = await (await browser.newContext()).newPage();
            await other.goto(`${{url}}/?group=hr#/settings`);
            await other.getByLabel("Personal token").fill(token);
            await other.getByRole("button", {{ name: "Log in" }}).click();
            await other.getByLabel("What it is for").fill("laptop");
            await other.getByRole("combobox", {{ name: "Role" }}).selectOption("runner");
            await other.getByLabel("Expires after").selectOption("30");
            await other.getByRole("button", {{ name: "Create token" }}).click();
            await other.locator("dialog").getByLabel("Personal token").fill(token);
            await other.keyboard.press("Enter");
            await other.locator(".new-token").waitFor();
            const tokens = await other.evaluate(() => fetch("api/tokens").then((r) => r.json()));
            const switcher = await other.locator("#groups summary").getAttribute("aria-label");
            await other.locator("#groups summary").click();
            await other.locator("#groups a", {{ hasText: "support" }}).click();
            await other.waitForURL(/group=support/);
            // Deleting a group asks for its name
            await page.goto(`${{url}}/?group=sales#/users`);
            page.removeAllListeners("dialog");
            const asked = [];
            page.on("dialog", (d) => {{ asked.push(d.message()); d.accept(asked.length === 1 ? "HR" : "hr"); }});
            const hr = page.locator('tr[data-id="group hr"]');
            await hr.getByRole("button", {{ name: "Delete" }}).click();
            const refused = await page.locator("main .error").textContent();
            await hr.getByRole("button", {{ name: "Delete" }}).click();
            await hr.waitFor({{ state: "detached" }});
            return {{ copied: copied === token, again, row, wrong, tokens, switcher, asked, refused }};
            """,
        )
    assert found["copied"] and found["again"] == 0
    assert "support: creator" in found["row"]
    assert found["wrong"]
    assert [(t["name"], t["max_role"]) for t in found["tokens"]["tokens"]][-1] == (
        "laptop",
        "runner",
    ) or ("laptop", "runner") in [(t["name"], t["max_role"]) for t in found["tokens"]["tokens"]]
    assert found["switcher"].startswith("Group hr")
    assert "for good" in found["asked"][0] and "group's name" in found["refused"]


@needs_browser
def test_a_link_opens_in_its_group_or_finds_nothing(ctx: AppContext) -> None:
    pages = _pages(ctx)
    access.add_user(_in(ctx, "support"), "uma", "admin")
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        said = in_browser(
            url,
            f"""
            const run = {json.dumps(pages[1])};
            await open({_login(ctx, "viewer")}); await page.waitForURL(/group=sales/);  // their only group
            await page.goto(`${{url}}/?group=sales#${{run}}`);
            const theirs = await until(async () => (await page.locator("h1").textContent()).trim());
            const other = await (await browser.newContext()).newPage();
            await other.goto(`${{url}}/${{{_login(ctx, "uma")}}}`); await other.waitForURL(/group=support/);
            const seen = [];
            for (const group of ["sales", "nosuch"]) {{
              await other.goto(`${{url}}/?group=${{group}}#${{run}}`);
              await other.getByRole("heading", {{ name: "Nothing found" }}).waitFor();
              seen.push(await other.locator("main").textContent());
            }}
            return [theirs, ...seen];
            """,
        )
    assert "found" not in said[0]
    assert said[1] == said[2] and "support" in said[1] and "sales" not in said[1]


@needs_browser
def test_what_is_typed_stays_when_the_group_or_the_role_changes(ctx: AppContext) -> None:
    sales = _in(ctx, "sales")
    access.set_role(_in(ctx, "support"), "creator", "viewer")
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        import threading

        def change() -> None:
            time.sleep(4)
            access.set_role(sales, "creator", "runner")

        changing = threading.Thread(target=change)
        changing.start()
        said = in_browser(
            url,
            f"""
            await open({_login(ctx, "creator")}); await page.locator("#me summary").waitFor();
            await page.goto(`${{url}}/?group=sales#/schedules/new`);
            await page.getByLabel("Workflow").first().selectOption({json.dumps(SUMMARY)});
            answer.dialogs = false; // stay on the page
            await page.locator("#groups summary").click();
            await page.locator("#groups a", {{ hasText: "support" }}).click({{ noWaitAfter: true }});
            await until(() => dialogs.length);
            const stayed = [page.url().includes("group=sales"), await page.getByLabel("Workflow").first().inputValue()];
            await until(async () => (await page.evaluate(() => {{ loadSession(); return document.getElementById("notice").textContent; }})).includes("runner"));
            stayed.push(await page.getByLabel("Workflow").first().inputValue());
            await page.keyboard.press("Escape"); // the menu
            await page.locator("#notice button").click();
            await page.getByRole("heading", {{ name: "Not for your role" }}).waitFor();
            return stayed;
            """,
        )
        changing.join()
    assert said == [True, SUMMARY, SUMMARY]


@needs_browser
def test_a_token_that_expires_soon_is_announced(ctx: AppContext) -> None:
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        steps = """
            await open({link}); await page.locator("#me summary").waitFor();
            await page.waitForTimeout(300);
            return [await page.locator("#me summary").getAttribute("aria-label"), await page.locator("#me .error").allTextContents()];
        """
        before = in_browser(url, steps.replace("{link}", _login(ctx, "boss")))
        access.create_token(ctx, "short", "boss", 13)  # it lasts most of its time still
        fresh = in_browser(url, steps.replace("{link}", _login(ctx, "boss")))
        _old_token(ctx, "ci", "boss", 13)
        after = in_browser(url, steps.replace("{link}", _login(ctx, "boss")))
    assert before == fresh == ["Logged in as boss", []]
    assert after[0] == "Logged in as boss, a token expires soon" and "ci expires" in after[1][0]


@needs_browser
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_what_only_a_login_shows_is_accessible(ctx: AppContext, theme: str) -> None:
    if not AXE.exists() and not os.environ.get("REQUIRE_BROWSER"):
        pytest.skip("needs axe-core: scripts/check_js.sh installs it")
    access.set_role(_in(ctx, "support"), "viewer", "viewer")
    _old_token(ctx, "ci", "viewer", 5)
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        problems = in_browser(
            url,
            f"""
            await open({_login(ctx, "viewer")}); await page.waitForURL(/group=/); await page.locator("#me summary").waitFor();
            await page.evaluate(() => localStorage.setItem("studio-theme", "{theme}"));
            const found = [];
            for (const [hash, menu] of [["/", "#groups"], ["/settings", "#me"], ["/workflows", null], ["/logs", null]]) {{
              await page.goto("about:blank");
              await page.goto(`${{url}}/?group=sales#${{hash}}`);
              await page.locator("main h1").waitFor();
              await page.waitForTimeout(500);
              if (menu) await page.locator(`${{menu}} summary`).click();
              await page.addScriptTag({{ path: {json.dumps(str(AXE))} }});
              const result = await page.evaluate(() => axe.run(document, {{ runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"], rules: {{ region: {{ enabled: false }}, "heading-order": {{ enabled: false }} }} }}));
              found.push(...result.violations.map((v) => `${{hash}} ${{v.id}}: ${{v.nodes[0].html.slice(0, 200)}}`));
            }}
            return found;
            """,
        )
    assert problems == []


@needs_browser
def test_another_login_leaves_nothing_of_the_person_before(ctx: AppContext) -> None:
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        said = in_browser(
            url,
            f"""
            await open({_login(ctx, "boss")}); await page.locator("#me summary").waitFor();
            await page.goto(`${{url}}/?group=sales#/users`);
            await page.locator('tr[data-id="user admin"]').waitFor();
            const other = await context.newPage();
            await open({_login(ctx, "viewer")}, other); await other.waitForURL(/group=sales/);
            await page.evaluate(() => loadSession());
            await page.getByRole("heading", {{ name: "Not for your role" }}).waitFor();
            const left = await page.locator("main").textContent();
            // The session ends: what was typed stays, and somebody logs in again
            await page.evaluate(() => {{ location.hash = "#/settings"; }});
            await page.getByLabel("What it is for").fill("half typed");
            await context.clearCookies();
            await page.evaluate(() => loadSession());
            await page.locator("dialog.login-dialog").waitFor();
            await page.locator("dialog").getByLabel("Personal token").fill({json.dumps(access.create_token(ctx, "v", "viewer").token)});
            await page.locator("dialog").getByRole("button", {{ name: "Log in" }}).click();
            await page.locator("dialog").waitFor({{ state: "detached" }});
            return [left, await page.getByLabel("What it is for").inputValue()];
            """,
        )
    assert "creator" not in said[0]  # one of the users in the list
    assert said[1] == "half typed"


@needs_browser
def test_a_new_users_token_and_a_form_stay_while_the_data_changes(ctx: AppContext) -> None:
    import threading

    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        adding = threading.Timer(4, lambda: access.add_user(ctx, "meanwhile", "super_admin"))
        adding.start()
        said = in_browser(
            url,
            f"""
            await open({_login(ctx, "boss")}); await page.locator("#me summary").waitFor();
            await page.goto(`${{url}}/?group=sales#/users`);
            const name = page.locator("form.access-form").first().getByLabel("Name", {{ exact: true }});
            await name.fill("dana");
            await page.getByRole("button", {{ name: "Add user" }}).click();
            await page.locator(".new-token").waitFor();
            await until(async () => (await page.evaluate(() => fetch("api/users").then((r) => r.text()))).includes("meanwhile"));
            await page.evaluate(() => resume()); // as when somebody comes back to the tab
            await page.locator('tr[data-id="user meanwhile"]').waitFor();
            const token = await page.locator(".new-token").count();
            await name.fill("half");
            await page.evaluate(() => fetch("api/groups", {{ method: "POST", headers: {{ "content-type": "application/json" }}, body: '{{"name": "new"}}' }}));
            await page.evaluate(() => resume());
            await page.waitForTimeout(500);
            const typedName = await name.inputValue();
            await page.evaluate(() => {{ typed = false; location.hash = "#/members"; }});
            await page.getByRole("heading", {{ name: "Members" }}).waitFor();
            await page.evaluate(() => {{ location.hash = "#/users"; }});
            await page.getByRole("heading", {{ name: "Users and groups" }}).waitFor();
            return [token, typedName, await page.locator(".new-token").count()];
            """,
        )
        adding.join()
    assert said == [1, "half", 0]


@needs_browser
def test_drafts_of_the_default_group_have_one_place(ctx: AppContext) -> None:
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        kept = in_browser(
            url,
            f"""
            await open({_login(ctx, "boss")}); await page.locator("#me summary").waitFor();
            const at = [];
            for (const query of ["", "?group=default", "?group=sales"]) {{
              await page.goto(`${{url}}/${{query}}#/settings`); await page.locator("h1").waitFor();
              at.push(await page.evaluate(() => groupKey("draft")));
            }}
            return at;
            """,
        )
    assert kept == ["draft", "draft", "draft.sales"]


@needs_browser
def test_a_proxys_unknown_user_is_told_why(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "s.sqlite", login=True, trusted_proxies=["127.0.0.1"], user_header="X-User"
    )
    access.add_user(app.state.ctx, "boss", "super_admin")
    with _serving(app) as url:
        said = in_browser(
            url,
            """
            await context.setExtraHTTPHeaders({ "X-User": "stranger" });
            await open("#/login"); await page.getByRole("heading", { name: "Log in" }).waitFor();
            return page.locator("main").textContent();
            """,
        )
    assert "stranger" in said
