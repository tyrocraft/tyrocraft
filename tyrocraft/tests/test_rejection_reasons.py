"""Tests for reasons for rejection: counted without a model, and lists to choose them from."""

import copy
import json
from typing import Any, Dict, List, Optional

import pytest

from tyrocraft.core import (
    EscalationStore,
    NoSQLEngine,
    SQLiteEngine,
    TinyDBEngine,
    WorkflowStatusLogger,
)
from tyrocraft.core.recommendations import (
    accept_recommendation,
    dismiss_recommendation,
    recommendation_item,
    recommendations,
    refresh_recommendations,
)
from tyrocraft.core.rejection_reasons import DEFAULT_REASONS, reasons_schema
from tyrocraft.core.workflow_validator import WorkflowValidator

ANY = {"source_type": "inline", "inline": {"type": "object"}}
LIST = {"source_type": "inline", "inline": reasons_schema(["Receipt is missing", "Too expensive"])}
TYPED = {"type": "object", "properties": {"reason": {"type": "string"}, "by": {"type": "string"}}}
APPROVE = {"id": "approve", "label": "Approve", "outcome": "continue"}
REJECT = {"id": "reject", "label": "Reject", "outcome": "fail"}


def _workflow(*actions: Dict[str, Any], **human: Any) -> Dict[str, Any]:
    offered = actions or (APPROVE, {**REJECT, "response_schema": LIST})
    return {
        "workflow_id": "expenses",
        "workflow_name": "Expenses",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": ANY},
        "workflow_output": {"schema": ANY},
        "nodes": [
            {
                "node_id": "ask",
                "node_type": "human",
                "name": "Ask",
                "dependencies": [],
                "input_mapping": {"request": {"from": "workflow_input"}},
                "human_config": {"title": "Approve it", "actions": list(offered), **human},
            }
        ],
    }


class Desk:
    """People who approve and reject."""

    def __init__(self, store: Optional[NoSQLEngine] = None) -> None:
        self.status = WorkflowStatusLogger(store=store or TinyDBEngine(":memory:"))
        self.escalations = EscalationStore(self.status.store)
        self._runs = 0

    def decide(
        self,
        count: int,
        response: Any = None,
        action: str = "reject",
        outcome: str = "fail",
        shown: Any = None,
    ) -> None:
        for _ in range(count):
            self._runs += 1
            choice: Dict[str, Any] = {"id": action, "outcome": outcome}
            if response is not None:
                choice["response_schema"] = {}
            asked = self.escalations.create(
                "human_task",
                "Approve it",
                [choice],
                run_id=f"run-{self._runs}",
                workflow_id="expenses",
                node_id="ask",
                context={"request": {"amount": 5, "receipt": "a.pdf"} if shown is None else shown},
            )
            who = ["ada", "bo"][self._runs % 2]
            self.escalations.resolve(asked.escalation_id, action, response, who)

    def approve(self, count: int, **more: Any) -> None:
        self.decide(count, action="approve", outcome="continue", **more)

    def suggested(self, definition: Any = None, **options: Any) -> List[Dict[str, Any]]:
        definition = definition or _workflow()
        found = recommendations(self.status, "expenses", definition=definition, **options)
        return [r for r in found if r["kind"] == "reason"]


@pytest.fixture
def desk() -> Desk:
    return Desk()


MISSING = {"reason": "Receipt is missing"}


class TestReasons:
    def test_a_frequent_reason(self, desk: Desk) -> None:
        desk.approve(28)
        desk.decide(12, MISSING)
        [found] = desk.suggested()
        assert found["node_id"] == "ask" and found["action"] is None
        assert found["title"] == "Check for “Receipt is missing” before asking at ask"
        assert "12 of 40 decisions at ask (30%) were rejections" in found["detail"]
        assert "by 2 people" in found["detail"] and "empty" not in found["detail"]
        assert found["value"] == 0.3
        evidence = found["evidence"]
        assert (evidence["cases"], evidence["decisions"], evidence["people"]) == (12, 40, 2)
        assert evidence["needs"] == (
            "10 rejections for the same reason, and 20% of all decisions at the step"
        )
        assert len(evidence["exceptions"]) == 12
        assert set(evidence["exceptions"][0]) == {"run_id", "escalation_id"}

    @pytest.mark.parametrize(
        "rejected, approved, options, count",
        [
            (9, 0, {}, 0),
            (10, 40, {}, 1),
            (10, 41, {}, 0),
            (9, 0, {"reason_cases": 9}, 1),
            (10, 90, {"reason_share": 0.1}, 1),
            (1, 0, {"reason_cases": 0}, 1),
        ],
    )
    def test_thresholds(
        self, desk: Desk, rejected: int, approved: int, options: Any, count: int
    ) -> None:
        desk.approve(approved)
        desk.decide(rejected, MISSING)
        assert len(desk.suggested(**options)) == count

    def test_each_frequent_reason(self, desk: Desk) -> None:
        desk.decide(10, {"reason": "Too expensive"})
        desk.decide(20, MISSING)
        found = desk.suggested()
        assert [r["evidence"]["reason"] for r in found] == ["Receipt is missing", "Too expensive"]
        assert len({r["id"] for r in found}) == 2

    def test_typed_reasons_are_equal_whatever_their_case_and_spaces(self, desk: Desk) -> None:
        for text in ("no receipt", "No  receipt", " NO RECEIPT "):
            desk.decide(4, {"reason": text})
        desk.decide(5, {"reason": "no receipt!"})
        assert [r["evidence"]["cases"] for r in desk.suggested()] == [12]

    def test_other_counts_what_was_typed_with_it(self, desk: Desk) -> None:
        desk.decide(12, {"reason": "Other"})
        assert desk.suggested() == []
        desk.decide(12, {"reason": "Other", "note": "Duplicate"})
        assert [r["evidence"]["reason"] for r in desk.suggested()] == ["Duplicate"]

    def test_a_long_reason_is_cut(self, desk: Desk) -> None:
        desk.decide(10, {"reason": "x" * 500})
        [found] = desk.suggested()
        assert found["evidence"]["reason"] == "x" * 99 + "…"
        assert "x" * 100 not in found["id"] + found["title"] + found["detail"]

    def test_a_rejection_that_lets_the_run_go_on(self, desk: Desk) -> None:
        desk.decide(10, MISSING, outcome="continue")
        assert len(desk.suggested()) == 1

    def test_reasons_of_other_actions_do_not_count(self, desk: Desk) -> None:
        desk.decide(20, MISSING, action="edit", outcome="continue")
        assert desk.suggested() == []

    def test_a_reason_that_people_were_shown_is_none(self, desk: Desk) -> None:
        definition = _workflow()
        definition["nodes"][0]["input_mapping"]["reason"] = {"from": "workflow_input.reason"}
        desk.decide(20, MISSING)
        assert desk.suggested(definition) == []

    def test_timeouts_do_not_count(self, desk: Desk) -> None:
        for i in range(20):
            asked = desk.escalations.create(
                "human_task",
                "Approve it",
                [REJECT],
                run_id=f"run-{i}",
                workflow_id="expenses",
                node_id="ask",
                timeout_seconds=0.0001,
                on_timeout="reject",
            )
            desk.escalations.wait(asked.escalation_id)
        assert desk.suggested(_workflow(APPROVE, REJECT)) == []

    @pytest.mark.parametrize(
        "definition, count",
        [
            (_workflow(suggest_changes=False), 0),
            (_workflow({**APPROVE, "approves": ["pay"]}, REJECT), 0),
            (_workflow({**APPROVE, "approves": ["pay"]}, REJECT, suggest_changes=True), 2),
        ],
    )
    def test_opting_out_and_in(self, desk: Desk, definition: Any, count: int) -> None:
        desk.decide(20, MISSING)
        assert len(desk.suggested(definition)) == count

    def test_a_broken_node_does_not_hide_the_rest(self, desk: Desk) -> None:
        desk.decide(10, MISSING)
        definition = _workflow()
        broken = {**definition["nodes"][0], "input_mapping": 3}
        definition["nodes"].insert(0, broken)
        assert len(desk.suggested(definition)) == 1

    def test_the_last_decisions_on_sqlite(self, tmp_path: Any) -> None:
        desk = Desk(SQLiteEngine(str(tmp_path / "status.sqlite")))
        desk.decide(20, MISSING)
        desk.approve(20)
        assert desk.suggested(last=20) == []
        assert len(desk.suggested(last=None)) == 1
        desk.status.store.close()


class TestEmptyFields:
    @pytest.mark.parametrize("empty", [None, "", "  ", [], {}])
    def test_the_field_that_was_empty(self, desk: Desk, empty: Any) -> None:
        desk.approve(28, shown={"amount": 7, "receipt": "a.pdf", "cost_center": None})
        desk.decide(12, MISSING, shown={"amount": 9, "receipt": empty, "cost_center": None})
        [found] = desk.suggested()
        assert found["evidence"]["empty_field"] == "request.receipt"
        assert (
            "In all of them the field request.receipt was empty, and in none of the other 28"
            in (found["detail"])
        )
        assert "a.pdf" not in json.dumps(found)

    def test_a_missing_field_is_empty(self, desk: Desk) -> None:
        desk.approve(20)
        desk.decide(12, MISSING, shown={"amount": 9})
        desk.decide(3, MISSING)
        [found] = desk.suggested()
        assert "In 12 of them the field request.receipt was empty" in found["detail"]

    def test_a_field_that_is_often_empty_says_nothing(self, desk: Desk) -> None:
        desk.approve(2, shown={"amount": 7})
        desk.approve(20)
        desk.decide(12, MISSING, shown={"amount": 9})
        [found] = desk.suggested()
        assert "empty_field" not in found["evidence"]
        [found] = desk.suggested(limit_share=0.8)
        assert "and in 2 of the other 22" in found["detail"]


class TestListOfReasons:
    def test_it_is_offered_where_people_often_reject(self, desk: Desk) -> None:
        definition = _workflow(APPROVE, REJECT)
        desk.approve(30)
        desk.decide(10)
        [found] = desk.suggested(definition)
        assert found["id"] == "reason:ask:list"
        assert "10 of 40 decisions at ask (25%) were rejections" in found["detail"]
        [change] = found["action"]["changes"]
        assert (change["node_id"], change["path"]) == ("ask", "human_config.actions")
        changed = copy.deepcopy(definition)
        changed["nodes"][0]["human_config"]["actions"] = change["value"]
        assert WorkflowValidator().validate(changed) == (True, [])
        approve, reject = change["value"]
        assert approve == APPROVE
        reasons = reject["response_schema"]["inline"]["properties"]["reason"]["enum"]
        assert reasons == [*DEFAULT_REASONS, "Other"]
        assert desk.suggested(changed) == []
        assert "response_schema" not in REJECT

    def test_it_starts_with_the_typed_reasons_that_were_found(self, desk: Desk) -> None:
        desk.decide(10, {"reason": "Duplicate"})
        form = {"source_type": "inline", "inline": TYPED}
        definition = _workflow(APPROVE, {**REJECT, "response_schema": form})
        reason, offered = desk.suggested(definition)
        assert reason["evidence"]["reason"] == "Duplicate"
        extended = offered["action"]["changes"][0]["value"][1]["response_schema"]["inline"]
        assert extended["properties"]["reason"]["enum"][0] == "Duplicate"
        assert extended["required"] == ["reason"] and "by" in extended["properties"]
        assert "enum" not in TYPED["properties"]["reason"]  # type: ignore[index]

    def test_not_for_few_rejections_or_a_form_in_a_file(self, desk: Desk) -> None:
        desk.decide(9)
        assert desk.suggested(_workflow(APPROVE, REJECT)) == []
        desk.decide(9)
        form = {"source_type": "file", "file_path": "reasons.json"}
        assert desk.suggested(_workflow(APPROVE, {**REJECT, "response_schema": form})) == []


def test_in_the_inbox(desk: Desk) -> None:
    """Refreshed, dismissed and applied like the other kinds."""
    desk.decide(10, MISSING)
    desk.decide(10, {"reason": "Too expensive"})

    def waiting() -> List[str]:
        refresh_recommendations(desk.status, "expenses", definition=_workflow())
        item = recommendation_item(desk.status, "expenses")
        return [r.id for r in item.recommendations] if item else []

    first, second = waiting()
    dismiss_recommendation(desk.status, "expenses", first, "ada")
    assert waiting() == [second]
    accept_recommendation(desk.status, "expenses", second, "ada")
    assert waiting() == []
