"""Several runs on one ``WorkflowEngine``, at the same time and one after the other (#635, #636)."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from agent_framework.core import WorkflowEngine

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


def test_a_child_workflow_does_not_inherit_its_parents_limit(tmp_path: Path) -> None:
    step = Counting()
    (tmp_path / "child.json").write_text(json.dumps(_workflow()))
    engine = _engine(step, max_parallel=4, workflows_dir=tmp_path)
    parent = _workflow(1)
    parent["nodes"] = [
        {
            "node_id": "call",
            "node_type": "workflow",
            "dependencies": [],
            "workflow_config": {"workflow": "child.json"},
            "input_mapping": {"x": {"from": "workflow_input.x"}},
            "output_mapping": {"is_workflow_output": True, "consumed_by": []},
        }
    ]
    result = engine.execute(parent, {"x": 7})
    assert result.success, result.error
    assert result.output["x"] == 7 and step.most == 4
