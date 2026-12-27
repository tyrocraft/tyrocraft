"""A person's decision that fails a node is final at any depth (#522): the person is asked
once, and no container around the node retries because of it."""

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from agent_framework.core import WorkflowEngine, WorkflowExecutionResult
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.workflow_exceptions import (
    LoopExecutionError,
    NodeExecutionError,
    RejectedError,
    is_rejection,
)
from agent_framework.tests.test_subworkflows import _call, _workflow

Node = Dict[str, Any]


def _node(node_id: str, node_type: str, **settings: Any) -> Node:
    return {"node_id": node_id, "node_type": node_type, "dependencies": [], **settings}


def _ask(node_id: str = "ask", **settings: Any) -> Node:
    """A human node that offers approve and reject."""
    actions = [
        {"id": "approve", "label": "Approve", "outcome": "continue"},
        {"id": "fail", "label": "Reject", "outcome": "fail"},
    ]
    config = {"title": "Approve it", "message": "Please approve", "actions": actions}
    return _node(node_id, "human", human_config=config, **settings)


def _broken(node_id: str = "ask", **settings: Any) -> Node:
    return _node(node_id, "function", function_config={"function": "broken"}, **settings)


def _failing(node_id: str = "ask") -> Node:
    """A node that fails and asks a person what to do."""
    handling = {"strategy": "escalate", "max_retries": 0, "wait_for_human": True}
    return _broken(node_id, error_handling=handling)


def _conditional(node_id: str, child: str, **settings: Any) -> Node:
    config = {"condition": "workflow_input.n > 1", "if_true": child}
    return _node(node_id, "conditional", conditional_config=config, **settings)


def _switch(node_id: str, child: str) -> Node:
    config = {"switch_field": "workflow_input.n", "cases": {"3": child}, "default": child}
    return _node(node_id, "switch", switch_config=config)


def _group(node_id: str, *children: str, execution: str = "sequential", **settings: Any) -> Node:
    members = {"group_nodes": list(children), "group_execution": execution}
    return _node(node_id, "group", **members, **settings)


def _loop(node_id: str, *children: str, **config: Any) -> Node:
    config = {"condition_type": "count", "count": 1, "max_iterations": 3, **config}
    return _node(node_id, "loop", loop_config={**config, "loop_body": list(children)})


class Run:
    """Runs ``nodes`` (which may call ``child`` as a workflow); a person takes ``action``."""

    def __init__(
        self,
        tmp_path: Path,
        nodes: List[Node],
        action: str = "fail",
        child: Optional[List[Node]] = None,
        workflow_input: Optional[Dict[str, Any]] = None,
    ):
        if child:
            (tmp_path / "child.json").write_text(json.dumps(_workflow("child", *child)))
        self.asked: List[str] = []
        self.calls = 0
        escalations = EscalationStore(TinyDBEngine(":memory:"), poll_seconds=0.01)
        engine = WorkflowEngine(escalations=escalations, workflows_dir=tmp_path)

        def broken(data: Any, context: Any) -> Dict[str, Any]:
            self.calls += 1
            raise ValueError("broken")

        engine.register_function("broken", broken)
        results: List[WorkflowExecutionResult] = []
        given = workflow_input or {"n": 3}
        thread = threading.Thread(
            target=lambda: results.append(engine.execute(_workflow("parent", *nodes), given)),
            daemon=True,
        )
        thread.start()
        deadline = time.monotonic() + 20
        while thread.is_alive() and time.monotonic() < deadline:
            for escalation in escalations.query(status="open"):
                self.asked.append(str(escalation.node_id))
                escalations.resolve(escalation.escalation_id, action, responder="kim")
            time.sleep(0.01)
        assert results, "the run didn't finish"
        self.result = results[0]
        #: Whether each run, those of child workflows too, counts as rejected (#561)
        self.rejected = [bool(run.rejected) for run in engine._status_logger.query()]


CONTAINERS: Dict[str, List[Node]] = {
    "conditional": [_conditional("outer", "ask")],
    "switch": [_switch("outer", "ask")],
    "group": [_group("outer", "ask")],
    "parallel group": [_group("outer", "ask", execution="parallel")],
    "loop": [_loop("outer", "ask")],
    "loop, conditional": [_loop("outer", "inner"), _conditional("inner", "ask")],
    "conditional, loop": [_conditional("outer", "inner"), _loop("inner", "ask")],
    "loop, parallel group": [
        _loop("outer", "inner"),
        _group("inner", "ask", execution="parallel"),
    ],
    "until_success, parallel group": [
        _loop("outer", "inner", condition_type="until_success"),
        _group("inner", "ask", execution="parallel"),
    ],
}


@pytest.mark.parametrize("make", [_ask, _failing], ids=["human node", "failed node"])
@pytest.mark.parametrize("containers", CONTAINERS.values(), ids=CONTAINERS)
def test_a_rejection_in_a_container_is_final(
    tmp_path: Path, containers: List[Node], make: Callable[[], Node]
) -> None:
    run = Run(tmp_path, [*containers, make()])

    assert run.asked == ["ask"]
    assert not run.result.success
    assert run.rejected == [True]


@pytest.mark.parametrize("make", [_ask, _failing], ids=["human node", "failed node"])
@pytest.mark.parametrize("nested", [False, True])
def test_a_rejection_in_a_child_run_is_final(
    tmp_path: Path, make: Callable[[], Node], nested: bool
) -> None:
    child = [_group("inner", "ask"), make()] if nested else [make()]
    run = Run(tmp_path, [_group("outer", "call"), _call("child.json")], child=child)

    assert run.asked == ["ask"]
    assert not run.result.success
    assert run.rejected == [True, True]


def test_a_rejection_in_one_of_parallel_iterations_is_final(tmp_path: Path) -> None:
    """Also when the iteration before it failed for another reason."""
    first = _conditional("inner", "ask")
    first["conditional_config"] = {
        "condition": "outer_current_item.output.n > 1",
        "if_true": "ask",
        "if_false": "break",
    }
    each = {"condition_type": "for_each", "iterate_over": "workflow_input.items"}
    loop = _loop("outer", "inner", **each, max_parallel_iterations=2)
    broken = _broken("break", error_handling={"strategy": "fail"})
    items = {"items": [{"n": 1}, {"n": 2}]}
    run = Run(tmp_path, [loop, first, _ask(), broken], workflow_input=items)

    assert run.asked == ["ask"]
    assert not run.result.success


def test_a_containers_error_handling_applies_without_retries(tmp_path: Path) -> None:
    skipping = _conditional("outer", "ask", error_handling={"strategy": "skip"})
    run = Run(tmp_path, [skipping, _ask()])

    assert run.asked == ["ask"]
    assert run.result.success, run.result.error
    assert "kim chose 'fail'" in run.result.node_results["outer"].metadata["skipped_due_to_error"]


def test_a_failing_fallback_of_a_rejection_does_not_ask_again(tmp_path: Path) -> None:
    ask = _ask(error_handling={"strategy": "fallback", "fallback_node": "instead"})
    instead = _broken("instead", error_handling={"strategy": "fail"})
    run = Run(tmp_path, [_group("outer", "ask"), ask, instead])

    assert run.asked == ["ask"]
    assert not run.result.success


@pytest.mark.parametrize("containers", [CONTAINERS["conditional"], CONTAINERS["loop"]])
def test_other_failures_in_a_container_are_retried(tmp_path: Path, containers: List[Node]) -> None:
    run = Run(tmp_path, [*containers, _broken(error_handling={"strategy": "fail"})])

    assert run.calls == 3
    assert not run.result.success


def test_other_failures_of_a_child_run_are_retried(tmp_path: Path) -> None:
    child = [_broken(error_handling={"strategy": "fail"})]
    assert Run(tmp_path, [_call("child.json")], child=child).calls == 3


def test_is_rejection_looks_through_wrapped_errors() -> None:
    rejected = NodeExecutionError("ask", "human", RejectedError("no"))
    loop = LoopExecutionError("loop", 1, 1, "no")
    assert not is_rejection(loop)
    loop.__cause__ = rejected
    assert is_rejection(NodeExecutionError("loop", "loop", loop))
    assert not is_rejection(ValueError("no"))
    assert not is_rejection(None)
