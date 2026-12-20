"""The async engine path (#236): execute_async, the async LLM port, cancellation."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

from agent_framework.core.agent_component import AgentComponent
from agent_framework.core.llm_client import (
    SyncLLMClient,
    as_sync_client,
    is_async_client,
    openai_client,
)
from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.tests import test_workflow_engine as engine_tests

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

    def make(client: Any, max_parallel: int = 10) -> WorkflowEngine:
        return WorkflowEngine(
            llm_client=client,
            default_model="m",
            max_parallel=max_parallel,
            schema_loader=SchemaLoader(str(schemas)),
            prompt_loader=PromptLoader(str(tmp_path)),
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
