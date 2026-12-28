"""Tests for decision limits: suggested from people's decisions, applied, checked at random."""

import copy
import json
import random
import re
import threading
from datetime import UTC, datetime
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

from tyrocraft.core import (
    PREBUILT_WORKFLOWS_DIR,
    EscalationStore,
    NoSQLEngine,
    SQLiteEngine,
    TinyDBEngine,
    WorkflowEngine,
    WorkflowStatusLogger,
)
from tyrocraft.core.decisions import decisions
from tyrocraft.core.recommendations import (
    accept_recommendation,
    dismiss_recommendation,
    recommendation_item,
    recommendations,
    refresh_recommendations,
)
from tyrocraft.core.workflow_validator import WorkflowValidator
from tyrocraft.dry_run import DryRunClient

ANY = {"source_type": "inline", "inline": {"type": "object"}}
ACTIONS: List[Dict[str, Any]] = [
    {"id": "approve", "label": "Approve", "outcome": "continue"},
    {"id": "note", "label": "Approve with a note", "outcome": "continue", "response_schema": ANY},
    {"id": "reject", "label": "Reject", "outcome": "fail"},
    {"id": "decline", "label": "Decline", "outcome": "continue"},
]


def _workflow(
    condition: str = "workflow_input.amount > 100",
    mapping: Any = None,
    branch: str = "if_true",
    human: Optional[Dict[str, Any]] = None,
    **config: Any,
) -> Dict[str, Any]:
    """A limit that asks a person: no task node, no tool."""
    other = {"if_true": "if_false", "if_false": "if_true"}[branch]
    return {
        "workflow_id": "expenses",
        "workflow_name": "Expenses",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": ANY},
        "workflow_output": {"schema": ANY},
        "nodes": [
            {
                "node_id": "check",
                "node_type": "conditional",
                "name": "Check",
                "dependencies": [],
                "conditional_config": {
                    "condition": condition,
                    branch: "ask",
                    **({other: "pass_on"} if branch == "if_false" else {}),
                    **config,
                },
            },
            {
                "node_id": "ask",
                "node_type": "human",
                "name": "Ask",
                "dependencies": [],
                "input_mapping": mapping or {"amount": {"from": "workflow_input.amount"}},
                "human_config": {"title": "Approve it", "actions": ACTIONS, **(human or {})},
            },
            *(
                [
                    {
                        "node_id": "pass_on",
                        "node_type": "group",
                        "name": "Pass On",
                        "dependencies": [],
                        "group_nodes": [],
                    }
                ]
                if branch == "if_false"
                else []
            ),
        ],
    }


class Desk:
    """People who answer the questions of a workflow."""

    def __init__(self, store: Optional[NoSQLEngine] = None) -> None:
        self.status = WorkflowStatusLogger(store=store or TinyDBEngine(":memory:"))
        self.escalations = EscalationStore(self.status.store)
        self.people = ["ada", "bo", "cy"]
        self._runs = 0

    def decide(
        self, amounts: Any, action: str = "approve", response: Any = None, **ask: Any
    ) -> None:
        for amount in amounts:
            self._runs += 1
            ask.setdefault("context", None)
            asked = self.escalations.create(
                "human_task",
                "Approve it",
                [{k: v for k, v in a.items() if k != "response_schema"} for a in ACTIONS]
                if response is None
                else [{**a, "response_schema": {}} for a in ACTIONS],
                workflow_id="expenses",
                node_id="ask",
                **{
                    "run_id": f"run-{self._runs}",
                    "path": "check/ask",
                    **ask,
                    "context": ask["context"] or {"amount": amount},
                },
            )
            responder = self.people[self._runs % len(self.people)]
            self.escalations.resolve(asked.escalation_id, action, response, responder)

    def suggested(self, definition: Any = None, **options: Any) -> List[Dict[str, Any]]:
        definition = definition or _workflow()
        found = recommendations(self.status, "expenses", definition=definition, **options)
        return [r for r in found if r["kind"] == "limit"]


@pytest.fixture
def desk() -> Desk:
    return Desk()


def _conditions(found: List[Dict[str, Any]]) -> List[str]:
    return [r["action"]["changes"][0]["value"] for r in found]


def _applied(definition: Dict[str, Any], recommendation: Any) -> Dict[str, Any]:
    """The definition with a recommendation's changes, as the Studio makes them."""
    changed = copy.deepcopy(definition)
    for change in recommendation["action"]["changes"]:
        node = next(n for n in changed["nodes"] if n["node_id"] == change["node_id"])
        section, name = change["path"].split(".")
        node[section][name] = change["value"]
    assert WorkflowValidator().validate(changed) == (True, [])
    return changed


class TestSuggestion:
    def test_the_evidence_and_the_change(self, desk: Desk) -> None:
        desk.decide(range(110, 148))
        desk.decide([112.75], "reject")
        [found] = desk.suggested()
        assert found["id"] == "limit:check:100"
        assert found["title"] == "Raise the limit of check from 100 to 140"
        assert found["evidence"]["people"] == 3
        assert (found["evidence"]["cases"], found["evidence"]["approved"]) == (32, 31)
        [exception] = found["evidence"]["exceptions"]
        assert set(exception) == {"run_id", "escalation_id"}
        assert found["evidence"]["needs"] == "10 decisions, 90% of them approvals"
        assert "112.75" not in json.dumps(found)  # no single value of a case
        today = datetime.now(UTC).date().isoformat()
        assert f"31 of 32 cases (decided by 3 people on {today}, UTC)" in found["detail"]
        assert [c["value"] for c in found["action"]["changes"]] == [
            "workflow_input.amount > 140",
            {"condition": "workflow_input.amount > 100", "share": 0.2},
        ]
        _applied(_workflow(), found)

    def test_too_few_cases(self, desk: Desk) -> None:
        desk.decide(range(110, 119))
        assert desk.suggested() == []
        desk.decide([119])
        assert len(desk.suggested()) == 1

    def test_mixed_decisions(self, desk: Desk) -> None:
        desk.decide(range(110, 150, 2))
        desk.decide(range(111, 150, 4), "reject")
        assert desk.suggested() == []

    def test_a_cluster_of_rejections_ends_the_range(self, desk: Desk) -> None:
        """Although all cases together would be equal enough."""
        desk.decide(range(101, 160))
        desk.decide([160, 161, 162, 163], "reject")
        desk.decide(range(164, 220))
        assert _conditions(desk.suggested()) == ["workflow_input.amount > 150"]

    @pytest.mark.parametrize("action", ["reject", "decline"])
    def test_rejections_never_speak_for_a_limit(self, desk: Desk, action: str) -> None:
        """Also those that let the run go on, for a later node that reads them."""
        desk.decide(range(110, 150), action)
        assert desk.suggested() == []

    def test_a_single_case_far_away_does_not_stretch_the_range(self, desk: Desk) -> None:
        desk.decide([*range(101, 120), 1_000_000])
        desk.decide([5000], "reject")
        assert _conditions(desk.suggested()) == ["workflow_input.amount > 110"]

    @pytest.mark.parametrize("approval_last", [True, False])
    def test_cases_with_the_same_value_stay_together(self, desk: Desk, approval_last: bool) -> None:
        desk.decide(range(101, 150))
        for action in (
            ["reject"] * 5 + ["approve"] if approval_last else ["approve"] + ["reject"] * 5
        ):
            desk.decide([150], action)
        assert _conditions(desk.suggested()) == ["workflow_input.amount > 140"]

    @pytest.mark.parametrize(
        "usual, rejected, beyond",
        [(85, range(121, 129), 130), (85, [130] * 8, 135), (20, [130] * 2, 135)],
    )
    def test_a_usual_value_does_not_hide_rejections_beyond_it(
        self, desk: Desk, usual: int, rejected: Any, beyond: int
    ) -> None:
        desk.decide([120] * usual)
        desk.decide(rejected, "reject")
        desk.decide([beyond])
        assert _conditions(desk.suggested()) == ["workflow_input.amount > 120"]

    @pytest.mark.parametrize(
        "rejected, usual, times",
        [(range(101, 110), 110, 81), ([105] * 9, 150, 81), (range(101, 105), 110, 36)],
    )
    def test_a_usual_value_does_not_hide_rejections_before_it(
        self, desk: Desk, rejected: Any, usual: int, times: int
    ) -> None:
        desk.decide(rejected, "reject")
        desk.decide([usual] * times)
        assert desk.suggested() == []

    def test_a_single_rejection_before_a_usual_value(self, desk: Desk) -> None:
        desk.decide([101], "reject")
        desk.decide([110] * 36)
        assert _conditions(desk.suggested()) == ["workflow_input.amount > 110"]

    def test_cases_of_one_value(self, desk: Desk) -> None:
        desk.decide([150] * 30)
        assert _conditions(desk.suggested()) == ["workflow_input.amount > 150"]

    def test_a_broken_node_does_not_hide_the_rest(self, desk: Desk) -> None:
        desk.decide(range(110, 150))
        definition = _workflow()
        for i, broken in enumerate(
            [
                {"control": "x"},
                {"if_true": ["ask"]},
                {"control": {"condition": 1}},
            ]
        ):
            node = copy.deepcopy(definition["nodes"][0])
            node["node_id"] = f"broken_{i}"
            node["conditional_config"].update(broken)
            definition["nodes"].insert(0, node)
        assert "limit:check:100" in [r["id"] for r in desk.suggested(definition)]

    @pytest.mark.parametrize("path", ["check_gift/ask", "ask", "flaky", "check/ask/0", None])
    def test_only_the_decisions_that_the_limit_asked_for(self, desk: Desk, path: Any) -> None:
        """Not those of another limit with the same person, or of a node that failed."""
        desk.decide(range(110, 150), path=path)
        desk.decide([120, 130], "reject")
        assert desk.suggested() == []

    def test_a_limit_inside_a_loop(self, desk: Desk) -> None:
        for i, amount in enumerate(range(110, 130)):
            desk.decide([amount], path=f"loop/{i}/check/ask", run_id="run")
        assert len(desk.suggested()) == 1

    def test_the_same_question_of_a_run_counts_once(self, desk: Desk) -> None:
        for i in range(30):
            desk.decide([150], path=f"loop/{i}/check/ask", run_id="run")
        assert desk.suggested() == []

    def test_every_rejection_of_a_run_counts(self, desk: Desk) -> None:
        """The items of a loop may differ in more than the value."""
        desk.decide([125] * 20)
        assert len(desk.suggested()) == 1
        for i in range(8):
            desk.decide([125], "decline", path=f"loop/{i}/check/ask", run_id="run")
        assert desk.suggested() == []

    def test_timeouts_do_not_count(self, desk: Desk) -> None:
        for amount in range(110, 130):
            asked = desk.escalations.create(
                "human_task",
                "Approve it",
                ACTIONS,
                run_id="run",
                workflow_id="expenses",
                node_id="ask",
                path="check/ask",
                context={"amount": amount},
                timeout_seconds=0.0001,
                on_timeout="approve",
            )
            desk.escalations.wait(asked.escalation_id)
        assert desk.suggested() == []

    def test_an_answer_with_a_note_is_an_exception(self, desk: Desk) -> None:
        first = _workflow(human={"actions": [ACTIONS[1], ACTIONS[0], *ACTIONS[2:]]})
        desk.decide(range(110, 130), "note", {"note": "only this once"})
        assert desk.suggested(first) == []
        desk.decide(range(110, 130), "note", {"note": "", "more": []})
        assert len(desk.suggested(first, last=20)) == 1
        assert desk.suggested(last=20) == []  # where another action is the approval

    @pytest.mark.parametrize(
        "options, count",
        [({}, 1), ({"limit_cases": 21}, 0), ({"limit_share": 0.96}, 0), ({"limit_cases": 20}, 1)],
    )
    def test_thresholds(self, desk: Desk, options: Any, count: int) -> None:
        desk.decide(range(110, 129))
        desk.decide([109], "reject")
        assert len(desk.suggested(**options)) == count

    def test_the_share_of_checks_is_an_option(self, desk: Desk) -> None:
        desk.decide(range(110, 130))
        [found] = desk.suggested(check_share=0.5)
        assert found["action"]["changes"][1]["value"]["share"] == 0.5
        assert "50% of them" in found["detail"]

    @pytest.mark.parametrize(
        "definition, amounts, expected",
        [
            (_workflow("workflow_input.amount < 0.8"), (0.6, 0.79), "workflow_input.amount < 0.6"),
            (_workflow("workflow_input.amount <= -5"), (-19, -6), "workflow_input.amount <= -19"),
            (_workflow("workflow_input.amount >= -20"), (-19, -6), "workflow_input.amount >= -10"),
            (
                _workflow("workflow_input.amount <= 100", branch="if_false"),
                (110, 150),
                "workflow_input.amount <= 150",
            ),
            (_workflow("$.workflow_input.amount>100"), (110, 150), "$.workflow_input.amount>150"),
        ],
    )
    def test_each_kind_of_limit(
        self, desk: Desk, definition: Any, amounts: Tuple[float, float], expected: str
    ) -> None:
        low, high = amounts
        desk.decide(round(low + (high - low) * i / 20, 3) for i in range(21))
        found = desk.suggested(definition)
        assert _conditions(found) == [expected]
        _applied(definition, found[0])

    def test_the_value_inside_an_object_that_is_shown(self, desk: Desk) -> None:
        for amount in range(110, 130):
            desk.decide([amount], context={"request": {"items": [{"price": amount}]}})
        definition = _workflow(
            "$.workflow_input.items[0].price > 100", {"request": {"from": "workflow_input"}}
        )
        assert len(desk.suggested(definition)) == 1

    @pytest.mark.parametrize(
        "definition",
        [
            _workflow("workflow_input.amount == 100"),
            _workflow("workflow_input.amount > workflow_input.limit"),
            _workflow(mapping={"amount": {"from": "workflow_input.other"}}),
            _workflow(mapping={"amount": {"from": "workflow_input.amount", "transform": "x"}}),
            _workflow(human={"suggest_changes": False}),
            _workflow(human={"actions": [{**ACTIONS[0], "approves": ["book"]}, *ACTIONS[1:]]}),
            _workflow(if_false="ask"),
            {"nodes": []},
        ],
    )
    def test_no_candidate(self, desk: Desk, definition: Any) -> None:
        desk.decide(range(110, 150))
        assert desk.suggested(definition) == []

    def test_not_past_a_node_that_rejects_cases_itself(self, desk: Desk) -> None:
        """Beyond a new limit, neither a person nor the node would reject them."""
        desk.decide(range(110, 148))
        entry = {"if_empty": "amount", "action": "reject", "check_share": 0.2}
        assert desk.suggested(_workflow())
        assert desk.suggested(_workflow(human={"auto_reject": [entry]})) == []
        assert desk.suggested(_workflow(human={"auto_reject": []}))

    def test_not_past_another_person(self, desk: Desk) -> None:
        """Whom no random check may spare the question."""
        desk.decide(range(101, 151))
        definition = _workflow(if_false="team")
        boss = {**definition["nodes"][1], "node_id": "boss"}
        team = {
            "node_id": "team",
            "node_type": "group",
            "name": "Team",
            "dependencies": [],
            "group_nodes": ["boss"],
        }
        definition["nodes"] += [team, boss]
        assert desk.suggested(definition) == []
        team["group_nodes"] = []
        assert len(desk.suggested(definition)) == 1

    def test_approvals_of_tool_calls_if_chosen(self, desk: Desk) -> None:
        desk.decide(range(110, 150))
        actions = [{**ACTIONS[0], "approves": ["book"]}, *ACTIONS[1:]]
        assert desk.suggested(_workflow(human={"actions": actions, "suggest_changes": True}))

    def test_redacted_and_other_values_are_skipped(self, desk: Desk) -> None:
        for value in ("[redacted]", None, True, "150", float("inf")):
            desk.decide([1] * 10, context={"amount": value})
        assert desk.suggested() == []

    def test_a_question_that_names_the_limit(self, desk: Desk) -> None:
        desk.decide(range(110, 150))
        [found] = desk.suggested(_workflow(human={"message": "It is over the limit of 100."}))
        assert "names the limit 100: change it too" in found["detail"]
        [found] = desk.suggested(_workflow(human={"message": "At most 1000 or 100.5."}))
        assert "names the limit" not in found["detail"]

    def test_the_last_decisions(self, desk: Desk) -> None:
        desk.decide(range(110, 130), "reject")
        desk.decide(range(110, 130))
        assert desk.suggested() == []
        assert len(desk.suggested(last=20)) == 1
        assert desk.suggested(last=None) == []

    def test_on_sqlite(self, tmp_path: Any) -> None:
        desk = Desk(SQLiteEngine(str(tmp_path / "status.sqlite")))
        desk.decide(range(110, 150))
        assert len(desk.suggested(last=None)) == len(desk.suggested()) == 1
        desk.status.store.close()

    def test_a_limit_never_goes_beyond_the_evidence(self) -> None:
        """Whatever the cases: enough of them within the new limit, and equal enough."""
        chance = random.Random(13)
        suggestions = 0
        for _ in range(60):
            desk = Desk()
            cases = [(round(chance.uniform(90, 400), 2), chance.random() < 0.95) for _ in range(40)]
            for amount, approved in cases:
                desk.decide([amount], "approve" if approved else "reject")
            for condition in _conditions(desk.suggested()):
                suggestions += 1
                new = float(condition.split()[-1])
                exempt = [approved for amount, approved in cases if 100 < amount <= new]
                assert len(exempt) >= 10
                assert sum(exempt) / len(exempt) >= 0.9
                assert new <= max(amount for amount, approved in cases if approved)
        assert suggestions > 10


class TestInbox:
    def test_accept_dismiss_and_the_decision_log(self, desk: Desk) -> None:
        desk.decide(range(110, 151))

        def shown(definition: Any) -> List[str]:
            item = refresh_recommendations(desk.status, "expenses", definition=definition)
            return [r.title for r in item.recommendations] if item else []

        old = _workflow()
        assert shown(old) == ["Raise the limit of check from 100 to 150"]
        dismiss_recommendation(desk.status, "expenses", "limit:check:100", "ada")
        assert shown(old) == []
        desk.decide(range(151, 201))  # people approve much more: worth another look
        assert shown(old) == ["Raise the limit of check from 100 to 200"]
        accept_recommendation(desk.status, "expenses", "limit:check:100", "bo")
        assert shown(old) == []
        desk.decide(range(110, 151))  # it wasn't changed after all
        assert shown(old) == ["Raise the limit of check from 100 to 200"]
        dismiss_recommendation(desk.status, "expenses", "limit:check:100", "cy")
        desk.decide(range(201, 251))
        assert shown(_workflow("workflow_input.amount > 200")) == [  # another limit by now
            "Raise the limit of check from 200 to 250"
        ]
        log = decisions(desk.status.store, "expenses")
        assert [(d.kind, d.node_id, d.accepted, d.by) for d in log] == [
            ("limit", "check", False, "cy"),
            ("limit", "check", True, "bo"),
            ("limit", "check", False, "ada"),
        ]


class TestChecks:
    """After the limit was raised: the random checks, and what they lead to."""

    CONTROL = {"condition": "workflow_input.amount > 100", "share": 0.2}

    def test_wrong_checks_of_one_run(self, desk: Desk) -> None:
        raised = _workflow("workflow_input.amount > 150", control=self.CONTROL)
        for i in range(2):
            path = f"loop/{i}/check/ask"
            desk.decide([125], "reject", path=path, run_id="run", control=True)
        [found] = desk.suggested(raised)
        assert found["id"] == "limit:check:restore:150"
        assert len(found["evidence"]["exceptions"]) == 2

    def test_wrong_checks_restore_the_limit(self, desk: Desk) -> None:
        raised = _workflow("workflow_input.amount > 150", control=self.CONTROL)
        desk.decide(range(101, 150))  # the evidence of then
        desk.decide(range(110, 118), control=True)
        desk.decide([120], "reject", control=True)
        assert desk.suggested(raised) == []
        desk.decide([121], "reject", control=True)
        [found] = desk.suggested(raised)
        assert found["id"] == "limit:check:restore:150"
        assert found["title"] == "Set the limit of check back from 150 to 100"
        assert (found["evidence"]["cases"], found["evidence"]["approved"]) == (10, 8)
        assert _conditions([found]) == ["workflow_input.amount > 100"]
        needs = "2 checks, and more than 10% of them, not approved"
        assert found["evidence"]["needs"] == needs
        assert desk.suggested(raised, limit_share=0.8) == []

    def test_checks_that_nobody_approves(self, desk: Desk) -> None:
        raised = _workflow("workflow_input.amount > 150", control=self.CONTROL)
        desk.decide(range(110, 140), "decline", control=True)
        assert _conditions(desk.suggested(raised)) == ["workflow_input.amount > 100"]

    def test_a_restored_limit_is_not_raised_past_the_wrong_checks(self, desk: Desk) -> None:
        desk.decide(range(101, 151))
        desk.decide(range(110, 131), control=True)
        desk.decide([135, 136, 137], "reject", control=True)
        desk.decide(range(151, 211))
        restored = _workflow(control=self.CONTROL)  # as the suggestion leaves it
        for condition in _conditions(desk.suggested(restored)):
            assert float(condition.split()[-1]) < 137

    def test_a_limit_raised_again_checks_from_the_first_one(self, desk: Desk) -> None:
        control = {**self.CONTROL, "share": 0.05}
        desk.decide(range(151, 201))
        [found] = desk.suggested(_workflow("workflow_input.amount > 150", control=control))
        assert found["action"]["changes"][1]["value"] == control

    def test_a_limit_lowered_meanwhile_is_checked_from_there(self, desk: Desk) -> None:
        desk.decide(range(81, 121))
        [found] = desk.suggested(_workflow("workflow_input.amount > 80", control=self.CONTROL))
        assert found["action"]["changes"][1]["value"] == {
            "condition": "workflow_input.amount > 80",
            "share": 0.2,
        }

    @pytest.mark.parametrize(
        "definition, error",
        [
            (_workflow(control=CONTROL), None),
            (_workflow(control={**CONTROL, "share": 1.1}), "maximum"),
            (_workflow(control={**CONTROL, "shares": 1}), "shares"),
            (_workflow(control={"share": 0.1}), "condition"),
            (_workflow(control=CONTROL, if_false="ask"), "exactly one"),
            (_workflow(human={"suggest_limit": False}), "suggest_limit"),
        ],
    )
    def test_validation(self, definition: Any, error: Optional[str]) -> None:
        valid, errors = WorkflowValidator().validate(definition)
        assert valid is (error is None)
        assert error is None or error in " ".join(errors)


class Runs:
    """Runs a workflow on an engine without a model, with a person who answers at once."""

    def __init__(self, engine: Optional[WorkflowEngine] = None) -> None:
        self.status = WorkflowStatusLogger()
        self.escalations = EscalationStore(self.status.store, poll_seconds=0.05)
        self.engine = engine or WorkflowEngine(
            status_logger=self.status, escalations=self.escalations, recommendations=True
        )
        self.answer = "approve"
        self._done = threading.Event()
        self._person = threading.Thread(target=self._answer, daemon=True)

    def _answer(self) -> None:
        while not self._done.wait(0.002):
            for asked in self.escalations.query(status="open"):
                self.escalations.resolve(asked.escalation_id, self.answer, responder="ada")

    def __enter__(self) -> "Runs":
        self._person.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._done.set()
        self._person.join(5)

    def asked(self, definition: Any, amounts: Any) -> List[Tuple[float, bool]]:
        """The amounts a person was asked about, and whether as a check."""
        before = {e.escalation_id for e in self.escalations.query()}
        for amount in amounts:
            result = self.engine.execute(definition, {"amount": amount})
            assert result.success, result.error
        new = [e for e in self.escalations.query() if e.escalation_id not in before]
        return sorted((e.context["amount"], e.control) for e in new)  # type: ignore[index]


@pytest.fixture
def runs() -> Iterator[Runs]:
    with Runs() as found:
        yield found


class TestEngine:
    def test_from_the_decisions_to_the_checks(self, runs: Runs) -> None:
        """A workflow without task nodes, on an engine without an ``llm_client``."""
        definition = _workflow()
        assert runs.asked(definition, [90, *range(105, 151, 5)]) == [
            (amount, False) for amount in range(105, 151, 5)
        ]
        item = recommendation_item(runs.status, "expenses")
        assert item is not None and item.status == "open"
        [found] = item.recommendations
        assert found.title == "Raise the limit of check from 100 to 150"
        raised = _applied(definition, found.model_dump())
        raised["nodes"][0]["conditional_config"]["control"]["share"] = 1
        assert runs.asked(raised, [90, 120, 160]) == [(120, True), (160, False)]

    def test_the_chosen_share_is_asked(self, runs: Runs) -> None:
        control = {"condition": "workflow_input.amount > 100", "share": 0.2}
        raised = _workflow("workflow_input.amount > 150", control=control)
        assert 3 <= len(runs.asked(raised, [120] * 100)) <= 40  # chance fails 1 in 10^5
        control["share"] = 0
        assert runs.asked(raised, [120] * 10) == []

    def test_limits_that_ask_at_the_same_node(self, runs: Runs) -> None:
        """Each learns from its own questions, also inside a group that lists the branches."""
        definition = _workflow()
        travel, ask = definition["nodes"]
        gift = {**travel, "node_id": "check_gift"}
        route = {
            "node_id": "kind",
            "node_type": "switch",
            "name": "Kind",
            "dependencies": [],
            "switch_config": {
                "switch_field": "workflow_input.kind",
                "cases": {"gift": "check_gift"},
                "default": "check",
            },
        }
        group = {
            "node_id": "group",
            "node_type": "group",
            "name": "Group",
            "dependencies": [],
            "group_nodes": ["kind", "check", "check_gift", "ask"],
        }
        definition["nodes"] = [group, route, travel, gift, ask]
        assert len(runs.asked(definition, range(110, 130))) == 20
        found = recommendations(runs.status, "expenses", definition=definition)
        assert [r["node_id"] for r in found if r["kind"] == "limit"] == ["check"]

    def test_a_control_never_spares_a_person(self, runs: Runs) -> None:
        """Left over after the limit was lowered again, below the old one."""
        control = {"condition": "workflow_input.amount > 100", "share": 1}
        assert runs.asked(_workflow("workflow_input.amount > 80", control=control), [90]) == [
            (90, False)
        ]

    def test_a_mistake_in_the_control_fails_every_run(self, runs: Runs) -> None:
        """Not a random share of them."""
        control = {"condition": "workflow_input.amont > 100", "share": 0}
        raised = _workflow("workflow_input.amount > 150", control=control)
        assert not runs.engine.execute(raised, {"amount": 120}).success

    def test_the_output_says_so(self, runs: Runs) -> None:
        control = {"condition": "workflow_input.amount > 100", "share": 1}
        raised = _workflow("workflow_input.amount > 150", control=control)
        raised["nodes"][0]["output_mapping"] = {"is_workflow_output": True}
        output = json.dumps(runs.engine.execute(raised, {"amount": 120}).output)
        assert '"condition_result": true' in output and '"control": true' in output
        assert '"control"' not in json.dumps(runs.engine.execute(raised, {"amount": 160}).output)

    def test_not_in_a_dry_run(self) -> None:
        control = {"condition": "workflow_input.amount > 100", "share": 1}
        raised = _workflow("workflow_input.amount > 150", control=control)
        result = WorkflowEngine(DryRunClient()).execute(raised, {"amount": 120})
        assert result.success
        assert "ask" not in json.dumps(result.output)

    def test_a_store_that_does_not_know_checks(self) -> None:
        """A subclass with the arguments of before still works without a control."""

        class Old(EscalationStore):
            def create(self, kind: str, title: str, actions: Any, **more: Any) -> Any:
                assert "control" not in more
                return super().create(kind, title, actions, **more)

        status = WorkflowStatusLogger()
        store = Old(status.store, poll_seconds=0.05)
        with Runs(WorkflowEngine(status_logger=status, escalations=store)) as runs:
            runs.escalations = store
            assert runs.asked(_workflow(), [120]) == [(120, False)]


def test_the_bundled_example_is_a_candidate(desk: Desk) -> None:
    path = PREBUILT_WORKFLOWS_DIR / "templates" / "expense_approval.json"
    definition = json.loads(path.read_text(encoding="utf-8"))
    for amount in range(101, 151):
        asked = desk.escalations.create(
            "human_task",
            "Approve the reimbursement",
            ACTIONS,
            run_id="run",
            workflow_id="expense_approval",
            node_id="approve",
            path="check_limit/approve",
            context={"amount": amount},
        )
        desk.escalations.resolve(asked.escalation_id, "approve", responder="ada")
    [found] = [
        r
        for r in recommendations(desk.status, "expense_approval", definition=definition)
        if r["kind"] == "limit"
    ]
    assert re.fullmatch("Raise the limit of check_limit from 100 to 150", found["title"])
    assert "50 of 50 cases (decided by 1 person" in found["detail"]
    assert "names the limit 100" in found["detail"]
    _applied(definition, found)
