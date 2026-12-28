"""Tool nodes that don't ask again (#537): a call that a human node's action approves, and
tools the engine lets run unattended."""

import copy
import json
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from tyrocraft.application.project_settings import (  # noqa: E402
    SettingsError,
    StudioSettings,
)
from tyrocraft.core import WorkflowEngine, WorkflowStatusLogger  # noqa: E402
from tyrocraft.core.checkpoints import CheckpointStore  # noqa: E402
from tyrocraft.core.dependency_graph import DependencyGraph, finished_before  # noqa: E402
from tyrocraft.core.escalations import EscalationStore  # noqa: E402
from tyrocraft.core.nosql_engine import TinyDBEngine  # noqa: E402
from tyrocraft.core.run_checkpoints import RunCheckpoints  # noqa: E402
from tyrocraft.core.workflow_assembly import assemble_workflow  # noqa: E402
from tyrocraft.core.workflow_validator import WorkflowValidator  # noqa: E402
from tyrocraft.tests.test_control_flow import STRING, branch, control, subtask  # noqa: E402
from tyrocraft.tests.test_mcp_tools import (  # noqa: E402
    ScriptedLLM,
    _answer,
    _message,
    _task,
    _workflow,
)
from tyrocraft.tests.test_workflow_build import CLARIFIER_OUTPUT  # noqa: E402

Node = Dict[str, Any]
Answer = Tuple[str, Any]


def human(node_id: str = "approve", approves: Any = ("book",), **node: Any) -> Node:
    actions: List[Dict[str, Any]] = [
        {"id": "yes", "label": "Approve", "outcome": "continue", "approves": list(approves)},
        {"id": "other", "label": "Later", "outcome": "continue"},
        {"id": "no", "label": "Reject", "outcome": "fail"},
    ]
    config = {"title": node_id, "actions": actions, **node.pop("config", {})}
    return {
        "node_id": node_id,
        "node_type": "human",
        "dependencies": [],
        "human_config": config,
        **node,
    }


def book(node_id: str = "book", source: Any = None, **node: Any) -> Node:
    return {
        "node_id": node_id,
        "node_type": "tool",
        "dependencies": ["approve"],
        "tool_config": {"server": "ledger", "tool": "book"},
        "input_mapping": {"total": source or {"from": "workflow_input.total"}},
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
        "error_handling": {"strategy": "fail"},
        **node,
    }


def workflow(*nodes: Node) -> Dict[str, Any]:
    definition: Dict[str, Any] = _workflow(copy.deepcopy(nodes[0]))
    definition["execution_strategy"] = "dag"
    definition["nodes"] = copy.deepcopy(list(nodes))
    return definition


class Office:
    """An engine with a ledger, and a person who answers each question by its title."""

    def __init__(self, store: Any = None, **options: Any):
        self.booked: List[Any] = []
        self.failures = 0  # the next calls that fail, after their effect
        self.store = store or TinyDBEngine(":memory:")
        self.escalations = EscalationStore(self.store, poll_seconds=0.01)
        self.status = WorkflowStatusLogger(store=self.store)
        self.asked: List[Any] = []
        server = MCPServer("ledger")

        @server.tool()
        def book(total: Any, token: str = "") -> Dict[str, Any]:
            """Book an amount."""
            self.booked.append(total)
            if self.failures:
                self.failures -= 1
                raise ToolError("the ledger is closed")
            return {"booked": total}

        @server.tool()
        def rate(total: Any) -> Dict[str, Any]:
            """Work out what to book."""
            return {"total": total * 2}

        self.engine = WorkflowEngine(
            **{
                "default_model": "gpt-4",
                "status_logger": self.status,
                "escalations": self.escalations,
                "checkpoints": CheckpointStore(self.store),
                "mcp_servers": {"ledger": {"server": server, "side_effects": ["book"]}},
                **options,
            }
        )

    def run(
        self,
        definition: Dict[str, Any],
        answers: Optional[Callable[[Any], str]] = None,
        workflow_input: Any = None,
        **options: Any,
    ) -> Any:
        """Execute; ``answers`` gives the action for each question (default: approve all)."""
        assert WorkflowValidator().validate(definition) == (True, [])
        done = threading.Event()

        def person() -> None:
            while not done.is_set():
                for e in self.escalations.query(status="open"):
                    self.asked.append(e)
                    default = "yes" if e.kind == "human_task" else "approve"
                    action = answers(e) if answers else default
                    if action:
                        self.escalations.resolve(e.escalation_id, action, None, responder="alex")
                time.sleep(0.005)

        thread = threading.Thread(target=person, daemon=True)
        thread.start()
        try:
            return self.engine.execute(definition, workflow_input or {"total": 492.46}, **options)
        finally:
            done.set()
            thread.join()

    @property
    def kinds(self) -> List[str]:
        return [e.kind for e in self.asked]


ASKED_ONCE = ["human_task"]
ASKED_TWICE = ["human_task", "tool_approval"]


# ------------------------------------------------------------------ one message


def test_an_approved_call_is_not_asked_again() -> None:
    office = Office()
    result = office.run(workflow(human(), book()))
    assert result.success, result.error
    assert office.kinds == ASKED_ONCE and office.booked == [492.46]
    [shown] = office.asked[0].calls
    assert (shown.node_id, shown.server, shown.tool) == ("book", "ledger", "book")
    assert shown.arguments == {"total": 492.46}
    # The run records which approval the call used, and by whom
    [call] = office.status.get_tool_calls(result.metadata["run_id"])
    assert (call.escalation_id, call.approved_by) == (office.asked[0].escalation_id, "alex")
    events = office.escalations.events(office.asked[0].escalation_id)
    assert [e.event for e in events] == ["created", "resolved", "approval_used"]
    [stored] = office.escalations.query()
    assert stored.calls[0].used_at and not hasattr(stored, "_fingerprints")


def test_a_separate_approval_is_recorded_too() -> None:
    office = Office()
    result = office.run(workflow(book(dependencies=[])))
    [call] = office.status.get_tool_calls(result.metadata["run_id"])
    assert (call.escalation_id, call.approved_by) == (office.asked[0].escalation_id, "alex")
    rejected = Office()
    result = rejected.run(workflow(book(dependencies=[])), lambda e: "reject")
    [call] = rejected.status.get_tool_calls(result.metadata["run_id"])
    assert call.status == "denied" and call.escalation_id and call.approved_by is None


def test_arguments_that_are_not_known_are_asked_for() -> None:
    rate = book("rate", tool_config={"server": "ledger", "tool": "rate"})
    late = book(source={"from": "rate.output.total"}, dependencies=["rate"])
    office = Office()
    assert office.run(workflow(human(), rate, late), workflow_input={"total": 5}).success
    assert office.asked[0].calls[0].arguments is None
    assert office.kinds == ASKED_TWICE and office.booked == [10]

    # Worked out before the question, they are shown
    office = Office()
    rate["dependencies"] = []
    nodes = (rate, human(dependencies=["rate"]), {**late, "dependencies": ["approve", "rate"]})
    assert office.run(workflow(*nodes), workflow_input={"total": 5}).success
    assert office.asked[0].calls[0].arguments == {"total": 10}
    assert office.kinds == ASKED_ONCE and office.booked == [10]


def test_a_call_that_reads_the_answer_is_asked_for() -> None:
    office = Office()
    by = book(source={"from": "approve.output.responder"})
    assert office.run(workflow(human(), by)).success
    assert office.asked[0].calls[0].arguments is None and office.kinds == ASKED_TWICE


def test_only_the_marked_action_approves() -> None:
    office = Office()
    answers = lambda e: "other" if e.kind == "human_task" else "approve"  # noqa: E731
    assert office.run(workflow(human(), book()), answers).success
    assert office.kinds == ASKED_TWICE


def test_a_timeout_approves_nothing() -> None:
    office = Office()
    node = human(config={"timeout_seconds": 0.05, "on_timeout": "yes"})
    answers = lambda e: "" if e.kind == "human_task" else "approve"  # noqa: E731
    assert office.run(workflow(node, book()), answers).success
    assert office.kinds[-1] == "tool_approval" and office.booked == [492.46]


def test_a_failed_call_uses_up_the_approval() -> None:
    office = Office()
    office.failures = 1
    retried = book(error_handling={"strategy": "retry", "max_retries": 1})
    assert office.run(workflow(human(), retried)).success
    assert office.kinds == ASKED_TWICE and office.booked == [492.46, 492.46]


@pytest.mark.parametrize("execution", ["sequential", "parallel"])
def test_a_failed_call_uses_up_the_approval_in_a_retried_group(execution: str) -> None:
    """The group keeps the answer, but it was for one call."""
    office = Office()
    office.failures = 1
    calls = {**book(dependencies=["approve"]), "output_mapping": {}}
    group = {
        "node_id": "group",
        "node_type": "group",
        "dependencies": [],
        "group_nodes": ["approve", "book"],
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
    }
    if execution == "parallel":
        group.update(dependencies=["approve"], group_nodes=["book"], group_execution=execution)
    result = office.run(workflow(group, human(), calls))
    assert result.success, result.error
    assert [e.kind for e in office.asked] == ["human_task", "tool_approval"]
    assert len(office.booked) == 2


def test_hidden_arguments_count_and_are_compared() -> None:
    definition = workflow(human(), book())
    definition["nodes"][1]["input_mapping"]["token"] = {"value": "s3cret"}
    office = Office()
    assert office.run(definition).success
    assert office.asked[0].calls[0].arguments["token"] == "[redacted]"
    assert office.kinds == ASKED_ONCE
    assert "s3cret" not in json.dumps(office.store.find("workflow_escalations"), default=str)

    approved = {"node_id": "book", "server": "ledger", "tool": "book"}
    action = {"id": "yes", "approves": ["book"]}
    e = office.escalations.create(
        "human_task",
        "t",
        [action],
        run_id="r",
        node_id="approve",
        calls=[{**approved, "arguments": {"token": "a"}}],
    )
    office.escalations.resolve(e.escalation_id, "yes", responder="alex")

    def use(token: str) -> Any:
        call = {**approved, "arguments": {"token": token}}
        return office.escalations.use_approval(["r"], ["approve"], "book", call)

    assert use("b") is None
    assert use("a") is not None
    assert use("a") is None  # once


def test_the_engines_handler_still_decides() -> None:
    calls: List[Any] = []

    def deny(call: Dict[str, Any]) -> bool:
        calls.append(call["arguments"])
        return False

    office = Office(tool_approval_handler=deny, unattended_tools=["ledger/book"])
    assert not office.run(workflow(human(), book())).success
    assert calls == [{"total": 492.46}] and office.booked == []


@pytest.mark.parametrize("parallel", [1, 3])
def test_in_a_loop_an_approval_counts_for_its_iteration(parallel: int) -> None:
    item = {"from": "each_current_item.output"}
    loop = {
        "node_id": "each",
        "node_type": "loop",
        "dependencies": [],
        "loop_config": {
            "condition_type": "for_each",
            "iterate_over": "workflow_input.totals",
            "loop_body": ["approve", "book"],
            "max_iterations": 10,
            "max_parallel_iterations": parallel,
        },
    }
    definition = workflow(
        loop,
        human(input_mapping={"total": item}),
        # The same call in every iteration, so only the iteration tells them apart
        book(source={"value": 7}),
    )
    office = Office()

    def answers(e: Any) -> str:
        if e.kind == "tool_approval":
            return "approve"
        return "yes" if e.context["total"] != 2 else "other"

    assert office.run(definition, answers, {"totals": [1, 2, 3]}).success
    assert sorted(office.kinds) == ["human_task"] * 3 + ["tool_approval"]
    assert office.booked == [7, 7, 7]

    definition["nodes"][2]["input_mapping"]["total"] = item
    office = Office()
    assert office.run(definition, None, {"totals": [1, 2, 3]}).success
    assert office.kinds == ["human_task"] * 3 and sorted(office.booked) == [1, 2, 3]
    assert sorted(e.calls[0].arguments["total"] for e in office.asked) == [1, 2, 3]


def test_a_value_left_from_the_last_iteration_is_not_shown() -> None:
    item = {"from": "each_current_item.output"}
    rate = book("rate", item, tool_config={"server": "ledger", "tool": "rate"})
    loop = {
        "node_id": "each",
        "node_type": "loop",
        "dependencies": [],
        "loop_config": {
            "condition_type": "for_each",
            "iterate_over": "workflow_input.totals",
            "loop_body": ["approve", "rate", "book"],
            "max_iterations": 10,
        },
    }
    late = book(source={"from": "rate.output.total"}, dependencies=["rate"])
    office = Office()
    assert office.run(workflow(loop, human(), rate, late), None, {"totals": [1, 2]}).success
    assert [e.calls[0].arguments for e in office.asked if e.calls] == [None, None]
    assert office.kinds == ASKED_TWICE * 2


def test_a_resumed_run_uses_an_approval_that_is_left() -> None:
    fail_once = book("rate", tool_config={"server": "ledger", "tool": "gone"})
    definition = workflow(human(), fail_once, book(dependencies=["rate"]))
    office = Office()
    failed = office.run(definition)
    assert not failed.success and office.booked == []

    checkpoints = CheckpointStore(office.store)
    checkpoints.resume(failed.metadata["run_id"], "second")
    definition["nodes"][1]["tool_config"]["tool"] = "rate"
    assert office.run(definition, run_id="second").success
    assert office.kinds == ASKED_ONCE and office.booked == [492.46]


def test_a_resumed_run_asks_again_after_a_failed_call() -> None:
    office = Office()
    office.failures = 1
    definition = workflow(human(), book())
    failed = office.run(definition)
    assert not failed.success
    CheckpointStore(office.store).resume(failed.metadata["run_id"], "second")
    assert office.run(definition, run_id="second").success
    assert office.kinds == ASKED_TWICE and office.booked == [492.46, 492.46]


@pytest.mark.parametrize("answered", [True, False])
def test_an_approval_survives_a_takeover(
    tmp_path: Path, answered: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another worker goes on with the store as the first one left it when it died: right
    after the answer, or while it waited for it."""
    file, left = tmp_path / "status.json", tmp_path / "left.json"
    definition = workflow(human(), book())
    first = Office(TinyDBEngine(str(file)))
    save = RunCheckpoints.save

    def leave() -> None:
        with first.store.transaction():  # not while another thread writes the file
            shutil.copy(file, left)

    async def die(self: RunCheckpoints, result: Any, path: str, *state: Any) -> None:
        await save(self, result, path, *state)
        if answered and path == "approve":
            leave()

    def answers(e: Any) -> str:
        if not answered:
            leave()
        return "yes"

    with monkeypatch.context() as patch:  # the class: each run has its own
        patch.setattr(RunCheckpoints, "save", die)
        first.run(definition, answers, run_id="r")

    second = Office(TinyDBEngine(str(left)))
    waiting = [n.node_run_id for n in second.status.get_node_runs("r") if n.status != "succeeded"]
    second.escalations.keep_for_resume("r", waiting, "worker")
    assert second.run(definition, run_id="r").success
    assert second.kinds == ([] if answered else ASKED_ONCE) and second.booked == [492.46]
    assert len(second.escalations.query()) == 1


def test_a_model_that_chooses_the_arguments_still_asks() -> None:
    llm = ScriptedLLM(_message(calls=[("ledger__book", {"total": 1})]), _answer(answer="done"))
    node = _task("ask", [{"server": "ledger", "tool": "book"}])
    office = Office(llm_client=llm.client, unattended_tools=["ledger/book"])
    assert office.run(_workflow(node), workflow_input={"question": "?"}).success
    assert office.kinds == ["tool_approval"] and office.booked == [1]


# ------------------------------------------------------------------ validation


def _errors(*nodes: Node, **definition: Any) -> List[str]:
    return WorkflowValidator().validate({**workflow(*nodes), **definition})[1]


def test_validation() -> None:
    assert _errors(human(), book()) == []
    where = "Human node 'approve' action 'yes' approves"
    assert _errors(human(), book(dependencies=[])) == [
        f"{where} 'book', which doesn't run after it (in the same loop iteration)"
    ]
    assert _errors(human(), book(dependencies=[]), execution_strategy="sequential") == []
    assert _errors(human(approves=["nope"])) == [f"{where} non-existent node 'nope'"]
    assert _errors(human(), human("book", ["approve"], dependencies=["approve"]))[0] == (
        f"{where} 'book', which is not a tool node"
    )
    failing = human()
    failing["human_config"]["actions"][0]["outcome"] = "fail"
    assert _errors(failing, book()) == [f"{where} calls, which needs outcome 'continue'"]


def _box(node_id: str, members: List[str], **node: Any) -> Node:
    return {"node_id": node_id, "node_type": "group", "group_nodes": members, **node}


@pytest.mark.parametrize(
    "nodes, before",
    [
        # Earlier members of a sequential group, and what the group depends on
        ([_box("g", ["a", "b"], dependencies=["z"]), {"node_id": "z"}], {"a", "z"}),
        ([_box("g", ["a", "b"], group_execution="parallel")], set()),
        # What ran in a finished group, but not in a finished loop
        ([_box("g", ["a"]), {"node_id": "b", "dependencies": ["g"]}], {"a", "g"}),
        (
            [
                {"node_id": "g", "node_type": "loop", "loop_config": {"loop_body": ["a"]}},
                {"node_id": "b", "dependencies": ["g"]},
            ],
            {"g"},
        ),
        # A fallback runs in place of its node, which didn't end well
        ([{"node_id": "a", "error_handling": {"fallback_node": "b"}}], set()),
    ],
)
def test_finished_before(nodes: List[Node], before: Any) -> None:
    given = {node["node_id"] for node in nodes}
    nodes = nodes + [{"node_id": n} for n in ("a", "b") if n not in given]
    assert finished_before({"nodes": nodes}, "b") == before


def test_an_approved_node_is_not_read() -> None:
    graph = DependencyGraph(workflow(human(), book()))
    assert "book" not in graph.named_nodes("approve")


# ------------------------------------------------------------------ workflow builder


def _build(
    steps: Dict[str, Tuple[str, List[str]]], *controls: Dict[str, Any], **expressions: str
) -> Dict[str, Any]:
    """What the builder's approvals approve, by ID. ``steps``: the tool (``book`` and
    ``mail`` have side effects) and the dependencies of each subtask."""
    subtasks = [
        subtask(name, {"total": "workflow_input.total"}, {"id": STRING}, dependencies=after)
        for name, (_, after) in steps.items()
    ]
    tools = [
        {
            "tool_id": f"ledger/{name}",
            "server": "ledger",
            "tool": name,
            "parameters": ["total"],
            "required_parameters": ["total"],
            "output_fields": {"id": "string"},
            "side_effects": name != "rate",
        }
        for name in ("book", "mail", "rate")
    ]
    planned = [{"subtask_id": name, "tool": f"ledger/{tool}"} for name, (tool, _) in steps.items()]
    definition = assemble_workflow(
        CLARIFIER_OUTPUT,
        {
            "decomposition": {
                "execution_plan": {
                    "type": "dag",
                    "subtasks": planned,
                    "control_flow": list(controls),
                }
            },
            "contracts": {
                "enriched_subtasks": subtasks,
                "control_flow": [
                    {"control_id": key, "expression": value} for key, value in expressions.items()
                ],
            },
            "subtask_results": {"results": []},
        },
        available_tools=tools,
    )
    assert WorkflowValidator().validate(definition) == (True, [])
    return {
        node["node_id"]: node["human_config"]["actions"][0].get("approves")
        for node in definition["nodes"]
        if node["node_type"] == "human"
    }


SIGN = control("sign", "approval")
DECIDED = {"pay": ("book", []), "tell": ("mail", [])}


def test_a_built_approval_approves_the_calls_after_it() -> None:
    assert _build({"pay": ("book", ["sign"])}, SIGN) == {"sign": ["pay"]}
    assert _build({"look": ("rate", ["sign"])}, SIGN) == {"sign": None}
    assert _build({"pay": ("book", [])}, control("sign", "approval", dependencies=["pay"])) == {
        "sign": None
    }


def test_a_built_approval_in_a_branch() -> None:
    """Only above a limit somebody is asked."""
    check = control("check", "condition", branches=[branch("true", "sign")])
    built = _build({"pay": ("book", ["check"])}, check, SIGN, check="workflow_input.total > 100")
    assert built == {"sign": ["pay"]}


@pytest.mark.parametrize(
    "kind, expression, yes, no",
    [
        ("condition", "sign.output.action == 'approve'", "true", "false"),
        ("condition", "sign.output.action != 'reject'", "true", "false"),
        ("condition", "sign.output.action == 'reject'", "false", "true"),
        ("switch", "sign.output.action", "approve", "reject"),
        ("switch", "sign.output.action", "default", "reject"),
    ],
)
def test_what_runs_after_a_rejection_is_not_approved(
    kind: str, expression: str, yes: str, no: str
) -> None:
    route = control("route", kind, branches=[branch(yes, "pay"), branch(no, "tell")])
    assert _build(DECIDED, SIGN, route, route=expression) == {"sign": ["pay"]}


def test_the_last_of_two_approvals_approves() -> None:
    second = control("second", "approval", dependencies=["sign"])
    assert _build({"pay": ("book", ["second"])}, SIGN, second) == {"sign": None, "second": ["pay"]}


def test_built_approvals_and_loops() -> None:
    inside = control("each", "for_each", steps=["sign", "pay"])
    steps = {"pay": ("book", ["sign"])}
    assert _build(steps, inside, SIGN, each="workflow_input.totals") == {"sign": ["pay"]}
    after = control("each", "for_each", steps=["pay"], dependencies=["sign"])
    built = _build({"pay": ("book", [])}, after, SIGN, each="workflow_input.totals")
    assert built == {"sign": None}  # one approval, but many calls


# ------------------------------------------------------------------ unattended tools


def test_an_unattended_tool_runs_without_a_question() -> None:
    for options in ({}, {"escalations": None}):
        office = Office(unattended_tools=["ledger/book"], **options)
        result = office.run(workflow(book(dependencies=[])))
        assert result.success and office.asked == [] and office.booked == [492.46]
        [call] = office.status.get_tool_calls(result.metadata["run_id"])
        assert call.unattended is True and call.approved_by is None


def test_only_the_named_tool_is_unattended() -> None:
    office = Office(unattended_tools=["ledger/rate"])
    assert office.run(workflow(book(dependencies=[]))).success
    assert office.kinds == ["tool_approval"]


@pytest.mark.parametrize("value", ["ledger/book", ["ledger"], ["/book"], ["ledger/"], [1]])
def test_the_setting_names_tools(value: Any) -> None:
    with pytest.raises(SettingsError):
        StudioSettings.from_dict({"unattended_tools": value})


def test_the_setting_is_the_projects() -> None:
    assert StudioSettings().unattended_tools == []
    names = ["ledger/book"]
    assert StudioSettings.from_dict({"unattended_tools": names}).unattended_tools == names
    for place in ({}, {"global_config": {}}):
        definition = workflow(book(dependencies=[]))
        (definition.setdefault("global_config", {}) if place else definition)[
            "unattended_tools"
        ] = names
        assert not WorkflowValidator().validate(definition)[0]
