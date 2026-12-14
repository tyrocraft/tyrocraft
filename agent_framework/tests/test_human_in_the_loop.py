"""Tests for human nodes in the engine (node_type "human", #173)."""

import copy
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.dry_run import DryRunClient
from agent_framework.visualization import node_status, to_graph

SKELETON = Path(__file__).resolve().parents[1] / "studio" / "static" / "new_workflow.json"

APPROVE: Dict[str, Any] = {
    "node_id": "approve",
    "node_type": "human",
    "name": "Approve",
    "dependencies": ["first_task"],
    "input_mapping": {"result": {"from": "first_task.output.result"}},
    "human_config": {
        "title": "Approve the result",
        "message": "Check it.",
        "actions": [
            {"id": "ok", "label": "OK", "outcome": "continue"},
            {
                "id": "edit",
                "label": "Edit",
                "outcome": "continue",
                "response_schema": {
                    "source_type": "inline",
                    "inline": {
                        "type": "object",
                        "required": ["result"],
                        "properties": {"result": {"type": "string"}},
                    },
                },
            },
            {"id": "skip_it", "label": "Skip", "outcome": "skip"},
            {"id": "no", "label": "Reject", "outcome": "fail"},
        ],
    },
}


class SchemaClient:
    """Answers every task node with a minimal valid output, like a dry run, but is a
    real client to the engine: human nodes ask people."""

    def __init__(self) -> None:
        self.chat = DryRunClient().chat


def _workflow(**human: Any) -> Dict[str, Any]:
    """The New skeleton (one task) followed by a human node, which gives the output."""
    workflow = json.loads(SKELETON.read_text(encoding="utf-8"))
    workflow["nodes"][0]["output_mapping"] = {}
    node = copy.deepcopy(APPROVE)
    node["output_mapping"] = {"is_workflow_output": True}
    node["human_config"].update(human)
    workflow["nodes"].append(node)
    return workflow


class Harness:
    """An engine with an escalation store, and a person answering from another thread."""

    def __init__(self, workflow: Dict[str, Any]):
        self.workflow = workflow
        self.store = TinyDBEngine(":memory:")
        self.escalations = EscalationStore(self.store, poll_seconds=0.02)
        self.status = WorkflowStatusLogger(store=self.store)
        self.engine = WorkflowEngine(
            llm_client=SchemaClient(),
            default_model="m",
            status_logger=self.status,
            escalations=self.escalations,
        )
        self.seen: List[Dict[str, Any]] = []  # escalations, as the person saw them

    def answer(
        self, *answers: Callable[[Dict[str, Any]], None], delay: float = 0.0
    ) -> threading.Thread:
        """Answer the next open escalations in turn (each callable gets the escalation)."""

        def person() -> None:
            for answer in answers:
                deadline = time.time() + 10
                while True:
                    open_ = self.escalations.query(status="open")
                    if open_:
                        break
                    assert time.time() < deadline, "no escalation was opened"
                    time.sleep(0.01)
                escalation = open_[0]
                self.seen.append({**escalation, "run_status": self.status.query()[0]["status"]})
                time.sleep(delay)
                answer(escalation)

        thread = threading.Thread(target=person, daemon=True)
        thread.start()
        return thread

    def take(self, action: str, response: Any = None) -> Callable[[Dict[str, Any]], None]:
        return lambda e: self.escalations.resolve(
            e["escalation_id"], action, response, responder="alex"
        )

    def run(self, workflow_input: Optional[Dict[str, Any]] = None) -> Any:
        example = self.workflow["workflow_input"]["examples"][0]
        return self.engine.execute(self.workflow, workflow_input or example)


def test_continue_outputs_the_action_response_and_responder() -> None:
    harness = Harness(_workflow())
    harness.answer(harness.take("edit", {"result": "better"}))

    result = harness.run()

    assert result.success, result.error
    assert result.output == {
        "action": "edit",
        "response": {"result": "better"},
        "responder": "alex",
    }
    seen = harness.seen[0]
    assert seen["run_status"] == "suspended"
    assert seen["context"] == {"result": "x"}  # the node's mapped input
    assert (seen["title"], seen["node_id"], seen["kind"]) == (
        "Approve the result",
        "approve",
        "human_task",
    )
    run = harness.status.query()[0]
    assert run["status"] == "succeeded"
    assert node_status(harness.status.get_run(run["run_id"])["nodes"])["approve"] == "succeeded"  # type: ignore[index]


def test_a_conditional_branches_on_the_chosen_action() -> None:
    workflow = _workflow()
    workflow["nodes"][1]["output_mapping"] = {}
    task = copy.deepcopy(workflow["nodes"][0])
    for node_id in ("send", "discard"):
        workflow["nodes"].append(
            {
                **copy.deepcopy(task),
                "node_id": node_id,
                "name": node_id,
                "dependencies": [],
                "output_mapping": {"is_workflow_output": True},
            }
        )
    workflow["nodes"].append(
        {
            "node_id": "decide",
            "node_type": "conditional",
            "dependencies": ["approve"],
            "conditional_config": {
                "condition": "approve.output.action == 'ok'",
                "if_true": "send",
                "if_false": "discard",
            },
        }
    )
    harness = Harness(workflow)
    harness.answer(harness.take("ok"))

    result = harness.run()

    assert result.success, result.error
    ran = {n["node_id"] for n in harness.status.get_run(result.metadata["run_id"])["nodes"]}  # type: ignore[index]
    assert "send" in ran and "discard" not in ran


def test_fail_is_not_retried_and_its_error_handling_applies() -> None:
    workflow = _workflow()
    workflow["nodes"][1]["error_handling"] = {"strategy": "fallback", "fallback_node": "manual"}
    manual = copy.deepcopy(workflow["nodes"][0])
    manual.update(node_id="manual", name="Manual", dependencies=[])
    workflow["nodes"].append(manual)
    harness = Harness(workflow)
    harness.answer(harness.take("no"))

    result = harness.run()

    assert result.success, result.error
    assert len(harness.escalations.query()) == 1  # asked once, not retried
    assert result.node_results["approve"].metadata.get("fallback_used") is True


def test_skip_skips_the_node() -> None:
    harness = Harness(_workflow())
    harness.answer(harness.take("skip_it"))

    result = harness.run()

    assert result.success, result.error
    run_id = result.metadata["run_id"]
    nodes = harness.status.get_run(run_id)["nodes"]  # type: ignore[index]
    assert {n["node_id"]: n["status"] for n in nodes}["approve"] == "skipped"


def test_waiting_does_not_count_against_the_workflow_timeout() -> None:
    workflow = _workflow()
    workflow["global_config"] = {"workflow_timeout": {"timeout_seconds": 0.5}}
    harness = Harness(workflow)
    harness.answer(harness.take("ok"), delay=1.0)

    result = harness.run()

    assert result.success, result.error


def test_timeout_takes_the_on_timeout_action() -> None:
    harness = Harness(_workflow(timeout_seconds=0.1, on_timeout="ok"))

    result = harness.run()

    assert result.success, result.error
    assert result.output["responder"] == "timeout"
    assert harness.escalations.query()[0]["status"] == "expired"


def test_cancelling_a_suspended_run() -> None:
    workflow = _workflow()
    after = copy.deepcopy(workflow["nodes"][0])
    after.update(node_id="after", name="After", dependencies=["approve"])
    workflow["nodes"].append(after)
    harness = Harness(workflow)
    harness.answer(lambda e: harness.escalations.cancel_run(e["run_id"], "kim"))

    result = harness.run()

    assert not result.success
    assert result.metadata.get("cancelled") is True
    assert "Cancelled by kim" in (result.error or "")
    run = harness.status.query()[0]
    assert run["status"] == "cancelled"
    assert "after" not in {n["node_id"] for n in harness.status.get_run(run["run_id"])["nodes"]}  # type: ignore[index]
    assert harness.escalations.query()[0]["status"] == "cancelled"


def test_a_cancel_request_stops_the_run_before_the_next_node() -> None:
    workflow = _workflow()
    harness = Harness(workflow)
    # Cancel as soon as the run is recorded: no node starts
    started = harness.status.workflow_started

    def cancel_on_start(run_id: str, definition: Dict[str, Any]) -> None:
        started(run_id, definition)
        harness.escalations.cancel_run(run_id, "kim")

    harness.status.workflow_started = cancel_on_start  # type: ignore[method-assign]

    result = harness.run()

    assert result.metadata.get("cancelled") is True
    assert harness.status.get_run(result.metadata["run_id"])["nodes"] == []  # type: ignore[index]


def test_a_human_node_in_a_loop_asks_once_per_item() -> None:
    workflow = _workflow()
    workflow["workflow_input"]["schema"]["inline"]["properties"]["items"] = {
        "type": "array",
        "items": {"type": "string"},
    }
    workflow["workflow_input"]["examples"][0]["items"] = ["a", "b"]
    approve = workflow["nodes"][1]
    approve.update(dependencies=[], output_mapping={})
    approve["input_mapping"] = {"item": {"from": "per_item_current_item.output"}}
    workflow["nodes"].append(
        {
            "node_id": "per_item",
            "node_type": "loop",
            "dependencies": ["first_task"],
            "output_mapping": {"is_workflow_output": True},
            "loop_config": {
                "condition_type": "for_each",
                "iterate_over": "workflow_input.items",
                "max_iterations": 5,
                "loop_body": ["approve"],
            },
        }
    )
    harness = Harness(workflow)
    harness.answer(harness.take("ok"), harness.take("ok"))

    result = harness.run()

    assert result.success, result.error
    assert [e["context"] for e in harness.seen] == [{"item": "a"}, {"item": "b"}]


def test_dry_run_takes_the_first_action_without_asking() -> None:
    workflow = _workflow()
    workflow["nodes"][1]["human_config"]["actions"].reverse()  # "no" (fail) is last; first: no
    workflow["nodes"][1]["human_config"]["actions"].insert(
        0, workflow["nodes"][1]["human_config"]["actions"].pop(2)
    )  # first: "edit", with a response schema
    engine = WorkflowEngine(llm_client=DryRunClient(), default_model="dry-run")

    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])

    assert result.success, result.error
    assert result.output == {"action": "edit", "response": {"result": "x"}, "responder": "dry-run"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda n: n.pop("human_config"), "is missing human_config"),
        (
            lambda n: n["human_config"]["actions"].append(n["human_config"]["actions"][0]),
            "duplicate action IDs",
        ),
        (lambda n: n["human_config"].update(timeout_seconds=5), "together"),
        (
            lambda n: n["human_config"].update(timeout_seconds=5, on_timeout="maybe"),
            "is not one of its actions",
        ),
        (
            lambda n: n["human_config"]["actions"][1]["response_schema"].update(
                inline={"type": "nope"}
            ),
            "not a valid JSON Schema",
        ),
    ],
)
def test_validation_of_human_nodes(change: Callable[[Dict[str, Any]], Any], message: str) -> None:
    workflow = _workflow()
    change(workflow["nodes"][1])
    engine = WorkflowEngine(llm_client=DryRunClient())

    valid, errors = engine.validate(workflow)

    assert not valid
    assert any(message in error for error in errors), errors


def test_human_config_only_on_human_nodes_and_runs_need_a_store() -> None:
    workflow = _workflow()
    workflow["nodes"][0]["human_config"] = copy.deepcopy(APPROVE["human_config"])
    assert any(
        "is not a human node" in e
        for e in WorkflowEngine(llm_client=DryRunClient()).validate(workflow)[1]
    )

    workflow = _workflow()
    without_store = WorkflowEngine(llm_client=SchemaClient())
    message = (
        "Human node 'approve' needs an escalation store: "
        "WorkflowEngine(..., escalations=EscalationStore(store))"
    )
    assert without_store.validate(workflow) == (True, [])  # the definition is fine
    assert without_store.preflight(workflow, workflow["workflow_input"]["examples"][0]) == [message]
    result = without_store.execute(workflow, workflow["workflow_input"]["examples"][0])
    assert not result.success and message in (result.error or "")


def test_graph_draws_a_user_task_and_the_waiting_status() -> None:
    graph = to_graph(_workflow(), {"approve": "waiting"})
    approve = next(n for n in graph["nodes"] if n["id"] == "approve")
    assert (approve["kind"], approve["marker"], approve["status"]) == ("task", "👤", "waiting")
    assert node_status(
        [{"node_id": "a", "status": "waiting"}, {"node_id": "a", "status": "running"}]
    ) == {"a": "waiting"}
