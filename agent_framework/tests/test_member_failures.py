"""Failed members of groups and loop bodies (#527): what fails, retries or goes on."""

import asyncio
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from agent_framework.core import WorkflowEngine, WorkflowExecutionResult
from agent_framework.core.checkpoints import CheckpointStore
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.tests.test_rejections import Run as RunWithPerson
from agent_framework.tests.test_rejections import (
    _ask,
    _conditional,
    _group,
    _loop,
    _node,
    _switch,
)
from agent_framework.tests.test_subworkflows import _workflow

Node = Dict[str, Any]
FAIL = {"error_handling": {"strategy": "fail"}}
HINTS = {"critical_for_success": False, "parallel_candidate": False}
GRACEFUL = {"orchestration_hints": {**HINTS, "can_fail_gracefully": True}}


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_framework.core.node_executor.RETRY_BACKOFF_SECONDS", 0)


def _call(node_id: str, **settings: Any) -> Node:
    """A node that calls ``run``; not retried itself."""
    return _node(node_id, "function", function_config={"function": "run"}, **{**FAIL, **settings})


class Run:
    """Runs ``nodes``. ``fails``: the calls (1, 2, ...) of a node that fail."""

    def __init__(
        self,
        nodes: List[Node],
        fails: Dict[str, Any],
        engine: Optional[Callable[..., WorkflowEngine]] = None,
        run_id: str = "r1",
    ):
        self.calls: List[str] = []

        def run(data: Any, context: Any) -> Dict[str, Any]:
            node_id = context.node_id
            self.calls.append(node_id)
            if self.calls.count(node_id) in fails.get(node_id, ()):
                raise ValueError(f"{node_id} broke")
            return {"call": self.calls.count(node_id), **(data or {})}

        workflow_engine = (engine or WorkflowEngine)()
        workflow_engine.register_function("run", run)
        self.result: WorkflowExecutionResult = asyncio.run(
            workflow_engine.execute_async(
                _workflow("parent", *nodes), {"n": 3, "items": [1, 2]}, run_id=run_id
            )
        )
        assert self.result.node_results, self.result.error  # the workflow is valid

    def count(self, node_id: str) -> int:
        return self.calls.count(node_id)


ALWAYS = range(1, 1000)
EACH = {"condition_type": "for_each", "iterate_over": "workflow_input.items"}
UNTIL_MET = {"condition_type": "until_condition", "success_condition": "bad.output.missing"}
LOOPS: Dict[str, Dict[str, Any]] = {
    "count": {},
    "for_each": EACH,
    "for_each in parallel": {**EACH, "max_parallel_iterations": 2},
    "until_condition": UNTIL_MET,
    "until_success": {"condition_type": "until_success"},
}


@pytest.mark.parametrize("config", LOOPS.values(), ids=LOOPS)
@pytest.mark.parametrize("between", [None, _conditional, _switch])
def test_a_failed_parallel_group_fails_the_loop_around_it(
    config: Dict[str, Any], between: Optional[Callable[[str, str], Node]]
) -> None:
    nodes = [_group("inner", "bad", "good", execution="parallel"), _call("bad"), _call("good")]
    if between:
        nodes += [_loop("outer", "middle", **config), between("middle", "inner")]
    else:
        nodes += [_loop("outer", "inner", **config)]
    run = Run(nodes, {"bad": ALWAYS})

    assert not run.result.success
    assert "bad broke" in str(run.result.node_results["outer"].error)


def test_a_retried_parallel_group_runs_only_its_failed_members_again() -> None:
    group = _group("group", "first", "bad", "worse", execution="parallel")
    nodes = [group, _call("first"), _call("bad"), _call("worse")]
    run = Run(nodes, {"bad": [1], "worse": [1, 2]})

    assert run.result.success, run.result.error
    assert (run.count("first"), run.count("bad"), run.count("worse")) == (1, 2, 3)
    output = run.result.node_results["group"].output
    assert {node_id: o["call"] for node_id, o in output.items()} == {
        "first": 1,
        "bad": 2,
        "worse": 3,
    }


def test_a_loop_around_it_runs_all_members_again() -> None:
    """The kept members are those of one execution of the group."""
    inner = _group("inner", "first", "bad", execution="parallel", **FAIL)
    run = Run([_loop("outer", "inner"), inner, _call("first"), _call("bad")], {"bad": [1]})

    assert run.result.success, run.result.error
    assert (run.count("first"), run.count("bad")) == (2, 2)


def test_a_failed_parallel_group_names_all_failed_members() -> None:
    group = _group("group", "bad", "good", "worse", execution="parallel", **FAIL)
    nodes = [group, _call("bad"), _call("good"), _call("worse")]
    error = str(Run(nodes, {"bad": ALWAYS, "worse": ALWAYS}).result.node_results["group"].error)

    assert error.startswith("Node 'group' (group) execution failed: Group execution failed: bad: ")
    assert "bad broke" in error and "worse broke" in error and "good" not in error


@pytest.mark.parametrize("bad", [["bad"], ["bad", "worse"]])
@pytest.mark.parametrize("strategy", ["skip", "fallback", "escalate"])
def test_a_parallel_groups_error_handling_applies(strategy: str, bad: List[str]) -> None:
    handling: Dict[str, Any] = {"strategy": strategy, "max_retries": 1}
    if strategy == "fallback":
        handling["fallback_node"] = "instead"
    if strategy == "escalate":
        handling["escalation_handler"] = "handler"
    escalated: List[Any] = []

    def engine() -> WorkflowEngine:
        engine = WorkflowEngine()
        engine.register_escalation_handler("handler", escalated.append)
        return engine

    group = _group("group", *bad, execution="parallel", error_handling=handling)
    nodes = [group, *map(_call, bad)] + ([_call("instead")] if strategy == "fallback" else [])
    run = Run(nodes, dict.fromkeys(bad, ALWAYS), engine)

    assert [run.count(node_id) for node_id in bad] == [2] * len(bad)
    assert run.result.success is (strategy != "escalate")
    assert run.count("instead") == (strategy == "fallback")
    assert len(escalated) == (strategy == "escalate")


def test_until_success_repeats_after_a_failure() -> None:
    loop = _loop("outer", "first", "bad", condition_type="until_success")
    run = Run([loop, _call("first"), _call("bad")], {"bad": [1, 2]})

    assert run.result.success, run.result.error
    assert run.calls == ["first", "bad"] * 3
    output = run.result.node_results["outer"].output
    assert output["iterations"] == 3 and output["results"][:2] == [{}, {}]
    assert output["results"][2]["bad"]["call"] == 3


@pytest.mark.parametrize("settings, calls", [({}, 3), ({"max_retries": 1}, 6)])
def test_until_success_fails_after_its_last_iteration(settings: Node, calls: int) -> None:
    """Its iterations are its attempts, unless it sets max_retries."""
    loop = {**_loop("outer", "bad", condition_type="until_success"), "error_handling": settings}
    run = Run([loop, _call("bad")], {"bad": ALWAYS})

    assert not run.result.success
    assert "bad broke" in str(run.result.node_results["outer"].error)
    assert run.count("bad") == calls


def test_a_rejection_ends_until_success(tmp_path: Path) -> None:
    run = RunWithPerson(tmp_path, [_loop("outer", "ask", condition_type="until_success"), _ask()])

    assert run.asked == ["ask"]
    assert not run.result.success


@pytest.mark.parametrize("execution", ["sequential", "parallel"])
def test_a_group_goes_on_without_a_member_that_may_fail(execution: str) -> None:
    group = _group("group", "bad", "good", execution=execution)
    run = Run([group, _call("bad", **GRACEFUL), _call("good")], {"bad": ALWAYS})

    assert run.result.success, run.result.error
    assert run.calls.count("bad") == run.calls.count("good") == 1
    assert set(run.result.node_results["group"].output) == {"good"}


@pytest.mark.parametrize("config", [LOOPS[k] for k in LOOPS if k != "until_condition"])
def test_a_loop_goes_on_without_a_node_that_may_fail(config: Dict[str, Any]) -> None:
    loop = _loop("outer", "bad", "good", **config)
    run = Run([loop, _call("bad", **GRACEFUL), _call("good")], {"bad": ALWAYS})

    assert run.result.success, run.result.error
    results = run.result.node_results["outer"].output["results"]
    assert len(results) == (2 if "iterate_over" in config else 1)
    assert all(set(result) == {"good"} for result in results)


def test_a_branch_that_may_fail_still_fails_its_conditional() -> None:
    run = Run([_conditional("outer", "bad"), _call("bad", **GRACEFUL)], {"bad": ALWAYS})
    assert not run.result.success


@pytest.mark.parametrize("parallel", [1, 2])
def test_a_tolerated_failure_leaves_no_output_of_an_earlier_iteration(parallel: int) -> None:
    loop = _loop("outer", "bad", "reads", **EACH, max_parallel_iterations=parallel)
    reads = _call("reads", dependencies=["bad"])
    reads["input_mapping"] = {"seen": {"from": "bad.output.call", "optional": True, "default": 0}}
    after = _call("after", dependencies=["outer"])
    after["input_mapping"] = reads["input_mapping"]
    run = Run([loop, _call("bad", **GRACEFUL), reads, after], {"bad": [2]})

    assert run.result.success, run.result.error
    results = run.result.node_results["outer"].output["results"]
    assert sorted(result["reads"]["seen"] for result in results) == [0, 1]
    if parallel == 1:
        assert run.result.node_results["after"].output["seen"] == 0


def test_a_new_run_resumes_a_retried_parallel_group_at_its_failed_members() -> None:
    store = TinyDBEngine(":memory:")
    checkpoints = CheckpointStore(store)

    def engine() -> WorkflowEngine:
        return WorkflowEngine(checkpoints=checkpoints)

    group = _group("group", "first", "inner", "soft", execution="parallel")
    inner = _group("inner", "second", "bad")
    nodes = [group, inner, _call("first"), _call("second"), _call("bad"), _call("soft", **GRACEFUL)]
    failed = Run(nodes, {"bad": ALWAYS, "soft": ALWAYS}, engine)
    assert not failed.result.success
    assert (failed.count("first"), failed.count("soft")) == (1, 1)
    assert failed.count("bad") == 9  # both groups retry

    checkpoints.resume("r1", "r2")
    resumed = Run(nodes, {}, engine, run_id="r2")
    assert resumed.result.success, resumed.result.error
    assert resumed.calls == ["bad"]
    assert set(resumed.result.node_results["group"].output) == {"first", "inner"}
