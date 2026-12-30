"""Tests for recommendations: the rules, their thresholds, and the per-workflow Inbox item."""

import json
import random
from typing import Any, Dict, List

import pytest

from tyrocraft.core import PREBUILT_WORKFLOWS_DIR, WorkflowStatusLogger
from tyrocraft.core.decisions import decisions
from tyrocraft.core.escalations import EscalationStore
from tyrocraft.core.recommendations import (
    RecommendationConflict,
    _corrections,
    acknowledge_recommendations,
    applied_effect,
    dismiss_recommendation,
    mark_applied,
    propose_recommendation,
    recommendation_items,
    recommendations,
    refresh_recommendations,
)
from tyrocraft.core.workflow_engine import WorkflowEngine
from tyrocraft.dry_run import DryRunClient
from tyrocraft.tests.records import plain
from tyrocraft.tests.test_analytics import Recorder, _task


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


def _runs(rec: Recorder, count: int, version: str = "1.0.0", **node: Any) -> None:
    failed = node.get("status") == "failed"
    for _ in range(count):
        rec.run([_task(**node)], status="failed" if failed else "succeeded", version=version)


def _kinds(rec: Recorder, **options: Any) -> List[str]:
    return [r["id"] for r in recommendations(rec.status, "flow", **options)]


MISSING = "At 'root': 'answer' is a required property (schema path: required)"
BAD = {"llm_attempts": 2}  # succeeded, but not first time


class TestRules:
    def test_recurring_validation_error(self, rec: Recorder) -> None:
        _runs(rec, 10, status="failed", validation_errors=[MISSING])
        _runs(rec, 30)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "error:a:response:answer:required"
        assert (found["kind"], found["node_id"]) == ("error", "a")
        assert found["value"] == pytest.approx(0.25)
        assert found["evidence"]["example"] == MISSING
        assert found["action"] is None

    def test_rare_or_few_errors_are_not_recommended(self, rec: Recorder) -> None:
        _runs(rec, 9, status="failed", validation_errors=[MISSING])  # under 10 executions
        assert _kinds(rec) == []
        _runs(rec, 1, status="failed", validation_errors=[MISSING])
        _runs(rec, 60)  # 10 of 70: under 20%
        assert _kinds(rec) == []

    def test_switch_to_a_better_model(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 10, **BAD)  # m1, now in use
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "model:a:m1->m2"
        assert found["evidence"]["metric"] == "first_pass_rate"
        assert (found["evidence"]["current"], found["evidence"]["better"]) == (0.0, 1.0)
        assert found["action"]["changes"] == [
            {
                "node_id": "a",
                "path": "agent_component.model_requirements.selected_model",
                "value": "m2",
            }
        ]

    def test_no_switch_when_the_better_model_is_in_use(self, rec: Recorder) -> None:
        _runs(rec, 10, **BAD)
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        assert _kinds(rec) == []

    def test_capping_hurts(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, max_tokens_configured=500, **BAD)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "capping:a"
        assert found["action"]["changes"] == [
            {"path": "inherited_constraints.token_budget", "scale": 1.5}
        ]

    def test_lessons_hurt(self, rec: Recorder) -> None:
        _runs(rec, 25, memory={"used": 0, "learned": 0, "group": "control"})
        _runs(rec, 25, memory={"used": 4, "learned": 0, "group": "lessons"}, **BAD)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "lessons:a"
        assert found["action"]["changes"] == [
            {"node_id": "a", "path": "agent_component.memory", "value": False}
        ]

    def test_lessons_rule_follows_the_certainty(self, rec: Recorder) -> None:
        self._lessons(rec, 0.5, control=(200, 50), lessons=(180, 70))
        [found] = recommendations(rec.status, "flow")  # 72% against 80%: z = 2.1
        assert found["id"] == "lessons:a"
        assert found["value"] == pytest.approx(0.08)  # half of delta is enough
        needs = found["evidence"]["needs"]
        assert "95% certain" in needs and "of 5 percentage points" in needs
        assert _kinds(rec, certainty=0.99) == []
        assert _kinds(rec, delta=0.2) == []
        assert _kinds(rec, min_executions=251) == []
        assert _kinds(rec, certainty=0) == ["lessons:a"]

    def _lessons(self, rec: Recorder, share: Any, control: Any, lessons: Any, **node: Any) -> None:
        """Runs of both groups: how many were valid at the first attempt, and not."""
        for group, (valid, invalid) in (("control", control), ("lessons", lessons)):
            memory = {"used": 0, "learned": 0, "group": group, "fingerprint": "f1"}
            memory.update({} if share is None else {"share": share}, **node.get("memory", {}))
            _runs(rec, valid, **{**node, "memory": memory})
            _runs(rec, invalid, **{**node, "memory": memory}, **BAD)

    def test_lessons_rule_is_careful_with_few_executions(self, rec: Recorder) -> None:
        self._lessons(rec, 0.5, control=(10, 0), lessons=(5, 5))  # z = 2.58, but an early look
        assert _kinds(rec) == []

    def test_lessons_rule_compares_within_periods_of_the_same_share(self, rec: Recorder) -> None:
        # The node got worse for other reasons when the share was lowered: 90%, then 50%
        self._lessons(rec, 0.5, control=(180, 20), lessons=(180, 20))
        self._lessons(rec, 0.1, control=(20, 20), lessons=(180, 180))
        assert _kinds(rec) == []  # together 83% against 64%
        self._lessons(rec, None, control=(0, 0), lessons=(0, 50))  # nothing to compare with
        assert _kinds(rec) == []

    def test_lessons_rule_looks_beyond_the_range_at_the_newest_settings(
        self, rec: Recorder
    ) -> None:
        harm: Dict[str, Any] = {"control": (100, 0), "lessons": (50, 50)}
        self._lessons(rec, 0.5, **harm)
        assert _kinds(rec, last=20) == ["lessons:a"]
        started = rec.status.store.find(rec.status.runs_collection, {})[-20]["started_at"]
        assert _kinds(rec, since=started) == []
        fine: Dict[str, Any] = {"control": (5, 0), "lessons": (5, 0)}
        self._lessons(rec, 0.5, **fine, memory={"fingerprint": "f2"})  # another output schema
        assert _kinds(rec) == []
        self._lessons(rec, 0.5, **fine)
        assert _kinds(rec) == ["lessons:a"]
        self._lessons(rec, 0.5, **fine, system_prompt_hash="p2" * 32)
        assert _kinds(rec) == []

    def test_lessons_rule_counts_no_dry_runs(self, rec: Recorder) -> None:
        self._lessons(rec, 0.5, control=(100, 0), lessons=(50, 50))
        rec.status.store.update(rec.status.runs_collection, {}, {"dry_run": True})
        self._lessons(rec, 0.5, control=(5, 0), lessons=(5, 0))
        assert _kinds(rec) == []

    def test_lessons_that_make_the_node_fail(self, rec: Recorder) -> None:
        memory = {"used": 0, "learned": 0, "share": 0.5}
        for group, failed in (("control", 0), ("lessons", 40)):
            own = {"memory": {**memory, "group": group}, **BAD}
            _runs(rec, 100 - failed, **own)
            _runs(rec, failed, **own, status="failed")
        [found] = [r for r in recommendations(rec.status, "flow") if r["kind"] == "lessons"]
        assert found["evidence"]["metric"] == "failure_rate"
        assert "failure rate was 40% against 0%" in found["detail"]

    def test_lessons_rule_ignores_chance_and_executions_before_the_first_lesson(
        self, rec: Recorder
    ) -> None:
        _runs(rec, 20, memory={"used": 0, "learned": 0})  # no lessons yet, all fine
        _runs(rec, 10, memory={"used": 0, "learned": 0, "group": "control"})
        _runs(rec, 8, memory={"used": 1, "learned": 0, "group": "lessons"})
        _runs(rec, 2, memory={"used": 1, "learned": 0, "group": "lessons"}, **BAD)
        assert _kinds(rec) == []  # 80% against 100%, of 10 each

    def test_error_that_lessons_do_not_prevent(self, rec: Recorder) -> None:
        error = "At 'root': 'answer' is a required property (schema path: required)"
        memory = {"used": 1, "learned": 1, "group": "lessons"}
        _runs(rec, 10, memory=memory, correction_errors=[error])
        [found] = recommendations(rec.status, "flow")
        assert found["evidence"]["with_lessons"] == 10
        assert "10 of them had lessons in the prompt" in found["detail"]

    def test_system_prompt_change_made_it_worse(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, system_prompt_hash="p2" * 32, **BAD)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "change:a:system_prompt:" + "p2" * 32
        assert found["evidence"]["before"]["first_pass_rate"] == 1.0

    def test_an_improving_change_is_not_recommended(self, rec: Recorder) -> None:
        _runs(rec, 10, **BAD)
        _runs(rec, 10, system_prompt_hash="p2" * 32)
        assert _kinds(rec) == []

    def test_version_and_tool_changes(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, version="2.0.0", **BAD)
        assert _kinds(rec) == ["change:a:version:2.0.0"]

        tools = Recorder()
        _runs(tools, 10, tools=[{"server": "s", "tool": "t", "hash": "h1" * 32}])
        _runs(tools, 10, tools=[{"server": "s", "tool": "t", "hash": "h2" * 32}], **BAD)
        assert [r["kind"] for r in recommendations(tools.status, "flow")] == ["change"]

    def test_thresholds(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 19)
        _runs(rec, 1, **BAD)  # m1 95% vs m2 100%: under 10 pp
        assert _kinds(rec) == []
        assert _kinds(rec, delta=0.05) == []  # may be chance
        assert _kinds(rec, delta=0.05, certainty=0.01) == ["model:a:m1->m2"]
        assert _kinds(rec, delta=0.05, certainty=0.01, min_executions=11) == []

    #: Records of the worse side and the ID of what is recommended then
    COMPARED = [
        ({"llm_parameters": {"model": "m2", "temperature": 0.2}}, "model:a:m2->m1"),
        ({"max_tokens_configured": 500}, "capping:a"),
        ({"system_prompt_hash": "p2" * 32}, "change:a:system_prompt:" + "p2" * 32),
        ({"version": "2.0.0"}, "change:a:version:2.0.0"),
        ({"tools": [{"server": "s", "tool": "t", "hash": "h2" * 32}]}, "change"),
    ]

    @pytest.mark.parametrize(
        "other, expected", COMPARED, ids=["model", "cap", "prompt", "version", "tools"]
    )
    def test_difference_that_may_be_chance(
        self, rec: Recorder, other: Dict[str, Any], expected: str
    ) -> None:
        _runs(rec, 10)
        _runs(rec, 8, **other)
        _runs(rec, 2, **other, **BAD)
        assert _kinds(rec) == []  # 80% against 100%, of 10 each
        [loose] = recommendations(rec.status, "flow", certainty=0.5)
        assert loose["id"].startswith(expected)
        assert loose["evidence"]["needs"].endswith("by more than chance (50% certain)")
        _runs(rec, 5, **other, **BAD)
        [found] = _kinds(rec)  # 53%: hardly chance
        assert found.startswith(expected)

    def test_executions_without_an_answer_prove_nothing(self, rec: Recorder) -> None:
        for version, bad in (("1.0.0", 0), ("2.0.0", 2)):
            _runs(rec, 60, version, status="skipped", llm_attempts=None)
            _runs(rec, 10 - bad, version)
            _runs(rec, bad, version, **BAD)
        assert _kinds(rec) == []  # 80% against 100%, of 10 answers each
        [found] = recommendations(rec.status, "flow", certainty=0)
        assert found["id"] == "change:a:version:2.0.0"
        after = found["evidence"]["after"]
        assert (after["executions"], after["answered"], after["first_pass_rate"]) == (70, 10, 0.8)
        assert _kinds(rec, certainty=0, min_executions=11) == []

    @pytest.mark.parametrize("certainty", [95, 1, -0.5, float("nan"), "0.95", True, None])
    def test_certainty_is_a_fraction(self, rec: Recorder, certainty: Any) -> None:
        with pytest.raises(ValueError, match="fraction from 0 to below 1"):
            recommendations(rec.status, "flow", certainty=certainty)
        with pytest.raises(ValueError, match="fraction from 0 to below 1"):
            WorkflowEngine(DryRunClient(), recommendations={"certainty": certainty})
        WorkflowEngine(DryRunClient(), recommendations={"certainty": 0.99})

    def test_without_certainty_the_needs_do_not_name_it(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, version="2.0.0", **BAD)
        [found] = recommendations(rec.status, "flow", certainty=0)
        assert "chance" not in found["evidence"]["needs"]

    def test_same_rate_is_rarely_recommended(self) -> None:
        """Two versions that are equally good: a difference between them is chance."""
        chance = random.Random(39)
        alarms = {0.01: 0, 0.95: 0}
        for _ in range(100):
            rec = Recorder()
            for version in ("1.0.0", "2.0.0"):
                for _ in range(10):
                    _runs(rec, 1, version, **({} if chance.random() < 0.8 else BAD))
            for certainty in alarms:
                alarms[certainty] += bool(_kinds(rec, certainty=certainty))
        assert alarms[0.95] <= 5
        assert alarms[0.01] >= 20  # as before there was a test for chance


class TestPeople:
    """What people did with the answers counts beside whether they were valid (#40)."""

    ACTIONS = [
        {"id": "approve", "label": "Approve", "outcome": "continue"},
        {"id": "stop", "label": "Stop", "outcome": "fail"},
        {"id": "reject", "label": "Reject", "outcome": "continue"},  # as the builder makes it
    ]

    M2 = {"model": "m2", "temperature": 0.2}

    def _definition(self, **human: Any) -> Dict[str, Any]:
        mapping = human.pop("input_mapping", {"text": {"from": "a.text"}})
        person = _node("ask", "a", node_type="human", input_mapping=mapping)
        person["human_config"] = {"title": "Send it?", "actions": self.ACTIONS, **human}
        return {"workflow_id": "flow", "nodes": [_node("a"), person]}

    def _models(self, rec: Recorder, **options: Any) -> List[str]:
        return [i for i in _kinds(rec, **options) if i.startswith("model:")]

    def _answered(
        self,
        rec: Recorder,
        count: int,
        action: str = "approve",
        response: Any = None,
        shown: Any = None,
        **task: Any,
    ) -> None:
        """Runs whose draft a person decided on."""
        desk = EscalationStore(rec.status.store)
        for _ in range(count):
            run_id = rec.run([_task(**task)])
            asked = desk.create(
                "human_task",
                "Send it?",
                self.ACTIONS
                if response is None
                else [{**a, "response_schema": {}} for a in self.ACTIONS],
                workflow_id="flow",
                node_id="ask",
                run_id=run_id,
                context=shown or {"text": "Dear Ada", "note": "[redacted]", "amount": 5},
            )
            desk.resolve(asked.escalation_id, action, response, "ada")

    def _m2_is_valid_more_often(self, rec: Recorder, **corrected: Any) -> None:
        """People change the drafts of m2 in half of the cases, and never those of m1."""
        m2 = {"llm_parameters": {"model": "m2", "temperature": 0.2}}
        self._answered(rec, 10, **m2)
        self._answered(rec, 10, **m2, **corrected)
        self._answered(rec, 20, **BAD)  # m1, now in use

    @pytest.mark.parametrize(
        "corrected",
        [{"action": "reject"}, {"action": "stop"}, {"response": {"text": "Hello Ada"}}],
        ids=["rejected", "stopped", "edited"],
    )
    def test_no_switch_to_a_model_whose_answers_people_correct(
        self, rec: Recorder, corrected: Dict[str, Any]
    ) -> None:
        self._m2_is_valid_more_often(rec, **corrected)
        assert self._models(rec, definition=self._definition()) == []
        assert self._models(rec) == ["model:a:m1->m2"]  # nobody is known to be asked

    @pytest.mark.parametrize(
        "human",
        [
            {"suggest_changes": False},
            {"input_mapping": {"text": {"from": "a.text"}, "more": {"from": "b.text"}}},
            {"input_mapping": {"summary": {"from": "a.text"}}},
        ],
        ids=["not to be learned from", "several nodes shown", "something else shown then"],
    )
    def test_decisions_that_do_not_count(self, rec: Recorder, human: Dict[str, Any]) -> None:
        self._m2_is_valid_more_often(rec, action="reject")
        definition = self._definition(**human)
        assert self._models(rec, definition=definition) == ["model:a:m1->m2"]
        # Nor for the other node shown, whichever is looked at first
        ran = rec.status.store.find(rec.status.nodes_collection, {})
        assert _corrections(rec.status, definition, {"a": ran, "b": ran}, None, "") == {}

    @pytest.mark.parametrize("entry", [{"default": "-"}, {"transform": "strip"}])
    def test_an_edit_counts_however_the_field_was_passed_on(
        self, rec: Recorder, entry: Dict[str, Any]
    ) -> None:
        self._m2_is_valid_more_often(rec, response={"text": "Hello Ada"})
        definition = self._definition(input_mapping={"text": {"from": "a.text", **entry}})
        assert self._models(rec, definition=definition) == []

    @pytest.mark.parametrize("entry", [{"from": "workflow_input.amount"}, {"value": 5}])
    @pytest.mark.parametrize(
        "corrected",
        [
            {"response": {"text": "Dear Ada", "amount": 6}},
            {"action": "reject", "shown": {"amount": 5, "summary": "of another node"}},
        ],
        ids=["edited", "another node shown then"],
    )
    def test_what_the_model_did_not_write_does_not_count(
        self, rec: Recorder, entry: Dict[str, Any], corrected: Dict[str, Any]
    ) -> None:
        self._m2_is_valid_more_often(rec, **corrected)
        mapping = {"amount": entry, "text": {"from": "a.text"}}
        definition = self._definition(input_mapping=mapping)
        assert self._models(rec, definition=definition) == ["model:a:m1->m2"]
        self._answered(rec, 20, response={"text": "Hello Ada", "amount": 5}, llm_parameters=self.M2)
        self._answered(rec, 1, **BAD)  # m1 is still in use
        assert self._models(rec, definition=definition) == []

    @pytest.mark.parametrize("order", [("reject", "approve"), ("approve", "reject")])
    def test_one_rejection_among_several_decisions_counts(self, rec: Recorder, order: Any) -> None:
        """Two human nodes showed the same answer."""
        self._m2_is_valid_more_often(rec)
        definition = self._definition()
        [_, ask] = definition["nodes"]
        definition["nodes"].append({**ask, "node_id": "again"})
        desk = EscalationStore(rec.status.store)
        store, collection = rec.status.store, desk.escalations_collection
        for record in store.find(collection, {}):
            number = int(record["run_id"].removeprefix("run"))
            if number >= 20:  # m1
                continue
            for node_id, action in zip(("ask", "again"), order, strict=True):
                asked = desk.create(
                    "human_task",
                    "Send it?",
                    self.ACTIONS,
                    workflow_id="flow",
                    node_id=node_id,
                    run_id=record["run_id"],
                    context={"text": "Dear Ada"},
                )
                desk.resolve(asked.escalation_id, action, None, "ada")
        assert self._models(rec, definition=definition) == []

    def test_decisions_before_since_do_not_count(self, rec: Recorder) -> None:
        self._m2_is_valid_more_often(rec, action="reject")
        definition = self._definition()
        by_node = {"a": rec.status.store.find(rec.status.nodes_collection, {})}
        for since, count in (("", 40), ("2999-01-01T00:00:00+00:00", 0)):
            assert len(_corrections(rec.status, definition, by_node, None, since)) == count

    def test_the_workflow_id_given_counts_not_the_definitions(self, rec: Recorder) -> None:
        self._m2_is_valid_more_often(rec, action="reject")
        definition = {**self._definition(), "workflow_id": "renamed in the file"}
        assert self._models(rec, definition=definition) == []

    def test_more_certainty_does_not_weaken_the_objection(self, rec: Recorder) -> None:
        m2 = {"llm_parameters": {"model": "m2", "temperature": 0.2}}
        self._answered(rec, 6, **m2)
        self._answered(rec, 4, "reject", **m2)
        self._answered(rec, 10, **BAD)
        for certainty in (0.95, 0.99):
            assert self._models(rec, definition=self._definition(), certainty=certainty) == []

    def test_decisions_on_another_prompt_do_not_count(self, rec: Recorder) -> None:
        old = {"system_prompt_hash": "p0" * 32}
        m2 = {"llm_parameters": {"model": "m2", "temperature": 0.2}}
        self._answered(rec, 20, "reject", **old, **m2)
        self._m2_is_valid_more_often(rec)
        [found] = [
            r
            for r in recommendations(rec.status, "flow", definition=self._definition())
            if r["kind"] == "model"
        ]
        assert found["evidence"]["people"]["m2"] == {"executions": 20, "corrected_rate": 0}

    def test_an_invalid_human_node_does_not_hide_the_rest(self, rec: Recorder) -> None:
        self._m2_is_valid_more_often(rec, action="reject")
        definition = self._definition()
        broken = {**definition["nodes"][1], "node_id": "broken", "input_mapping": ["a.text"]}
        definition["nodes"].insert(0, broken)
        assert self._models(rec, definition=definition) == []

    def test_an_answer_that_changes_nothing_is_no_edit(self, rec: Recorder) -> None:
        self._m2_is_valid_more_often(rec, response={"text": "Dear Ada", "note": "mine"})
        mapping = {"text": {"from": "a.text"}, "note": {"from": "a.note"}}
        [found] = recommendations(
            rec.status, "flow", definition=self._definition(input_mapping=mapping)
        )
        assert found["evidence"]["people"]["m2"] == {"executions": 20, "corrected_rate": 0}

    def test_a_node_that_ran_twice_in_a_run_does_not_count(self, rec: Recorder) -> None:
        self._m2_is_valid_more_often(rec, action="reject")
        for number in range(40):
            again = {**_task(), "node_run_id": f"again{number}", "run_id": f"run{number}"}
            again |= {"workflow_id": "flow", "node_id": "a", "status": "succeeded", "attempts": 1}
            again |= {"node_type": "task", "llm_attempts": 2, "started_at": "2026-01-01T09:00:00"}
            again["llm_parameters"] = {"model": "m3"}
            rec.status.store.insert(rec.status.nodes_collection, again)
        assert "model:a:m1->m2" in self._models(rec, definition=self._definition())

    def test_too_few_decisions_do_not_prevent_it_but_are_named(self, rec: Recorder) -> None:
        m2 = {"llm_parameters": {"model": "m2", "temperature": 0.2}}
        _runs(rec, 10, **m2)
        self._answered(rec, 5, "reject", **m2)
        self._answered(rec, 15, **BAD)
        [found] = recommendations(rec.status, "flow", definition=self._definition())
        assert found["evidence"]["people"] == {
            "m1": {"executions": 15, "corrected_rate": 0},
            "m2": {"executions": 5, "corrected_rate": 1},
        }
        assert "people rejected or edited 0% of 15 by m1 and 100% of 5 by m2" in found["detail"]

    def test_the_text_says_what_was_compared(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 10, **BAD)
        [found] = recommendations(rec.status, "flow", definition=self._definition())
        assert found["detail"].endswith(
            "This says how often the answers were valid, not how good they were. "
            "Read some answers of both before you switch."
        )
        assert "people" not in found["evidence"]

    def test_the_next_best_model_is_recommended_instead(self, rec: Recorder) -> None:
        self._answered(rec, 5, **BAD, llm_parameters={"model": "m3", "temperature": 0.2})
        self._answered(rec, 15, llm_parameters={"model": "m3", "temperature": 0.2})
        self._m2_is_valid_more_often(rec, action="reject")
        assert self._models(rec, definition=self._definition()) == ["model:a:m1->m3"]


def _node(node_id: str, *dependencies: str, **config: Any) -> Dict[str, Any]:
    return {"node_id": node_id, "node_type": "task", "dependencies": [*dependencies], **config}


def _reads(source: str) -> Dict[str, Any]:
    return {"input_mapping": {"text": {"from": source}}}


def _took(node_id: str, seconds: float, parent: Any = None, iteration: Any = None) -> Any:
    """A node execution of so many seconds."""
    record = {"node_id": node_id, "duration_ms": seconds * 1000}
    return {**record, "parent_node_id": parent, "loop_iteration": iteration}


class TestSpeed:
    """What would shorten a run, by the recorded durations and the workflow's definition."""

    def _speed(
        self,
        strategy: str,
        nodes: List[Dict[str, Any]],
        seconds: Dict[str, float],
        iterations: int = 0,
        runs: int = 10,
        **options: Any,
    ) -> List[Dict[str, Any]]:
        """The recommendations after ``runs`` runs in which each node took ``seconds``
        (and each loop had ``iterations``)."""
        rec = Recorder()
        inside = [
            _task(node_id=child, parent_node_id=node["node_id"], loop_iteration=i)
            for node in nodes
            if node["node_type"] == "loop"
            for child in node["loop_config"]["loop_body"]
            for i in range(iterations)
        ]
        for _ in range(runs):
            rec.run([_task(node_id=n, duration_ms=s * 1000) for n, s in seconds.items()] + inside)
        definition = {"workflow_id": "flow", "execution_strategy": strategy, "nodes": nodes}
        found = recommendations(rec.status, "flow", **{"definition": definition, **options})
        assert all(r["kind"] == "speed" for r in found)
        return found

    def test_independent_nodes_of_a_sequential_workflow(self) -> None:
        nodes = [_node("a"), _node("b"), _node("c"), _node("end", "a", "b", "c")]
        nodes[3].update(input_mapping={n: {"from": f"{n}.output"} for n in "abc"})
        seconds = {"a": 3, "b": 3, "c": 3, "end": 3}
        [found] = self._speed("sequential", nodes, seconds)
        assert (found["id"], found["node_id"]) == ("speed::dag", None)
        assert found["value"] == pytest.approx(0.5)
        assert found["evidence"]["run_ms"] == 12_000
        assert found["evidence"]["estimated_ms"] == 6000
        assert [n["share"] for n in found["evidence"]["critical_path"]] == [0.25] * 4
        assert found["action"]["changes"] == [{"path": "execution_strategy", "value": "dag"}]
        assert "side effects" in found["detail"]
        assert "6.0 s instead of 12.0 s" in found["detail"]

        assert self._speed("dag", nodes, seconds) == []
        assert self._speed("sequential", nodes, seconds, definition=None) == []

    def test_nothing_to_gain(self) -> None:
        chain = [_node("a"), _node("b", "a", **_reads("a.output.x")), _node("c")]
        assert self._speed("sequential", chain[:2], {"a": 3, "b": 3}) == []
        # c could run beside them: under 10% of the run, then under half a second
        assert self._speed("sequential", chain, {"a": 9, "b": 9, "c": 1.9}) == []
        assert self._speed("sequential", chain, {"a": 0.2, "b": 0.2, "c": 0.4}) == []
        assert self._speed("sequential", chain, {"a": 3, "b": 3, "c": 3}) != []

    def test_not_enough_runs_of_every_node(self) -> None:
        nodes = [_node("a"), _node("b")]
        assert self._speed("sequential", nodes, {"a": 3, "b": 3}, runs=9) == []
        assert self._speed("sequential", [*nodes, _node("new")], {"a": 3, "b": 3}) == []

    def test_no_dag_for_a_node_that_relies_on_the_order(self) -> None:
        nodes = [_node("a"), _node("b", **_reads("a.x"))]  # reads a without depending on it
        assert self._speed("sequential", nodes, {"a": 3, "b": 3}) == []

    def test_dependency_that_is_never_read(self) -> None:
        nodes = [
            _node("load"),
            _node("slow", "load", **_reads("load.output")),
            _node("last", "slow", **_reads("load.output")),
        ]
        [found] = self._speed("dag", nodes, {"load": 1, "slow": 5, "last": 4})
        assert (found["id"], found["node_id"]) == ("speed:last:waits:slow", "last")
        # it still waits for what it reads further up
        assert found["evidence"]["estimated_ms"] == 6000
        assert found["title"] == "Check whether last has to wait for slow"
        assert found["action"] is None

    @pytest.mark.parametrize(
        "config, inside",
        [
            (_reads("slow"), []),
            (_reads("${slow.output.x}"), []),
            (
                {
                    "node_type": "aggregator",
                    "aggregation_config": {"strategy": "merge", "source_nodes": ["slow"]},
                },
                [],
            ),
            (
                {
                    "node_type": "conditional",
                    "conditional_config": {"condition": "$.slow['output'].x == 1", "if_true": "in"},
                },
                [_node("in")],
            ),
            ({"node_type": "group", "group_nodes": ["in"]}, [_node("in", **_reads("slow.output"))]),
        ],
        ids=["mapping", "template", "aggregator", "condition", "inside a group"],
    )
    def test_dependency_that_is_read(self, config: Any, inside: Any) -> None:
        seconds = {"slow": 5, "last": 5}
        nodes = [_node("slow"), _node("last", "slow", **config), *inside]
        assert self._speed("dag", nodes, seconds) == []
        assert self._speed("dag", [_node("slow"), _node("last", "slow")], seconds) != []

    def test_a_task_takes_over_the_choice_of_a_model_recommender(self) -> None:
        schema = {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
        nodes = [_node("pick", agent_component={"output_schema": schema}), _node("work", "pick")]
        assert self._speed("dag", nodes, {"pick": 5, "work": 5}) == []

    def _loop(self, *body: Dict[str, Any], **config: Any) -> List[Dict[str, Any]]:
        loop = {"condition_type": "for_each", "iterate_over": "workflow_input.items", **config}
        loop["loop_body"] = [n["node_id"] for n in body]
        return [_node("each", node_type="loop", loop_config=loop), *body]

    def test_loop_with_independent_iterations(self) -> None:
        nodes = self._loop(_node("draft"), _node("check", **_reads("draft.output")))
        [found] = self._speed("dag", nodes, {"each": 10}, iterations=5)
        assert (found["id"], found["node_id"]) == ("speed:each:iterations", "each")
        assert found["evidence"]["iterations"] == 5
        assert found["evidence"]["estimated_ms"] == 4000  # two rounds instead of five
        assert found["action"]["changes"] == [
            {"node_id": "each", "path": "loop_config.max_parallel_iterations", "value": 3}
        ]
        assert self._speed("dag", nodes, {"each": 10}, iterations=1) == []

    def test_loop_whose_nodes_may_have_side_effects_gets_a_question(self) -> None:
        nodes = self._loop(_node("send", node_type="tool"), _node("draft"))
        [found] = self._speed("dag", nodes, {"each": 10}, iterations=5)
        assert found["title"].startswith("Check whether each ")
        assert "side effects of send" in found["detail"]
        assert found["action"] is None

    @pytest.mark.parametrize(
        "config, body",
        [
            ({"max_parallel_iterations": 2}, [_node("draft")]),
            ({"condition_type": "count"}, [_node("draft")]),
            ({}, [_node("draft", **_reads("draft.output"))]),
            ({}, [_node("draft", **_reads("check.output")), _node("check")]),
        ],
        ids=["already parallel", "not for_each", "reads itself", "reads a later node"],
    )
    def test_loop_that_is_no_candidate(self, config: Any, body: Any) -> None:
        assert self._speed("dag", self._loop(*body, **config), {"each": 10}, iterations=5) == []

    def _inside(
        self,
        nodes: List[Dict[str, Any]],
        *executions: Dict[str, Any],
        config: Any = None,
        runs: int = 10,
        others: int = 0,
    ) -> List[Dict[str, Any]]:
        """The recommendations after ``runs`` runs with these node executions, and
        ``others`` with only the first one."""
        rec = Recorder()
        for i in range(runs + others):
            rec.run([_task(**e) for e in (executions if i < runs else executions[:1])])
        definition = {"workflow_id": "flow", "execution_strategy": "dag", "nodes": nodes}
        definition["global_config"] = config or {}
        return recommendations(rec.status, "flow", definition=definition)

    def _group(self, *members: Dict[str, Any], **config: Any) -> List[Dict[str, Any]]:
        ids = [n["node_id"] for n in members]
        return [_node("all", node_type="group", group_nodes=ids, **config), *members]

    #: A group of 10 s whose members a and b take 6 and 4 s
    GROUP = (_took("all", 10), _took("a", 6, "all"), _took("b", 4, "all"))

    def test_group_with_independent_members(self) -> None:
        nodes = self._group(_node("a"), _node("b"), group_execution="sequential")
        [found] = self._inside(nodes, *self.GROUP)
        assert (found["id"], found["node_id"]) == ("speed:all:members", "all")
        assert found["title"] == "Run the members of all at the same time"
        assert found["evidence"]["estimated_ms"] == pytest.approx(6000)
        assert found["evidence"]["members"] == ["a", "b"]
        assert found["action"]["changes"] == [
            {"node_id": "all", "path": "group_execution", "value": "parallel"}
        ]
        assert self._inside(nodes, *self.GROUP, config={"max_parallel_nodes": 1}) == []

    @pytest.mark.parametrize(
        "members, config",
        [
            ([_node("a"), _node("b")], {"group_execution": "parallel"}),
            ([_node("a"), _node("b", **_reads("a.output"))], {}),
            ([_node("a", **_reads("b.output")), _node("b")], {}),
            ([_node("a")], {}),
        ],
        ids=["already parallel", "reads a member", "reads a later member", "one member"],
    )
    def test_group_that_is_no_candidate(self, members: Any, config: Any) -> None:
        assert self._inside(self._group(*members, **config), *self.GROUP) == []

    def test_group_whose_order_may_matter_gets_a_question(self) -> None:
        nodes = self._group(_node("a"), _node("b", "a"))
        [found] = self._inside(nodes, *self.GROUP)
        assert found["title"].startswith("Check whether all ")
        assert "b depends on a" in found["detail"]
        assert found["evidence"]["depends"] == [{"node_id": "b", "waits_for": "a"}]
        assert found["action"] is None

        [found] = self._inside(self._group(_node("a"), _node("b", node_type="tool")), *self.GROUP)
        assert "b may have side effects" in found["detail"]
        assert found["action"] is None

    def test_loop_inside_a_group(self) -> None:
        nodes = [*self._group(_node("a"), _node("each")), *self._loop(_node("draft"))]
        nodes = [n for n in nodes if n["node_id"] != "each" or n["node_type"] == "loop"]
        nodes[0]["group_execution"] = "parallel"
        drafts = [_took("draft", 3, "each", i) for i in range(3)]
        # In parallel the group still waits for its longest other member
        executions = [_took("all", 9), _took("a", 4, "all"), _took("each", 9, "all"), *drafts]
        [found] = self._inside(nodes, *executions)
        assert found["id"] == "speed:each:iterations"
        assert found["evidence"]["estimated_ms"] == pytest.approx(4000)
        assert found["action"]["changes"][0]["node_id"] == "each"
        assert self._inside(nodes, _took("all", 9), _took("a", 9, "all"), *executions[2:]) == []

        nodes[0]["group_execution"] = "sequential"
        executions[0] = _took("all", 13)
        found = self._inside(nodes, *executions)
        estimates = {r["id"]: r["evidence"]["estimated_ms"] for r in found}
        assert estimates == {
            "speed:all:members": pytest.approx(9000),
            "speed:each:iterations": pytest.approx(7000),
        }

    def test_loop_inside_a_loop(self) -> None:
        inner = self._loop(_node("draft"))
        outer = self._loop(inner[0], condition_type="count")
        nodes = [{**outer[0], "node_id": "outer"}, *inner]
        loops = [_took("each", 3, "outer", i) for i in range(2)]
        drafts = [_took("draft", 1, "each", i) for _ in range(2) for i in range(3)]
        executions = [_took("outer", 6), *loops, *drafts]
        [found] = self._inside(nodes, *executions)
        assert (found["id"], found["evidence"]["iterations"]) == ("speed:each:iterations", 3)
        assert found["evidence"]["estimated_ms"] == pytest.approx(2000)
        # Two at a time already: a faster one saves half as much
        nodes[0]["loop_config"].update(condition_type="for_each", max_parallel_iterations=2)
        [found] = self._inside(nodes, _took("outer", 3), *executions[1:])
        assert found["evidence"]["estimated_ms"] == pytest.approx(1000)

    def test_a_branch_counts_by_its_time_per_run(self) -> None:
        config = {"condition": "$.workflow_input.x == 1", "if_true": "each"}
        nodes = [_node("if", node_type="conditional", conditional_config=config)]
        nodes += self._loop(_node("draft"))
        drafts = [_took("draft", 3, "each", i) for i in range(3)]
        executions = [_took("if", 9), _took("each", 9, "if"), *drafts]
        [found] = self._inside(nodes, *executions)
        assert found["value"] == pytest.approx(2 / 3)
        # A loop body may list the branches of a node in it as well
        outer = _node("outer", node_type="loop", loop_config={"loop_body": ["if", "each"]})
        [found] = self._inside(
            [outer, *nodes], _took("outer", 9), _took("if", 9, "outer"), *executions[1:]
        )
        assert found["value"] == pytest.approx(2 / 3)
        [found] = self._inside(nodes, *executions, others=10)  # it ran in half of the runs
        assert found["value"] == pytest.approx(1 / 3)
        assert self._inside(nodes, *executions, runs=9, others=10) == []

    def test_deliberate_order_of_improve_target_gets_at_most_a_question(self) -> None:
        path = PREBUILT_WORKFLOWS_DIR / "improve_target.json"
        definition = json.loads(path.read_text(encoding="utf-8"))
        loops = ["change_lessons", "add_lessons", "recommend"]
        seconds = {"load_evidence": 1, "analyse": 5, "record_review": 5}
        found = self._speed(
            "dag",
            definition["nodes"],
            {**seconds, **dict.fromkeys(loops, 9), "recommend": 20},
            iterations=5,
            definition=definition,
        )
        assert [r["id"] for r in found] == [
            "speed:record_review:waits:recommend",
            "speed:recommend:iterations",
        ]
        assert [r["action"] for r in found] == [None, None]

    def test_dismissed_and_applied(self) -> None:
        rec = Recorder()
        definition = {"workflow_id": "flow", "nodes": [_node("a"), _node("b")]}
        for _ in range(10):
            rec.run([_task(node_id=n, duration_ms=3000) for n in "ab"])
        item = refresh_recommendations(rec.status, "flow", definition=definition)
        assert item is not None and [r.id for r in item.recommendations] == ["speed::dag"]
        needs = "10 executions of each step, and 10% and 0.5 s of the run time to gain"
        assert (item.recommendations[0].evidence or {})["needs"] == needs
        mark_applied(rec.status, "flow", "speed::dag", "ada")
        item = refresh_recommendations(rec.status, "flow", definition=definition)
        assert item is not None and item.recommendations == []
        [decision] = decisions(rec.status.store, "flow")
        assert (decision.kind, decision.node_id) == ("speed", None)
        assert applied_effect(rec.status, decision)["before"]["executions"] == 20


class TestInboxItem:
    def _model_case(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 10, **BAD)

    def test_no_item_without_recommendations(self, rec: Recorder) -> None:
        _runs(rec, 10)
        assert plain(refresh_recommendations(rec.status, "flow")) is None
        assert plain(recommendation_items(rec.status)) == []

    def test_open_acknowledge_and_reopen(self, rec: Recorder) -> None:
        self._model_case(rec)
        item = plain(refresh_recommendations(rec.status, "flow"))
        assert item is not None
        assert item["status"] == "open"
        assert [r["id"] for r in item["recommendations"]] == ["model:a:m1->m2"]

        acknowledged = plain(acknowledge_recommendations(rec.status, "flow", "ada"))
        assert (acknowledged["status"], acknowledged["acknowledged_by"]) == ("acknowledged", "ada")
        again = plain(refresh_recommendations(rec.status, "flow"))
        assert again is not None and again["status"] == "acknowledged"  # nothing new

        _runs(rec, 10, status="failed", validation_errors=[MISSING])  # a new one
        reopened = plain(refresh_recommendations(rec.status, "flow"))
        assert reopened is not None and reopened["status"] == "open"
        assert plain(recommendation_items(rec.status, status="open"))[0]["workflow_id"] == "flow"

    def test_dismissed_until_the_evidence_moves(self, rec: Recorder) -> None:
        self._model_case(rec)
        plain(refresh_recommendations(rec.status, "flow"))
        item = plain(dismiss_recommendation(rec.status, "flow", "model:a:m1->m2", "ada"))
        assert item["recommendations"] == []
        assert item["status"] == "closed"
        assert item["dismissed"]["model:a:m1->m2"]["by"] == "ada"

        _runs(rec, 1, **BAD)  # m1 still 0% first pass: the same evidence
        assert plain(refresh_recommendations(rec.status, "flow"))["recommendations"] == []  # type: ignore[index]

        # The gap grows past the threshold again? It can't (100 pp); m2 falling back
        # narrows it by more than 10 pp: a different picture, shown again
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2}, **BAD)
        _runs(rec, 1, **BAD)
        item = plain(refresh_recommendations(rec.status, "flow", delta=0.05))
        assert item is not None
        assert [r["id"] for r in item["recommendations"]] == ["model:a:m1->m2"]
        assert "model:a:m1->m2" not in item["dismissed"]

    def test_dismissing_one_computed_over_another_range(self, rec: Recorder) -> None:
        self._model_case(rec)
        with pytest.raises(KeyError):
            plain(
                dismiss_recommendation(rec.status, "flow", "model:a:m1->m2", "ada")
            )  # no item, no value
        item = plain(dismiss_recommendation(rec.status, "flow", "model:a:m1->m2", "ada", value=1.0))
        assert item["dismissed"]["model:a:m1->m2"]["value"] == 1.0
        assert plain(refresh_recommendations(rec.status, "flow"))["recommendations"] == []  # type: ignore[index]

    def test_closes_when_nothing_is_left(self, rec: Recorder) -> None:
        self._model_case(rec)
        plain(refresh_recommendations(rec.status, "flow"))
        _runs(rec, 30, llm_parameters={"model": "m2", "temperature": 0.2})  # m2 now in use
        item = plain(refresh_recommendations(rec.status, "flow"))
        assert item is not None and item["status"] == "closed"
        assert plain(recommendation_items(rec.status, status="open")) == []


class TestEngineRefresh:
    """An engine that is asked to refreshes a workflow's item after each run."""

    def _engine(self, **options: Any) -> Any:
        from tyrocraft.core import WorkflowEngine
        from tyrocraft.core.escalations import EscalationStore
        from tyrocraft.tests.test_status_logger import _client

        store = WorkflowStatusLogger().store
        return WorkflowEngine(
            default_model="gpt-4",
            llm_client=options.pop("llm_client", None) or _client(),
            status_logger=WorkflowStatusLogger(store=store),
            escalations=EscalationStore(store),
            **options,
        )

    def _calls(self, monkeypatch: pytest.MonkeyPatch) -> List[Any]:
        import tyrocraft.core.recommendations as module

        calls: List[Any] = []
        monkeypatch.setattr(
            module,
            "refresh_recommendations",
            lambda status, workflow_id, **options: calls.append((workflow_id, options)),
        )
        return calls

    @pytest.mark.parametrize(
        "given, options", [(True, {}), ({}, {}), ({"delta": 0.2}, {"delta": 0.2})]
    )
    def test_after_each_run(
        self, monkeypatch: pytest.MonkeyPatch, given: Any, options: Any
    ) -> None:
        from tyrocraft.tests.test_status_logger import _two_step_workflow

        calls = self._calls(monkeypatch)
        engine = self._engine(recommendations=given)
        engine.execute(_two_step_workflow(), {})
        assert calls == [("two_steps", {"definition": _two_step_workflow(), **options})]

    def test_not_by_default_nor_for_dry_runs_and_without_escalations(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from tyrocraft.core import WorkflowEngine
        from tyrocraft.dry_run import DryRunClient
        from tyrocraft.tests.test_status_logger import _client, _two_step_workflow

        calls = self._calls(monkeypatch)
        self._engine().execute(_two_step_workflow(), {})
        self._engine(recommendations=False).execute(_two_step_workflow(), {})
        self._engine(recommendations=True, llm_client=DryRunClient()).execute(
            _two_step_workflow(), {}
        )
        WorkflowEngine(
            default_model="gpt-4",
            llm_client=_client(),
            status_logger=WorkflowStatusLogger(),
            recommendations=True,
        ).execute(_two_step_workflow(), {})
        assert calls == []

    def test_a_failing_refresh_never_fails_the_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import tyrocraft.core.recommendations as module
        from tyrocraft.tests.test_status_logger import _two_step_workflow

        calls: List[Any] = []

        def broken(*args: Any, **kwargs: Any) -> None:
            calls.append(args)
            raise RuntimeError("store down")

        monkeypatch.setattr(module, "refresh_recommendations", broken)
        assert self._engine(recommendations=True).execute(_two_step_workflow(), {}).success
        assert calls


class TestProposed:
    CHANGE = ("prompt", "Say that `answer` is required", "Missing in 8 of 20 runs")

    def test_stays_until_a_person_decides_and_is_not_made_again(self, rec: Recorder) -> None:
        _runs(rec, 20)
        item = propose_recommendation(rec.status, "flow", "a", *self.CHANGE, "mcp", "Answer.")
        [proposed] = item.recommendations
        assert proposed.action is not None and proposed.action["changes"] == [
            {
                "node_id": "a",
                "path": "agent_component.system_prompt",
                "value": {"source_type": "inline", "inline": "Answer."},
            }
        ]
        again = propose_recommendation(rec.status, "flow", "a", *self.CHANGE, "mcp", "Answer.")
        assert len(again.recommendations) == 1
        acknowledge_recommendations(rec.status, "flow", "ana")
        refreshed = refresh_recommendations(rec.status, "flow")
        assert refreshed is not None and refreshed.status == "acknowledged"
        assert [r.id for r in refreshed.recommendations] == [proposed.id]

        done = mark_applied(rec.status, "flow", proposed.id, "ana")
        assert (done.status, done.recommendations, done.proposed) == ("closed", [], [])
        again = propose_recommendation(rec.status, "flow", "a", *self.CHANGE, "mcp", "Answer.")
        assert again.recommendations == []
        refreshed = refresh_recommendations(rec.status, "flow")
        assert refreshed is not None and refreshed.recommendations == []

    def test_one_of_each_kind_waits_per_node(self, rec: Recorder) -> None:
        rec.run([_task(), _task(node_id="b")])
        for node_id, kind in (("a", "prompt"), ("a", "schema"), ("b", "prompt")):
            propose_recommendation(rec.status, "flow", node_id, kind, "X", "Y")
        with pytest.raises(RecommendationConflict, match="system prompt of 'a' waits"):
            propose_recommendation(rec.status, "flow", "a", "prompt", "Z", "Y")
        [item] = recommendation_items(rec.status, "open")
        assert len(item.recommendations) == 3

    @pytest.mark.parametrize(
        "kind, change, prompt, message",
        [
            ("model", "X", None, "kind must be"),
            ("prompt", " ", None, "A change has"),
            ("prompt", "X", " ", "A system_prompt has"),
            ("schema", "X", "Answer.", "goes with the kind prompt"),
        ],
    )
    def test_refused(
        self, rec: Recorder, kind: str, change: str, prompt: Any, message: str
    ) -> None:
        _runs(rec, 1)
        with pytest.raises(ValueError, match=message):
            propose_recommendation(rec.status, "flow", "a", kind, change, "Y", None, prompt)

    def test_only_for_a_task_node_that_ran(self, rec: Recorder) -> None:
        rec.run([_task(node_type="human")])
        with pytest.raises(KeyError):
            propose_recommendation(rec.status, "flow", "a", "prompt", "X", "Y")
