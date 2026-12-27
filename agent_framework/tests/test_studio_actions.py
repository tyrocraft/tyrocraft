"""What people do in the Studio, in a real browser: the clicks behind the API."""

import json
import shutil
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

pytest.importorskip("fastapi")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework.application.context import AppContext  # noqa: E402
from agent_framework.application.project_settings import (  # noqa: E402
    StudioSettings,
    load_settings,
    save_settings,
)
from agent_framework.core.nosql_engine import open_store  # noqa: E402
from agent_framework.core.status_logger import WorkflowStatusLogger  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.helpers import in_browser, needs_browser  # noqa: E402
from agent_framework.tests.studio_helpers import (  # noqa: E402
    _SchemaClient,
    _start_approval,
    _wait_for,
)
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402
from agent_framework.tests.test_studio_ui import _serving  # noqa: E402

NAME = 'await page.evaluate(() => localStorage.setItem("workflow-studio.responder", "Ann"));'


@pytest.fixture
def studio(tmp_path: Path) -> Iterator[TestClient]:
    """A Studio on SQLite with the example workflows and a stand-in model."""
    (tmp_path / "workflows").mkdir()
    for file in ("reply_approval.json", "single_task_summary.json"):
        shutil.copy(EXAMPLES_DIR / file, tmp_path / "workflows" / file)
    save_settings(
        tmp_path / "studio.json",
        StudioSettings(
            store="s.sqlite", workflows="workflows", base_url="http://127.0.0.1:9/v1", model="m"
        ),
    )
    app = create_app(settings_path=tmp_path / "studio.json", llm_client=_SchemaClient())
    with TestClient(app) as client:
        yield client


CLARIFY = "prebuilt:clarify_and_build.json"


def _example(studio: TestClient, file: str) -> Any:
    return studio.get(f"/api/workflows/{file}").json()["run"]["input"]


def _asked(studio: TestClient) -> Dict[str, Any]:
    """A run that waits for an answer: its escalation."""
    run_id = _start_approval(studio)
    [escalation] = _wait_for(
        lambda: studio.get(f"/api/escalations?status=open&run_id={run_id}").json()["escalations"]
    )
    return dict(escalation)


@needs_browser
def test_an_answered_request_follows_its_run_to_the_end(studio: TestClient) -> None:
    asked = _asked(studio)
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/escalations/{asked["escalation_id"]}");
            // Without a name: asked for here, before anything is typed
            const early = await page.locator(".answer-actions button:enabled").count();
            await page.getByLabel(/Your name/).fill("Ann");
            await page.getByRole("button", {{ name: "Save name" }}).click();
            await page.getByRole("button", {{ name: "Approve", exact: true }}).click();
            await page.locator(".panel-facts .status.succeeded").waitFor();  // no reload
            return {{ early, name: await page.evaluate(() => localStorage.getItem("workflow-studio.responder")) }};
            """,
        )
    assert found == {"early": 0, "name": "Ann"}


@needs_browser
def test_unsent_text_survives_a_reload_and_is_gone_once_sent(studio: TestClient) -> None:
    asked = _asked(studio)
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/inbox"); {NAME}
            await open("#/workflows/single_task_summary.json");
            const input = page.locator(".run-panel textarea").first();
            await input.fill("My own text");
            await page.reload();
            await until(async () => await input.inputValue() === "My own text");

            await open("#/escalations/{asked["escalation_id"]}");
            await page.locator(".answer-actions button", {{ hasText: "Edit" }}).click();
            const reply = page.locator(".response-form textarea, .response-form input").first();
            await reply.fill("My own answer");
            await page.reload();
            await until(async () => await reply.inputValue() === "My own answer");
            await page.getByRole("button", {{ name: /^Submit/ }}).click();
            await page.locator(".response-form").waitFor({{ state: "detached" }});

            await open("#/workflows/single_task_summary.json");
            await page.locator(".run-cta").click();
            await page.waitForURL(/#\\/runs\\//);
            return page.evaluate(() => [sessionStorage.getItem("workflow-studio.responses"), sessionStorage.getItem("workflow-studio.inputs")]);
            """,
        )
    assert found == ["[]", "[]"]


@needs_browser
def test_two_tabs_do_not_overwrite_each_others_draft(studio: TestClient) -> None:
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            const draft = (tab) => tab.evaluate(() => JSON.parse(localStorage.getItem("workflow-studio.draft")).text);
            const edit = (tab, text) => tab.evaluate((t) => { draft.text = t; storeDraft(); }, text);
            await open("#/workflows");
            const other = await context.newPage();
            await open("#/workflows", other);
            await edit(page, '{"a": 1}');
            await until(() => other.evaluate(() => draft.text === '{"a": 1}'));  // no edits there: follows
            await edit(other, '{"b": 1}');
            const banner = page.locator(".draft-conflict");
            await banner.waitFor();
            await edit(page, '{"a": 2}');
            const kept = await draft(page);  // nothing is written before the choice
            await banner.getByRole("button", { name: "Keep mine" }).click();
            const mine = await draft(page);
            await other.locator(".draft-conflict").getByRole("button", { name: "Load that one" }).click();
            return [kept, mine, await other.evaluate(() => draft.text), await banner.count()];
            """,
        )
    assert found == ['{"b": 1}', '{"a": 2}', '{"a": 2}', 0]


@needs_browser
def test_unsaved_settings_are_not_lost_without_a_question(
    studio: TestClient, tmp_path: Path
) -> None:
    with _serving(studio.app) as url:
        found: List[Any] = in_browser(
            url,
            """
            await open("#/settings/project");
            const model = page.getByLabel(/^Baseline runs/);
            await model.fill("70");
            await page.getByText("Unsaved changes").waitFor();
            answer.dialogs = false;
            await page.getByRole("link", { name: "Workflows", exact: true }).first().click();
            await until(() => dialogs.length === 1 && page.url().endsWith("#/settings/project"));
            const kept = await model.inputValue();
            await page.getByRole("button", { name: "Discard" }).click();
            await until(async () => await model.inputValue() !== "70");
            await model.fill("80");
            await page.getByRole("button", { name: "Save", exact: true }).click();
            await page.getByText(/^Saved to/).waitFor();
            await page.getByRole("link", { name: "Workflows", exact: true }).first().click();
            await page.waitForURL(/#\\/workflows/);
            return [kept, dialogs.length];
            """,
        )
    assert found == ["70", 1]
    assert load_settings(tmp_path / "studio.json").analytics_last_runs == 80


def _record(store: Any, status: str, number: int, **node: Any) -> None:
    """``number`` finished runs with one node each."""
    definition = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text())
    logger = WorkflowStatusLogger(store=store)
    for index in range(number):
        run_id = f"{status}-{node.get('error_cause', '')}-{index}"
        logger.workflow_started(run_id, definition)
        node_run = logger.node_started(run_id, "single_task_summary", definition["nodes"][0])
        store.update(logger.nodes_collection, {"node_run_id": node_run}, {"status": status, **node})
        logger.workflow_finished(run_id, status == "succeeded", error=node.get("error"))


def test_the_figures_cover_all_runs_whatever_is_listed(studio: TestClient) -> None:
    store = studio.app.state.ctx.run_store()  # type: ignore[attr-defined]
    logger = WorkflowStatusLogger(store=store)
    runs = logger.runs_collection
    _record(store, "succeeded", 30)
    _record(store, "failed", 10, error="Boom", error_cause="ValueError")
    _record(store, "failed", 5, error="No", error_cause="RejectedError")
    # A run recorded before runs said so themselves
    old = store.find_one(runs, {"rejected": True})
    with store.transaction():
        store.delete(runs, {"run_id": old["run_id"]})
        store.insert(runs, {k: v for k, v in old.items() if k != "rejected"})

    listed = studio.get("/api/runs?limit=7&overview=true").json()
    assert len(listed["runs"]) == 7
    counts, day = listed["overview"]["counts"], listed["overview"]["last_day"]
    assert (counts["all"], counts["succeeded"], counts["failed"], counts["rejected"]) == (
        45,
        30,
        10,
        5,
    )
    assert (day["runs"], day["succeeded"], day["failed"], day["rejected"]) == (45, 30, 10, 5)
    other = studio.get("/api/runs?overview=true&workflow_id=other").json()
    assert other["overview"]["counts"]["all"] == 0

    kpis = studio.get("/api/analytics/workflows/single_task_summary?last=100").json()
    assert kpis["workflow"]["success_rate"] == 0.75  # 30 of the 40 that nobody rejected
    [node] = kpis["nodes"].values()
    assert (round(node["failure_rate"], 3), round(node["rejection_rate"], 3)) == (0.222, 0.111)


@needs_browser
def test_a_rejection_is_not_shown_as_a_failure(studio: TestClient) -> None:
    asked = _asked(studio)
    answer = {"responder": "Ann", "action": "reject", "response": {"reason": "Too short"}}
    studio.post(f"/api/escalations/{asked['escalation_id']}/resolve", json=answer)
    run = _wait_for(
        lambda: (
            (r := studio.get(f"/api/runs/{asked['run_id']}").json())["status"] != "suspended" and r
        )
    )
    run = _wait_for(
        lambda: (r := studio.get(f"/api/runs/{asked['run_id']}").json())["status"] == "failed" and r
    )
    assert run["rejected"] is True
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/");
            const chip = page.locator(".chips button", {{ hasText: "Rejected" }});
            await chip.waitFor();
            const list = [await page.locator("td .status").first().textContent(), await chip.textContent()];
            await open("#/runs/{asked["run_id"]}");
            return [...list, await page.locator(".hero-text h1").textContent()];
            """,
        )
    assert found[:2] == ["rejected", "Rejected1"] and found[2].startswith("Rejected by Ann")


@needs_browser
def test_a_cancelled_run_is_resumed(studio: TestClient) -> None:
    asked = _asked(studio)
    run_id = asked["run_id"]
    studio.post(f"/api/runs/{run_id}/cancel", json={"responder": "Ann"})
    _wait_for(lambda: studio.get(f"/api/runs/{run_id}").json().get("resumable"))
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/runs/{run_id}"); {NAME}
            await page.getByRole("button", {{ name: "Resume from…" }}).click();
            const rows = page.locator(".resume-versions tbody tr");
            await rows.first().waitFor();
            const plan = await rows.first().textContent();
            await page.getByLabel("Resume from").selectOption({{ index: 1 }});
            await page.getByRole("button", {{ name: /^Resume with version/ }}).waitFor();
            await page.getByRole("button", {{ name: "Resume", exact: true }}).click();
            await page.waitForURL((address) => address.hash.startsWith("#/runs/") && !address.hash.includes("{run_id}"));
            await page.getByText("resumes run {run_id[:8]}").waitFor();
            return plan;
            """,
        )
    assert "draft_reply" in found


@needs_browser
def test_a_workflow_is_duplicated_edited_and_saved(studio: TestClient, tmp_path: Path) -> None:
    with _serving(studio.app) as url:
        in_browser(
            url,
            """
            await open("#/workflows/reply_approval.json");
            await page.locator("details.menu summary").click();
            await page.getByRole("button", { name: "Duplicate" }).click();
            await page.waitForURL(/#\\/create$/);
            await page.getByLabel("Workflow name").fill("My copy");
            await page.getByLabel("Workflow name").press("Tab");
            await page.locator(".draft-status .status.succeeded").waitFor();
            await page.getByRole("button", { name: "Save as…" }).click();
            await page.getByLabel("File name").fill("copy.json");
            await page.locator(".save").getByRole("button", { name: "Save", exact: true }).click();
            await page.getByText("Saved as").waitFor();
            """,
        )
    saved = json.loads((tmp_path / "workflows" / "copy.json").read_text())
    assert (saved["workflow_id"], saved["workflow_name"]) == ("reply_approval_copy", "My copy")


@needs_browser
def test_the_conversation_goes_on_with_each_message(studio: TestClient) -> None:
    started = studio.post("/api/runs", json={"file": CLARIFY, "input": _example(studio, CLARIFY)})
    assert started.status_code == 202, started.text
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/runs/{started.json()["run_id"]}"); {NAME}
            const box = page.locator(".composer textarea");
            await box.waitFor();
            const before = await page.locator(".thread > *").count();
            await box.fill("Every morning, please");
            await page.locator(".composer .create-actions button").first().click();
            await page.getByText("Every morning, please").waitFor();
            await until(async () => await page.locator(".thread > *").count() >= before + 2);
            return before;
            """,
        )
    assert found >= 1


@needs_browser
def test_a_schedule_is_switched_off_and_deleted(studio: TestClient) -> None:
    body = {"workflow_file": "single_task_summary.json", "cron": "0 9 * * 1", "input": _input()}
    made = studio.post("/api/schedules", json=body)
    assert made.status_code == 201, made.text
    schedule_id = made.json()["schedule_id"]
    with _serving(studio.app) as url:
        in_browser(
            url,
            """
            await open("#/schedules");
            const row = page.locator("tr", { hasText: "single_task_summary.json" });
            await row.locator("input[type=checkbox]").click();
            await row.getByText("paused").waitFor();
            await row.getByRole("button", { name: "Delete" }).click();
            await row.waitFor({ state: "detached" });
            """,
        )
    assert studio.get(f"/api/schedules/{schedule_id}").status_code == 404


def _input() -> Any:
    definition = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text())
    return definition["workflow_input"]["examples"][0]


@needs_browser
def test_data_and_files_are_copied_from_the_settings(studio: TestClient, tmp_path: Path) -> None:
    _asked(studio)
    for folder in ("workflows/inner", "schemas", "prompts"):
        (tmp_path / folder).mkdir()
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            await open("#/settings/project");
            await page.getByLabel(/^Status store/).first().fill("new.sqlite");
            await page.getByRole("button", { name: "Copy all data to the new store" }).click();
            await page.getByText(/Copied \\d+ documents/).waitFor();

            await page.locator("label.setting, div.setting", { hasText: /^Workflows/ }).getByRole("button", { name: "Browse…" }).click();
            const picker = page.locator("dialog.picker");
            await picker.locator(".picker-list").getByText("inner").waitFor();
            await picker.getByRole("button", { name: "Choose this folder" }).click();
            await picker.waitFor({ state: "detached" });
            await page.getByText("Unsaved changes").waitFor();
            await page.getByRole("button", { name: "Discard" }).click();
            // The form is drawn anew: a choice made in the old one would be lost
            await until(async () => await page.getByLabel(/^Status store/).first().inputValue() !== "new.sqlite");

            await page.getByLabel(/^Project assets/).selectOption("store");
            await page.getByRole("button", { name: "Copy the folders' files into the store" }).click();
            await page.getByText(/Copied \\d+ workflows/).waitFor();
            return dialogs.length;
            """,
        )
    assert found == 2  # each copy asked first
    with open_store(tmp_path / "new.sqlite") as copied:
        assert copied.count("workflow_runs") == 1
    assert studio.app.state.ctx.run_store().count("assets") == 2  # type: ignore[attr-defined]


@needs_browser
def test_a_missing_input_is_marked_at_its_field(studio: TestClient) -> None:
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            await open("#/workflows/single_task_summary.json");
            const field = page.locator(".run-panel [data-field] textarea, .run-panel [data-field] input").first();
            await field.fill("");
            await page.locator(".run-cta").click();
            const invalid = page.locator(".run-panel [aria-invalid=true]");
            await invalid.first().waitFor();
            const note = await page.locator(".run-panel .field-error").first().textContent();
            const focused = await invalid.first().evaluate((node) => node === document.activeElement);
            const described = await invalid.first().evaluate((node) => document.getElementById(node.getAttribute("aria-describedby")).textContent);
            const original = await page.locator(".run-panel details li").first().textContent();
            return { note, focused, described, original };
            """,
        )
    assert found["focused"] and found["described"] == found["note"]
    assert found["note"].startswith(("Enter ", "This can't be empty"))
    assert "schema path" in found["original"]


def test_runs_are_searched_filtered_and_paged_by_the_server(studio: TestClient) -> None:
    store = studio.app.state.ctx.run_store()  # type: ignore[attr-defined]
    _record(store, "succeeded", 6)
    _record(store, "failed", 3, error="Boom", error_cause="ValueError")
    _record(store, "failed", 2, error="No", error_cause="RejectedError")

    def listed(query: str) -> Any:
        found = studio.get(f"/api/runs?{query}").json()
        return len(found["runs"]), found["total"]

    assert listed("limit=4") == (4, 11)
    assert listed("limit=4&status=succeeded") == (4, 6)
    assert listed("limit=9&status=failed,abandoned") == (3, 3)
    assert (
        listed("limit=9&status=failed") == listed("limit=9&status=failed&dry_runs=false") == (3, 3)
    )
    assert listed("limit=9&status=rejected") == (2, 2)
    assert listed("limit=2&search=BOOM") == (2, 3)
    assert listed("limit=9&search=boom single_task") == (3, 3)
    assert listed("limit=9&search=succeeded--4") == (1, 1)
    assert listed("limit=9&since=2999-01-01T00:00:00") == (0, 0)
    assert listed("limit=20&since=2000-01-01T00:00:00&dry_runs=false") == (11, 11)
    assert "total" not in studio.get("/api/runs").json()


@needs_browser
def test_a_run_is_found_beyond_the_listed_ones(studio: TestClient) -> None:
    store = studio.app.state.ctx.run_store()  # type: ignore[attr-defined]
    _record(store, "failed", 1, error="Boom", error_cause="ValueError")
    _record(store, "succeeded", 60)
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            await open("#/");
            const rows = page.locator("table.runs tbody tr");
            await until(async () => await rows.count() === 50);
            await page.getByRole("button", { name: "Load more" }).click();
            await until(async () => await rows.count() === 61);
            const search = page.getByRole("searchbox", { name: "Search runs" });
            await search.pressSequentially("boom");
            await until(async () => await rows.count() === 1);
            const focused = await search.evaluate((box) => box === document.activeElement);
            return [await search.inputValue(), focused, page.url().split("#")[1]];
            """,
        )
    assert found == ["boom", True, "/?q=boom"]


@needs_browser
def test_requests_are_told_apart_and_answered_one_after_the_other(studio: TestClient) -> None:
    asked = [_asked(studio) for _ in range(2)]
    with _serving(studio.app) as url:
        found: Any = in_browser(
            url,
            f"""
            await open("#/inbox");
            const lines = page.locator(".request-line");
            await until(async () => await lines.count() === 2);
            const line = await lines.first().innerText();
            await open("#/escalations/{asked[0]["escalation_id"]}");
            await page.getByLabel(/Your name/).fill("Ann");
            await page.getByRole("button", {{ name: "Save name" }}).click();
            await page.getByRole("button", {{ name: "Approve", exact: true }}).click();
            const next = page.getByRole("link", {{ name: "Next request (1 left)" }});
            await next.click();
            await page.waitForURL(/{asked[1]["escalation_id"]}/);
            return line;
            """,
        )
    assert found.strip()


@needs_browser
def test_a_run_page_starts_with_the_result(studio: TestClient) -> None:
    example = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text())
    given = example["workflow_input"]["examples"][0]
    body = {"file": "single_task_summary.json", "input": given, "dry_run": True}
    started = studio.post("/api/runs", json=body)
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    _wait_for(lambda: studio.get(f"/api/runs/{run_id}").json()["status"] == "succeeded")
    with _serving(studio.app) as url:
        found: Any = in_browser(
            url,
            f"""
            await open("#/runs/{run_id}");
            const card = page.locator(".result-card");
            await card.waitFor();
            return card.locator("h4").first().innerText();
            """,
        )
    assert found.startswith("Result (placeholder of a dry run)")


def test_a_schedule_says_which_field_is_wrong_and_when_it_runs(studio: TestClient) -> None:
    def check(**params: str) -> Any:
        return studio.get("/api/schedules/check", params={"file": "x.json", **params}).json()

    zone = check(cron="0 9 * * 1-5", timezone="Berlin")
    assert "no time zone 'Berlin'" in zone["problem"] and zone["next_runs"] == []
    assert "cron expression isn't valid" in check(cron="99 9 * * *", timezone="UTC")["problem"]
    fine = check(cron="30 9 * * *", timezone="UTC")
    assert fine["problem"] is None and len(fine["next_runs"]) == 3
    assert all("T09:30:00" in moment for moment in fine["next_runs"])


@needs_browser
def test_a_weekday_schedule_needs_no_cron(studio: TestClient, tmp_path: Path) -> None:
    (tmp_path / "workflows" / "broken.json").write_text('{"workflow_id": "broken"}')
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            await open("#/schedules/new");
            const file = page.getByLabel("Workflow", { exact: true });
            const broken = await file.locator('option[value="broken.json"]').evaluate((e) => e.disabled);
            const chosen = await file.inputValue();
            const often = page.getByLabel("How often");
            const minute = page.getByLabel("Minute of the hour");
            await often.selectOption("hour");
            await minute.fill("75");
            await minute.press("Tab");
            const minutes = [await minute.inputValue()];
            await minute.fill("");
            await minute.press("Tab");
            minutes.push(await minute.inputValue());
            await often.selectOption("weekdays");
            await page.getByLabel("Time", { exact: true }).fill("07:45");
            await page.getByText(/Next: /).waitFor();
            await page.getByLabel("Time", { exact: true }).fill(""); // stays at the last time
            await page.getByRole("button", { name: "Create schedule" }).click();
            await page.getByText("Choose the workflow to run.").waitFor();
            await file.selectOption("single_task_summary.json");
            await page.locator(".input-editor .run-input-form").waitFor();
            await page.getByRole("button", { name: "Create schedule" }).click();
            await page.locator("td code", { hasText: "45 7 * * 1-5" }).waitFor();
            return [broken, chosen, ...minutes];
            """,
        )
    assert found == [True, "", "59", "59"]


@needs_browser
def test_the_first_steps_show_until_there_are_runs(studio: TestClient) -> None:
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            {NAME.replace("await page", 'await open(""); await page', 1)}
            await page.reload();
            await page.route("**/api/models", (route) => route.fulfill({{ json: {{ models: [], discovery_error: "Connection refused" }} }}));
            await page.reload();
            const steps = page.locator(".first-steps li");
            await steps.first().waitFor();
            const count = await steps.count();
            const name = await steps.first().getAttribute("class");
            await page.getByText(/doesn't answer as expected: Connection refused/).waitFor();
            await page.getByRole("button", {{ name: "Dismiss" }}).click();
            await page.locator(".tiles").waitFor();
            await page.reload();
            await page.locator(".tiles").waitFor();
            return [count, name, await steps.count()];
            """,
        )
    assert found == [3, "done", 0]


@needs_browser
def test_an_unknown_address_is_no_list_of_runs(studio: TestClient) -> None:
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            const said = [];
            for (const hash of ["#/doesnotexist", "#/runs/nope", "#/workflows/nope.json", "#/escalations/nope", "#/?status=failed"]) {
                await open(hash);
                await page.reload();
                await page.locator("main h1").waitFor();
                said.push([await page.locator("main h1").innerText(), await page.getByText("may have been deleted").count()]);
            }
            return said;
            """,
        )
    missing = ["This page can't be shown", 1]
    assert found == [["Page not found", 0], missing, missing, missing, ["Runs", 0]]


@needs_browser
def test_run_is_above_the_graph_on_a_phone_and_the_menu_works_by_keyboard(
    studio: TestClient,
) -> None:
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            await page.setViewportSize({ width: 390, height: 844 });
            await open("#/workflows/single_task_summary.json");
            const top = (selector) => page.locator(selector).first().evaluate((e) => e.getBoundingClientRect().top);
            await page.locator(".run-panel").waitFor();
            const above = await top(".run-panel") < await top(".workflow-main");
            const menu = page.locator("details.menu");
            await menu.locator("summary").focus();
            await page.keyboard.press("Enter");
            const items = await menu.getByRole("button").count();
            await page.keyboard.press("Escape");
            const closed = !(await menu.evaluate((e) => e.open));
            return [above, items, closed, await menu.locator("summary").evaluate((e) => e === document.activeElement)];
            """,
        )
    assert found == [True, 5, True, True]


def test_health_is_that_of_the_store(studio: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert studio.get("/health").json() == {"status": "ok"}

    def broken() -> Any:
        raise OSError("disk I/O error in /secret/place")

    monkeypatch.setattr(studio.app.state.ctx, "run_store", broken)  # type: ignore[attr-defined]
    answer = studio.get("/health")
    assert answer.status_code == 503 and "secret" not in answer.text


@pytest.mark.parametrize("file", ["s.sqlite", "s.json"])
def test_a_store_whose_file_was_deleted_is_noticed(tmp_path: Path, file: str) -> None:
    ctx = AppContext.from_settings(tmp_path / file)
    ctx.check_run_store()
    ctx.check_run_store()
    for left in tmp_path.iterdir():
        left.unlink()
    with pytest.raises(FileNotFoundError):
        ctx.check_run_store()
    AppContext.from_settings(tmp_path / file).run_store()  # creates another one there
    with pytest.raises(FileNotFoundError):
        ctx.check_run_store()


@needs_browser
def test_saved_settings_are_not_drawn_over_another_page_or_a_new_change(
    studio: TestClient,
) -> None:
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            """
            await open("#/settings/project");
            const runs = page.getByLabel(/^Baseline runs/);
            await page.locator("details.advanced summary").click();
            const save = page.getByRole("button", { name: "Save", exact: true });
            await runs.fill("70");
            await save.click();
            await page.getByText(/^Saved to/).waitFor();
            await runs.fill("69"); // saved again before the page is drawn anew
            await save.click();
            await page.waitForTimeout(1600);
            const second = await runs.inputValue();
            await runs.fill("70");
            await save.click();
            await page.getByText(/^Saved to/).waitFor();
            await runs.fill("71"); // before the page is drawn anew
            await page.waitForTimeout(1500);
            const kept = [await runs.inputValue(), await page.getByText("Unsaved changes").count()];
            await save.click();
            await until(async () => await page.getByText("Unsaved changes").count() === 0);
            await page.getByRole("link", { name: "You", exact: true }).click();
            await page.waitForTimeout(1500);
            return [second, ...kept, dialogs.length, await page.locator("main h1").innerText()];
            """,
        )
    assert found == ["69", "71", 1, 0, "Your settings"]


@needs_browser
def test_a_missing_value_is_marked_in_a_schedule_and_an_answer_too(studio: TestClient) -> None:
    asked = _asked(studio)
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            const marked = async () => {{
                await until(async () => await page.locator('[aria-invalid="true"]').count() === 1);
                return page.evaluate(() => document.activeElement.getAttribute("aria-invalid"));
            }};
            await open("#/schedules/new");
            await page.getByLabel("Workflow", {{ exact: true }}).selectOption("single_task_summary.json");
            await page.locator(".input-editor .run-input-form textarea").first().fill("");
            await page.getByRole("button", {{ name: "Create schedule" }}).click();
            const schedule = await marked();
            await page.evaluate(() => localStorage.setItem("workflow-studio.responder", "Ann"));
            await open("#/escalations/{asked["escalation_id"]}");
            await page.reload();
            await page.getByRole("button", {{ name: "Edit and approve" }}).click();
            await page.locator(".answer textarea").first().fill("");
            await page.locator(".answer").getByRole("button", {{ name: /^Submit/ }}).click();
            return [schedule, await marked()];
            """,
        )
    assert found == ["true", "true"]
