"""What people do in the Studio, in a real browser: the clicks behind the API."""

import json
import shutil
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

pytest.importorskip("fastapi")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework.application.project_settings import (  # noqa: E402
    StudioSettings,
    load_settings,
    save_settings,
)
from agent_framework.core.status_logger import WorkflowStatusLogger  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.helpers import in_browser, needs_browser  # noqa: E402
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402
from agent_framework.tests.test_studio import (  # noqa: E402
    _SchemaClient,
    _start_approval,
    _wait_for,
)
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
            await open("#/settings");
            const model = page.getByLabel(/^Baseline runs/);
            await model.fill("70");
            await page.getByText("Unsaved changes").waitFor();
            answer.dialogs = false;
            await page.getByRole("link", { name: "Workflows", exact: true }).first().click();
            await until(() => dialogs.length === 1 && page.url().endsWith("#/settings"));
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
            return [...list, await page.locator(".hero-text h2").textContent()];
            """,
        )
    assert found[:2] == ["rejected", "Rejected1"] and found[2].startswith("Rejected by Ann")
