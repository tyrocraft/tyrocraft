"""Failed members of groups and loop bodies (#527): what fails, retries or goes on."""

import asyncio
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from tyrocraft.core import WorkflowEngine, WorkflowExecutionResult
from tyrocraft.core.checkpoints import CheckpointStore
from tyrocraft.core.escalations import EscalationStore
from tyrocraft.core.nosql_engine import TinyDBEngine
from tyrocraft.tests.test_rejections import Run as RunWithPerson
from tyrocraft.tests.test_rejections import (
    _ask,
    _conditional,
    _group,
    _loop,
    _node,
    _switch,
)
from tyrocraft.tests.test_subworkflows import _workflow

Node = Dict[str, Any]
FAIL = {"error_handling": {"strategy": "fail"}}
HINTS = {"critical_for_success": False, "parallel_candidate": False}
GRACEFUL = {"orchestration_hints": {**HINTS, "can_fail_gracefully": True}}


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tyrocraft.core.node_executor.RETRY_BACKOFF_SECONDS", 0)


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


@pytest.mark.parametrize("execution", ["sequential", "parallel"])
@pytest.mark.parametrize("config", [LOOPS[k] for k in LOOPS if k != "until_condition"])
def test_a_loop_around_it_keeps_them_too(config: Dict[str, Any], execution: str) -> None:
    """Not ``until_success``: its iterations run all nodes."""
    inner = _group("inner", "first", "bad", execution=execution, **FAIL)
    loop = _loop("outer", "inner", **config)
    run = Run([loop, inner, _call("first"), _call("bad")], {"bad": [1]})

    assert run.result.success, run.result.error
    each, again = "iterate_over" in config, config.get("condition_type") == "until_success"
    assert (run.count("first"), run.count("bad")) == ((2, 3) if each else (1 + again, 2))


def test_a_retried_sequential_group_goes_on_at_its_failed_member() -> None:
    group = _group("group", "first", "soft", "bad", "last")
    bad = _call("bad", dependencies=["first"])
    bad["input_mapping"] = {"seen": {"from": "first.output.call"}}
    nodes = [group, _call("first"), _call("soft", **GRACEFUL), bad, _call("last")]
    run = Run(nodes, {"bad": [1, 2], "soft": ALWAYS})

    assert run.result.success, run.result.error
    assert run.calls == ["first", "soft", "bad", "bad", "bad", "last"]
    output = run.result.node_results["group"].output
    assert {node_id: o["call"] for node_id, o in output.items()} == {
        "first": 1,
        "bad": 3,
        "last": 1,
    }
    assert output["bad"]["seen"] == 1


def test_a_retry_that_a_person_decides_keeps_what_worked() -> None:
    def engine() -> WorkflowEngine:
        return WorkflowEngine(escalations=EscalationStore(TinyDBEngine(":memory:"), 0.01))

    asks = {"strategy": "escalate", "max_retries": 0, "wait_for_human": True}
    unanswered = {"timeout_seconds": 0.01, "on_timeout": "retry"}  # as if someone chose it
    handling = {**asks, "escalation": unanswered}
    group = _group("group", "first", "bad", error_handling=handling)
    run = Run([group, _call("first"), _call("bad")], {"bad": [1, 2]}, engine)

    assert run.result.success, run.result.error
    assert run.calls == ["first", "bad", "bad", "bad"]


@pytest.mark.parametrize("parallel", [1, 2])
def test_a_retried_loop_goes_on_at_its_failed_node(parallel: int) -> None:
    """In the reported case, the first person's trip was booked again."""
    loop = _loop("outer", "book", "mail", **EACH, max_parallel_iterations=parallel)
    book, mail = _call("book"), _call("mail", dependencies=["book"])
    book["input_mapping"] = {"item": {"from": "outer_current_item.output"}}
    mail["input_mapping"] = {"trip": {"from": "book.output.item"}}
    run = Run([loop, book, mail], {"mail": [2]})

    assert run.result.success, run.result.error
    assert (run.count("book"), run.count("mail")) == (2, 3)
    results = run.result.node_results["outer"].output["results"]
    assert [(r["book"]["item"], r["mail"]["trip"]) for r in results] == [(1, 1), (2, 2)]


def test_a_retried_until_condition_loop_does_not_end_early() -> None:
    """Its condition is met by the outputs of the failed attempt's last iteration."""
    config = {"condition_type": "until_condition", "success_condition": "first.output.call == 3"}
    loop = _loop("outer", "first", "bad", "last", **config)
    run = Run([loop, _call("first"), _call("bad"), _call("last")], {"bad": [3]})

    assert run.result.success, run.result.error
    assert run.calls == ["first", "bad", "last"] * 2 + ["first", "bad", "bad", "last"]
    results = run.result.node_results["outer"].output["results"]
    assert [r["first"]["call"] for r in results] == [1, 2, 3]


@pytest.mark.parametrize("around", [False, True])
def test_a_retried_until_success_loop_starts_over(around: bool) -> None:
    """Also what is nested in it, if it is retried itself or a group around it. The loop in
    it checks its condition again: now it is met."""
    settings: Dict[str, Any] = {"condition_type": "until_success", "max_iterations": 2}
    retried = {"error_handling": {"strategy": "retry", "max_retries": 1}}
    until = {"condition_type": "until_condition", "success_condition": "first.output.call == 3"}
    loop = {**_loop("loop", "first", "inner", **settings), **(FAIL if around else retried)}
    nodes = [loop, _call("first"), _loop("inner", "bad", "last", **until, max_iterations=1)]
    nodes += [_call("bad"), _call("last")]
    nodes[2].update(FAIL)
    if around:
        nodes += [{**_group("group", "before", "loop"), **retried}, _call("before")]
    run = Run(nodes, {"bad": [1, 2]})

    assert run.result.success, run.result.error
    assert run.calls == ["before"] * around + ["first", "bad"] * 2 + ["first"]


def test_an_until_success_loop_that_timed_out_starts_over() -> None:
    """The draft that failed its check must not pass in the retry."""
    calls: List[str] = []

    def run(data: Any, context: Any) -> Dict[str, Any]:
        calls.append(context.node_id)
        if calls == ["first", "bad"]:
            raise ValueError("a bad draft")
        if calls == ["first", "bad"] * 2:
            time.sleep(1.1)
        return {"call": calls.count(context.node_id)}

    engine = WorkflowEngine()
    engine.register_function("run", run)
    loop = _loop("loop", "first", "bad", condition_type="until_success")
    loop["timeout"] = {"value": 1, "unit": "seconds"}
    loop["error_handling"] = {"strategy": "retry", "max_retries": 1}
    definition = _workflow("parent", loop, _call("first"), _call("bad"))
    result = asyncio.run(engine.execute_async(definition, {"n": 3}))
    assert result.success, result.error
    assert calls == ["first", "bad"] * 3
    assert result.node_results["loop"].output["results"][0]["first"] == {"call": 3}


def test_a_retried_loop_gives_each_iteration_the_same_item() -> None:
    """Its filter reads an output of its body, which is that of a later iteration by then."""
    calls: List[Any] = []

    def run(data: Any, context: Any) -> Dict[str, Any]:
        calls.append((context.node_id, data["item"]))
        if len(calls) == 6:
            raise ValueError("the third mail")
        return dict(data)

    engine = WorkflowEngine()
    engine.register_function("run", run)
    item = {"input_mapping": {"item": {"from": "loop_current_item.output"}}}
    config = {**EACH, "filter_condition": "item != book.output.item"}
    loop = _loop("loop", "book", "mail", **config, max_iterations=9)
    loop["error_handling"] = {"strategy": "retry", "max_retries": 1}
    definition = _workflow("parent", loop, _call("book", **item), _call("mail", **item))
    result = asyncio.run(engine.execute_async(definition, {"n": 3, "items": [1, 2, 1, 1, 3]}))
    assert result.success, result.error
    assert [item for node_id, item in calls if node_id == "book"] == [1, 2, 1, 3]
    assert [item for node_id, item in calls if node_id == "mail"] == [1, 2, 1, 1, 3]


def _with_fallback(node: Node, fallback: str) -> Node:
    handling = {"strategy": "fallback", "fallback_node": fallback, "max_retries": 0}
    return {**node, "error_handling": handling}


@pytest.mark.parametrize("kind", [_conditional, _switch])
def test_a_fallback_decides_itself(kind: Callable[[str, str], Node]) -> None:
    main = _with_fallback(_conditional("main", "bad"), "other")
    run = Run([main, kind("other", "good"), _call("bad"), _call("good")], {"bad": ALWAYS})
    assert run.result.success, run.result.error
    assert run.calls == ["bad", "good"]


def test_a_fallback_checks_its_own_condition() -> None:
    met = {"condition_type": "until_condition", "success_condition": "workflow_input.n == 3"}
    main = _with_fallback(_loop("main", "bad", **{**met, "success_condition": "false"}), "other")
    run = Run([main, _loop("other", "good", **met), _call("bad"), _call("good")], {"bad": ALWAYS})
    assert run.result.success, run.result.error
    assert run.calls == ["bad"]


def test_a_fallback_that_starts_over_keeps_what_worked_before_it() -> None:
    group = _group("around", "main", error_handling={"strategy": "retry", "max_retries": 1})
    main = _with_fallback(_group("main", "first", "bad"), "other")
    other = _loop("other", "good", condition_type="until_success", max_iterations=1)
    nodes = [group, main, other, _call("first"), _call("bad"), _call("good")]
    run = Run(nodes, {"bad": [1], "good": ALWAYS})
    assert run.result.success, run.result.error
    assert run.calls == ["first", "bad", "good", "bad"]


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("main", [_loop("main", "bad"), _call("main"), _conditional("main", "bad")])
def test_a_resumed_run_goes_on_in_a_fallback(main: Node, changed: bool) -> None:
    checkpoints = CheckpointStore(TinyDBEngine(":memory:"))

    def engine() -> WorkflowEngine:
        return WorkflowEngine(checkpoints=checkpoints)

    nodes = [_with_fallback(main, "other"), _group("other", "first", "last", **FAIL)]
    nodes += [_call("first"), _call("last")] + [_call("bad")] * (main["node_type"] != "function")
    broken = {"main": ALWAYS, "bad": ALWAYS}
    failed = Run(nodes, {**broken, "last": ALWAYS}, engine)
    assert not failed.result.success and failed.calls[1:] == ["first", "last"]

    if changed:
        nodes[2] = _call("first", input_mapping={"n": {"from": "workflow_input.n"}})
    run_engine = engine()
    plan = run_engine.resumption(checkpoints, None).plan("r1", _workflow("parent", *nodes))
    actions = {n["node_id"]: n["action"] for n in plan.nodes}
    assert actions["first"] == ("run" if changed else "reuse")
    whole = run_engine.resumption(checkpoints, None).plan(
        "r1", _workflow("parent", *nodes), from_node="main"
    )
    assert "first" in whole.repeated["r1"]  # to warn of what it may have done
    checkpoints.resume("r1", "r2", plan.docs, plan.fresh, plan.repeated["r1"])
    resumed = Run(nodes, broken, engine, run_id="r2")
    assert resumed.result.success, resumed.result.error
    assert resumed.calls[1:] == ["first"] * changed + ["last"]


def test_a_retried_until_success_loop_decides_again() -> None:
    config = {"condition": "first.output.call == 3", "if_true": "good", "if_false": "bad"}
    check = {**_conditional("check", "bad"), "conditional_config": config, **FAIL}
    settings: Dict[str, Any] = {"condition_type": "until_success", "max_iterations": 2}
    loop = _loop("loop", "first", "check", **settings)
    loop["error_handling"] = {"strategy": "retry", "max_retries": 1}
    run = Run([loop, _call("first"), check, _call("good"), _call("bad")], {"bad": ALWAYS})

    assert run.result.success, run.result.error
    assert run.calls == ["first", "bad"] * 2 + ["first", "good"]


def test_a_run_that_resumes_a_failed_until_success_loop_starts_it_over() -> None:
    checkpoints = CheckpointStore(TinyDBEngine(":memory:"))

    def engine() -> WorkflowEngine:
        return WorkflowEngine(checkpoints=checkpoints)

    loop = _loop("loop", "first", "bad", condition_type="until_success", max_iterations=2)
    nodes = [_call("before"), loop, _call("first"), _call("bad")]
    assert not Run(nodes, {"bad": ALWAYS}, engine).result.success
    checkpoints.resume("r1", "r2")
    resumed = Run(nodes, {}, engine, run_id="r2")
    assert resumed.result.success, resumed.result.error
    assert resumed.calls == ["first", "bad"]


def test_a_retried_conditional_keeps_its_branch() -> None:
    nodes = [_conditional("outer", "group"), _group("group", "first", "bad", **FAIL)]
    run = Run([*nodes, _call("first"), _call("bad")], {"bad": [1]})

    assert run.result.success, run.result.error
    assert run.calls == ["first", "bad", "bad"]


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
    assert failed.count("second") == 1

    checkpoints.resume("r1", "r2")
    resumed = Run(nodes, {}, engine, run_id="r2")
    assert resumed.result.success, resumed.result.error
    assert resumed.calls == ["bad"]
    assert set(resumed.result.node_results["group"].output) == {"first", "inner"}
