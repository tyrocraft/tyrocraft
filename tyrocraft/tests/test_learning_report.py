"""The report on whether learning works in a project (#134)."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from tyrocraft.application import AppContext
from tyrocraft.application.learning import learning_report
from tyrocraft.application.roles import Caller, acting_as
from tyrocraft.core.decisions import record_decision
from tyrocraft.core.nosql_engine import open_store
from tyrocraft.tests.test_analytics import START, Recorder, _task

WEEK = 7 * 24 * 60  # the recorder's runs are a minute apart
SECRETS = ("secret-flow", "secret-step", "Secret lesson", "secret-person", "secret-client")


@pytest.fixture
def rec(tmp_path: Path) -> Iterator[Recorder]:
    with open_store(str(tmp_path / "status.sqlite")) as store:
        yield Recorder(store)


def _report(rec: Recorder, tmp_path: Path, names: bool = False) -> Dict[str, Any]:
    ctx = AppContext.from_settings(store_path=tmp_path / "status.sqlite")
    try:
        return learning_report(ctx, names).model_dump()
    finally:
        ctx.close()


def _runs(rec: Recorder, count: int, group: str, attempts: int = 1, **run: Any) -> None:
    memory = {"used": 1, "learned": 0, "group": group}
    for _ in range(count):
        task = _task(node_id=run.get("node", "secret-step"), memory=memory, llm_attempts=attempts)
        rec.run([task], workflow_id=run.get("workflow", "secret-flow"), tags=run.get("tags"))


def _decide(rec: Recorder, count: int, accepted: bool, source: str, **more: Any) -> None:
    values = {"about": "lesson", "kind": "lesson", "node_id": "secret-step", **more}
    for _ in range(count):
        record_decision(
            rec.status.store,
            values["about"],
            values["kind"],
            source,
            accepted,
            "secret-person",
            values.get("workflow_id", "secret-flow"),
            values["node_id"],
            "item",
            lesson="Secret lesson",
            **({"at": values["at"]} if "at" in values else {}),
        )


def test_an_empty_project(rec: Recorder, tmp_path: Path) -> None:
    report = _report(rec, tmp_path)
    assert "No step has run with agent memory yet" in report["markdown"]
    assert report["usage"]["weeks"] == 0 and report["lessons"]["answer"] is None
    assert [c["met"] for c in report["criteria"]] == [False, False, None, None]


def test_a_project_that_meets_what_it_can(rec: Recorder, tmp_path: Path) -> None:
    for week in range(8):
        rec.runs = week * WEEK
        _runs(rec, 10, "lessons")
        _runs(rec, 10, "control", attempts=2)
    _decide(rec, 12, True, "mcp:improvement")
    _decide(rec, 8, False, "mcp:improvement")
    report = _report(rec, tmp_path)
    assert report["usage"]["weeks"] == 8 and report["usage"]["runs"] == 160
    assert report["lessons"]["title"] == "Lessons help"
    assert [c["met"] for c in report["criteria"]] == [True, True, None, None]
    assert "20 decisions, 60% accepted" in report["markdown"]


def test_weeks_of_use_are_weeks_with_real_runs_with_memory(rec: Recorder, tmp_path: Path) -> None:
    _runs(rec, 1, "lessons")
    rec.runs = 3 * WEEK
    _runs(rec, 1, "lessons", tags=["dry-run"])
    rec.runs = 4 * WEEK
    rec.run([_task()])  # without memory
    rec.runs = 5 * WEEK
    _runs(rec, 1, "lessons", workflow="improve_target")  # the framework's own
    rec.runs = 6 * WEEK
    _runs(rec, 1, "lessons")
    usage = _report(rec, tmp_path)["usage"]
    assert (usage["weeks"], usage["executions"], usage["workflows"]) == (2, 2, 1)


def test_it_has_no_names_or_content_unless_asked(rec: Recorder, tmp_path: Path) -> None:
    for node in ("secret-step", "secret-other"):  # steps with an answer of their own
        _runs(rec, 30, "lessons", node=node)
        _runs(rec, 30, "control", attempts=2, node=node)
    _decide(rec, 1, True, "mcp:secret-client")
    _decide(rec, 1, True, "rules", about="recommendation", kind="prompt")
    text = json.dumps(_report(rec, tmp_path))
    assert not [s for s in (*SECRETS, "secret") if s in text]
    named = _report(rec, tmp_path, names=True)
    assert [w["workflow_id"] for w in named["workflows"]] == ["secret-flow"]
    assert named["workflows"][0]["decisions"] == 2 and "| secret-flow | 1 |" in named["markdown"]


def test_steps_with_the_same_id_in_two_workflows_arent_mixed(rec: Recorder, tmp_path: Path) -> None:
    # Lessons do nothing in either; mixed, the easy one's lessons would look like help
    for workflow, attempts, groups in (("easy", 1, (90, 10)), ("hard", 2, (10, 90))):
        for group, count in zip(("lessons", "control"), groups, strict=True):
            _runs(rec, count, group, attempts, workflow=workflow)
    lessons = _report(rec, tmp_path)["lessons"]
    assert lessons["difference"] == 0 and lessons["comparisons"] == 2


def test_decisions_by_who_suggested(rec: Recorder, tmp_path: Path) -> None:
    _decide(rec, 3, True, "rules")
    _decide(rec, 1, False, "mcp:mine")
    _decide(rec, 2, True, "mcp")
    _decide(rec, 1, True, "mcp:improvement", workflow_id="improve_target")  # the framework's own
    found = {d["source"]: (d["decisions"], d["rate"]) for d in _report(rec, tmp_path)["decisions"]}
    assert found == {
        "rules": (3, 1),
        "mcp:improvement": (0, None),
        "mcp": (3, pytest.approx(2 / 3)),
        "person": (0, None),
    }


@pytest.mark.parametrize(
    ("before", "after", "found"),
    [((2, 40), (1, 40), "better"), ((1, 40), (2, 40), "worse"), ((2, 40), (1, 9), "too_early")],
)
def test_applied_improvements(
    rec: Recorder, tmp_path: Path, before: Any, after: Any, found: str
) -> None:
    _runs(rec, before[1], "lessons", before[0])
    at = (START + timedelta(minutes=rec.runs + 30)).isoformat()
    rec.runs += 60
    _runs(rec, after[1], "lessons", after[0])
    about = {"about": "recommendation", "node_id": "secret-step", "at": at}
    _decide(rec, 1, True, "rules", kind="prompt", **about)
    _decide(rec, 1, True, "rules", kind="speed", **about)
    _decide(rec, 1, False, "rules", kind="prompt", **about)
    counts = _report(rec, tmp_path)["improvements"]
    assert counts.pop("applied") == 2 and counts.pop("other") == 1
    assert {k for k, v in counts.items() if v} == {found}


def test_executions_without_an_answer_dont_make_a_rate_surer(rec: Recorder, tmp_path: Path) -> None:
    def runs(attempts: int) -> None:
        _runs(rec, 4, "lessons", attempts)
        for _ in range(96):
            rec.run(
                [{"node_id": "secret-step", "status": "skipped", "llm_attempts": None}],
                workflow_id="secret-flow",
            )

    runs(2)
    at = (START + timedelta(minutes=rec.runs + 30)).isoformat()
    rec.runs += 60
    runs(1)
    _decide(rec, 1, True, "rules", about="recommendation", kind="prompt", at=at)
    assert _report(rec, tmp_path)["improvements"]["too_early"] == 1


def test_broken_records_dont_hide_the_others(
    rec: Recorder, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _runs(rec, 3, "lessons")
    store, status = rec.status.store, rec.status
    store.insert(status.runs_collection, {"run_id": "broken", "status": "succeeded"})
    run = {"workflow_id": "secret-flow", "status": "succeeded"}
    store.insert(status.runs_collection, {**run, "run_id": "no-start"})
    store.insert(status.runs_collection, {**run, "started_at": START.isoformat()})
    store.update_one(status.nodes_collection, {"run_id": "run0"}, {"started_at": "yesterday"})
    store.update_one(status.nodes_collection, {"run_id": "run1"}, {"node_id": None})
    store.insert("workflow_decisions", {"decision_id": "broken", "lesson": ["Secret lesson"]})
    _decide(rec, 1, True, "rules", about="recommendation", kind="prompt")
    report = _report(rec, tmp_path)
    assert (report["usage"]["executions"], report["usage"]["weeks"]) == (2, 1)
    assert report["decisions"][0]["decisions"] == report["improvements"]["applied"] == 1
    assert "Decision broken is left out" in caplog.text and "Secret" not in caplog.text


def test_it_is_the_whole_projects_whoever_asks(rec: Recorder, tmp_path: Path) -> None:
    _runs(rec, 1, "lessons")
    _decide(rec, 1, True, "rules")
    ctx = AppContext.from_settings(store_path=tmp_path / "status.sqlite")
    ctx.settings.runs_of_others = "hidden"
    try:
        with acting_as(Caller("someone", "u1", groups={"default": "viewer"})):
            report = learning_report(ctx)
    finally:
        ctx.close()
    assert report.usage.executions == report.decisions[0].decisions == 1
