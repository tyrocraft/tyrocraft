"""for_each loops whose iterations run at the same time (#443).

The order of the work is set by gates between the answers of ``ItemClient``.
"""

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pytest

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger, workflow_engine
from agent_framework.core.checkpoints import CHECKPOINTS_COLLECTION, CheckpointStore
from agent_framework.core.data_router import DataRouter
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.node_executor import NodeExecutionResult, NodeExecutor
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.tests.records import plain
from agent_framework.tests.test_checkpoints import _changed, _engine, _lose_worker, _node
from agent_framework.tests.test_human_in_the_loop import APPROVE


class ItemClient:
    """An async LLM double. Node ``a`` of item 0 is asked (``+a0``) and answered
    (``-a0``) with ``{"node": "a", "item": 0}``; ``events`` has the order. ``gates``: an
    answer waits for events (separated by spaces). ``fail``: requests that fail. ``hang``: those never
    answered (``lost`` is set once all of them were asked)."""

    def __init__(
        self,
        gates: Optional[Dict[str, str]] = None,
        fail: Iterable[str] = (),
        hang: Iterable[str] = (),
        invalid_once: Iterable[str] = (),
        tokens: int = 1,
    ) -> None:
        self.gates, self.fail, self.hang = gates or {}, set(fail), set(hang)
        self.invalid_once, self.tokens = set(invalid_once), tokens
        self.events: List[str] = []
        self.inputs: Dict[str, Any] = {}
        self.lost = threading.Event()
        self.aborted: List[str] = []
        self.active = self.most = 0
        self._happened: Dict[str, asyncio.Event] = {}
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    @property
    def asked(self) -> List[str]:
        return [event[1:] for event in self.events if event[0] == "+"]

    def _event(self, name: str) -> asyncio.Event:
        return self._happened.setdefault(name, asyncio.Event())

    def _log(self, name: str) -> None:
        self.events.append(name)
        self._event(name).set()

    async def create(self, **request: Any) -> Any:
        system = request["messages"][0]["content"]
        node = system.split("Node ", 1)[1].split()[0]
        text = "\n".join(m["content"] for m in request["messages"])
        data = json.loads(text.split("## Input Data", 1)[1].split("```json", 1)[1].split("```")[0])
        key = f"{node}{data.get('item', '')}"
        self.inputs[key] = data
        self.active += 1
        self.most = max(self.most, self.active)
        try:
            self._log(f"+{key}")
            if self.hang and self.hang <= set(self.asked):
                self.lost.set()
            if key in self.hang:
                await asyncio.Event().wait()
            for gate in self.gates.get(key, "").split():
                await asyncio.wait_for(self._event(gate).wait(), 10)
            self._log(f"-{key}")
        except asyncio.CancelledError:
            self.aborted.append(key)
            raise
        finally:
            self.active -= 1
        if key in self.fail:
            raise RuntimeError(f"{key} is down")
        answer: Any = {"node": node, "item": data.get("item")}
        if key in self.invalid_once:
            self.invalid_once.remove(key)
            answer = []
        message = SimpleNamespace(content=json.dumps(answer), tool_calls=None, refusal=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(total_tokens=self.tokens),
        )


def _task(node_id: str, dependencies: Tuple[str, ...] = (), **reads: Any) -> Dict[str, Any]:
    """A task whose input is the current item of loop ``l`` and the outputs it reads."""
    sources = [source.split(".")[0] for source in reads.values() if isinstance(source, str)]
    known = [source for source in sources if not source.endswith("_current_item")]
    node = _node(node_id, (*dependencies, *dict.fromkeys(known)))
    node["input_mapping"] = {
        name: {"from": source} if isinstance(source, str) else source
        for name, source in {"item": "l_current_item.output", **reads}.items()
        if source is not None
    }
    return node


def _function(node_id: str) -> Dict[str, Any]:
    """A node that calls the function of its name with the current item."""
    node = {k: v for k, v in _task(node_id).items() if k != "agent_component"}
    return {**node, "node_type": "function", "function_config": {"function": node_id}}


def _loop(node_id: str, body: List[str], dependencies: Tuple[str, ...] = (), **loop: Any) -> Any:
    config = {"condition_type": "for_each", "loop_body": body, **loop}
    config.setdefault("iterate_over", "workflow_input.items")
    return _node(node_id, dependencies, node_type="loop", loop_config=config)


def _workflow(*nodes: Dict[str, Any], **fields: Any) -> Dict[str, Any]:
    """The nodes, each of which fails after its first attempt unless it says otherwise."""
    return {
        "workflow_id": "w",
        "workflow_name": "W",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
        "nodes": [{"error_handling": {"strategy": "fail"}, **node} for node in nodes],
        **fields,
    }


def _two_step(limit: int = 3, **loop: Any) -> Dict[str, Any]:
    """Loop ``l`` over ``a`` and ``b`` (which reads ``a``), then ``z``, which reads both."""
    return _workflow(
        _loop("l", ["a", "b"], max_parallel_iterations=limit, **loop),
        _task("a"),
        _task("b", from_a="a.output.item"),
        _task("z", ("l",), item=None, a="a.output.item", b="b.output.item"),
    )


@pytest.fixture
def store(tmp_path: Path) -> TinyDBEngine:
    return TinyDBEngine(str(tmp_path / "status.json"))


def _run(
    tmp_path: Path,
    store: TinyDBEngine,
    client: ItemClient,
    workflow: Dict[str, Any],
    items: Any = 4,
    run_id: str = "r1",
) -> Any:
    items = list(range(items)) if isinstance(items, int) else items
    engine = _engine(tmp_path, client, store)  # type: ignore[arg-type]
    return asyncio.run(engine.execute_async(workflow, {"items": items}, run_id=run_id))


# -------------------------------------------------------------- order and data


def test_iterations_overlap_up_to_the_limit(tmp_path: Path, store: TinyDBEngine) -> None:
    # The first three are answered only once all of them were asked, in whatever order
    client = ItemClient(gates=dict.fromkeys(("a0", "a1", "a2"), "+a0 +a1 +a2"))

    result = _run(tmp_path, store, client, _two_step(limit=3), items=6)

    assert result.success, result.error
    assert client.most == 3
    # The fourth starts once one of the first three is through its body
    assert "-b" in "".join(client.events[: client.events.index("+a3")])


def test_results_are_in_item_order_and_later_nodes_read_the_last_items_outputs(
    tmp_path: Path, store: TinyDBEngine
) -> None:
    # The iterations finish in reverse
    client = ItemClient(gates={"b0": "-b1", "b1": "-b2"})

    result = _run(tmp_path, store, client, _two_step(), items=3)

    assert result.success, result.error
    assert [e for e in client.events if e.startswith("-b")] == ["-b2", "-b1", "-b0"]
    loop = result.node_results["l"]
    assert loop.output == {
        "iterations": 3,
        "results": [
            {"a": {"node": "a", "item": i}, "b": {"node": "b", "item": i}} for i in range(3)
        ],
    }
    assert [client.inputs[f"b{i}"]["from_a"] for i in range(3)] == [0, 1, 2]
    assert client.inputs["z"] == {"a": 2, "b": 2}
    assert result.metadata["intermediate_outputs"]["a"]["item"] == 2
    assert "l_current_item" not in result.metadata["intermediate_outputs"]


def test_the_last_items_result_is_kept_without_the_others(
    tmp_path: Path, store: TinyDBEngine
) -> None:
    client = ItemClient(gates={"a0": "-b2"})

    result = _run(tmp_path, store, client, _two_step(accumulate_results=False), items=3)

    output = result.node_results["l"].output
    assert output["iterations"] == 3
    assert [r["a"]["item"] for r in output["results"]] == [2]


@pytest.mark.parametrize(
    "limit, seen",
    [
        (None, [-1, 0, 1]),
        (1, [-1, 0, 1]),  # as without the setting: one after another
        (3, [-1, -1, -1]),  # side by side, an iteration sees no other's outputs
    ],
)
def test_only_iterations_in_sequence_read_the_one_before(
    tmp_path: Path, store: TinyDBEngine, limit: Optional[int], seen: List[int]
) -> None:
    workflow = _workflow(
        _loop("l", ["a"], **({} if limit is None else {"max_parallel_iterations": limit})),
        _task("a", before={"from": "a.output.item", "default": -1}),
    )
    client = ItemClient()

    result = _run(tmp_path, store, client, workflow, items=3)

    assert result.success, result.error
    assert [client.inputs[f"a{i}"]["before"] for i in range(3)] == seen
    if limit != 3:
        assert client.events == ["+a0", "-a0", "+a1", "-a1", "+a2", "-a2"]


def _branches(container: str) -> Dict[str, Any]:
    """Each iteration chooses ``x`` (even items) or ``y`` by the output of its own ``a``."""
    if container == "conditional":
        config = {"condition": "a.output.item == 0", "if_true": "x", "if_false": "y"}
        choose = _node("k", node_type="conditional", conditional_config=config)
    else:
        cases = {"0": "x", "2": "x"}
        config = {"switch_field": "a.output.item", "cases": cases, "default": "y"}
        choose = _node("k", node_type="switch", switch_config=config)
    return _workflow(
        _loop("l", ["a", "k", "b"], max_parallel_iterations=3),
        _task("a"),
        choose,
        _task("x", item="a.output.item"),
        _task("y", item="a.output.item"),
        _task("b", branch="k.output.branch_executed", of="k.output.branch_output.item"),
        _task("z", ("l",), item=None, x="x.output.item", y="y.output.item", b="b.output.item"),
    )


@pytest.mark.parametrize(
    "container, chosen",
    [("conditional", "xyyy"), ("switch", "xyxy")],
    ids=["conditional", "switch"],
)
def test_each_iteration_chooses_its_own_branch(
    tmp_path: Path, store: TinyDBEngine, container: str, chosen: str
) -> None:
    client = ItemClient(gates={"a0": "+a2", "b1": "+b3"})

    result = _run(tmp_path, store, client, _branches(container))

    assert result.success, result.error
    assert [client.inputs[f"b{i}"]["branch"] for i in range(4)] == list(chosen)
    assert [client.inputs[f"b{i}"]["of"] for i in range(4)] == [0, 1, 2, 3]
    assert sorted(k for k in client.inputs if k[0] in "xy") == sorted(
        f"{node}{i}" for i, node in enumerate(chosen)
    )
    # As in sequence: the last item that ran the branch
    assert client.inputs["z"] == {"x": chosen.rindex("x"), "y": 3, "b": 3}


@pytest.mark.parametrize("outer, inner", [(2, 2), (1, 2), (2, 1), (1, 1)])
def test_nested_loops(tmp_path: Path, store: TinyDBEngine, outer: int, inner: int) -> None:
    workflow = _workflow(
        _loop("o", ["name", "l", "after"], max_parallel_iterations=outer),
        _loop(
            "l",
            ["a", "b"],
            iterate_over="o_current_item.output.items",
            max_parallel_iterations=inner,
        ),
        _task("name", item="o_current_item.output.name"),
        _task("a", group="name.output.item"),
        _task("b", from_a="a.output.item", group="name.output.item"),
        _task("after", item="o_current_item.output.name", last="b.output.item"),
        _task("z", ("o",), item=None, last="b.output.item"),
    )
    items = [{"name": "g", "items": [0, 1, 2]}, {"name": "h", "items": [3, 4]}]
    gates = {"a0": "+a1"} if inner > 1 else {}
    if outer > 1:
        gates["b2"] = "+afterh"  # the second group is done first
    client = ItemClient(gates=gates)

    result = _run(tmp_path, store, client, workflow, items=items)

    assert result.success, result.error
    results = result.node_results["o"].output["results"]
    assert [[r["b"]["item"] for r in each["l"]["results"]] for each in results] == [
        [0, 1, 2],
        [3, 4],
    ]
    assert [client.inputs[f"b{i}"]["group"] for i in range(5)] == list("ggghh")
    assert [client.inputs[f"b{i}"]["from_a"] for i in range(5)] == list(range(5))
    assert client.inputs["afterg"]["last"] == 2 and client.inputs["afterh"]["last"] == 4
    assert client.inputs["z"] == {"last": 4}


@pytest.mark.parametrize("limit", [1, 2, 9])
def test_the_filter_and_max_iterations_count_as_in_sequence(
    tmp_path: Path, store: TinyDBEngine, limit: int
) -> None:
    workflow = _two_step(limit, filter_condition="item != 1", max_iterations=3)
    client = ItemClient(gates={"a0": "+a2"} if limit > 1 else {})

    result = _run(tmp_path, store, client, workflow, items=[0, 1, 2, 1, 3, 1, 4])

    assert result.success, result.error
    assert sorted(client.asked) == ["a0", "a2", "a3", "b0", "b2", "b3", "z"]
    loop = result.node_results["l"]
    assert [r["a"]["item"] for r in loop.output["results"]] == [0, 2, 3]
    assert loop.metadata["actual_iterations"] == 3
    # The items after the last iteration are not looked at
    assert (loop.metadata["items_total"], loop.metadata["items_filtered_out"]) == (7, 2)


def test_each_iteration_keeps_its_own_lessons_and_another_run_in_it_its_own_data() -> None:
    router, other = DataRouter({"items": [0, 1]}), DataRouter({})
    executor = NodeExecutor(SchemaResolver(), SimpleNamespace(chat=None), router)  # type: ignore[arg-type]
    both = asyncio.Barrier(2)
    read: Dict[int, Any] = {}

    async def run_body(nodes: List[str], strategy: str) -> List[NodeExecutionResult]:
        item: Any = router.get_output("l_current_item")
        router.recalled["a"] = ("fingerprint", [{"lesson": item}])
        other.store_output("theirs", {"item": item})  # a workflow that a function node runs
        await both.wait()
        read[item] = router.recalled["a"]
        return [NodeExecutionResult("a", "task")]

    executor.set_group_executor(run_body)

    asyncio.run(executor.execute_node_async(_loop("l", ["a"], max_parallel_iterations=2)))

    assert read == {n: ("fingerprint", [{"lesson": n}]) for n in (0, 1)}
    assert router.recalled["a"] == read[1]  # after the loop: the last item's
    assert router.node_outputs == {} and other.node_outputs == {"theirs": {"item": 1}}


# ---------------------------------------------------------- status and people


def test_attempts_tokens_and_iterations_are_recorded_per_iteration(
    tmp_path: Path, store: TinyDBEngine
) -> None:
    client = ItemClient(gates={"a0": "+a2"}, invalid_once=["a1"], tokens=10)

    result = _run(tmp_path, store, client, _two_step(), items=3)

    assert result.success, result.error
    records = plain(WorkflowStatusLogger(store=store).get_node_runs("r1"))
    of_a = {n["loop_iteration"]: n for n in records if n["node_id"] == "a"}
    assert {i: n["llm_attempts"] for i, n in of_a.items()} == {0: 1, 1: 2, 2: 1}
    assert {i: n["total_tokens"] for i, n in of_a.items()} == {0: 10, 1: 20, 2: 10}
    assert [bool(of_a[i]["correction_errors"]) for i in range(3)] == [False, True, False]
    assert {n["parent_node_id"] for n in of_a.values()} == {"l"}


def test_each_iteration_gets_its_own_persons_answer(tmp_path: Path, store: TinyDBEngine) -> None:
    ask = {**APPROVE, "input_mapping": {"item": {"from": "l_current_item.output"}}}
    ask["dependencies"] = []
    workflow = _workflow(
        _loop("l", ["approve", "b"], max_parallel_iterations=2),
        ask,
        _task("b", answer="approve.output.response.result"),
    )
    client, escalations = ItemClient(), EscalationStore(store, poll_seconds=0.02)
    engine = _engine(tmp_path, client, store)  # type: ignore[arg-type]
    engine._escalations = escalations

    async def main() -> Any:
        run = asyncio.create_task(engine.execute_async(workflow, {"items": [0, 1]}, run_id="r1"))
        for _ in range(500):
            asked = await asyncio.to_thread(escalations.query, status="open")
            if len(asked) == 2:  # both wait at the same time
                break
            await asyncio.sleep(0.02)
        by_item = {plain(e)["context"]["item"]: e.escalation_id for e in asked}
        for item in (1, 0):
            response = {"result": f"for {item}"}
            await asyncio.to_thread(
                escalations.resolve, by_item[item], "edit", response, responder="kim"
            )
        return await run

    result = asyncio.run(main())

    assert result.success, result.error
    assert [client.inputs[f"b{i}"]["answer"] for i in range(2)] == ["for 0", "for 1"]


# ----------------------------------------------------------- limits and failure


@pytest.mark.parametrize("limit, started", [(1, 2), (2, 2), (3, 3)])
def test_no_iteration_starts_once_the_token_budget_is_used_up(
    tmp_path: Path, store: TinyDBEngine, limit: int, started: int
) -> None:
    workflow = _workflow(
        _loop("l", ["f", "a"], max_parallel_iterations=limit),
        _function("f"),
        _task("a"),
        inherited_constraints={"token_budget": 15},
    )
    all_asked = " ".join(f"+a{i}" for i in range(limit))
    client = ItemClient(gates={f"a{i}": all_asked for i in range(limit)}, tokens=10)
    engine = _engine(tmp_path, client, store)  # type: ignore[arg-type]
    called: List[int] = []
    engine.register_function("f", lambda data, context: called.append(data["item"]) or {})

    result = asyncio.run(engine.execute_async(workflow, {"items": list(range(6))}, run_id="r1"))

    assert not result.success and "budget" in result.error
    # Those already running end normally, over the budget
    assert sorted(client.asked) == [f"a{i}" for i in range(started)]
    assert result.metadata["tokens_used"] == 10 * started
    # In sequence, the first task node of the next iteration refuses to start
    assert sorted(called) == list(range(started if limit > 1 else started + 1))


def test_no_iteration_starts_once_the_time_is_up(
    tmp_path: Path, store: TinyDBEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = ItemClient(gates={"a0": "+a1"})
    engine = _engine(tmp_path, client, store)  # type: ignore[arg-type]
    loop = _loop("l", ["f", "a"], max_parallel_iterations=2)
    workflow = _workflow(loop, _function("f"), _task("a"))
    called: List[int] = []

    def use_up_the_time(data: Dict[str, Any], context: Any) -> Dict[str, Any]:
        called.append(data["item"])
        if data["item"] == 2:
            [run] = running
            run._executor._workflow_deadline = 0.0
        return {}

    engine.register_function("f", use_up_the_time)
    running: List[WorkflowEngine] = []  # the run's own copy of the engine
    initialize = WorkflowEngine._initialize_execution
    monkeypatch.setattr(
        WorkflowEngine,
        "_initialize_execution",
        lambda self, *args: (running.append(self), initialize(self, *args))[1],
    )

    result = asyncio.run(engine.execute_async(workflow, {"items": list(range(9))}, run_id="r1"))

    assert not result.success and "timed out" in result.error.lower()
    assert "a2" not in client.asked
    assert max(called) <= 3  # the other running iteration may be the next item's


@pytest.mark.parametrize("fail", [["a1"], ["a1", "a0"]], ids=["one", "two"])
def test_a_failing_iteration_lets_the_running_ones_finish(
    tmp_path: Path, store: TinyDBEngine, fail: List[str]
) -> None:
    # Item 1 fails while item 0 and 2 are in their first node
    client = ItemClient(gates={"a1": "+a2", "a0": "-a1", "a2": "-a0"}, fail=fail)

    result = _run(tmp_path, store, client, _two_step(), items=6)

    assert not result.success
    # Two errors: the first in item order counts, not the first in time
    first = min(fail)
    assert (
        f"failed at iteration {first[1]}/10" in result.error and f"{first} is down" in result.error
    )
    finished = {"a0", "a1", "a2", "b0", "b2"} - ({"b0"} if "a0" in fail else set())
    assert set(client.asked) == finished


def test_a_condition_that_fails_lets_the_running_iterations_finish(
    tmp_path: Path, store: TinyDBEngine
) -> None:
    workflow = _two_step(filter_condition="item < 9")
    client = ItemClient()

    result = _run(tmp_path, store, client, workflow, items=[0, 1, "x", 3])

    assert not result.success and "failed at iteration 2/10" in result.error
    assert sorted(client.asked) == ["a0", "a1", "b0", "b1"]


def test_a_retried_loop_starts_over(tmp_path: Path, store: TinyDBEngine) -> None:
    client = ItemClient(fail=["b1"])
    workflow = _two_step()
    workflow["nodes"][0]["error_handling"] = {"strategy": "retry", "max_retries": 1}
    failures: List[str] = []

    class FailsOnce(set):  # type: ignore[type-arg]
        def __contains__(self, key: object) -> bool:
            failed = key == "b1" and not failures
            failures.extend(["b1"] if failed else [])
            return failed

    client.fail = FailsOnce()

    result = _run(tmp_path, store, client, workflow, items=3)

    assert result.success, result.error
    assert sorted(client.asked) == [
        "a0",
        "a0",
        "a1",
        "a1",
        "a2",
        "a2",
        *"b0 b0 b1 b1 b2 b2".split(),
        "z",
    ]
    assert [r["b"]["item"] for r in result.node_results["l"].output["results"]] == [0, 1, 2]


# ----------------------------------------------------------- cancel and resume


def test_a_cancel_request_stops_all_running_iterations(
    tmp_path: Path, store: TinyDBEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_engine, "CANCEL_POLL_SECONDS", 0.05)
    client = ItemClient(hang=["b0", "a1", "a2"])
    escalations = EscalationStore(store)
    engine = _engine(tmp_path, client, store)  # type: ignore[arg-type]
    engine._escalations = escalations

    async def main() -> Any:
        items = {"items": list(range(5))}
        run = asyncio.create_task(engine.execute_async(_two_step(), items, run_id="r1"))
        assert await asyncio.to_thread(client.lost.wait, 10)
        await asyncio.to_thread(escalations.cancel_run, "r1", "kim")
        return await run

    result = asyncio.run(main())

    assert result.metadata["cancelled"] is True and result.error == "Cancelled by kim"
    assert sorted(client.asked) == ["a0", "a1", "a2", "b0"]
    records = plain(WorkflowStatusLogger(store=store).get_node_runs("r1"))
    ended = sorted((n["node_id"], n["loop_iteration"] or 0, n["error_type"]) for n in records)
    cancelled = "WorkflowCancelledError"
    assert ended == [
        ("a", 0, None),
        ("a", 1, cancelled),
        ("a", 2, cancelled),
        ("b", 0, cancelled),
        ("l", 0, cancelled),
    ]
    assert not [n for n in records if n["status"] == "running"]


def test_a_cancel_request_waits_until_the_iterations_ends_are_recorded(
    tmp_path: Path, store: TinyDBEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop doesn't cancel iterations again that the request already stopped (#470)."""
    monkeypatch.setattr(workflow_engine, "CANCEL_POLL_SECONDS", 0.01)
    iterations: List[Any] = []  # their tasks
    all_run, may_write = threading.Event(), threading.Event()
    writing = threading.Semaphore(0)
    node_finished, stop_nodes = WorkflowStatusLogger.node_finished, NodeExecutor._stop_nodes

    async def hang(*_: Any) -> Dict[str, Any]:
        iterations.append(asyncio.current_task())
        if len(iterations) == 3:
            all_run.set()
        await asyncio.Event().wait()
        return {}

    def slow_write(*args: Any, **kwargs: Any) -> None:
        writing.release()
        may_write.wait(10)
        node_finished(*args, **kwargs)

    def stop_the_loop_last(executor: NodeExecutor) -> None:
        # Else their order in the set decides whether a second cancel does any harm
        tasks = executor._tasks
        executor._tasks = set(iterations)
        stop_nodes(executor)
        executor._tasks = tasks
        stop_nodes(executor)

    monkeypatch.setattr(WorkflowStatusLogger, "node_finished", slow_write)
    monkeypatch.setattr(NodeExecutor, "_stop_nodes", stop_the_loop_last)
    engine = _engine(tmp_path, ItemClient(), store)  # type: ignore[arg-type]
    engine._escalations = escalations = EscalationStore(store)
    engine.register_function("f", hang)
    workflow = _workflow(_loop("l", ["f"], max_parallel_iterations=3), _function("f"))

    async def main() -> Any:
        run = asyncio.create_task(engine.execute_async(workflow, {"items": [0, 1, 2]}, run_id="r1"))
        try:
            assert await asyncio.to_thread(all_run.wait, 10)
            await asyncio.to_thread(escalations.cancel_run, "r1", "kim")
            for _ in iterations:
                assert await asyncio.to_thread(writing.acquire, timeout=5)
            for _ in range(10):  # a second cancel would end them within a few loop steps
                await asyncio.sleep(0)
            assert not any(task.done() for task in iterations)
        finally:
            may_write.set()
        await run
        return plain(WorkflowStatusLogger(store=store).get_node_runs("r1"))

    records = asyncio.run(main())

    ended = sorted((n["node_id"], n["loop_iteration"] or 0, n["error_type"]) for n in records)
    cancelled = "WorkflowCancelledError"
    assert ended == [
        ("f", 0, cancelled),
        ("f", 1, cancelled),
        ("f", 2, cancelled),
        ("l", 0, cancelled),
    ]


def _lose_with_a_gap(tmp_path: Path, store: TinyDBEngine, workflow: Dict[str, Any]) -> None:
    """Lose the worker while ``b`` of item 1 runs; the iterations of items 0, 2 and 3 have
    finished."""
    lost = ItemClient(hang=["b1"])
    engine = _engine(tmp_path, lost, store)  # type: ignore[arg-type]
    execute = engine.execute_async
    engine.execute_async = lambda w, _, run_id: execute(  # type: ignore[method-assign]
        w, {"items": list(range(4))}, run_id=run_id
    )
    _lose_worker(engine, lost, workflow, saved="l/3/b")  # type: ignore[arg-type]
    assert sorted(lost.asked) == ["a0", "a1", "a2", "a3", "b0", "b1", "b2", "b3"]
    paths = {d["path"] for d in store.find(CHECKPOINTS_COLLECTION) if "path" in d}
    assert paths == {f"l/{i}/{node}" for i in range(4) for node in "ab"} - {"l/1/b"}


@pytest.mark.parametrize("limit", [3, 1], ids=["parallel", "in sequence"])
def test_a_lost_run_goes_on_with_the_gap(tmp_path: Path, store: TinyDBEngine, limit: int) -> None:
    """Also if the limit was lowered meanwhile."""
    _lose_with_a_gap(tmp_path, store, _two_step(max_iterations=4))
    client = ItemClient()

    result = _run(tmp_path, store, client, _two_step(limit, max_iterations=4))

    assert result.success, result.error
    assert client.asked == ["b1", "z"]
    assert client.inputs["b1"] == {"item": 1, "from_a": 1}
    assert client.inputs["z"] == {"a": 3, "b": 3}
    results = result.node_results["l"].output["results"]
    assert [(r["a"]["item"], r["b"]["item"]) for r in results] == [(i, i) for i in range(4)]


@pytest.mark.parametrize(
    "fail, node_id, from_node, kept, expected",
    [
        (["b1"], None, None, 3, "b1 z"),
        (["b1"], "l", None, 3, "b1 z"),  # another limit
        (["b1"], "b", None, 3, "b1 z"),  # finished iterations are kept whatever changed
        (["b1"], "a", None, 3, "a1 b1 z"),
        (["b1", "b2"], "a", None, 2, "a1 a2 b1 b2 z"),
        (["b1"], None, "l/2/b", 1, "a3 b1 b2 b3 z"),  # a1 is before the chosen node
        (["b1"], None, "l/2/a", 1, "a2 a3 b1 b2 b3 z"),
        (["b1"], "a", "l/2/b", 1, "a1 a2 a3 b1 b2 b3 z"),
        (["b1"], None, "l/0/b", 0, "a1 a2 a3 b0 b1 b2 b3 z"),
    ],
)
def test_a_run_that_resumes_a_failed_one_fills_its_gaps(
    tmp_path: Path,
    store: TinyDBEngine,
    fail: List[str],
    node_id: Optional[str],
    from_node: Optional[str],
    kept: int,
    expected: str,
) -> None:
    workflow = _two_step(limit=4, max_iterations=4)
    failed = _run(tmp_path, store, ItemClient(gates={"b1": "+b3"}, fail=fail), workflow)
    assert not failed.success
    changed = {None: workflow, "l": _two_step(limit=2, max_iterations=4)}.get(node_id) or _changed(
        workflow, str(node_id)
    )
    client, checkpoints = ItemClient(), CheckpointStore(store)
    engine = _engine(tmp_path, client, store)  # type: ignore[arg-type]

    resumption = engine.resumption(checkpoints, WorkflowStatusLogger(store=store))
    plan = resumption.plan("r1", changed, from_node)
    checkpoints.resume("r1", "r2", plan.docs, plan.fresh, plan.repeated["r1"])
    result = asyncio.run(engine.execute_async(changed, {"items": list(range(4))}, run_id="r2"))

    assert result.success, result.error
    assert sorted(client.asked) == expected.split()
    results = result.node_results["l"].output["results"]
    assert [(r["a"]["item"], r["b"]["item"]) for r in results] == [(i, i) for i in range(4)]
    assert client.inputs["z"] == {"a": 3, "b": 3}
    [loop] = [n for n in plan.nodes if n["node_id"] == "l"]
    assert loop["iterations"] == kept


def test_the_plan_of_a_loop_with_several_unfinished_iterations(
    tmp_path: Path, store: TinyDBEngine
) -> None:
    workflow = _two_step(limit=4, max_iterations=4)
    _run(tmp_path, store, ItemClient(gates={"a2": "+a3"}, fail=["b0", "a2"]), workflow)
    engine = _engine(tmp_path, ItemClient(), store)  # type: ignore[arg-type]
    resumption = engine.resumption(CheckpointStore(store), WorkflowStatusLogger(store=store))

    plan = resumption.plan("r1", workflow)

    assert [(n["node_id"], n["action"], n["reason"]) for n in plan.nodes] == [
        ("l", "continue", "not finished"),
        ("a", "reuse", "finished (iteration 0)"),
        ("b", "run", "not finished (iteration 0)"),
        ("a", "run", "not finished (iteration 2)"),
        ("b", "run", "not finished (iteration 2)"),
        ("z", "run", "not finished"),
    ]


def test_child_runs_of_later_iterations_without_a_checkpoint_start_over_too(
    tmp_path: Path, store: TinyDBEngine
) -> None:
    workflow = _two_step(limit=4, max_iterations=4)
    fail = ["b0", "a1", "a2", "a3"]  # only a of item 0 finished
    _run(tmp_path, store, ItemClient(gates={"a1": "-a0"}, fail=fail), workflow)
    engine = _engine(tmp_path, ItemClient(), store)  # type: ignore[arg-type]
    resumption = engine.resumption(CheckpointStore(store), WorkflowStatusLogger(store=store))

    plan = resumption.plan("r1", workflow, "l/0/a")

    assert {"l/1", "l/2", "l/3"} <= set(plan.fresh)
