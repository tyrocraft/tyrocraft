"""The async engine path (#236): execute_async, the async LLM port, cancellation."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from agent_framework.core.agent_component import AgentComponent
from agent_framework.core.checkpoints import CHECKPOINTS_COLLECTION, CheckpointStore
from agent_framework.core.events import events_after
from agent_framework.core.llm_client import (
    SyncLLMClient,
    as_sync_client,
    is_async_client,
    openai_client,
)
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.tests import test_workflow_engine as engine_tests
from agent_framework.tests.records import plain

# The engine's execution tests again, with execute() going through execute_async()
# awaited inside a running event loop (see run_through_execute_async)
TestExecutionAsync = engine_tests.TestWorkflowEngineExecution
TestGlobalConfigurationAsync = engine_tests.TestGlobalConfiguration
TestLifecycleHooksAsync = engine_tests.TestLifecycleHooks
TestErrorHandlingStrategiesAsync = engine_tests.TestErrorHandlingStrategies
TestOrchestrationHintsAsync = engine_tests.TestOrchestrationHints
TestExecutionStrategiesAsync = engine_tests.TestExecutionStrategies
TestTimeoutEnforcementAsync = engine_tests.TestTimeoutEnforcement
TestConstraintEnforcementAsync = engine_tests.TestConstraintEnforcement
TestModelEndpointRoutingAsync = engine_tests.TestModelEndpointRouting
#: WorkflowEngine.execute, before run_through_execute_async replaces it
REAL_EXECUTE = WorkflowEngine.execute


@pytest.fixture(autouse=True)
def run_through_execute_async(monkeypatch):
    """execute() = await execute_async() in a coroutine (for the imported tests)."""

    def execute(self, workflow_definition, workflow_input, timeout_seconds=None):
        async def main():
            return await self.execute_async(workflow_definition, workflow_input, timeout_seconds)

        return asyncio.run(main())

    monkeypatch.setattr(WorkflowEngine, "execute", execute)


def _response(content: str) -> Any:
    message = SimpleNamespace(content=content, tool_calls=None, refusal=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=1)
    )


class SlowAsyncClient:
    """An async LLM double: each request takes ``delay`` seconds; tracks concurrency."""

    def __init__(self, delay: float = 0.3) -> None:
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.threads: set = set()
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **params: Any) -> Any:
        self.calls += 1
        self.threads.add(threading.get_ident())
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        return _response(json.dumps({"result": "ok"}))


def _task(node_id: str, dependencies=()) -> Dict[str, Any]:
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
            "system_prompt": {"source_type": "inline", "inline": "Process."},
        },
    }


def _workflow(strategy: str, nodes) -> Dict[str, Any]:
    return {
        "workflow_id": "w",
        "workflow_name": "W",
        "version": "1.0.0",
        "execution_strategy": strategy,
        "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
        "nodes": nodes,
    }


@pytest.fixture
def make_engine(tmp_path):
    schemas = tmp_path / "schemas"
    schemas.mkdir()
    (schemas / "workflow_definition_schema.json").write_text(
        json.dumps({"type": "object", "required": ["workflow_id", "nodes"]})
    )

    def make(client: Any, max_parallel: int = 10, **options: Any) -> WorkflowEngine:
        return WorkflowEngine(
            llm_client=client,
            default_model="m",
            max_parallel=max_parallel,
            schema_loader=SchemaLoader(str(schemas)),
            prompt_loader=PromptLoader(str(tmp_path)),
            **options,
        )

    return make


def test_parallel_nodes_run_at_the_same_time_on_one_thread(make_engine):
    client = SlowAsyncClient(delay=0.3)
    nodes = [_task(f"n{i}") for i in range(5)]
    engine = make_engine(client)

    start = time.monotonic()
    result = asyncio.run(engine.execute_async(_workflow("parallel", nodes), {}))

    assert result.success, result.error
    assert result.nodes_executed == 5
    assert client.max_active == 5  # all five requests were in flight together
    assert len(client.threads) == 1  # ... on one event loop thread
    assert time.monotonic() - start < 5 * 0.3


def test_max_parallel_bounds_the_running_nodes(make_engine):
    client = SlowAsyncClient(delay=0.1)
    engine = make_engine(client, max_parallel=2)

    result = engine.execute(_workflow("parallel", [_task(f"n{i}") for i in range(5)]), {})

    assert result.success, result.error
    assert client.max_active == 2


@pytest.mark.parametrize("strategy", ["parallel", "dag"])
def test_the_longest_remaining_chain_starts_first(make_engine, strategy):
    def nodes(*hinted: str) -> List[Dict[str, Any]]:
        found = [
            _task("x"),
            _task("y"),
            _task("root"),
            _task("middle", ["root"]),
            _task("z"),
            _task("end", ["middle"]),
        ]
        for node in found:
            node["orchestration_hints"] = {"parallel_candidate": node["node_id"] in hinted}
        return found

    def order(max_parallel: int, *hinted: str) -> List[str]:
        started: List[str] = []
        engine = make_engine(SlowAsyncClient(delay=0.01), max_parallel=max_parallel)
        run = engine._run_top_level_node

        async def record(node_id: str) -> Any:
            started.append(node_id)
            return await run(node_id)

        engine._run_top_level_node = record
        result = engine.execute(_workflow(strategy, nodes(*hinted)), {})
        assert result.success, result.error
        return started

    # A node that becomes ready later still goes before shorter chains that wait. Equal
    # ones start in the order of the definition, those with the hint first
    assert order(1) == ["root", "middle", "x", "y", "z", "end"]
    assert order(1, "z") == ["root", "middle", "z", "x", "y", "end"]
    assert order(10)[:4] == ["root", "x", "y", "z"]


def test_a_node_that_waits_for_a_slot_does_not_start_after_a_failure(make_engine):
    class Failing(SlowAsyncClient):
        async def create(self, **params: Any) -> Any:
            raise RuntimeError("down")

    engine = make_engine(Failing(), max_parallel=1)
    result = engine.execute(_workflow("dag", [_task("a"), _task("b")]), {})
    assert not result.success
    assert list(result.node_results) == ["a"]


def test_requests_of_a_synchronous_client_run_at_the_same_time(make_engine):
    # More than asyncio's own threads (at most 32); each request waits for all the others
    together = threading.Barrier(40, timeout=10)

    def create(**params: Any) -> Any:
        together.wait()
        return _response('{"result": "ok"}')

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    nodes = [_task(f"n{i}") for i in range(40)]

    result = make_engine(client, max_parallel=40).execute(_workflow("parallel", nodes), {})

    assert result.success, result.error


class GatedClient(SlowAsyncClient):
    """Answers a node's request (its prompt names it) once the node it is gated by was asked."""

    def __init__(self, gates: Dict[str, str], answers: Optional[Dict[str, str]] = None) -> None:
        super().__init__(0)
        self.gates, self.answers = gates, answers or {}
        self.asked: list = []

    async def create(self, **params: Any) -> Any:
        node_id = params["messages"][0]["content"].split()[1]
        self.asked.append(node_id)
        deadline = time.monotonic() + 5
        while self.gates.get(node_id, node_id) not in self.asked:
            assert time.monotonic() < deadline, f"{node_id} waits for {self.gates[node_id]}"
            await asyncio.sleep(0.01)
        return _response(self.answers.get(node_id, '{"result": "ok"}'))


def _named(node_id: str, dependencies=(), **fields: Any) -> Dict[str, Any]:
    node = {**_task(node_id, dependencies), **fields}
    node["agent_component"]["system_prompt"]["inline"] = f"Node {node_id} ."
    return node


@pytest.mark.parametrize("strategy", ["dag", "parallel"])
def test_a_node_starts_once_its_dependencies_are_done(make_engine, strategy):
    # slow is only answered once third was asked: it must not hold fast's successors up
    client = GatedClient({"slow": "third"})
    nodes = [
        _named("slow"),
        _named("fast"),
        _named("second", ["fast"]),
        _named("third", ["second"]),
    ]

    result = make_engine(client).execute(_workflow(strategy, nodes), {})

    assert result.success, result.error
    # third and slow then finish in either order
    assert list(result.node_results)[:2] == ["fast", "second"]


@pytest.mark.parametrize(
    "condition", ["slow.output.n > 1", "$.slow.output.n > 1", "$['slow']['output']['n'] > 1"]
)
def test_an_output_read_without_a_dependency_is_waited_for(make_engine, condition):
    client = GatedClient({"slow": "other"}, {"slow": '{"n": 2}'})
    decide = {
        "node_id": "decide",
        "node_type": "conditional",
        "dependencies": ["fast"],
        "conditional_config": {
            "condition": condition,
            "if_true": "yes",
            "if_false": "no",
        },
    }
    nodes = [_named("fast"), _named("slow"), _named("other", ["fast"]), decide]
    nodes += [_named("yes"), _named("no")]

    result = make_engine(client).execute(_workflow("dag", nodes), {})

    assert result.success, result.error
    assert "yes" in client.asked and "no" not in client.asked


def test_after_a_critical_failure_running_nodes_finish_and_no_other_starts(make_engine):
    client = GatedClient({"slow": "bad", "bad": "slow"}, {"bad": "not JSON"})
    nodes = [_named("slow"), _named("bad"), _named("after_slow", ["slow"])]
    nodes[1]["agent_component"]["max_retries"] = 1
    client.gates["slow"] = "never"  # until bad has failed

    async def main() -> Any:
        engine = make_engine(client)
        run = asyncio.create_task(engine.execute_async(_workflow("dag", nodes), {}))
        await asyncio.sleep(0.5)
        client.asked.append("never")
        return await run

    result = asyncio.run(main())

    assert not result.success
    assert result.node_results["slow"].success and not result.node_results["bad"].success
    assert "after_slow" not in client.asked


def test_execute_and_execute_async_agree(make_engine):
    workflow = _workflow("dag", [_task("a"), _task("b", ["a"]), _task("c", ["a"])])

    sync = make_engine(SlowAsyncClient(0)).execute(workflow, {})
    async_ = asyncio.run(make_engine(SlowAsyncClient(0)).execute_async(workflow, {}))

    assert (sync.success, sync.nodes_executed, sync.output) == (
        async_.success,
        async_.nodes_executed,
        async_.output,
    )
    assert sorted(sync.node_results) == sorted(async_.node_results) == ["a", "b", "c"]


def test_execute_works_inside_a_running_event_loop(make_engine):
    engine = make_engine(SlowAsyncClient(0))

    async def main():
        return REAL_EXECUTE(engine, _workflow("sequential", [_task("a")]), {})

    assert asyncio.run(main()).success


def test_cancelling_the_task_cancels_the_run(make_engine):
    client = SlowAsyncClient(delay=0.5)
    engine = make_engine(client)
    workflow = _workflow("sequential", [_task("a"), _task("b", ["a"])])

    async def main():
        task = asyncio.create_task(engine.execute_async(workflow, {}))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    time.sleep(0.7)  # node "a" finishes in its thread; "b" must not start
    assert client.calls == 1


class HangingAsyncClient:
    """An async LLM double whose requests never answer; records aborted requests."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.aborted = threading.Event()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **params: Any) -> Any:
        self.started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.aborted.set()
            raise
        return _response("{}")


def test_cancelling_the_task_aborts_the_in_flight_request(make_engine):
    client = HangingAsyncClient()
    engine = make_engine(client)

    async def main():
        task = asyncio.create_task(engine.execute_async(_workflow("sequential", [_task("a")]), {}))
        assert await asyncio.to_thread(client.started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert client.aborted.wait(5)


def test_a_cancel_request_aborts_the_in_flight_request(make_engine, tmp_path, monkeypatch):
    from agent_framework.core import workflow_engine
    from agent_framework.core.escalations import EscalationStore
    from agent_framework.core.nosql_engine import TinyDBEngine

    monkeypatch.setattr(workflow_engine, "CANCEL_POLL_SECONDS", 0.05)
    escalations = EscalationStore(TinyDBEngine(str(tmp_path / "status.json")))
    escalations.store.insert(escalations.runs_collection, {"run_id": "r1"})
    client = HangingAsyncClient()
    engine = make_engine(client)
    engine._escalations = escalations
    workflow = _workflow("parallel", [_task("a"), _task("b")])

    def cancel_once_started():
        assert client.started.wait(5)
        escalations.cancel_run("r1", "alex")

    canceller = threading.Thread(target=cancel_once_started)
    canceller.start()
    start = time.monotonic()
    result = asyncio.run(engine.execute_async(workflow, {}, run_id="r1"))
    canceller.join()

    assert client.aborted.wait(5)  # set on LLM_LOOP once the abort reaches it
    assert not result.success
    assert result.error == "Cancelled by alex"
    assert result.metadata["cancelled"] is True
    assert time.monotonic() - start < 5


class FailingAsyncClient:
    """An async LLM double whose requests fail at once."""

    def __init__(self) -> None:
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **params: Any) -> Any:
        self.calls += 1
        raise RuntimeError("unavailable")


def test_a_cancel_request_ends_a_retry_backoff(make_engine, tmp_path, monkeypatch):
    from agent_framework.core import node_executor, workflow_engine
    from agent_framework.core.escalations import EscalationStore
    from agent_framework.core.nosql_engine import TinyDBEngine

    monkeypatch.setattr(workflow_engine, "CANCEL_POLL_SECONDS", 0.05)
    monkeypatch.setattr(node_executor, "RETRY_BACKOFF_SECONDS", 60)
    escalations = EscalationStore(TinyDBEngine(str(tmp_path / "status.json")))
    escalations.store.insert(escalations.runs_collection, {"run_id": "r1"})
    client = FailingAsyncClient()
    engine = make_engine(client)
    engine._escalations = escalations
    node = {**_task("a"), "error_handling": {"strategy": "retry", "max_retries": 2}}

    def cancel_once_failed():
        while client.calls == 0:
            time.sleep(0.01)
        escalations.cancel_run("r1", "alex")

    canceller = threading.Thread(target=cancel_once_failed)
    canceller.start()
    start = time.monotonic()
    result = asyncio.run(engine.execute_async(_workflow("sequential", [node]), {}, run_id="r1"))
    canceller.join()

    assert result.error == "Cancelled by alex"
    assert time.monotonic() - start < 5  # not after the 60 s backoff
    assert client.calls == 1  # no retry after the cancel


class BlockingSyncClient:
    """A synchronous LLM double (not abortable): each request waits for ``release``."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.done = threading.Event()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **params: Any) -> Any:
        self.started.set()
        self.release.wait(10)
        self.done.set()
        return _response(json.dumps({"result": "ok"}))


def _node_records(status: Any) -> list:
    return status.store.find(status.nodes_collection, {})


@pytest.mark.parametrize("closed_meanwhile", [False, True])
def test_a_cancelled_node_is_recorded_at_once_and_its_late_result_is_dropped(
    make_engine, closed_meanwhile
):
    from agent_framework.core.status_logger import WorkflowStatusLogger

    status = WorkflowStatusLogger()
    client = BlockingSyncClient()  # its request runs on in a thread after the cancel
    engine = make_engine(client, status_logger=status)

    async def main():
        task = asyncio.create_task(engine.execute_async(_workflow("sequential", [_task("a")]), {}))
        assert await asyncio.to_thread(client.started.wait, 5)
        if closed_meanwhile:  # e.g. failed by the attempt that resumes the run
            [record] = _node_records(status)
            status.store.update(
                status.nodes_collection,
                {"node_run_id": record["node_run_id"]},
                {"status": "failed", "error": "lost"},
            )
        start = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert time.monotonic() - start < 5  # the cancel doesn't wait for the request
        client.release.set()  # (asyncio.run waits for the request's thread)

    asyncio.run(main())
    [record] = _node_records(status)
    assert record["status"] == "failed"
    if closed_meanwhile:
        assert record["error"] == "lost"
    else:
        assert record["error_type"] == "WorkflowCancelledError"
    assert client.done.wait(5)
    time.sleep(0.2)
    assert _node_records(status) == [record]  # the late answer changes nothing


def test_nested_parallel_groups_run_as_tasks_without_a_thread_pool(make_engine, monkeypatch):
    from agent_framework.core import workflow_engine

    def no_pool(*args, **kwargs):
        raise AssertionError("the async path uses no thread pool")

    monkeypatch.setattr(workflow_engine, "ThreadPoolExecutor", no_pool)
    client = SlowAsyncClient(delay=0.3)
    group = {
        "node_id": "g",
        "node_type": "group",
        "dependencies": [],
        "group_nodes": ["g1", "g2", "g3"],
        "group_execution": "parallel",
    }
    nodes = [group] + [_task(f"g{i}") for i in (1, 2, 3)]

    result = asyncio.run(make_engine(client).execute_async(_workflow("sequential", nodes), {}))

    assert result.success, result.error
    assert client.calls == 3
    assert client.max_active == 3  # the members' requests were in flight together


class TestSyncLLMClient:
    def test_wraps_an_async_client(self):
        async_client = SlowAsyncClient(0)
        client = SyncLLMClient(async_client)

        response = client.chat.completions.create(model="m", messages=[])

        assert json.loads(response.choices[0].message.content) == {"result": "ok"}
        assert client.async_client is async_client

    def test_rejects_a_sync_client(self):
        sync = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=print)))
        with pytest.raises(TypeError, match="async"):
            SyncLLMClient(sync)
        assert as_sync_client(sync) is sync
        assert not is_async_client(sync)

    def test_cannot_block_its_own_loop(self):
        client = SyncLLMClient(SlowAsyncClient(0))

        async def call_on_the_llm_loop():
            client.chat.completions.create(model="m", messages=[])

        from agent_framework.core.llm_client import LLM_LOOP

        future = asyncio.run_coroutine_threadsafe(call_on_the_llm_loop(), LLM_LOOP.loop)
        with pytest.raises(RuntimeError, match="own event loop"):
            future.result(5)

    def test_openai_adapter(self):
        from openai import AsyncOpenAI

        client = openai_client("http://localhost:1/v1", "key")
        derived = client.with_options(base_url="http://localhost:2/v1")

        assert isinstance(client.async_client, AsyncOpenAI)
        assert isinstance(derived, SyncLLMClient)
        assert str(derived.async_client.base_url) == "http://localhost:2/v1/"
        client.close()

    def test_agent_component_and_engine_accept_an_async_client(self, make_engine):
        schema = {"type": "object", "properties": {"result": {"type": "string"}}}
        component = AgentComponent(
            system_prompt="Do it.",
            input_schema={"type": "object"},
            output_schema=schema,
            llm_client=SlowAsyncClient(0),
            llm_parameters={"model": "m"},
        )
        assert isinstance(component.llm_client, SyncLLMClient)
        assert component.execute({})["result"] == "ok"

        engine = make_engine(SlowAsyncClient(0))
        assert isinstance(engine._llm_client, SyncLLMClient)


def test_app_context_uses_the_async_openai_adapter(tmp_path):
    from agent_framework.application.context import _openai_client
    from agent_framework.application.project_settings import StudioSettings

    client: Optional[Any] = _openai_client(StudioSettings(base_url="http://localhost:1/v1"))
    assert isinstance(client, SyncLLMClient)


def test_node_logic_runs_on_the_loop_with_async_hooks(make_engine):
    client = SlowAsyncClient(delay=0.05)
    engine = make_engine(client)
    seen = []

    async def on_node_start(context):
        seen.append((context["node_id"], threading.get_ident()))

    engine.register_hook("started", on_node_start)
    group = {
        "node_id": "g",
        "node_type": "group",
        "dependencies": [],
        "group_nodes": ["g1", "g2"],
        "group_execution": "parallel",
    }
    workflow = {
        **_workflow("sequential", [group, _task("g1"), _task("g2")]),
        "hooks": {"on_node_start": "started"},
    }

    async def main():
        result = await engine.execute_async(workflow, {})
        return result, threading.get_ident()

    result, loop_thread = asyncio.run(main())

    assert result.success, result.error
    assert sorted(node_id for node_id, _ in seen) == ["g", "g1", "g2"]
    assert {thread for _, thread in seen} == {loop_thread}  # no thread per node


def test_a_cancel_request_does_not_wait_for_a_blocking_hook(make_engine, tmp_path, monkeypatch):
    from agent_framework.core import workflow_engine
    from agent_framework.core.escalations import EscalationStore
    from agent_framework.core.nosql_engine import TinyDBEngine

    monkeypatch.setattr(workflow_engine, "CANCEL_POLL_SECONDS", 0.05)
    escalations = EscalationStore(TinyDBEngine(str(tmp_path / "status.json")))
    escalations.store.insert(escalations.runs_collection, {"run_id": "r1"})
    client = SlowAsyncClient(delay=0.05)
    engine = make_engine(client)
    engine._escalations = escalations
    started, release = threading.Event(), threading.Event()

    def blocking_hook(context):  # synchronous: runs in a thread, not abortable
        started.set()
        release.wait(10)

    engine.register_hook("blocking", blocking_hook)
    workflow = {
        **_workflow("sequential", [_task("a"), _task("b", ["a"])]),
        "hooks": {"on_node_start": "blocking"},
    }

    def cancel_once_started():
        assert started.wait(5)
        escalations.cancel_run("r1", "alex")

    async def main():
        start = time.monotonic()
        result = await engine.execute_async(workflow, {}, run_id="r1")
        elapsed = time.monotonic() - start
        release.set()  # (asyncio.run waits for the hook's thread)
        return result, elapsed

    canceller = threading.Thread(target=cancel_once_started)
    canceller.start()
    result, elapsed = asyncio.run(main())
    canceller.join()

    assert result.error == "Cancelled by alex"
    assert elapsed < 5
    assert client.calls == 0  # node "a" never sent its request


def _first_open(escalations):
    for _ in range(250):
        open_now = plain(escalations.query(status="open"))
        if open_now:
            return open_now[0]
        time.sleep(0.02)
    raise AssertionError("no escalation opened")


def test_a_cancel_request_ends_a_wait_for_a_person(make_engine, tmp_path, monkeypatch):
    from agent_framework.core import workflow_engine
    from agent_framework.core.escalations import EscalationStore
    from agent_framework.core.nosql_engine import TinyDBEngine
    from agent_framework.core.status_logger import WorkflowStatusLogger

    monkeypatch.setattr(workflow_engine, "CANCEL_POLL_SECONDS", 0.05)
    store = TinyDBEngine(str(tmp_path / "status.json"))
    status = WorkflowStatusLogger(store=store)
    escalations = EscalationStore(store, poll_seconds=30)  # only the cancel can end the wait
    engine = make_engine(SlowAsyncClient(), status_logger=status, escalations=escalations)
    human = {
        "node_id": "ask",
        "node_type": "human",
        "dependencies": [],
        "input_mapping": {},
        "output_mapping": {},
        "human_config": {"title": "Approve", "actions": [{"id": "ok", "outcome": "continue"}]},
    }

    async def main():
        task = asyncio.create_task(engine.execute_async(_workflow("sequential", [human]), {}))
        asking = await asyncio.to_thread(_first_open, escalations)
        start = time.monotonic()
        run_id = asking["run_id"]
        await asyncio.to_thread(escalations.cancel_run, run_id, "alex")
        result = await task
        return result, time.monotonic() - start

    result, elapsed = asyncio.run(main())

    assert result.error == "Cancelled by alex"
    assert elapsed < 5


class SlowStore(TinyDBEngine):
    """An in-memory store whose every call blocks its thread for ``delay`` seconds."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay
        self.saves = 0

    def _slow(self) -> None:
        time.sleep(self.delay)

    def insert(self, collection, document):
        self._slow()
        if collection == CHECKPOINTS_COLLECTION:
            self.saves += 1
        return super().insert(collection, document)

    def update(self, collection, query, update_data):
        self._slow()
        return super().update(collection, query, update_data)

    def find(self, collection, query=None, **options):
        self._slow()
        return super().find(collection, query, **options)

    def find_one(self, collection, query):
        self._slow()
        return super().find_one(collection, query)

    def delete(self, collection, query):
        self._slow()
        return super().delete(collection, query)


def test_a_slow_store_does_not_block_other_runs_on_the_loop(make_engine):
    """#303: every store call of the async engine runs in a thread, so a slow store
    never stalls the loop; two runs on one loop progress together, and each run's
    events and checkpoints stay in order."""
    delay = 0.05
    store = SlowStore(delay)
    workflow = _workflow("sequential", [_task("a"), _task("b", ["a"])])

    def engine() -> WorkflowEngine:
        return make_engine(
            SlowAsyncClient(delay=0.01),
            status_logger=WorkflowStatusLogger(store=store),
            checkpoints=CheckpointStore(store),
        )

    async def main():
        gaps = []

        async def ticker(done: asyncio.Event) -> None:
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.005)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        done = asyncio.Event()
        ticks = asyncio.create_task(ticker(done))
        one, two = engine(), engine()
        results = await asyncio.gather(
            one.execute_async(workflow, {}, run_id="one"),
            two.execute_async(workflow, {}, run_id="two"),
        )
        done.set()
        await ticks
        return results, gaps

    store.delay = 0  # a first run warms up imports and caches
    asyncio.run(engine().execute_async(workflow, {}, run_id="warm-up"))
    store.delay, store.saves = delay, 0

    results, gaps = asyncio.run(main())

    assert all(r.success for r in results), [r.error for r in results]
    # The loop kept ticking while store calls slept in threads
    assert max(gaps) < delay, f"the loop was blocked for {max(gaps):.3f}s"
    assert store.saves == 6  # per run: its start and one checkpoint per node
    for run_id in ("one", "two"):
        events = [(e.kind, e.status) for e in events_after(store, 0, run_id)]
        assert events[0] == ("run", "running") and events[-1] == ("run", "succeeded"), events
        nodes = [e for e in events if e[0] == "node"]
        assert nodes and all(e[0] == "node" for e in events[1:-1]), events
        assert CheckpointStore(store).load(run_id) == {}  # cleared after the finish
    # Both runs progressed together: each one's nodes ran before the other finished
    seq = {
        (e.run_id, e.kind, e.status): e.seq
        for e in events_after(store, 0)
        if e.kind in ("run", "node") and e.run_id in ("one", "two")
    }
    for run_id, other in (("one", "two"), ("two", "one")):
        assert seq[(run_id, "node", "running")] < seq[(other, "run", "succeeded")], seq
        run = WorkflowStatusLogger(store=store).get_run(run_id)
        assert run.status == "succeeded" and [n.node_id for n in run.nodes] == ["a", "b"]
