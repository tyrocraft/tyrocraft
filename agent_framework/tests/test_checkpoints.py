"""Per-node checkpoints: a run executed again under its run ID resumes (#261)."""

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from agent_framework.core.checkpoints import CHECKPOINTS_COLLECTION, CheckpointStore
from agent_framework.core.node_executor import NodeExecutionResult, NodeExecutor
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.core.workflow_exceptions import WorkflowError
from agent_framework.dry_run import DryRunClient
from agent_framework.tests.records import plain

EXAMPLES = Path(__file__).parents[1] / "workflows" / "templates"


class RecordingClient(DryRunClient):
    """A dry-run client that keeps each request's messages."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: List[Any] = []
        answer = self.chat.completions.create

        def create(**request: Any) -> Any:
            self.requests.append(request["messages"])
            return answer(**request)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


class KeptCheckpoints(CheckpointStore):
    """Checkpoints that outlive the run: its worker died before the run finished."""

    def clear(self, run_id: str) -> int:
        return 0


def _workflow(file: str) -> Dict[str, Any]:
    workflow: Dict[str, Any] = json.loads((EXAMPLES / file).read_text())
    return workflow


class CountingClient(RecordingClient):
    """Reports 10 tokens per request."""

    def __init__(self) -> None:
        super().__init__()
        create = self.chat.completions.create

        def counted(**request: Any) -> Any:
            response = create(**request)
            response.usage = SimpleNamespace(total_tokens=10)
            return response

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=counted))


def _execute(
    store: TinyDBEngine,
    checkpoints: CheckpointStore,
    workflow: Dict[str, Any],
    client: Any = None,
    on_start: Any = None,
) -> tuple[Any, RecordingClient, WorkflowStatusLogger]:
    client = client or RecordingClient()
    status = WorkflowStatusLogger(store=store)
    engine = WorkflowEngine(
        llm_client=client, default_model="dry-run", status_logger=status, checkpoints=checkpoints
    )
    if on_start is not None:
        engine.register_hook("start", on_start)
        workflow = {**workflow, "hooks": {"on_start": "start"}}
    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0], run_id="r1")
    return result, client, status


@pytest.fixture
def store(tmp_path: Path) -> TinyDBEngine:
    return TinyDBEngine(str(tmp_path / "status.json"))


def test_checkpoint_round_trip(store: TinyDBEngine) -> None:
    checkpoints = CheckpointStore(store)
    result = NodeExecutionResult("a", "task", output={"x": 1}, metadata={"can_fail_gracefully": 0})
    checkpoints.save("r1", result, {"a": {"x": 1}})
    checkpoints.save("r1", result, {"a": {"x": 2}})  # replaces
    assert checkpoints.load("r1") == {"a": (result, {"a": {"x": 2}})}
    checkpoints.save("r1", result, {"a": {"x": 3}}, path="loop/1/a")  # a loop body's node
    assert checkpoints.load("r1")["loop/1/a"] == (result, {"a": {"x": 3}})
    assert checkpoints.clear("r1") == 2
    assert checkpoints.load("r2") == {}
    assert checkpoints.load("r1") == {}


@pytest.mark.parametrize(
    "file, unfinished",
    [
        ("simple_sequential_workflow.json", "generate_report"),
        # DAG with group, loop, switch and conditional containers
        ("support_ticket_triage.json", "compose_reply"),
    ],
)
def test_a_run_executed_again_skips_its_checkpointed_nodes(
    store: TinyDBEngine, file: str, unfinished: str
) -> None:
    workflow = _workflow(file)
    first, first_client, _ = _execute(store, KeptCheckpoints(store), workflow)
    assert first.success, first.error
    # The worker died while the last node was running: no checkpoint for it
    store.delete(CHECKPOINTS_COLLECTION, {"run_id": "r1", "node_id": unfinished})
    nodes_before = len(WorkflowStatusLogger(store=store).get_node_runs("r1"))

    again, client, status = _execute(store, CheckpointStore(store), workflow)

    assert again.success, again.error
    # Only the unfinished node ran again, with the same (restored) input
    assert client.requests == [first_client.requests[-1]]
    assert again.output == first.output
    assert set(again.node_results) == set(first.node_results)
    new_nodes = plain(status.get_node_runs("r1"))[nodes_before:]
    assert [n["node_id"] for n in new_nodes] == [unfinished]
    assert store.find(CHECKPOINTS_COLLECTION) == []  # gone once the run finished


def test_a_resumed_run_counts_the_tokens_of_its_restored_nodes(store: TinyDBEngine) -> None:
    workflow = _workflow("simple_sequential_workflow.json")
    workflow["inherited_constraints"] = {
        "domain": None,
        "tone": None,
        "audience": None,
        "other_constraints": [],
        "token_budget": 25,
    }
    first, _, _ = _execute(store, KeptCheckpoints(store), workflow, CountingClient())
    # 3 nodes x 10 tokens: the third node starts with 5 left and runs over
    assert first.metadata["tokens_used"] == 30
    store.delete(CHECKPOINTS_COLLECTION, {"run_id": "r1", "node_id": "generate_report"})

    again, client, _ = _execute(store, CheckpointStore(store), workflow, CountingClient())

    # The two restored nodes count: the budget allows the third node as before, no more
    assert len(client.requests) == 1
    assert again.metadata["tokens_used"] == 30


def test_on_start_hooks_run_once_per_run(store: TinyDBEngine) -> None:
    calls: List[Any] = []
    workflow = _workflow("simple_sequential_workflow.json")
    first, _, _ = _execute(store, KeptCheckpoints(store), workflow, on_start=calls.append)
    assert first.success and len(calls) == 1
    store.delete(CHECKPOINTS_COLLECTION, {"run_id": "r1", "node_id": "generate_report"})

    again, _, _ = _execute(store, CheckpointStore(store), workflow, on_start=calls.append)

    assert again.success and len(calls) == 1  # the resumed run didn't run it again
    assert store.find(CHECKPOINTS_COLLECTION) == []
    # Executed again once finished (checkpoints cleared), the run starts over
    _execute(store, CheckpointStore(store), workflow, on_start=calls.append)
    assert len(calls) == 2


def test_without_checkpoints_nothing_is_saved(store: TinyDBEngine) -> None:
    client = RecordingClient()
    engine = WorkflowEngine(llm_client=client, default_model="dry-run")
    workflow = _workflow("simple_sequential_workflow.json")
    assert engine.execute(workflow, workflow["workflow_input"]["examples"][0]).success
    assert store.find(CHECKPOINTS_COLLECTION) == []


def test_a_failed_run_keeps_its_checkpoints_but_starts_over_under_its_own_id(
    store: TinyDBEngine,
) -> None:
    saved: List[str] = []

    class Watched(CheckpointStore):
        def save(
            self,
            run_id: str,
            result: NodeExecutionResult,
            outputs: Any,
            tokens_used: int = 0,
            path: Any = None,
        ) -> None:
            saved.append(result.node_id)
            super().save(run_id, result, outputs, tokens_used, path)

    class Failing(RecordingClient):
        def __init__(self) -> None:
            super().__init__()
            answer = self.chat.completions.create

            def create(**request: Any) -> Any:
                if len(self.requests) >= 2:
                    raise RuntimeError("down")
                return answer(**request)

            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    workflow = _workflow("simple_sequential_workflow.json")
    engine = WorkflowEngine(
        llm_client=Failing(), default_model="dry-run", checkpoints=Watched(store)
    )
    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0], run_id="r1")
    assert not result.success and saved[:2] == ["extract_insights", "analyze_patterns"]
    kept = CheckpointStore(store)
    assert set(kept.load("r1")) >= {"extract_insights", "analyze_patterns"}
    start = kept.start("r1")
    assert start and start["finished"] and start["definition"] == workflow

    again, client, _ = _execute(store, kept, workflow)
    assert again.success and len(client.requests) == len(again.node_results)
    assert store.find(CHECKPOINTS_COLLECTION) == []


# ----------------------------------------------- children of containers (#294)


def _node(node_id: str, dependencies: tuple = (), **fields: Any) -> Dict[str, Any]:
    if fields:  # a container
        return {"node_id": node_id, "dependencies": list(dependencies), **fields}
    inline = {"source_type": "inline", "inline": {"type": "object"}}
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": list(dependencies),
        "input_mapping": {},
        "output_mapping": {},
        "agent_component": {
            "input_schema": inline,
            "output_schema": inline,
            "system_prompt": {"source_type": "inline", "inline": f"Node {node_id}"},
        },
    }


def _loop_workflow(loop: Dict[str, Any]) -> Dict[str, Any]:
    """Loop ``l`` (body: task ``a`` and sequential group ``g`` of ``b`` and ``c``),
    then task ``z``."""
    return {
        "workflow_id": "w",
        "workflow_name": "W",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
        "nodes": [
            _node("l", node_type="loop", loop_config={"loop_body": ["a", "g"], **loop}),
            _node("a"),
            _node("g", node_type="group", group_nodes=["b", "c"], group_execution="sequential"),
            _node("b"),
            _node("c"),
            _node("z", ("l",)),
        ],
    }


class NodeClient:
    """An async LLM double answering ``{"node": <id>, "call": <n-th call of it>}``;
    with ``lose_at``, that call never answers (its worker is lost there); with
    ``lose_node``, that node's first call (whatever the order of parallel members)."""

    def __init__(self, lose_at: Optional[int] = None, lose_node: Optional[str] = None) -> None:
        self.calls: List[str] = []
        self.lose_at = lose_at
        self.lose_node = lose_node
        self.lost = threading.Event()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **request: Any) -> Any:
        node = request["messages"][0]["content"].split("Node ", 1)[1].split()[0]
        self.calls.append(node)
        if len(self.calls) == self.lose_at or (
            node == self.lose_node and node not in self.calls[:-1]
        ):
            self.lost.set()
            await asyncio.sleep(60)
        content = json.dumps({"node": node, "call": self.calls.count(node)})
        message = SimpleNamespace(content=content, tool_calls=None, refusal=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=1)
        )


def _engine(tmp_path: Path, client: NodeClient, store: TinyDBEngine) -> WorkflowEngine:
    from agent_framework.core.prompt_loader import PromptLoader
    from agent_framework.core.schema_loader import SchemaLoader

    schemas = tmp_path / "schemas"
    schemas.mkdir(parents=True, exist_ok=True)
    (schemas / "workflow_definition_schema.json").write_text(
        json.dumps({"type": "object", "required": ["workflow_id", "nodes"]})
    )
    return WorkflowEngine(
        llm_client=client,
        default_model="m",
        schema_loader=SchemaLoader(str(schemas)),
        prompt_loader=PromptLoader(str(tmp_path)),
        status_logger=WorkflowStatusLogger(store=store),
        checkpoints=CheckpointStore(store),
    )


def _lose_worker(
    engine: WorkflowEngine, client: NodeClient, workflow: Dict[str, Any], saved: str = ""
) -> None:
    """Run until the client's ``lose_at``-th call (and the checkpoint at path
    ``saved``, if given, exists), then cancel the run's task."""
    store = engine._checkpoints.store  # type: ignore[union-attr]

    async def main() -> None:
        task = asyncio.create_task(engine.execute_async(workflow, {}, run_id="r1"))
        assert await asyncio.to_thread(client.lost.wait, 5)
        for _ in range(500):
            if not saved or store.find_one(CHECKPOINTS_COLLECTION, {"path": saved}):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())


@pytest.mark.parametrize(
    "loop",
    [
        {"condition_type": "count", "count": 3, "max_iterations": 10},
        # A while loop: its condition is evaluated again from the restored outputs
        {"condition_type": "until_condition", "success_condition": "c.output.call == 3"},
        {"condition_type": "count", "count": 3, "accumulate_results": False},
    ],
)
# 5: b of iteration 1 (the nested group's first member); 6: c (its second); 7: a
@pytest.mark.parametrize("lose_at", [5, 6, 7])
def test_a_run_lost_inside_a_loop_resumes_at_the_unfinished_child(
    tmp_path: Path, loop: Dict[str, Any], lose_at: int
) -> None:
    workflow = _loop_workflow(loop)
    full = NodeClient()
    uninterrupted = _engine(tmp_path / "1", full, TinyDBEngine(str(tmp_path / "1.json")))
    expected = asyncio.run(uninterrupted.execute_async(workflow, {}, run_id="r0"))
    assert expected.success, expected.error
    assert full.calls == ["a", "b", "c"] * 3 + ["z"]

    store = TinyDBEngine(str(tmp_path / "status.json"))
    lost = NodeClient(lose_at)
    _lose_worker(_engine(tmp_path, lost, store), lost, workflow)
    paths = {d["path"] for d in store.find(CHECKPOINTS_COLLECTION) if "path" in d}
    assert "l/0/g/c" in paths and "l/0/g" in paths and "l/0/a" in paths
    assert "l" not in paths  # the loop itself was still running

    # Another worker: the finished iterations and children are not run again
    resumed = NodeClient()
    resumed.calls = lost.calls[: lose_at - 1]  # the answers count on as before
    result = asyncio.run(_engine(tmp_path, resumed, store).execute_async(workflow, {}, run_id="r1"))

    assert result.success, result.error
    assert resumed.calls == full.calls
    assert result.output == expected.output
    assert result.node_results["l"].output == expected.node_results["l"].output
    assert store.find(CHECKPOINTS_COLLECTION) == []


def test_a_run_lost_inside_a_nested_parallel_group_reruns_only_unfinished_members(
    tmp_path: Path,
) -> None:
    workflow = _loop_workflow({"condition_type": "count", "count": 1})
    workflow["nodes"][2]["group_execution"] = "parallel"
    store = TinyDBEngine(str(tmp_path / "status.json"))
    lost = NodeClient(lose_node="c")  # a and b answered (b's checkpoint saved); c hangs
    _lose_worker(_engine(tmp_path, lost, store), lost, workflow, saved="l/0/g/b")
    assert lost.calls[0] == "a" and sorted(lost.calls[1:]) == ["b", "c"]  # b, c in parallel

    resumed = NodeClient()
    result = asyncio.run(_engine(tmp_path, resumed, store).execute_async(workflow, {}, run_id="r1"))

    assert result.success, result.error
    assert resumed.calls == ["c", "z"]


# ------------------------------------------- the branch a conditional chose (#306)


def _branch_workflow(container: str) -> Dict[str, Any]:
    """Task ``a``, then conditional/switch ``k`` choosing sequential group ``g`` (``b``,
    ``c``) over task ``x``, then task ``z``."""
    workflow = _loop_workflow({})
    if container == "conditional":
        k = _node(
            "k",
            ("a",),
            node_type="conditional",
            conditional_config={"condition": "a.output.call == 1", "if_true": "g", "if_false": "x"},
        )
    else:
        k = _node(
            "k",
            ("a",),
            node_type="switch",
            switch_config={"switch_field": "a.output.node", "cases": {"a": "g"}, "default": "x"},
        )
    workflow["nodes"] = [
        _node("a"),
        k,
        _node("g", node_type="group", group_nodes=["b", "c"], group_execution="sequential"),
        _node("b"),
        _node("c"),
        _node("x"),
        _node("z", ("k",)),
    ]
    return workflow


@pytest.mark.parametrize("container", ["conditional", "switch"])
def test_a_run_lost_inside_a_chosen_branch_resumes_without_deciding_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, container: str
) -> None:
    workflow = _branch_workflow(container)
    full = NodeClient()
    uninterrupted = _engine(tmp_path / "1", full, TinyDBEngine(str(tmp_path / "1.json")))
    expected = asyncio.run(uninterrupted.execute_async(workflow, {}, run_id="r0"))
    assert expected.success, expected.error
    assert full.calls == ["a", "b", "c", "z"]

    store = TinyDBEngine(str(tmp_path / "status.json"))
    lost = NodeClient(lose_at=3)  # c, the branch's second member
    _lose_worker(_engine(tmp_path, lost, store), lost, workflow)
    documents = store.find(CHECKPOINTS_COLLECTION)
    assert {d["path"] for d in documents if "path" in d} == {"a", "k/g/b"}
    assert [d["choice"]["branch"] for d in documents if "choice_path" in d] == ["g"]

    # Another worker: the choice is kept, not decided again; only c (and z) run
    def decided_again(*args: Any) -> Any:
        raise AssertionError("the branch was chosen again")

    monkeypatch.setattr(NodeExecutor, "_evaluate_condition", decided_again)
    monkeypatch.setattr(NodeExecutor, "_evaluate_switch_field", decided_again)
    resumed = NodeClient()
    resumed.calls = lost.calls[:2]
    result = asyncio.run(_engine(tmp_path, resumed, store).execute_async(workflow, {}, run_id="r1"))

    assert result.success, result.error
    assert resumed.calls == full.calls
    assert result.output == expected.output
    assert result.node_results["k"].output == expected.node_results["k"].output
    assert store.find(CHECKPOINTS_COLLECTION) == []


# ------------------------------------------------- a new run resumes a failed one (#355)


class FlakyClient(NodeClient):
    """Fails every call from the ``fail_from``-th on."""

    def __init__(self, fail_from: Optional[int] = None) -> None:
        super().__init__()
        self.fail_from = fail_from

    async def create(self, **request: Any) -> Any:
        if self.fail_from is not None and len(self.calls) + 1 >= self.fail_from:
            self.calls.append("failed")
            raise RuntimeError("down")
        return await super().create(**request)


def _strategy(workflow: Dict[str, Any], **error_handling: Any) -> Dict[str, Any]:
    return {**workflow, "global_config": {"default_error_handling": error_handling}}


def _resume(
    tmp_path: Path, store: TinyDBEngine, workflow: Dict[str, Any], calls: List[str]
) -> tuple[Any, List[str]]:
    """Resume ``r1`` as ``r2``, its answers counted on from ``calls``; the result and new calls."""
    client = NodeClient()
    client.calls = list(calls)
    checkpoints = CheckpointStore(store)
    checkpoints.resume("r1", "r2")
    assert (checkpoints.resumes("r2") or {})["resumed_from"] == "r1"
    result = asyncio.run(_engine(tmp_path, client, store).execute_async(workflow, {}, run_id="r2"))
    return result, client.calls[len(calls) :]


@pytest.mark.parametrize("fail_from", [2, 5, 6, 7, 10])
@pytest.mark.parametrize("retries", [0, 1])
def test_a_new_run_resumes_a_failed_loop_in_its_failed_iteration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_from: int, retries: int
) -> None:
    monkeypatch.setattr("agent_framework.core.node_executor.RETRY_BACKOFF_SECONDS", 0)
    # Retried: the loop starts over and fails at once, but its first attempt got further
    workflow = _strategy(
        _loop_workflow({"condition_type": "count", "count": 3}),
        strategy="retry",
        max_retries=retries,
    )
    store = TinyDBEngine(str(tmp_path / "status.json"))
    client = FlakyClient(fail_from)
    failed = asyncio.run(_engine(tmp_path, client, store).execute_async(workflow, {}, run_id="r1"))
    assert not failed.success
    full = ["a", "b", "c"] * 3 + ["z"]
    done = full[: fail_from - 1]
    assert client.calls[: fail_from - 1] == done

    result, calls = _resume(tmp_path, store, workflow, done)

    assert result.success, result.error
    assert calls == full[fail_from - 1 :]
    assert [i["a"]["call"] for i in result.node_results["l"].output["results"]] == [1, 2, 3]
    # The failed run can be resumed again; the new one succeeded, so its checkpoints are gone
    assert CheckpointStore(store).start("r1") is not None
    assert store.find(CHECKPOINTS_COLLECTION, {"run_id": "r2"}) == []


def _changed(workflow: Dict[str, Any], node_id: str, **loop: Any) -> Dict[str, Any]:
    """The workflow with another prompt of a task, or other settings of a loop."""
    workflow = json.loads(json.dumps(workflow))
    [node] = [n for n in workflow["nodes"] if n["node_id"] == node_id]
    if loop:
        node["loop_config"].update(loop)
    else:
        prompt = {"source_type": "inline", "inline": f"Node {node_id} fixed"}
        node["agent_component"]["system_prompt"] = prompt
    return workflow


@pytest.mark.parametrize(
    "fail_from, node_id, loop, iterations, expected",
    [
        # In the second iteration, at c: the first one is kept whatever changed in the body
        (6, "c", {}, 1, "c abc z"),
        (6, "b", {}, 1, "bc abc z"),
        (6, "a", {}, 1, "a c abc z"),  # b doesn't read from a
        (6, "z", {}, 1, "c abc z"),
        (6, "l", {"count": 2}, 1, "c z"),  # when it ends is checked again
        (6, "l", {"accumulate_results": False}, 1, "c abc z"),  # only its output changes
        (4, "a", {}, 1, "abc abc z"),  # right after an iteration
        (6, "l", {"loop_body": ["g", "a"]}, None, "bca bca bca z"),  # another body starts over
        # At z, after the loop: a finished loop runs again if anything in it changed
        (10, "z", {}, None, "z"),
        (10, "b", {}, None, "abc abc abc z"),
        (10, "l", {"count": 2}, None, "abc abc z"),
    ],
)
def test_a_changed_workflow_keeps_the_finished_iterations_of_a_failed_loop(
    tmp_path: Path,
    fail_from: int,
    node_id: str,
    loop: Dict[str, Any],
    iterations: Optional[int],
    expected: str,
) -> None:
    workflow = _strategy(_loop_workflow({"condition_type": "count", "count": 3}), strategy="fail")
    store = TinyDBEngine(str(tmp_path / "status.json"))
    client = FlakyClient(fail_from)
    asyncio.run(_engine(tmp_path, client, store).execute_async(workflow, {}, run_id="r1"))
    changed = _changed(workflow, node_id, **loop)
    resumed, checkpoints = NodeClient(), CheckpointStore(store)
    engine = _engine(tmp_path, resumed, store)

    plan = engine.resumption(checkpoints, WorkflowStatusLogger(store=store)).plan("r1", changed)
    checkpoints.resume("r1", "r2", plan.docs, plan.fresh, plan.repeated["r1"])
    result = asyncio.run(engine.execute_async(changed, {}, run_id="r2"))

    assert result.success, result.error
    assert resumed.calls == list(expected.replace(" ", ""))
    [entry] = [n for n in plan.nodes if n["node_id"] == "l"]
    assert entry.get("iterations") == iterations


@pytest.mark.parametrize(
    "fail_from, from_node, expected",
    [
        # At z, after the loop: iterations before the chosen node's are kept, later ones run again
        (10, "l", "abc abc abc z"),
        (10, "l/0/a", "a abc abc z"),  # b and c don't read from a
        (10, "l/1/g", "bc abc z"),
        (10, "l/1/g/b", "b abc z"),
        (10, "l/2/g/c", "c z"),
        # In the second iteration, at c
        (6, "l/0/g/c", "c abc abc z"),
        (6, "l/1/a", "a c abc z"),
        (6, "l/1/g", "bc abc z"),
    ],
)
def test_a_run_resumes_from_a_chosen_node(
    tmp_path: Path, fail_from: int, from_node: str, expected: str
) -> None:
    workflow = _strategy(_loop_workflow({"condition_type": "count", "count": 3}), strategy="fail")
    store = TinyDBEngine(str(tmp_path / "status.json"))
    client = FlakyClient(fail_from)
    asyncio.run(_engine(tmp_path, client, store).execute_async(workflow, {}, run_id="r1"))
    resumed, checkpoints = NodeClient(), CheckpointStore(store)
    engine = _engine(tmp_path, resumed, store)
    resumption = engine.resumption(checkpoints, WorkflowStatusLogger(store=store))

    plan = resumption.plan("r1", workflow, from_node)
    checkpoints.resume("r1", "r2", plan.docs, plan.fresh, plan.repeated["r1"])
    result = asyncio.run(engine.execute_async(workflow, {}, run_id="r2"))

    assert result.success, result.error
    assert resumed.calls == list(expected.replace(" ", ""))
    assert len(result.node_results["l"].output["results"]) == 3
    reasons = {n["node_id"]: n["reason"] for n in plan.nodes}
    assert reasons[from_node.split("/")[-1]] == "chosen to run again"
    if fail_from == 10:
        assert reasons["z"] == f"after {from_node.split('/')[-1]}, which runs again"


def test_only_nodes_with_something_to_repeat_can_be_chosen(tmp_path: Path) -> None:
    workflow = _strategy(_loop_workflow({"condition_type": "count", "count": 3}), strategy="fail")
    store = TinyDBEngine(str(tmp_path / "status.json"))
    engine = _engine(tmp_path, FlakyClient(6), store)
    asyncio.run(engine.execute_async(workflow, {}, run_id="r1"))
    resumption = engine.resumption(CheckpointStore(store), WorkflowStatusLogger(store=store))
    assert resumption.plan("r1", workflow).from_nodes == [
        "l",
        *("l/0/a", "l/0/g", "l/0/g/b", "l/0/g/c"),
        *("l/1/a", "l/1/g", "l/1/g/b"),
    ]
    for wrong in ("z", "l/1", "l/1/g/c", "l/2/a", "a", "nope"):
        with pytest.raises(WorkflowError, match=f"can't be resumed from '{wrong}'"):
            resumption.plan("r1", workflow, wrong)


def test_a_chosen_branch_node_runs_again_in_the_same_branch(tmp_path: Path) -> None:
    workflow = _workflow_of_tasks("a", "b", "z")
    config = {"condition": "a.output.call == 1", "if_true": "b"}
    workflow["nodes"].insert(
        1, _node("if", ("a",), node_type="conditional", conditional_config=config)
    )
    workflow = _strategy(workflow, strategy="fail")
    store = TinyDBEngine(str(tmp_path / "status.json"))
    engine = _engine(tmp_path, FlakyClient(3), store)
    assert not asyncio.run(engine.execute_async(workflow, {}, run_id="r1")).success
    resumed, checkpoints = NodeClient(), CheckpointStore(store)
    engine = _engine(tmp_path, resumed, store)
    resumption = engine.resumption(checkpoints, WorkflowStatusLogger(store=store))
    plan = resumption.plan("r1", workflow, "if/b")
    checkpoints.resume("r1", "r2", plan.docs, plan.fresh, plan.repeated["r1"])
    assert asyncio.run(engine.execute_async(workflow, {}, run_id="r2")).success
    assert resumed.calls == ["b", "z"]


def test_a_result_of_a_changed_fallback_node_is_not_reused(tmp_path: Path) -> None:
    workflow = _workflow_of_tasks("a", "z", "f")
    workflow["nodes"][0]["error_handling"] = {"strategy": "fallback", "fallback_node": "f"}
    workflow["nodes"][1]["error_handling"] = {"strategy": "fail"}
    store = TinyDBEngine(str(tmp_path / "status.json"))

    class OnlyFallback(NodeClient):
        async def create(self, **request: Any) -> Any:
            if "Node f" not in request["messages"][0]["content"]:
                raise RuntimeError("down")
            return await super().create(**request)

    engine = _engine(tmp_path, OnlyFallback(), store)
    failed = asyncio.run(engine.execute_async(workflow, {}, run_id="r1"))
    assert failed.node_results["a"].success and not failed.success
    resumption = engine.resumption(CheckpointStore(store), WorkflowStatusLogger(store=store))

    def action(definition: Dict[str, Any]) -> str:
        return str(resumption.plan("r1", definition).nodes[0]["action"])

    assert action(workflow) == "reuse"
    assert action(_changed(workflow, "f")) == "run"
    assert action(_changed(workflow, "z")) == "reuse"


def test_a_worker_lost_in_a_containers_retry_resumes_that_attempt(store: TinyDBEngine) -> None:
    checkpoints = CheckpointStore(store)

    def save(path: str, call: int, success: bool = True, tokens: int = 0) -> None:
        node = path.split("/")[-1]
        result = NodeExecutionResult(node, "task", output={"call": call}, success=success)
        checkpoints.save("r1", result, {}, tokens, path)

    def restored(run_id: str) -> Dict[str, int]:
        return {path: r.output["call"] for path, (r, _) in checkpoints.load(run_id).items()}

    save("before", 0)
    save("l/0/a", 1)
    save("l/1/a", 2, tokens=70)
    checkpoints.save_choice("r1", "l/1/k", {"branch": "x"})
    checkpoints.new_attempt("r1", "l")
    save("l/0/a", 3)
    assert restored("r1") == {"before": 0, "l/0/a": 3}
    assert checkpoints.choices("r1") == {}
    assert checkpoints.tokens_used("r1") == 70  # the first attempt's tokens still count

    checkpoints.new_attempt("r1", "l")  # got less far than the first: that one is kept
    save("l/0/a", 4)
    checkpoints.resume("r1", "r2")
    assert restored("r2") == {"before": 0, "l/0/a": 1, "l/1/a": 2}
    assert checkpoints.choices("r2") == {"l/1/k": {"branch": "x"}}
    assert checkpoints.tokens_used("r2") == 0

    save("l/1/a", 5)
    save("l/2/a", 6)  # the current attempt got further
    checkpoints.resume("r1", "r3")
    assert restored("r3") == {"before": 0, "l/0/a": 4, "l/1/a": 5, "l/2/a": 6}


def test_a_new_run_restores_a_failure_the_run_went_on_from(store: TinyDBEngine) -> None:
    checkpoints = CheckpointStore(store)
    for path, metadata in {
        "graceful": {"can_fail_gracefully": True},
        "budget": {"can_fail_gracefully": True, "token_budget_exhausted": True},
        "critical": {"can_fail_gracefully": False},
        "l/0/graceful": {"can_fail_gracefully": True},
        "l/0/body": {},  # a loop or group fails with it
        "g/member": {},
    }.items():
        node = path.split("/")[-1]
        result = NodeExecutionResult(node, "group", success=False, error="x", metadata=metadata)
        checkpoints.save("r1", result, {}, path=path)
    checkpoints.resume("r1", "r2")
    assert set(checkpoints.load("r2")) == {"graceful", "l/0/graceful"}


def test_a_run_out_of_tokens_resumes_with_a_fresh_budget(tmp_path: Path) -> None:
    workflow = _workflow_of_tasks("a", "b", "c")
    workflow["inherited_constraints"] = {"token_budget": 2}
    store = TinyDBEngine(str(tmp_path / "status.json"))
    client = NodeClient()
    failed = asyncio.run(_engine(tmp_path, client, store).execute_async(workflow, {}, run_id="r1"))
    assert failed.metadata.get("token_budget_exhausted") and client.calls == ["a", "b"]

    result, calls = _resume(tmp_path, store, workflow, client.calls)

    assert result.success, result.error
    assert calls == ["c"] and result.metadata["tokens_used"] == 1


def _workflow_of_tasks(*node_ids: str) -> Dict[str, Any]:
    workflow = _loop_workflow({})
    workflow["nodes"] = [
        _node(node_id, node_ids[max(0, i - 1) : i]) for i, node_id in enumerate(node_ids)
    ]
    return workflow


def test_prune_deletes_old_checkpoints_of_ended_runs(store: TinyDBEngine) -> None:
    checkpoints = CheckpointStore(store)
    for run_id in ("old", "going", "new"):
        checkpoints.mark_started(run_id, {}, {})
        checkpoints.save(run_id, NodeExecutionResult("a", "task"), {})
    store.update(CHECKPOINTS_COLLECTION, {"run_id": "old"}, {"saved_at": "2000-01-01"})
    store.update(CHECKPOINTS_COLLECTION, {"run_id": "going"}, {"saved_at": "2000-01-01"})
    store.update(
        CHECKPOINTS_COLLECTION, {"run_id": "new", "node_id": "a"}, {"saved_at": "2000-01-01"}
    )
    assert checkpoints.prune("2001-01-01", keep=lambda run_id: run_id == "going") == 1
    assert {d["run_id"] for d in store.find(CHECKPOINTS_COLLECTION)} == {"going", "new"}
