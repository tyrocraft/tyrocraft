"""Per-node checkpoints: a run executed again under its run ID resumes (#261)."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from agent_framework.core.checkpoints import CHECKPOINTS_COLLECTION, CheckpointStore
from agent_framework.core.node_executor import NodeExecutionResult
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.dry_run import DryRunClient

EXAMPLES = Path(__file__).parents[1] / "examples" / "workflows"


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


def _execute(
    store: TinyDBEngine, checkpoints: CheckpointStore, workflow: Dict[str, Any]
) -> tuple[Any, RecordingClient, WorkflowStatusLogger]:
    client = RecordingClient()
    status = WorkflowStatusLogger(store=store)
    engine = WorkflowEngine(
        llm_client=client, default_model="dry-run", status_logger=status, checkpoints=checkpoints
    )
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
    assert checkpoints.load("r2") == {}
    assert checkpoints.clear("r1") == 1 and checkpoints.load("r1") == {}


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
    new_nodes = status.get_node_runs("r1")[nodes_before:]
    assert [n["node_id"] for n in new_nodes] == [unfinished]
    assert store.find(CHECKPOINTS_COLLECTION) == []  # gone once the run finished


def test_without_checkpoints_nothing_is_saved(store: TinyDBEngine) -> None:
    client = RecordingClient()
    engine = WorkflowEngine(llm_client=client, default_model="dry-run")
    workflow = _workflow("simple_sequential_workflow.json")
    assert engine.execute(workflow, workflow["workflow_input"]["examples"][0]).success
    assert store.find(CHECKPOINTS_COLLECTION) == []


def test_a_failed_run_clears_its_checkpoints(store: TinyDBEngine) -> None:
    saved: List[str] = []

    class Watched(CheckpointStore):
        def save(self, run_id: str, result: NodeExecutionResult, outputs: Any) -> None:
            saved.append(result.node_id)
            super().save(run_id, result, outputs)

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
    assert store.find(CHECKPOINTS_COLLECTION) == []
