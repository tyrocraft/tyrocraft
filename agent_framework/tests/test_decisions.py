"""Tests for the decision log: what is logged, acceptance rates, and applied recommendations."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_framework.core import NodeMemory, recommendations
from agent_framework.core.decisions import (
    acceptance_rates,
    decisions,
    held_back,
    record_decision,
    show_again,
    source_of,
)
from agent_framework.core.nosql_engine import NoSQLEngine, open_store
from agent_framework.core.recommendations import (
    accept_recommendation,
    applied_effect,
    dismiss_recommendation,
    refresh_recommendations,
)
from agent_framework.tests.test_analytics import START, Recorder, _task

MISSING = "At 'root': 'answer' is a required property (schema path: required)"
ERROR = "error:a:response:answer:required"


@pytest.fixture
def rec(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    """A recorder whose clock the recommendations use: its next run starts now."""
    recorder = Recorder()
    clock = lambda: (START + timedelta(minutes=recorder.runs)).isoformat()  # noqa: E731
    monkeypatch.setattr(recommendations, "_now", clock)
    return recorder


def _runs(rec: Recorder, count: int, failing: bool = False) -> None:
    for _ in range(count):
        if failing:
            rec.run([_task(status="failed", validation_errors=[MISSING])], status="failed")
        else:
            rec.run([_task()])


def _shown(rec: Recorder) -> list[str]:
    item = refresh_recommendations(rec.status, "flow")
    return [r.id for r in item.recommendations] if item else []


@pytest.mark.parametrize(
    "proposed_by, source",
    [(None, "person"), ("ana", "person"), ("mcpherson", "person"), ("mcp", "mcp")]
    + [("mcp:improvement", "mcp:improvement")],
)
def test_people_are_one_source_and_mcp_clients_several(proposed_by: str, source: str) -> None:
    assert source_of(proposed_by) == source


def test_decisions_on_lessons_outlive_the_lesson() -> None:
    memory = NodeMemory()
    lesson_id = memory.propose("flow", "a", "Be brief", "r1", proposed_by="mcp")["lesson_id"]
    memory.review(lesson_id, True, "ana", "Answer briefly.")
    for action, text, accept in (("reword", "Be short", False), ("delete", None, True)):
        lesson = memory.suggest(lesson_id, action, "Useless", "mcp", text)
        memory.review_suggestion(lesson_id, lesson["suggestion"]["suggestion_id"], accept, "ben")
    assert memory.lessons() == []
    found = decisions(memory.store, "flow")
    assert [(d.about, d.kind, d.accepted, d.by) for d in found] == [
        ("suggestion", "delete", True, "ben"),
        ("suggestion", "reword", False, "ben"),
        ("lesson", "lesson", True, "ana"),
    ]
    assert (found[1].lesson, found[1].text) == ("Answer briefly.", "Be short")
    assert (found[1].reason, found[1].item_id) == ("Useless", lesson_id)
    assert decisions(memory.store, "other") == []


def test_a_refused_review_logs_nothing() -> None:
    memory = NodeMemory()
    lesson_id = memory.propose("flow", "a", "Be brief", "r1")["lesson_id"]
    memory.review(lesson_id, False, "ana")
    with pytest.raises(ValueError):
        memory.review(lesson_id, True, "ana")
    assert len(decisions(memory.store)) == 1


def test_acceptance_rates_by_kind_and_source() -> None:
    memory = NodeMemory()
    for text, by, approve in (("A", "ana", True), ("B", "ben", False), ("C", "mcp", True)):
        lesson = memory.propose("flow", "a", text, "r1", proposed_by=by)
        memory.review(lesson["lesson_id"], approve, "kim")
    rates = acceptance_rates(decisions(memory.store))
    assert [(r["source"], r["accepted"], r["decisions"], r["rate"]) for r in rates] == [
        ("mcp", 1, 1, 1.0),
        ("person", 1, 2, 0.5),
    ]
    assert acceptance_rates([]) == []


def test_an_applied_recommendation_comes_back_only_if_later_runs_speak_for_it(
    rec: Recorder,
) -> None:
    _runs(rec, 20, failing=True)
    assert _shown(rec) == [ERROR]
    accept_recommendation(rec.status, "flow", ERROR, "ana")
    assert _shown(rec) == []
    _runs(rec, 20)  # the share falls to a half: a dismissed one would be shown again
    assert _shown(rec) == []
    _runs(rec, 10, failing=True)
    assert _shown(rec) == [ERROR]
    [decision] = decisions(rec.status.store, "flow")
    assert (decision.kind, decision.node_id, decision.source) == ("error", "a", "rules")
    assert decision.value == 1.0 and "answer" in (decision.text or "")


def test_the_effect_compares_the_runs_before_and_after(rec: Recorder) -> None:
    _runs(rec, 60, failing=True)
    refresh_recommendations(rec.status, "flow")
    accept_recommendation(rec.status, "flow", ERROR, "ana")
    _runs(rec, 5)
    [decision] = decisions(rec.status.store)
    effect = applied_effect(rec.status, decision)
    assert (effect["before"]["executions"], effect["before"]["failure_rate"]) == (50, 1.0)
    assert (effect["after"]["executions"], effect["after"]["failure_rate"]) == (5, 0.0)


def test_the_effect_of_a_speed_recommendation_has_the_run_time(rec: Recorder) -> None:
    def run(seconds: float, *nodes: Any, **options: Any) -> str:
        return rec.run([_task(), *nodes], duration_ms=seconds * 1000, **options)

    run(8)
    run(9)
    accept_recommendation(rec.status, "flow", "speed::dag", "ana", value=0.5)
    [decision] = decisions(rec.status.store)
    effect = applied_effect(rec.status, decision)
    assert (effect["before"]["timed_runs"], effect["before"]["run_ms"]) == (2, 8000)
    assert (effect["after"]["timed_runs"], effect["after"]["run_ms"]) == (0, None)

    # Not the workflow's time: stopped early, waited, started again, resumed, dry
    run(1, status="failed")
    run(900, _task(node_id="ask", escalation_id="e"))
    run(900, _task())
    resumed = run(1)
    rec.status.store.update(
        rec.status.runs_collection, {"run_id": resumed}, {"resumed_from": "run0"}
    )
    run(1, tags=["dry-run"])
    run(3)
    run(4, _task(node_id="in", parent_node_id="a"), _task(node_id="in", parent_node_id="a"))
    after = applied_effect(rec.status, decision)["after"]
    assert (after["timed_runs"], after["run_ms"]) == (2, 3000)
    assert after["executions"] == 10  # the rates are of all runs but the dry one


def test_the_effect_of_other_recommendations_has_no_run_time(rec: Recorder) -> None:
    _runs(rec, 10, failing=True)
    accept_recommendation(rec.status, "flow", ERROR, "ana", value=1.0)
    [decision] = decisions(rec.status.store)
    assert "run_ms" not in applied_effect(rec.status, decision)["before"]


def test_a_dismissal_is_logged_as_declined(rec: Recorder) -> None:
    _runs(rec, 20, failing=True)
    refresh_recommendations(rec.status, "flow")
    dismiss_recommendation(rec.status, "flow", ERROR, "ana")
    [decision] = decisions(rec.status.store)
    assert (decision.about, decision.accepted, decision.by) == ("recommendation", False, "ana")


NOW = datetime(2026, 12, 1, tzinfo=UTC)
WORDING = ("suggestion", "reword", "mcp")


def _decide(store: NoSQLEngine, answers: str, days_ago: float = 1, **changes: Any) -> None:
    """Decisions on suggested rewordings from ``mcp``: ``y`` accepted, ``n`` declined."""
    for n, answer in enumerate(answers):
        at = NOW - timedelta(days=days_ago) + timedelta(seconds=n)
        values = {"about": "suggestion", "kind": "reword", "source": "mcp", **changes}
        record_decision(
            store,
            accepted=answer == "y",
            by="ana",
            workflow_id="flow",
            node_id="a",
            item_id="x",
            at=at.isoformat(),
            **values,
        )


@pytest.mark.parametrize(
    "answers, options, held",
    [
        ("n" * 9, {}, False),  # too few
        ("n" * 10, {}, True),
        ("y" + "n" * 9, {}, False),  # exactly 10%
        ("y" * 20 + "n" * 10, {}, True),  # the latest ones count
        ("n" * 3, {"last": 3}, True),
        ("yn", {"last": 2, "below": 0.6}, True),
        ("n" * 100, {"last": 100, "below": 0.07}, True),
        ("y" * 7 + "n" * 93, {"last": 100, "below": 0.07}, False),
    ],
)
def test_a_source_is_held_back_when_its_latest_proposals_were_declined(
    answers: str, options: Any, held: bool
) -> None:
    store = open_store()
    _decide(store, answers)
    found = held_back(store, now=NOW, **options)
    assert found == ({"flow": {WORDING}} if held else {})


def test_people_are_never_held_back_and_kinds_and_workflows_count_alone() -> None:
    store = open_store()
    _decide(store, "n" * 20, source="person", about="lesson", kind="lesson")
    _decide(store, "n" * 5)
    _decide(store, "n" * 5, kind="delete")
    assert held_back(store, now=NOW) == {}
    _decide(store, "n" * 5)
    assert held_back(store, "flow", now=NOW) == {"flow": {WORDING}}
    assert held_back(store, "other", now=NOW) == {}


def test_a_pause_shows_a_source_again_and_counts_afresh() -> None:
    store = open_store()
    _decide(store, "n" * 10, days_ago=40)
    assert held_back(store, now=NOW - timedelta(days=20)) == {"flow": {WORDING}}
    assert held_back(store, now=NOW) == {}
    _decide(store, "n" * 9)
    assert held_back(store, now=NOW) == {}
    _decide(store, "n", days_ago=0.5)
    assert held_back(store, now=NOW) == {"flow": {WORDING}}


def test_showing_a_source_again_counts_afresh() -> None:
    store = open_store()
    _decide(store, "n" * 10)
    show_again(store, "flow", WORDING, "ana")
    show_again(store, "flow", WORDING, "ben")
    assert held_back(store, now=NOW) == {}
