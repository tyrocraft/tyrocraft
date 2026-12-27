"""Several runs on one ``WorkflowEngine``, at the same time and one after the other (#635, #636)."""

import asyncio
import gc
import json
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from tyrocraft.core import WorkflowEngine, WorkflowStatusLogger
from tyrocraft.core.checkpoints import CheckpointStore
from tyrocraft.core.escalations import EscalationStore
from tyrocraft.core.nosql_engine import TinyDBEngine
from tyrocraft.core.run import Run
from tyrocraft.dry_run import DryRunClient

OBJECT = {"source_type": "inline", "inline": {"type": "object"}}


def _workflow(limit: Optional[int] = None, nodes: int = 4) -> Dict[str, Any]:
    """Function nodes ``n0``, ``n1``, ... side by side, then ``end``, which has their outputs."""
    first = [
        {
            "node_id": f"n{i}",
            "node_type": "function",
            "dependencies": [],
            "function_config": {"function": "step"},
            "input_mapping": {"x": {"from": "workflow_input.x"}},
        }
        for i in range(nodes)
    ]
    end = {
        "node_id": "end",
        "node_type": "function",
        "dependencies": [node["node_id"] for node in first],
        "function_config": {"function": "step"},
        "input_mapping": {"x": {"from": "n0.output.x"}},
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
    }
    return {
        "workflow_id": f"shared_{limit or 0}",
        "workflow_name": "Shared",
        "version": "1.0.0",
        "execution_strategy": "dag",
        "workflow_input": {"schema": OBJECT},
        "workflow_output": {"schema": OBJECT},
        "nodes": [*first, end],
        **({"global_config": {"max_parallel_nodes": limit}} if limit else {}),
    }


async def _step(data: Dict[str, Any], context: Any) -> Dict[str, Any]:
    await asyncio.sleep(0.005)
    return {"x": data["x"]}


def _engine(step: Any, **options: Any) -> WorkflowEngine:
    engine = WorkflowEngine(**options)
    engine.register_function("step", step)
    return engine


@pytest.fixture
def engine() -> WorkflowEngine:
    return _engine(_step)


def test_runs_in_threads_get_their_own_output(engine: WorkflowEngine) -> None:
    with ThreadPoolExecutor(8) as threads:
        runs = threads.map(lambda x: engine.execute(_workflow(), {"x": x}), range(40))
        assert [run.output["x"] for run in runs] == list(range(40))


def test_runs_on_one_event_loop_get_their_own_output(engine: WorkflowEngine) -> None:
    async def main() -> List[Any]:
        runs = [engine.execute_async(_workflow(), {"x": x}) for x in range(40)]
        return list(await asyncio.gather(*runs))

    assert [run.output["x"] for run in asyncio.run(main())] == list(range(40))


class Counting:
    """A step that records how many of its kind ran at the same time."""

    def __init__(self) -> None:
        self.now = self.most = 0

    async def __call__(self, data: Dict[str, Any], context: Any) -> Dict[str, Any]:
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(0.02)
        self.now -= 1
        return {"x": data["x"]}


def test_a_limit_of_one_workflow_ends_with_its_run() -> None:
    step = Counting()
    engine = _engine(step, max_parallel=4)
    for workflow, most in ((_workflow(1), 1), (_workflow(), 4), (_workflow(2), 2)):
        step.most = 0
        assert engine.execute(workflow, {"x": 1}).success
        assert step.most == most


def _calling(child: Path, workflow: Dict[str, Any]) -> Dict[str, Any]:
    """A workflow whose only node runs ``workflow``, saved as ``child``."""
    child.write_text(json.dumps(workflow))
    parent = _workflow(1)
    parent["nodes"] = [
        {
            "node_id": "call",
            "node_type": "workflow",
            "dependencies": [],
            "workflow_config": {"workflow": child.name},
            "input_mapping": {"x": {"from": "workflow_input.x"}},
            "output_mapping": {"is_workflow_output": True, "consumed_by": []},
        }
    ]
    return parent


def test_a_child_workflow_does_not_inherit_its_parents_limit(tmp_path: Path) -> None:
    step = Counting()
    engine = _engine(step, max_parallel=4, workflows_dir=tmp_path)
    result = engine.execute(_calling(tmp_path / "child.json", _workflow()), {"x": 7})
    assert result.success, result.error
    assert result.output["x"] == 7 and step.most == 4


def test_no_field_of_the_engine_changes_during_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: List[Run] = []
    initialize = Run._initialize
    monkeypatch.setattr(
        Run, "_initialize", lambda self, *args: (runs.append(self), initialize(self, *args))[1]
    )
    store = TinyDBEngine(str(tmp_path / "store.json"))
    seen: List[Dict[str, Any]] = []

    def step(data: Dict[str, Any], context: Any) -> Dict[str, Any]:
        seen.append(dict(vars(engine)))
        return {"x": data["x"]}

    engine = _engine(
        step,
        escalations=EscalationStore(store),
        checkpoints=CheckpointStore(store),
        mcp_servers={"unused": {"command": "none"}},
        workflows_dir=tmp_path,
    )
    engine.register_hook("hook", lambda context: None)
    parent = _calling(tmp_path / "child.json", _workflow(2))
    parent["hooks"] = {"on_start": "hook"}
    before = dict(vars(engine))
    assert engine.execute(parent, {"x": 1}).success
    assert (len(seen), len(runs)) == (5, 2)
    for fields in [*seen, vars(engine), *(vars(run._engine) for run in runs)]:
        assert fields.keys() == before.keys()
        assert [name for name in before if fields[name] is not before[name]] == []


def test_a_change_of_the_engine_is_for_later_runs(tmp_path: Path) -> None:
    """A run, its child runs included, keeps the configuration it started with."""
    step = Counting()

    async def change(data: Dict[str, Any], context: Any) -> Dict[str, Any]:
        engine._max_parallel = 1
        return {"x": data["x"]}

    engine = _engine(step, max_parallel=4, workflows_dir=tmp_path)
    engine.register_function("change", change)
    parent = _calling(tmp_path / "child.json", _workflow())
    first = {
        "node_id": "first",
        "node_type": "function",
        "dependencies": [],
        "function_config": {"function": "change"},
        "input_mapping": {"x": {"from": "workflow_input.x"}},
    }
    parent["nodes"][0]["dependencies"] = ["first"]
    parent["nodes"].insert(0, first)
    for most in (4, 1):
        step.most = 0
        assert engine.execute(parent, {"x": 1}).success
        assert step.most == most


def test_a_child_that_refuses_its_input_does_not_call_its_parents_hooks(tmp_path: Path) -> None:
    called: List[str] = []
    engine = _engine(_step, workflows_dir=tmp_path)
    engine.register_hook("failed", lambda context: called.append(context["workflow_id"]))
    child = _workflow(2)
    child["hooks"] = {"on_error": "failed"}  # nor its own: it didn't start
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    child["workflow_input"] = {"schema": {"source_type": "inline", "inline": schema}}
    parent = _calling(tmp_path / "child.json", child)
    parent["hooks"] = {"on_error": "failed"}
    parent["nodes"][0]["error_handling"] = {"strategy": "fail"}
    result = engine.execute(parent, {"x": 1})
    assert not result.success and "Input validation" in str(result.error)
    assert called == [parent["workflow_id"]]


def test_a_subclass_executes_its_child_runs_too(tmp_path: Path) -> None:
    executed: List[str] = []

    class Own(WorkflowEngine):
        async def execute_async(self, workflow_definition: Any, *args: Any, **kwargs: Any) -> Any:
            executed.append(workflow_definition["workflow_id"])
            return await super().execute_async(workflow_definition, *args, **kwargs)

    status = WorkflowStatusLogger(TinyDBEngine(str(tmp_path / "store.json")))
    engine = Own(workflows_dir=tmp_path, status_logger=status)
    engine.register_function("step", _step)
    parent = _calling(tmp_path / "child.json", _workflow(2))
    assert engine.execute(parent, {"x": 1}, run_id="r").success
    assert executed == [parent["workflow_id"], "shared_2"]
    parents = {run.workflow_id: run.parent_run_id for run in status.query()}
    assert parents == {parent["workflow_id"]: None, "shared_2": "r"}


def test_what_a_subclass_sets_for_a_child_run_ends_with_it(tmp_path: Path) -> None:
    """Else a dry run could become a real one (review of #25)."""
    clients: List[Any] = []

    class Own(WorkflowEngine):
        async def execute_async(self, workflow_definition: Any, *args: Any, **kwargs: Any) -> Any:
            clients.append(self._llm_client)
            if workflow_definition["workflow_id"] == "shared_2":
                self.set_llm_client(None)
            return await super().execute_async(workflow_definition, *args, **kwargs)

    dry = DryRunClient()
    engine = Own(dry, workflows_dir=tmp_path)
    engine.register_function("step", _step)
    parent = _calling(tmp_path / "first.json", _workflow(2))
    [second] = _calling(tmp_path / "second.json", _workflow(3))["nodes"]
    parent["nodes"].append({**second, "node_id": "later", "dependencies": ["call"]})
    parent["nodes"][0]["output_mapping"]["consumed_by"] = ["later"]
    result = engine.execute(parent, {"x": 1})
    assert result.success, result.error
    assert clients == [dry, dry, dry]


def test_a_child_run_keeps_its_parent_however_a_subclass_executes_it(tmp_path: Path) -> None:
    """In a thread without this context, and after a run on another engine (review of #25)."""
    status = WorkflowStatusLogger(TinyDBEngine(str(tmp_path / "store.json")))
    other = _engine(_step, status_logger=status)

    class Own(WorkflowEngine):
        async def execute_async(self, workflow_definition: Any, *args: Any, **kwargs: Any) -> Any:
            await other.execute_async(_workflow(3), {"x": 1})
            run = super().execute_async(workflow_definition, *args, **kwargs)
            return await asyncio.get_running_loop().run_in_executor(None, asyncio.run, run)

    engine = Own(workflows_dir=tmp_path, status_logger=status)
    engine.register_function("step", _step)
    result = engine.execute(_calling(tmp_path / "child.json", _workflow(2)), {"x": 1}, run_id="r")
    assert result.success, result.error
    parents = {(run.workflow_id, run.parent_run_id) for run in status.query()}
    assert parents == {("shared_1", None), ("shared_2", "r"), ("shared_3", None)}


def test_a_finished_run_is_freed_at_once(
    engine: WorkflowEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not when the garbage collector runs, which doesn't see how large the outputs are."""
    executors: List[Any] = []
    initialize = Run._initialize

    def record(self: Run, *args: Any) -> None:
        initialize(self, *args)
        executors.append(weakref.ref(self._executor))

    monkeypatch.setattr(Run, "_initialize", record)
    gc.disable()
    try:
        assert engine.execute(_workflow(), {"x": 1}).success
        assert [ref() for ref in executors] == [None]
    finally:
        gc.enable()


def test_a_run_that_a_function_starts_is_not_a_child_run(tmp_path: Path) -> None:
    async def start(data: Dict[str, Any], context: Any) -> Dict[str, Any]:
        return (await engine.execute_async(_workflow(3), data)).output

    status = WorkflowStatusLogger(TinyDBEngine(str(tmp_path / "store.json")))
    engine = _engine(_step, workflows_dir=tmp_path, status_logger=status)
    engine.register_function("start", start)
    child = _workflow(2, nodes=1)
    child["nodes"][0]["function_config"]["function"] = "start"
    result = engine.execute(_calling(tmp_path / "child.json", child), {"x": 1}, run_id="r")
    assert result.success, result.error
    parents = {run.workflow_id: run.parent_run_id for run in status.query()}
    assert parents == {"shared_1": None, "shared_2": "r", "shared_3": None}
