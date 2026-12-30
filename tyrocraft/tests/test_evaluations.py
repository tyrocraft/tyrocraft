"""Evaluations as jobs of a project (#145): start, follow, cancel, continue, kept apart."""

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from tyrocraft.application import (
    analytics,
    escalations,
    evaluations,
    groups,
    learning,
    lessons,
    runs,
)
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Conflict, Invalid, NotFound, Unavailable
from tyrocraft.application.evaluation import BUNDLED_CASES, load_case_sets
from tyrocraft.application.roles import Caller, acting_as
from tyrocraft.core.nosql_engine import open_store
from tyrocraft.runtime.worker import JobQueue
from tyrocraft.studio import create_app
from tyrocraft.tests.helpers import in_browser, needs_browser
from tyrocraft.tests.test_evaluation import Model
from tyrocraft.tests.test_evaluation_improvements import Improver, _recommend
from tyrocraft.tests.test_studio_ui import _serving

TICKETS = ["support_ticket"]
RUNS = 8 + 2 * 12
ENDED = ("succeeded", "failed", "cancelled")


class Slow(Model):
    """Waits for ``go`` once it has answered ``before`` times."""

    def __init__(self, before: int) -> None:
        super().__init__()
        self.before, self.waits, self.go = before, threading.Event(), threading.Event()

    def _create(self, **request: Any) -> Any:
        if len(self.prompts) >= self.before:
            self.waits.set()
            assert self.go.wait(20)
        return super()._create(**request)


def _context(tmp_path: Path, model: Any) -> AppContext:
    ctx = AppContext.from_settings(store_path=tmp_path / "status.sqlite")
    ctx.llm_client, ctx.default_model = model, "m"
    return ctx


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    ctx = _context(tmp_path, Model())
    yield ctx
    ctx.close()


def _until(ctx: AppContext, evaluation_id: str, *statuses: str) -> Any:
    deadline = time.monotonic() + 40
    while (found := evaluations.get_evaluation(ctx, evaluation_id)).status not in statuses:
        assert time.monotonic() < deadline, found
        time.sleep(0.02)
    return found


def _start(ctx: AppContext, **options: Any) -> str:
    return evaluations.start_evaluation(ctx, RUNS, TICKETS, repeat=1, **options).evaluation_id


def _logged(ctx: AppContext) -> Any:
    ctx.start_logs()
    assert ctx._logs is not None
    ctx._logs.flush()
    return ctx.run_store().find("log_records", {})


def _project(ctx: AppContext) -> Dict[str, Any]:
    """What the project shows of its runs."""
    report = learning.learning_report(ctx, names=True).model_dump()
    return {
        "runs": runs.list_runs(ctx).model_dump(),
        "analytics": analytics.analytics_overview(ctx).model_dump(),
        "learning": {k: v for k, v in report.items() if k not in ("reported_at", "markdown")},
        "lessons": lessons.list_lessons(ctx).model_dump(),
        "inbox": escalations.list_escalations(ctx).model_dump(),
        "decisions": analytics.list_decisions(ctx).model_dump(),
        "logs": [e for e in _logged(ctx) if e.get("run_id")],
    }


def test_an_evaluation_runs_and_leaves_the_project_as_it_was(ctx: AppContext) -> None:
    before = _project(ctx)
    evaluation_id = _start(ctx)
    found = _until(ctx, evaluation_id, *ENDED)
    assert (found.status, found.done, found.total) == ("succeeded", RUNS, RUNS)
    assert found.title == "Lessons help" and found.markdown.startswith("# Lessons help")
    assert _project(ctx) == before
    [listed] = evaluations.list_evaluations(ctx).evaluations
    assert (listed.title, listed.cases) == ("Lessons help", TICKETS)


def test_the_improvement_workflows_suggestions_are_evaluated_too(tmp_path: Path) -> None:
    ctx = _context(tmp_path, Improver(recommendations=[_recommend()]))
    try:
        before = _project(ctx)
        with pytest.raises(Invalid, match=f"up to {RUNS + 1} runs"):
            _start(ctx, kind="improvements")
        with pytest.raises(Invalid, match="kind must be"):
            _start(ctx, kind="other")
        asked = evaluations.start_evaluation(
            ctx, RUNS + 1, TICKETS, repeat=1, kind="improvements"
        ).evaluation_id
        found = _until(ctx, asked, *ENDED)
        assert (found.status, found.title, found.kind) == (
            "succeeded",
            "Suggestions help",
            "improvements",
        )
        assert _project(ctx) == before  # nothing in the Inbox
    finally:
        ctx.close()


def test_nothing_is_sent_to_a_model_before_the_number_of_runs_is_confirmed(ctx: AppContext) -> None:
    for wrong in (0, RUNS - 1, RUNS + 1):
        with pytest.raises(Invalid, match=f"up to {RUNS} runs"):
            evaluations.start_evaluation(ctx, wrong, TICKETS, repeat=1)
    for options in ({"cases": []}, {"repeat": 0}, {"repeat": 21}):
        with pytest.raises(Invalid):
            evaluations.start_evaluation(ctx, RUNS, **options)  # type: ignore[arg-type]
    with pytest.raises(NotFound):
        evaluations.start_evaluation(ctx, RUNS, ["other"])
    ctx.llm_client = None
    with pytest.raises(Unavailable):
        _start(ctx)
    assert evaluations.list_evaluations(ctx).evaluations == []


def test_cancelled_it_keeps_what_is_done_and_goes_on(tmp_path: Path) -> None:
    model = Slow(before=20)
    ctx = _context(tmp_path, model)
    try:
        evaluation_id = _start(ctx)
        assert model.waits.wait(20)
        with pytest.raises(Conflict):  # one at a time
            _start(ctx)
        with pytest.raises(Conflict):
            evaluations.delete_evaluation(ctx, evaluation_id)
        assert evaluations.cancel_evaluation(ctx, evaluation_id).cancelling
        model.go.set()
        stopped = _until(ctx, evaluation_id, *ENDED)
        assert stopped.status == "cancelled" and 0 < stopped.done < RUNS
        assert "**Incomplete:**" in stopped.markdown
        with pytest.raises(Conflict):
            evaluations.cancel_evaluation(ctx, evaluation_id)
        asked = len(model.prompts)
        with pytest.raises(Invalid, match="are left"):
            evaluations.continue_evaluation(ctx, evaluation_id, RUNS)
        evaluations.continue_evaluation(ctx, evaluation_id, RUNS - stopped.done)
        ended = _until(ctx, evaluation_id, "succeeded", "failed")
        assert (ended.status, ended.done, ended.error) == ("succeeded", RUNS, None)
        assert 0 < len(model.prompts) - asked < 2 * RUNS - asked
        with pytest.raises(Conflict):
            evaluations.continue_evaluation(ctx, evaluation_id, 0)
    finally:
        model.go.set()
        ctx.close()


def test_another_worker_goes_on_after_a_restart(tmp_path: Path) -> None:
    model = Slow(before=20)
    first = _context(tmp_path, model)
    evaluation_id = _start(first)
    assert model.waits.wait(20)
    first.hand_back()  # the server stops, its run in progress still waits for the model
    again = _context(tmp_path, Model())
    try:
        again.worker().wake()
        found = _until(again, evaluation_id, *ENDED)
        assert (found.status, found.done) == ("succeeded", RUNS)
        model.go.set()  # the old worker's run ends late: it counts for nothing
        time.sleep(0.5)
        late = evaluations.get_evaluation(again, evaluation_id)
        assert (late.status, late.report) == (found.status, found.report)
        results = again.run_store().find(f"{evaluation_id}/evaluation_results", {})
        assert len({r["key"] for r in results}) == len(results)
    finally:
        model.go.set()
        first.close()
        again.close()


def test_a_model_that_doesnt_answer_fails_it_and_it_can_go_on(tmp_path: Path) -> None:
    model = Model()
    model.fails_after = 4
    ctx = _context(tmp_path, model)
    try:
        evaluation_id = _start(ctx)
        found = _until(ctx, evaluation_id, *ENDED)
        assert found.status == "failed" and "got no answer" in found.error
        model.fails_after = 10**9
        ctx.default_model = "another"  # it goes on with its own
        evaluations.continue_evaluation(ctx, evaluation_id, RUNS - found.done)
        assert _until(ctx, evaluation_id, "succeeded").model == "m"
    finally:
        ctx.close()


def test_cancelled_while_queued_it_goes_on_once(ctx: AppContext) -> None:
    ctx.run_worker = False
    evaluation_id = _start(ctx)
    evaluations.cancel_evaluation(ctx, evaluation_id)
    evaluations.continue_evaluation(ctx, evaluation_id, RUNS)
    ctx.run_worker = True
    ctx.worker().wake()
    assert _until(ctx, evaluation_id, *ENDED).status == "succeeded"
    store = ctx.run_store()
    deadline = time.monotonic() + 10
    while store.count("jobs", {"status": {"$ne": "done"}}):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert store.count(f"{evaluation_id}/workflow_runs", {}) == RUNS


def test_a_worker_that_lost_its_lease_unnoticed_writes_nothing_more(tmp_path: Path) -> None:
    model, second = Slow(before=20), Slow(before=0)
    first, again = _context(tmp_path, model), _context(tmp_path, second)
    evaluation_id = _start(first)
    try:
        assert model.waits.wait(20)
        store = again.run_store()
        past = {"expires_at": "2000-01-01T00:00:00+00:00"}
        assert store.update("jobs", {"run_id": evaluation_id}, past) == 1
        again.worker().wake()
        assert second.waits.wait(20)
        asked, results = len(model.prompts), f"{evaluation_id}/evaluation_results"
        kept = store.count(results, {})
        model.go.set()
        time.sleep(1)
        assert store.count(results, {}) == kept
        assert len(model.prompts) - asked <= 3  # at most the run in progress
        second.go.set()
        found = _until(again, evaluation_id, *ENDED)
        assert (found.status, found.done) == ("succeeded", RUNS)
    finally:
        model.go.set()
        second.go.set()
        first.close()
        again.close()


def test_a_late_run_writes_nothing_once_the_evaluation_is_deleted(tmp_path: Path) -> None:
    model = Slow(before=4)
    first = _context(tmp_path, model)
    evaluation_id = _start(first)
    assert model.waits.wait(20)
    first.hand_back()
    again = _context(tmp_path, Model())
    again.run_worker = False
    try:
        evaluations.cancel_evaluation(again, evaluation_id)
        evaluations.delete_evaluation(again, evaluation_id)
        model.go.set()
        time.sleep(1)
        left = again.run_store().list_collections()
        assert not [c for c in left if c.startswith("evaluation-")]
    finally:
        model.go.set()
        first.close()
        again.close()


def test_a_training_case_without_an_answer_is_named_and_left_out(ctx: AppContext) -> None:
    [tickets] = load_case_sets(BUNDLED_CASES, TICKETS)
    lost = json.dumps(tickets.training[1]["input"]["ticket"])[1:30]

    class Lossy(Model):
        def _create(self, **request: Any) -> Any:
            if lost in request["messages"][-1]["content"]:
                raise RuntimeError("timed out")
            return super()._create(**request)

    ctx.llm_client = Lossy()
    found = _until(ctx, _start(ctx), *ENDED)
    assert (found.status, found.done) == ("succeeded", RUNS - 1)
    assert "**No answer** in these training cases" in found.markdown


def test_who_revokes_a_token_or_deletes_a_group_stops_it_too(tmp_path: Path) -> None:
    ctx = _context(tmp_path, Model())
    ctx.run_worker = False
    try:
        with acting_as(Caller("ann", "u1", groups={"default": "admin"}, token_id="t1")):
            evaluation_id = _start(ctx)
        assert runs._started_with(ctx, ["other"]) == []
        [found] = runs._started_with(ctx, ["t1"])
        assert (found["run_id"], found["workflow_name"]) == (evaluation_id, "Evaluation")
        assert runs._stop_run(ctx, evaluation_id, "ann")
        assert runs._started_with(ctx, ["t1"]) == []
        assert evaluations.get_evaluation(ctx, evaluation_id).status == "cancelled"
        other = _start(ctx)
        groups._stop_runs(ctx)
        assert evaluations.get_evaluation(ctx, other).status == "cancelled"
    finally:
        ctx.close()


def test_a_login_that_ends_meanwhile_starts_nothing(ctx: AppContext) -> None:
    ctx.run_worker = False
    calls: List[int] = []

    def again() -> Caller:
        calls.append(1)
        if len(calls) > 1:
            raise NotFound("gone")
        return person

    person = Caller("ann", "u1", groups={"default": "admin"}, again=again)
    with acting_as(person), pytest.raises(NotFound, match="gone"):
        _start(ctx)
    [left] = evaluations.list_evaluations(ctx).evaluations
    assert left.status == "cancelled"


def test_one_from_before_there_were_kinds_is_about_lessons(ctx: AppContext) -> None:
    ctx.run_worker = False
    evaluation_id = _start(ctx)
    store = ctx.run_store()
    [old] = store.find("evaluations", {})
    store.delete("evaluations", {})
    store.insert("evaluations", {k: v for k, v in old.items() if k != "kind" and k[0] != "_"})
    [listed] = evaluations.list_evaluations(ctx).evaluations
    assert (listed.evaluation_id, listed.kind) == (evaluation_id, "lessons")
    ctx.run_worker = True
    ctx.worker().wake()
    assert _until(ctx, evaluation_id, *ENDED).title == "Lessons help"


def test_one_that_no_worker_works_on_can_be_cancelled(ctx: AppContext) -> None:
    ctx.run_worker = False
    evaluation_id = _start(ctx)
    store = ctx.run_store()
    job = JobQueue(store).claim("old")
    assert job is not None
    JobQueue(store).finish(job["job_id"], "old")
    store.update_one("evaluations", {"evaluation_id": evaluation_id}, {"status": "running"})
    assert evaluations.cancel_evaluation(ctx, evaluation_id).status == "cancelled"


def test_deleting_one_leaves_nothing_of_it_and_the_others(ctx: AppContext) -> None:
    kept, gone = _start(ctx), ""
    _until(ctx, kept, *ENDED)
    gone = _start(ctx)
    _until(ctx, gone, *ENDED)
    compared = evaluations.get_evaluation(ctx, kept, compare=gone).markdown
    assert compared is not None and "Both have the same settings." in compared
    evaluations.delete_evaluation(ctx, gone)
    assert not [c for c in ctx.run_store().list_collections() if c.startswith(gone)]
    assert evaluations.get_evaluation(ctx, kept).done == RUNS
    with pytest.raises(NotFound):
        evaluations.get_evaluation(ctx, kept, compare=gone)


def test_a_part_of_a_store_sees_only_its_own(tmp_path: Path) -> None:
    with open_store(tmp_path / "s.sqlite") as whole:
        whole.insert("runs", {"run_id": "project"})
        one, other = (evaluations.PartOfStore(whole, prefix) for prefix in ("a/", "b/"))
        one.insert_many("runs", [{"run_id": "1", "n": 1}, {"run_id": "2", "n": 1}])
        assert other.find("runs") == [] and other.list_collections() == []
        assert one.count("runs") == 2 and one.list_collections() == ["runs"]
        assert one.update("runs", {"n": 1}, {"n": 2}) == 2
        assert one.update_one("runs", {"run_id": "1"}, {"n": 3})
        assert one.find_one("runs", {"n": 3})["run_id"] == "1"  # type: ignore[index]
        assert one.delete_one("runs", {"n": 3}) and one.delete("runs", {"n": 2}) == 1
        one.insert("runs", {"run_id": "3"})
        assert one.drop_collection("runs") and one.count("runs") == 0
        one.close()
        assert json.dumps([r["run_id"] for r in whole.find("runs")]) == '["project"]'


@needs_browser
def test_the_studio_page_confirms_starts_and_shows_the_report(ctx: AppContext) -> None:
    app = create_app(store_path=ctx.store, login=False, llm_client=Model(), default_model="m")
    with _serving(app) as url:
        found = in_browser(
            url,
            """
            const shot = (name) => process.env.SHOTS && page.screenshot({ path: `${process.env.SHOTS}/${name}.png`, fullPage: true });
            await open("#/learning");
            const start = page.getByRole("button", { name: "Start evaluation" });
            await start.waitFor();
            const parts = await page.locator("main h2").allTextContents();
            await shot("learning");
            const lines = await page.locator("section:first-of-type table:visible").evaluateAll((tables) =>
              tables.map((table) => [...table.querySelectorAll("th")].map((th) => Math.round(th.getBoundingClientRect().left))));
            const all = await page.locator("form p strong").textContent();
            for (const box of await page.locator("form input[type=checkbox]:not([name=support_ticket])").all()) await box.uncheck();
            await page.locator("input[name=repeat]").fill("1");
            const some = await page.locator("form p strong").textContent();
            answer.dialogs = false;
            await start.click();
            const refused = (await page.evaluate(() => fetch("api/analytics/evaluations").then((r) => r.json()))).evaluations.length;
            answer.dialogs = true;
            await start.click();
            await page.locator("article h3").first().waitFor();
            await shot("evaluation");
            const title = await page.locator("h1").textContent();
            const [file] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download" }).click()]);
            const name = file.suggestedFilename();
            await open("#/learning");
            await page.locator("section table a").first().waitFor();
            await shot("learning-list");
            const row = await page.locator("section:last-of-type tbody tr").first().textContent();
            return { parts, lines, all, some, refused, title, name, row, dialogs };
            """,
        )
    assert found["parts"] == ["Your real workflows", "Evaluation"]
    decisions, criteria = found["lines"]
    assert decisions == criteria and len(decisions) == 3  # the columns line up
    assert (found["all"], found["some"]) == ("Up to 240 runs", f"Up to {RUNS} runs")
    assert found["refused"] == 0 and len(found["dialogs"]) == 2
    assert f"up to {RUNS} runs" in found["dialogs"][0]
    assert found["title"] == "Lessons help" and found["name"].endswith(".md")
    assert "Lessons help" in found["row"] and f"{RUNS} of {RUNS}" in found["row"]
