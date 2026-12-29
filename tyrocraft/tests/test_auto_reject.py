"""Tests for the rejections that a human node makes without asking (``auto_reject``)."""

import copy
import json
import threading
from typing import Any, Dict, Iterator, List, Optional

import pytest

from tyrocraft.core import EscalationStore, WorkflowEngine, WorkflowStatusLogger
from tyrocraft.core.auto_reject import is_empty
from tyrocraft.core.mapping_fields import field_problems
from tyrocraft.core.workflow_validator import WorkflowValidator
from tyrocraft.dry_run import DryRunClient
from tyrocraft.tests.test_rejection_reasons import (
    ANY,
    APPROVE,
    LIST,
    MISSING,
    REJECT,
    Desk,
    _workflow,
)

REJECTS = {**REJECT, "response_schema": LIST}
ENTRY = {
    "if_empty": "request.receipt",
    "action": "reject",
    "response": MISSING,
    "check_share": 0,
}


def _rejecting(*entries: Any, reject: Any = None, **human: Any) -> Dict[str, Any]:
    entries = entries or (ENTRY,)
    return _workflow(APPROVE, reject or REJECTS, auto_reject=list(entries), **human)


class People:
    """A person who approves everything at once, on an engine without a model."""

    def __init__(self) -> None:
        self.status = WorkflowStatusLogger()
        self.escalations = EscalationStore(self.status.store, poll_seconds=0.02)
        self.engine = WorkflowEngine(status_logger=self.status, escalations=self.escalations)
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._answer, daemon=True)

    def _answer(self) -> None:
        while not self.done.wait(0.002):
            for asked in self.escalations.query(status="open"):
                self.escalations.resolve(asked.escalation_id, "approve", responder="ada")

    def run(self, definition: Any, receipt: Optional[str] = "", **options: Any) -> Any:
        data = {"amount": 5, **({} if receipt is None else {"receipt": receipt})}
        return self.engine.execute(definition, data, **options)

    @property
    def asked(self) -> List[Any]:
        return self.escalations.query()


@pytest.fixture
def people() -> Iterator[People]:
    found = People()
    found.thread.start()
    yield found
    found.done.set()
    found.thread.join(5)


class TestEngine:
    @pytest.mark.parametrize("receipt", ["", "  ", None])
    def test_an_empty_field_rejects_without_asking(
        self, people: People, receipt: Optional[str]
    ) -> None:
        result = people.run(_rejecting(), receipt)
        assert not result.success and people.asked == []
        assert "'reject' was taken without asking a person" in str(result.error)
        assert "request.receipt is empty" in str(result.error)
        [run] = people.status.query(workflow_id="expenses")
        assert run.rejected  # not a failure of the workflow

    def test_other_cases_go_to_a_person(self, people: People) -> None:
        result = people.run(_rejecting(), "a.pdf")
        assert result.success and result.output["responder"] == "ada"
        [asked] = people.asked
        assert asked.checked_field is None

    def test_a_rejection_that_lets_the_run_go_on(self, people: People) -> None:
        result = people.run(_rejecting(reject={**REJECTS, "outcome": "continue"}))
        assert result.output == {
            "action": "reject",
            "response": MISSING,
            "responder": "auto-reject",
        }
        assert people.asked == []

    def test_a_response_that_the_action_does_not_ask_for_is_left_out(self, people: People) -> None:
        result = people.run(_rejecting(reject={**REJECT, "outcome": "continue"}))
        assert result.output["response"] is None

    def test_the_random_checks_go_to_a_person(self, people: People) -> None:
        assert people.run(_rejecting({**ENTRY, "check_share": 1})).success
        [asked] = people.asked
        assert asked.checked_field == "request.receipt" and not asked.control

    def test_the_random_draw_is_the_same_for_a_retry(
        self, people: People, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seeds: List[str] = []
        monkeypatch.setattr(
            "tyrocraft.core.nodes.human.in_control_group",
            lambda seed, share: bool(seeds.append(seed)),  # type: ignore[func-returns-value]
        )
        people.run(_rejecting())
        [run] = people.status.query(workflow_id="expenses")
        shown = people.status.get_run(run.run_id)
        assert shown is not None
        assert seeds == [node.node_run_id for node in shown.nodes if node.node_type == "human"]

    def test_the_share_of_checks(self, people: People) -> None:
        for _ in range(60):
            people.run(_rejecting({**ENTRY, "check_share": 0.5}))
        assert 15 <= len(people.asked) <= 45  # 1 in 10,000 runs of the test is outside

    def test_the_first_entry_that_matches(self, people: People) -> None:
        other = {**ENTRY, "if_empty": "request.comment", "check_share": 1}
        assert not people.run(_rejecting(ENTRY, other)).success
        assert people.run(_rejecting(other, ENTRY)).success

    def test_an_answer_that_does_not_match_a_schema_in_a_file_asks(
        self, people: People, tmp_path: Any
    ) -> None:
        (tmp_path / "form.json").write_text(json.dumps(LIST["inline"]), encoding="utf-8")
        people.engine = WorkflowEngine(
            status_logger=people.status, escalations=people.escalations, schema_dirs=[tmp_path]
        )
        form = {**REJECT, "response_schema": {"source_type": "file", "file_path": "form.json"}}
        assert not people.run(_rejecting(reject=form)).success and people.asked == []
        wrong = {**ENTRY, "response": {"reason": "Not in the list"}}
        assert people.run(_rejecting(wrong, reject=form)).success
        assert people.asked[0].checked_field is None  # not picked at random

    def test_a_check_of_a_limit_always_asks(self, people: People) -> None:
        definition = _rejecting()
        definition["nodes"].insert(
            0,
            {
                "node_id": "big",
                "node_type": "conditional",
                "name": "Big",
                "dependencies": [],
                "conditional_config": {
                    "condition": "workflow_input.amount > 10",
                    "if_true": "ask",
                    "control": {"condition": "workflow_input.amount > 1", "share": 1},
                },
            },
        )
        assert people.run(definition).success
        [asked] = people.asked
        assert asked.control

    def test_a_resumed_run_waits_for_the_person_who_was_asked(self, people: People) -> None:
        lost = people.escalations.create(
            "human_task", "Approve it", [APPROVE], run_id="r1", node_id="ask", node_run_id="lost"
        )
        people.escalations.keep_for_resume("r1", ["lost"], "worker")
        assert people.run(_rejecting(), run_id="r1").success
        assert [e.escalation_id for e in people.asked] == [lost.escalation_id]

    @pytest.mark.parametrize("mapping", [{"optional": True}, {"default": ""}])
    def test_a_step_that_failed_is_no_empty_field(self, people: People, mapping: Any) -> None:
        def scan(_: Any, __: Any) -> Any:
            raise RuntimeError("scanner offline")

        people.engine.register_function("scan", scan)
        definition = _rejecting({**ENTRY, "if_empty": "receipt"})
        [ask] = definition["nodes"]
        ask["dependencies"] = ["read"]
        ask["input_mapping"] = {"receipt": {"from": "read.output.receipt", **mapping}}
        schema = {"source_type": "inline", "inline": FORM}
        read = {
            "node_id": "read",
            "node_type": "function",
            "name": "Read",
            "dependencies": [],
            "input_mapping": {},
            "function_config": {"function": "scan", "output_schema": schema},
            "error_handling": {"strategy": "skip"},
        }
        definition["nodes"].insert(0, read)
        assert people.run(definition).success
        assert [e.checked_field for e in people.asked] == [None]

    @pytest.mark.parametrize("receipt, asked", [(None, 1), ("", 0)])
    def test_in_a_workflow_that_another_runs(
        self, people: People, tmp_path: Any, receipt: Optional[str], asked: int
    ) -> None:
        """What the other one didn't pass on may have failed there."""
        (tmp_path / "child.json").write_text(json.dumps(_rejecting()), encoding="utf-8")
        people.engine = WorkflowEngine(
            status_logger=people.status, escalations=people.escalations, workflows_dir=tmp_path
        )
        parent = _workflow()
        parent["workflow_id"] = "parent"
        parent["nodes"] = [
            {
                "node_id": "kid",
                "node_type": "workflow",
                "name": "Kid",
                "dependencies": [],
                "input_mapping": {
                    "amount": {"from": "workflow_input.amount"},
                    "receipt": {"from": "workflow_input.receipt", "optional": True},
                },
                "workflow_config": {"workflow": "child.json"},
            }
        ]
        assert people.run(parent, receipt).success is bool(asked)
        assert len(people.asked) == asked

    def test_a_retry_around_it_does_not_overrule_a_person(
        self, people: People, monkeypatch: Any
    ) -> None:
        """First picked at random and approved, then a member after it fails."""
        draws = iter([True, False])  # a second one would drop the answer
        monkeypatch.setattr(
            "tyrocraft.core.nodes.human.in_control_group", lambda *_: next(draws, False)
        )
        calls = []

        def flaky(_: Any, __: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("try again")
            return {}

        people.engine.register_function("flaky", flaky)
        definition = _rejecting()
        definition["nodes"] += [
            {
                "node_id": "flaky",
                "node_type": "function",
                "name": "Flaky",
                "dependencies": [],
                "input_mapping": {},
                "function_config": {"function": "flaky"},
                "error_handling": {"strategy": "fail"},
            },
            {
                "node_id": "both",
                "node_type": "group",
                "name": "Both",
                "dependencies": [],
                "group_nodes": ["ask", "flaky"],
                "group_execution": "sequential",
                "error_handling": {"strategy": "retry", "max_retries": 1},
            },
        ]
        assert people.run(definition).success and len(calls) == 2
        assert [e.checked_field for e in reversed(people.asked)] == ["request.receipt"]

    def test_not_in_a_dry_run(self) -> None:
        result = WorkflowEngine(llm_client=DryRunClient()).execute(_rejecting(), {"receipt": ""})
        assert result.success and result.output["action"] == "approve"

    def test_it_still_needs_an_escalation_store(self) -> None:
        result = WorkflowEngine().execute(_rejecting(), {"receipt": ""})
        assert "needs an escalation store" in str(result.error)

    def test_a_store_that_does_not_know_checks(self, people: People) -> None:
        """A subclass with the arguments of before still works without ``auto_reject``."""

        class Old(EscalationStore):
            def create(self, kind: str, title: str, actions: Any, **more: Any) -> Any:
                assert "checked_field" not in more
                return super().create(kind, title, actions, **more)

        old = Old(people.status.store, poll_seconds=0.02)
        people.engine = WorkflowEngine(status_logger=people.status, escalations=old)
        assert people.run(_workflow()).success


FORM = {
    "type": "object",
    "properties": {
        "amount": {},
        "receipt": {},
        "details": {"type": "object", "properties": {"receipt": {}}},
        "nothing": {"anyOf": [{"type": "null"}]},
        "either": {"anyOf": [{"properties": {"a": {}}}, {"properties": {"b": {}}}]},
    },
}


def _node(**mapping: Any) -> Dict[str, Any]:
    return {"node_id": "ask", "input_mapping": mapping}


INPUT = _node(
    request={"from": "workflow_input"},
    receipt={"from": "$.workflow_input.receipt", "optional": True},
    wrong={"from": "workflow_input.reciept", "optional": True},
    fixed={"value": "No. ${workflow_input.receipt}"},
    blank={"from": "workflow_input.receipt", "default": ""},
    filled={"from": "workflow_input.receipt", "default": "-"},
    misspelled={"from": "workflow_input.reciept", "default": ""},
    parts={"from": "workflow_input.details", "default": {"receipt": ""}},
    moved={"from": "workflow_input.detail", "default": {"receipt": ""}},
)
STEP = _node(
    request={"from": "read.output", "optional": True},
    receipt={"from": "read.output.receipt", "optional": True},
    filled={"from": "read.output.receipt", "default": "-"},
    blank={"from": "read.output.receipt", "default": ""},
    unknown={"from": "other.output"},
)


@pytest.mark.parametrize(
    "node, shown, field, empty",
    [
        # There, with or without content
        *[(INPUT, {"request": {"amount": v}}, "request.amount", False) for v in (0, False, "x")],
        *[
            (INPUT, {"request": {"amount": v}}, "request.amount", True)
            for v in (None, "", " \n", [], {})
        ],
        (STEP, {"unknown": {"a": ""}}, "unknown.a", True),
        # Missing where the schema has it
        (INPUT, {"request": {"amount": 1}}, "request.receipt", True),
        (INPUT, {"request": {}}, "request.receipt", True),
        (INPUT, {"request": {"amount": 1}}, "request.details.receipt", True),
        (INPUT, {}, "receipt", True),
        (STEP, {"request": {"amount": 1}}, "request.receipt", True),
        # Only the default
        (INPUT, {"blank": ""}, "blank", True),
        (INPUT, {"filled": "-"}, "filled", False),
        (INPUT, {"misspelled": ""}, "misspelled", False),
        (INPUT, {"parts": {"receipt": ""}}, "parts.receipt", True),
        (INPUT, {"moved": {"receipt": ""}}, "moved.receipt", False),
        (INPUT, {"request": {"nothing": None}}, "request.nothing.at_all", False),
        # Missing, but maybe misspelled, elsewhere, or not always there
        (INPUT, {"request": {"amount": 1}}, "request.recipt", False),
        (INPUT, {}, "wrong", False),
        (INPUT, {}, "fixed", False),
        (INPUT, {}, "nothing", False),
        (INPUT, {"request": {"either": {}}}, "request.either.a", False),
        (STEP, {"unknown": {"b": 1}}, "unknown.a", False),
        # Not what was expected
        (INPUT, {"request": {"details": 5}}, "request.details.receipt", False),
        (INPUT, {"request": {"details": [{"receipt": ""}]}}, "request.details.receipt", False),
        (INPUT, None, "request.receipt", False),
        # A step that was skipped leaves nothing
        (STEP, {}, "receipt", False),
        (STEP, {}, "request.receipt", False),
        (STEP, {"request": {}}, "request.receipt", False),
        (STEP, {"request": {}}, "request", False),
        (STEP, {"blank": ""}, "blank", False),
        (STEP, {"filled": ""}, "filled", True),
    ],
)
def test_empty(node: Any, shown: Any, field: str, empty: bool) -> None:
    assert is_empty(shown, field, node, {"workflow_input": FORM, "read": FORM}) is empty


class TestValidation:
    def test_valid(self) -> None:
        assert WorkflowValidator().validate(_rejecting()) == (True, [])

    @pytest.mark.parametrize(
        "change, error",
        [
            ({"if_empty": "receipt"}, "needs 'receipt' in the node's input_mapping"),
            ({"if_empty": ""}, "if_empty"),
            ({"action": "approve"}, "has to be a rejection"),
            ({"action": "refuse"}, "is not one of the node's actions"),
            ({"action": "later"}, "has to be a rejection"),
            ({"response": {"reason": "Not in the list"}}, "doesn't match the action's schema"),
            ({"response": None}, "doesn't match the action's schema"),
            ({"check_share": 1.5}, "check_share"),
            ({"check_shar": 1}, "check_shar"),
        ],
    )
    def test_mistakes(self, change: Any, error: str) -> None:
        later = {"id": "later", "label": "Later", "outcome": "skip"}
        definition = _workflow(APPROVE, REJECTS, later, auto_reject=[{**ENTRY, **change}])
        valid, errors = WorkflowValidator().validate(definition)
        assert not valid and error in "\n".join(errors)

    @pytest.mark.parametrize(
        "field, error",
        [
            ("request.recipt", "declares no field 'recipt' (did you mean 'receipt'?)"),
            ("request.note", "declares no field 'note'"),  # only the form for rejecting has it
            ("request.receipt", None),
        ],
    )
    def test_a_field_elsewhere_or_misspelled(
        self, people: People, field: str, error: Optional[str]
    ) -> None:
        """There is a warning, and a person is asked."""
        definition = copy.deepcopy(_rejecting({**ENTRY, "if_empty": field}))
        schemas = {"workflow_input": definition["workflow_input"]["schema"]["inline"]}
        errors, warnings = field_problems(definition, schemas)
        assert errors == [] and (error in warnings[0] if error else warnings == [])
        assert people.run(definition, None).success is bool(error)
        schemas["workflow_input"]["additionalProperties"] = False
        assert len(people.engine.preflight(definition, {"amount": 5})) == bool(error)

    def test_the_share_is_required(self) -> None:
        entry = {k: v for k, v in ENTRY.items() if k != "check_share"}
        valid, errors = WorkflowValidator().validate(_rejecting(entry))
        assert not valid and "check_share" in "\n".join(errors)

    def test_a_first_action_is_never_taken(self) -> None:
        definition = _workflow(REJECTS, APPROVE, auto_reject=[ENTRY])
        assert "has to be a rejection" in "\n".join(WorkflowValidator().validate(definition)[1])

    def test_a_field_only_once(self) -> None:
        errors = WorkflowValidator().validate(_rejecting(ENTRY, ENTRY))[1]
        assert "has several auto_reject for 'request.receipt'" in "\n".join(errors)

    def test_a_broken_form_is_reported_once(self) -> None:
        form = {"source_type": "inline", "inline": {"type": "nothing"}}
        errors = WorkflowValidator().validate(
            _rejecting(reject={**REJECT, "response_schema": form})
        )[1]
        assert "is not a valid JSON Schema" in "\n".join(errors)


def _applied(definition: Any, found: Dict[str, Any]) -> Dict[str, Any]:
    """The definition with a finding's change, as the Studio makes it."""
    changed = copy.deepcopy(definition)
    [change] = found["action"]["changes"]
    assert (change["node_id"], change["path"]) == ("ask", "human_config.auto_reject")
    config = changed["nodes"][0]["human_config"]
    entries = config.get("auto_reject", [])
    if "add" in change:
        config["auto_reject"] = [*entries, change["add"]]
    else:
        field = change["remove"]["if_empty"]
        config["auto_reject"] = [e for e in entries if e["if_empty"] != field]
    return changed


@pytest.fixture
def desk() -> Desk:
    desk = Desk()
    desk.approve(28)
    desk.decide(12, MISSING, shown={"amount": 9, "receipt": ""})
    return desk


EMPTY = {"amount": 9, "receipt": ""}


class TestSuggestion:
    def test_from_the_reason_to_the_entry(self, desk: Desk) -> None:
        [found] = desk.suggested()
        assert found["action"]["label"] == "Reject them without asking"
        assert "The step can reject such cases itself" in found["detail"]
        assert "but for 20%, picked at random" in found["detail"]
        assert "Check this in a step before it" not in found["detail"]
        changed = _applied(_workflow(), found)
        assert changed["nodes"][0]["human_config"]["auto_reject"] == [{**ENTRY, "check_share": 0.2}]
        assert WorkflowValidator().validate(changed) == (True, [])
        assert desk.suggested(changed) == []

    def test_the_share_is_an_option(self, desk: Desk) -> None:
        [found] = desk.suggested(check_share=0.5)
        assert found["action"]["changes"][0]["add"]["check_share"] == 0.5

    def test_only_the_reason_is_answered(self) -> None:
        desk = Desk()
        desk.approve(20)
        desk.decide(12, {**MISSING, "note": "Jane forgot it"}, shown=EMPTY)
        [found] = desk.suggested()
        assert found["action"]["changes"][0]["add"]["response"] == MISSING
        assert "Jane" not in json.dumps(found)

    def test_a_typed_reason(self) -> None:
        desk = Desk()
        desk.approve(20)
        typed = {"reason": "Other", "note": "No receipt"}
        desk.decide(12, typed, shown=EMPTY)
        [found] = desk.suggested()
        assert found["action"]["changes"][0]["add"]["response"] == typed

    @pytest.mark.parametrize(
        "definition",
        [
            _workflow({**REJECT, "response_schema": LIST}, APPROVE),
            _workflow(APPROVE, {"id": "no", "label": "No", "outcome": "fail"}),
            _workflow(  # the form needs more than the reason
                APPROVE,
                {
                    **REJECT,
                    "response_schema": {
                        **ANY,
                        "inline": {
                            "type": "object",
                            "required": ["by"],
                            "properties": {"reason": {"enum": ["Receipt is missing"]}, "by": {}},
                        },
                    },
                },
            ),
        ],
    )
    def test_not_what_the_node_could_not_answer(self, desk: Desk, definition: Any) -> None:
        found = next(r for r in desk.suggested(definition) if "empty_field" in r["evidence"])
        assert found["action"] is None and "Check this in a step before it" in found["detail"]

    def test_not_if_people_took_different_actions(self) -> None:
        desk = Desk()
        desk.approve(20)
        desk.decide(8, MISSING, shown=EMPTY)
        desk.decide(8, MISSING, action="cancel", shown=EMPTY)
        [found] = desk.suggested()
        assert found["action"] is None

    def _check(self, desk: Desk, count: int, action: str) -> None:
        for _ in range(count):
            outcome = "fail" if action == "reject" else "continue"
            asked = desk.escalations.create(
                "human_task",
                "Approve it",
                [{"id": action, "outcome": outcome, "response_schema": {}}],
                run_id=f"check-{action}",
                workflow_id="expenses",
                node_id="ask",
                context={"request": EMPTY},
                checked_field="request.receipt",
            )
            desk.escalations.resolve(asked.escalation_id, action, MISSING, "ada")

    @pytest.mark.parametrize("right, wrong, count", [(5, 1, 0), (5, 2, 1), (18, 2, 0), (17, 2, 1)])
    def test_checks_that_people_do_not_reject(
        self, desk: Desk, right: int, wrong: int, count: int
    ) -> None:
        self._check(desk, right, "reject")
        self._check(desk, wrong, "approve")
        definition = _rejecting()
        found = desk.suggested(definition)
        assert len(found) == count
        if found:
            assert found[0]["title"] == "Always ask at ask if request.receipt is empty"
            assert f"{wrong} of {right + wrong} of them" in found[0]["detail"]
            assert len(found[0]["evidence"]["exceptions"]) == wrong
            changed = _applied(definition, found[0])
            assert changed["nodes"][0]["human_config"]["auto_reject"] == []
            assert WorkflowValidator().validate(changed) == (True, [])

    def test_checks_of_a_node_that_approves_tool_calls(self, desk: Desk) -> None:
        """Nothing is learned from its decisions, but a check that is wrong is found."""
        self._check(desk, 2, "approve")
        definition = _rejecting()
        definition["nodes"][0]["human_config"]["actions"][0] = {**APPROVE, "approves": ["pay"]}
        assert [r["id"] for r in desk.suggested(definition)] == ["reason:ask:ask:request.receipt"]
        definition["nodes"][0]["human_config"]["suggest_changes"] = False
        assert desk.suggested(definition) == []

    @pytest.mark.parametrize("both", [True, False])
    def test_two_fields_that_are_empty_together(self, both: bool) -> None:
        desk = Desk()
        desk.approve(20, shown={"receipt": "a.pdf", "comment": "x"})
        desk.decide(12, MISSING, shown={"receipt": "", "comment": "" if both else "x"})
        [found] = desk.suggested()
        assert ("The same goes for request.receipt: only a person" in found["detail"]) is both
        assert (found["action"] is None) is both

    def test_a_field_that_an_earlier_version_did_not_have(self) -> None:
        desk = Desk()
        desk.decide(12, MISSING, shown={"amount": 9}, version="1.0.0")
        desk.approve(20, version="1.1.0")
        [found] = desk.suggested()
        assert found["action"] is None and "empty_field" not in found["evidence"]
        desk.decide(12, MISSING, shown={"amount": 9}, version="1.1.0")
        assert desk.suggested()[0]["action"]

    def test_a_refuted_field_does_not_come_back_as_a_part_of_it(self) -> None:
        desk = Desk()
        definition = _workflow()
        properties = definition["workflow_input"]["schema"]["inline"]["properties"]
        definition["workflow_input"]["schema"] = {
            **ANY,
            "inline": {
                "type": "object",
                "properties": {
                    **properties,
                    "receipt": {"type": "object", "properties": {"url": {}, "date": {}}},
                },
            },
        }
        desk.approve(20, shown={"receipt": {"url": "x", "date": "y"}})
        desk.decide(38, MISSING, shown={"receipt": {}})
        [found] = desk.suggested(definition)
        assert found["action"]["changes"][0]["add"]["if_empty"] == "request.receipt"
        self._check(desk, 2, "approve")
        [found] = desk.suggested(definition)
        assert found["action"] is None and "empty_field" not in found["evidence"]

    def test_without_random_checks(self, desk: Desk) -> None:
        [found] = desk.suggested(check_share=0)
        assert found["detail"].endswith("Then nobody is asked about them.")

    def test_it_is_not_suggested_again_after_wrong_checks(self, desk: Desk) -> None:
        self._check(desk, 7, "reject")
        self._check(desk, 2, "approve")
        found = desk.suggested(_workflow(), limit_share=0.8)
        assert [r["action"] for r in found] == [None]
        assert "empty_field" not in found[0]["evidence"]
