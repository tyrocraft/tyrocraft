"""Tests for human nodes in the engine (node_type "human", #173)."""

import copy
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from agent_framework.core import NodeMemory, WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.escalations import EscalationStore, EscalationValidationError
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.dry_run import DryRunClient
from agent_framework.tests.records import plain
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
                    open_ = plain(self.escalations.query(status="open"))
                    run_status = plain(self.status.query())[0]["status"] if open_ else None
                    if run_status == "suspended":  # set just after the escalation opens
                        break
                    assert time.time() < deadline, "no escalation was opened"
                    time.sleep(0.01)
                escalation = open_[0]
                self.seen.append({**escalation, "run_status": run_status})
                time.sleep(delay)
                answer(escalation)

        thread = threading.Thread(target=person, daemon=True)
        thread.start()
        return thread

    def take(self, action: str, response: Any = None) -> Callable[[Dict[str, Any]], None]:
        return lambda e: plain(
            self.escalations.resolve(e["escalation_id"], action, response, responder="alex")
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
    run = plain(harness.status.query())[0]
    assert run["status"] == "succeeded"
    assert (
        node_status(plain(harness.status.get_run(run["run_id"]))["nodes"])["approve"] == "succeeded"
    )  # type: ignore[index]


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
    ran = {n["node_id"] for n in plain(harness.status.get_run(result.metadata["run_id"]))["nodes"]}  # type: ignore[index]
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
    assert len(plain(harness.escalations.query())) == 1  # asked once, not retried
    assert result.node_results["approve"].metadata.get("fallback_used") is True


def test_skip_skips_the_node() -> None:
    harness = Harness(_workflow())
    harness.answer(harness.take("skip_it"))

    result = harness.run()

    assert result.success, result.error
    run_id = result.metadata["run_id"]
    nodes = plain(harness.status.get_run(run_id))["nodes"]  # type: ignore[index]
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
    assert plain(harness.escalations.query())[0]["status"] == "expired"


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
    run = plain(harness.status.query())[0]
    assert run["status"] == "cancelled"
    assert "after" not in {
        n["node_id"] for n in plain(harness.status.get_run(run["run_id"]))["nodes"]
    }  # type: ignore[index]
    assert plain(harness.escalations.query())[0]["status"] == "cancelled"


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
    assert plain(harness.status.get_run(result.metadata["run_id"]))["nodes"] == []  # type: ignore[index]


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
        (lambda n: n["human_config"].update(presentation="bubbles"), "is not one of"),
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


# ------------------------------------------------------------ escalate on failure (phase 2)


class FlakyClient:
    """Answers like a dry run, except that the first ``failures`` requests fail, and so
    does every request whose prompt lacks ``needs`` (a reviewer's note)."""

    def __init__(self, failures: int = 99, needs: Optional[str] = None):
        self.failures = failures
        self.needs = needs
        self.prompts: List[str] = []
        self.chat = type("Chat", (), {"completions": self})()

    def create(self, **request: Any) -> Any:
        prompt = request["messages"][0]["content"]
        self.prompts.append(prompt)
        if self.needs is not None and self.needs in prompt:
            return DryRunClient().chat.completions.create(**request)
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("LLM endpoint unreachable")
        return DryRunClient().chat.completions.create(**request)


def _failing_workflow(**escalation: Any) -> Dict[str, Any]:
    """The New skeleton: its one task escalates to a person when it fails."""
    workflow = json.loads(SKELETON.read_text(encoding="utf-8"))
    workflow["nodes"][0]["error_handling"] = {
        "strategy": "escalate",
        "max_retries": 0,
        "escalation_handler": "notify",
        "wait_for_human": True,
        **({"escalation": escalation} if escalation else {}),
    }
    return workflow


class FailureHarness(Harness):
    def __init__(
        self, workflow: Dict[str, Any], client: FlakyClient, memory: Optional[NodeMemory] = None
    ):
        super().__init__(workflow)
        self.client = client
        self.notified: List[Dict[str, Any]] = []
        self.engine = WorkflowEngine(
            llm_client=client,
            default_model="m",
            status_logger=self.status,
            escalations=self.escalations,
            memory=memory,
        )
        self.engine.register_escalation_handler("notify", self.notified.append)


def test_retry_with_a_note_adds_it_to_the_prompt() -> None:
    client = FlakyClient(needs="Use the backup plan")
    harness = FailureHarness(_failing_workflow(), client)
    harness.answer(harness.take("retry", {"note": "Use the backup plan"}))

    result = harness.run()

    assert result.success, result.error
    assert result.output == {"result": "x"}
    assert "## Reviewer Note\n\nUse the backup plan" in client.prompts[-1]
    escalation = harness.seen[0]
    assert (escalation["kind"], escalation["title"]) == ("node_failure", "Node 'first_task' failed")
    assert escalation["context"]["error_type"] == "NodeExecutionError"
    assert [a["id"] for a in escalation["actions"]] == ["retry", "provide_output", "skip", "fail"]
    assert harness.notified[0]["node_id"] == "first_task"  # the handler still notifies first
    assert result.node_results["first_task"].metadata["human_retries"] == 1


@pytest.mark.parametrize("learns", [True, False])
def test_what_a_person_did_for_a_failed_node_is_proposed_as_a_lesson(learns: bool) -> None:
    workflow = _failing_workflow()
    workflow.setdefault("global_config", {})["memory"] = {
        "learn_from_people": learns,
        "control_share": 0,  # always told its lessons
    }
    memory = NodeMemory()
    note = {"note": "Use the backup plan"}
    for answer in (("retry", note), ("provide_output", {"result": "good"})):
        harness = FailureHarness(workflow, FlakyClient(needs="Use the backup plan"), memory)
        harness.answer(harness.take(*answer))
        assert harness.run().success

    found = {m["lesson"]: m for m in memory.lessons()}
    example = 'Example of a correct output, provided by a person: {"result": "good"}'
    assert set(found) == ({"Use the backup plan", example} if learns else set())
    if not learns:
        return
    assert {m["status"] for m in found.values()} == {"proposed"}
    client = FlakyClient(failures=0)
    assert FailureHarness(workflow, client, memory).run().success
    assert "backup plan" not in client.prompts[0]  # not before a person approved it
    memory.review(found["Use the backup plan"]["lesson_id"], approve=True)
    assert FailureHarness(workflow, client, memory).run().success
    assert "- Use the backup plan" in client.prompts[1] and example not in client.prompts[1]


def test_a_note_that_did_not_help_is_not_proposed() -> None:
    workflow = _failing_workflow()
    workflow.setdefault("global_config", {})["memory"] = {"learn_from_people": True}
    memory = NodeMemory()
    harness = FailureHarness(workflow, FlakyClient(), memory)
    harness.answer(harness.take("retry", {"note": "Try harder"}), harness.take("fail"))
    assert not harness.run().success
    assert memory.lessons() == []


REASON = {
    "source_type": "inline",
    "inline": {"type": ["object", "null"], "properties": {"reason": {"type": "string"}}},
}
EDITED = "People often correct `result` before it is used: check it with extra care."


def _answered(memory: NodeMemory, action: str, response: Any = None, **settings: Any) -> None:
    """Run a task and the human node after it, which a person answers."""
    workflow = _workflow()
    workflow["nodes"][1]["human_config"]["actions"][-1]["response_schema"] = REASON
    workflow["global_config"] = {"memory": {"learn_from_people": True, **settings}}
    harness = FailureHarness(workflow, FlakyClient(failures=0), memory)
    harness.answer(harness.take(action, response))
    harness.run()


def test_the_reason_of_a_rejection_is_proposed_for_the_node_that_wrote_the_draft() -> None:
    memory = NodeMemory()
    _answered(memory, "no", {"reason": "Never promise a refund"})
    [lesson] = memory.lessons()
    assert (lesson["node_id"], lesson["lesson"]) == ("first_task", "Never promise a refund")
    assert (lesson["status"], lesson["proposed_by"]) == ("proposed", "alex")


def test_a_field_edited_in_three_runs_is_proposed_without_its_values() -> None:
    memory = NodeMemory()
    for value in ("better", "best"):
        _answered(memory, "edit", {"result": value})
    _answered(memory, "edit", {"result": "x"})  # as the model wrote it: no edit
    assert memory.lessons() == []
    _answered(memory, "edit", {"result": "finest"})
    [lesson] = memory.lessons()
    assert (lesson["node_id"], lesson["lesson"], lesson["status"]) == (
        "first_task",
        EDITED,
        "proposed",
    )
    memory.review(lesson["lesson_id"], approve=False)
    _answered(memory, "edit", {"result": "other"})
    assert [m["status"] for m in memory.lessons()] == ["rejected"]


@pytest.mark.parametrize(
    "action, response, settings",
    [
        ("no", {"reason": "Too long"}, {"learn_from_people": False}),
        ("no", {"reason": "Too long"}, {"enabled": False}),
        ("no", {"reason": "  "}, {}),
        ("no", None, {}),
        ("ok", None, {}),
    ],
)
def test_an_answer_that_teaches_nothing(action: str, response: Any, settings: Any) -> None:
    memory = NodeMemory()
    _answered(memory, action, response, **settings)
    assert memory.lessons() == []


def test_a_failing_memory_does_not_fail_the_human_node(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(NodeMemory, "propose_from_human_node", broken)
    workflow = _workflow()
    workflow["global_config"] = {"memory": {"learn_from_people": True}}
    harness = FailureHarness(workflow, FlakyClient(failures=0), NodeMemory())
    harness.answer(harness.take("edit", {"result": "better"}))
    assert harness.run().success


def test_a_failed_retry_asks_again() -> None:
    harness = FailureHarness(_failing_workflow(), FlakyClient())
    harness.answer(harness.take("retry"), harness.take("fail"))

    result = harness.run()

    assert not result.success
    assert len(plain(harness.escalations.query())) == 2
    assert harness.seen[1]["context"]["attempts"] == 2


def test_provide_output_is_checked_against_the_output_schema() -> None:
    harness = FailureHarness(_failing_workflow(), FlakyClient())
    rejected: List[str] = []

    def provide(escalation: Dict[str, Any]) -> None:
        try:
            plain(
                harness.escalations.resolve(
                    escalation["escalation_id"], "provide_output", {"wrong": 1}, responder="alex"
                )
            )
        except EscalationValidationError as e:
            rejected.extend(e.errors)
        plain(
            harness.escalations.resolve(
                escalation["escalation_id"],
                "provide_output",
                {"result": "by hand"},
                responder="alex",
            )
        )

    harness.answer(provide)

    result = harness.run()

    assert result.success, result.error
    assert result.output == {"result": "by hand"}
    assert any("result" in error for error in rejected)
    assert result.node_results["first_task"].metadata["output_provided_by"] == "alex"


def test_skip_and_a_restricted_set_of_actions_with_a_timeout() -> None:
    harness = FailureHarness(
        _failing_workflow(actions=["skip", "fail"], timeout_seconds=0.1, on_timeout="skip"),
        FlakyClient(),
    )

    result = harness.run()

    assert result.success, result.error
    [escalation] = plain(harness.escalations.query())
    assert [a["id"] for a in escalation["actions"]] == ["skip", "fail"]
    assert escalation["status"] == "expired"
    nodes = plain(harness.status.get_run(result.metadata["run_id"]))["nodes"]  # type: ignore[index]
    assert nodes[0]["status"] == "skipped"


def test_without_wait_for_human_a_failure_still_fails_at_once() -> None:
    workflow = _failing_workflow()
    del workflow["nodes"][0]["error_handling"]["wait_for_human"]
    harness = FailureHarness(workflow, FlakyClient())

    result = harness.run()

    assert not result.success
    assert plain(harness.escalations.query()) == []
    assert len(harness.notified) == 1


def test_a_dry_run_does_not_wait_on_a_failure() -> None:
    workflow = _failing_workflow()
    del workflow["nodes"][0]["error_handling"]["escalation_handler"]
    workflow["nodes"][0]["input_mapping"]["text"]["from"] = "workflow_input.missing"

    result = WorkflowEngine(llm_client=DryRunClient(), default_model="d").execute(
        workflow, workflow["workflow_input"]["examples"][0]
    )

    assert not result.success  # failed as without wait_for_human


@pytest.mark.parametrize(
    ("handling", "message"),
    [
        ({"strategy": "retry", "wait_for_human": True}, "need strategy 'escalate'"),
        ({"strategy": "escalate", "escalation": {"title": "t"}}, "needs wait_for_human true"),
        (
            {"strategy": "escalate", "wait_for_human": True, "escalation": {"timeout_seconds": 5}},
            "together",
        ),
        (
            {
                "strategy": "escalate",
                "wait_for_human": True,
                "escalation": {"actions": ["fail"], "timeout_seconds": 5, "on_timeout": "skip"},
            },
            "is not one of its actions",
        ),
    ],
)
def test_validation_of_wait_for_human(handling: Dict[str, Any], message: str) -> None:
    workflow = json.loads(SKELETON.read_text(encoding="utf-8"))
    workflow["nodes"][0]["error_handling"] = handling

    valid, errors = WorkflowEngine(llm_client=DryRunClient()).validate(workflow)

    assert not valid
    assert any(message in error for error in errors), errors


def test_wait_for_human_needs_a_store_to_run() -> None:
    workflow = _failing_workflow()
    del workflow["nodes"][0]["error_handling"]["escalation_handler"]
    engine = WorkflowEngine(llm_client=SchemaClient())

    errors = engine.preflight(workflow, workflow["workflow_input"]["examples"][0])

    assert errors == [
        "Node 'first_task' error_handling waits for a person (wait_for_human) and needs an "
        "escalation store: WorkflowEngine(..., escalations=EscalationStore(store))"
    ]


def test_a_resumed_run_reuses_its_kept_escalation_whatever_its_title() -> None:
    """A kept escalation is matched by the node's checkpoint path and kind (#306):
    a title built from LLM output may differ on the rerun."""
    harness = Harness(_workflow(timeout_seconds=5, on_timeout="no"))  # no hang if not reused
    lost = harness.escalations.create(
        "human_task",
        "Approve yesterday's result",  # the lost attempt's title
        APPROVE["human_config"]["actions"],
        run_id="r1",
        node_id="approve",
        node_run_id="lost",
    ).escalation_id
    plain(harness.escalations.resolve(lost, "ok", responder="alex"))
    harness.escalations.keep_for_resume("r1", ["lost"], "worker")

    example = harness.workflow["workflow_input"]["examples"][0]
    result = harness.engine.execute(harness.workflow, example, run_id="r1")

    assert result.success, result.error
    assert result.output == {"action": "ok", "response": None, "responder": "alex"}
    escalations = plain(harness.escalations.query())
    assert [e["escalation_id"] for e in escalations] == [lost]
    assert plain(harness.escalations.events(lost))[-1]["event"] == "resumed"
