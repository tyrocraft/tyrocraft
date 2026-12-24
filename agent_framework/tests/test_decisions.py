"""Tests for the decision log: what is logged, acceptance rates, and applied recommendations."""

from datetime import timedelta

import pytest

from agent_framework.core import NodeMemory, recommendations
from agent_framework.core.decisions import acceptance_rates, decisions, source_of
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


def test_a_dismissal_is_logged_as_declined(rec: Recorder) -> None:
    _runs(rec, 20, failing=True)
    refresh_recommendations(rec.status, "flow")
    dismiss_recommendation(rec.status, "flow", ERROR, "ana")
    [decision] = decisions(rec.status.store)
    assert (decision.about, decision.accepted, decision.by) == ("recommendation", False, "ana")
