"""Resuming a failed, cancelled or abandoned run as a new one (#355), through the use cases."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List

import pytest

from agent_framework.application import escalations as escalations_uc
from agent_framework.application import events as events_uc
from agent_framework.application import runs as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import Conflict
from agent_framework.core.checkpoints import CHECKPOINTS_COLLECTION, CheckpointStore
from agent_framework.core.status_logger import WorkflowStatusLogger, current_node_run_id
from agent_framework.dry_run import DryRunClient


class Model:
    """A dry run's answers from a real client, which fails while ``down``."""

    def __init__(self) -> None:
        self.down = False
        self.requests = 0
        answer = DryRunClient().chat.completions.create

        def create(**request: Any) -> Any:
            if self.down:
                raise RuntimeError("down")
            self.requests += 1
            return answer(**request)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


@pytest.fixture
def model() -> Model:
    return Model()


def _task(node_id: str, *dependencies: str) -> Dict[str, Any]:
    inline = {"source_type": "inline", "inline": {"type": "object"}}
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": list(dependencies),
        "input_mapping": {},
        "output_mapping": {},
        "error_handling": {"strategy": "fail"},
        "agent_component": {
            "input_schema": inline,
            "output_schema": inline,
            "system_prompt": {
                "source_type": "inline",
                "inline": f"You are the {node_id} step of a test workflow; answer briefly.",
            },
            "model_requirements": {
                "required_capabilities": ["reasoning"],
                "reasoning_depth": "basic",
            },
        },
    }


ASK = {
    "node_id": "ask",
    "node_type": "human",
    "dependencies": ["first"],
    "input_mapping": {},
    "human_config": {
        "title": "Go on?",
        "actions": [{"id": "ok", "label": "OK", "outcome": "continue"}],
    },
}


@pytest.fixture
def ctx(tmp_path: Path, model: Model) -> Iterator[AppContext]:
    """A project with workflow ``w.json``: task ``first``, human ``ask``, task ``last``."""
    inline = {"source_type": "inline", "inline": {"type": "object"}}
    (tmp_path / "workflows").mkdir()
    workflow = {
        "workflow_id": "tasks",
        "workflow_name": "Tasks",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": inline},
        "workflow_output": {"schema": inline},
        "nodes": [_task("first"), ASK, _task("last", "ask")],
    }
    (tmp_path / "workflows" / "w.json").write_text(json.dumps(workflow))
    ctx = AppContext.from_settings(
        tmp_path / "status.sqlite",
        workflows_dir=tmp_path / "workflows",
        llm_client=model,
        default_model="m",
        mcp_servers={"mail": {"command": "mail", "side_effects": ["send"]}},
    )
    yield ctx
    ctx.close()


def _wait_for(check: Callable[[], Any]) -> Any:
    deadline = time.monotonic() + 15
    while not (value := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return value


def _status(ctx: AppContext, run_id: str, status: str) -> Any:
    return _wait_for(lambda: (r := uc.get_run(ctx, run_id)).status == status and r)


def _answer(ctx: AppContext, run_id: str) -> None:
    [escalation] = _wait_for(
        lambda: [e for e in uc.get_run(ctx, run_id).escalations if e.status == "open"]
    )
    escalations_uc.act_on_escalation(
        ctx, escalation.escalation_id, "resolve", "alex", "ok", None, None
    )


def _failed_run(ctx: AppContext, model: Model) -> str:
    """A run that failed at ``last``, after a person answered."""
    run_id = uc.start_run(ctx, "w.json", {})
    _status(ctx, run_id, "suspended")
    model.down = True
    _answer(ctx, run_id)
    _status(ctx, run_id, "failed")
    model.down = False
    return run_id


def test_a_failed_run_is_resumed_as_a_new_linked_run(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    failed = uc.get_run(ctx, run_id)
    assert failed.resumable and failed.resume_warnings == [] and model.requests == 1

    resumed = uc.resume_run(ctx, run_id)

    run = _status(ctx, resumed.run_id, "succeeded")
    assert resumed.run_id != run_id
    assert resumed.resumed_from == run.resumed_from == run_id
    assert model.requests == 2  # only the last node asked the model
    assert [node.node_id for node in run.nodes] == ["last"]
    # The page shows the restored nodes and answers too
    assert {n.id: n.status for n in run.graph.nodes if n.id in ("first", "ask", "last")} == {
        "first": "succeeded",
        "ask": "succeeded",
        "last": "succeeded",
    }
    assert [e.run_id for e in run.escalations] == [run_id]
    assert not run.resumable
    assert uc.get_run(ctx, run_id).status == "failed"  # as it was, still resumable
    with pytest.raises(Conflict, match="is succeeded: nothing to resume"):
        uc.resume_run(ctx, resumed.run_id)


def test_a_cancelled_run_asks_again(ctx: AppContext, model: Model) -> None:
    run_id = uc.start_run(ctx, "w.json", {})
    _status(ctx, run_id, "suspended")
    with pytest.raises(Conflict, match="nothing to resume"):
        uc.resume_run(ctx, run_id)
    uc.cancel_run(ctx, run_id, "alex")
    assert _status(ctx, run_id, "cancelled").resumable

    new_run_id = uc.resume_run(ctx, run_id).run_id
    _answer(ctx, new_run_id)

    _status(ctx, new_run_id, "succeeded")
    assert model.requests == 2


def test_an_abandoned_run_is_resumed(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    ctx.run_store().update("workflow_runs", {"run_id": run_id}, {"status": "abandoned"})
    _status(ctx, uc.resume_run(ctx, run_id).run_id, "succeeded")


def test_a_run_without_checkpoints_is_refused(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    store = ctx.run_store()
    events_uc.prune_events_due(ctx, every=0)
    assert uc.get_run(ctx, run_id).resumable  # not old enough
    store.update(CHECKPOINTS_COLLECTION, {"run_id": run_id}, {"saved_at": "2000-01-01"})
    events_uc.prune_events_due(ctx, every=0)
    assert not uc.get_run(ctx, run_id).resumable
    with pytest.raises(Conflict, match="has no checkpoints to resume from"):
        uc.resume_run(ctx, run_id)


def test_a_child_run_is_not_resumed_by_itself(ctx: AppContext) -> None:
    status = WorkflowStatusLogger(store=ctx.run_store())
    status.workflow_started("child", {"workflow_id": "w"}, parent=("parent", "call"))
    status.workflow_finished("child", False)
    CheckpointStore(ctx.run_store()).mark_started("child", {"workflow_id": "w"}, {})
    with pytest.raises(Conflict, match="part of run 'parent'"):
        uc.resume_run(ctx, "child")


def test_resuming_warns_of_side_effects_it_may_repeat(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    status = WorkflowStatusLogger(store=ctx.run_store())
    nodes: List[Any] = status.get_node_runs(run_id)
    by_id = {node.node_id: node.node_run_id for node in nodes}
    for node_id, tool, outcome in (
        ("first", "send", "succeeded"),  # not run again
        ("last", "send", "succeeded"),
        ("last", "send", "failed"),
        ("last", "send", "denied"),  # never ran
        ("last", "read", "succeeded"),  # no side effects
    ):
        token = current_node_run_id.set(by_id[node_id])
        call = {"node_id": node_id, "server": "mail", "tool": tool, "status": outcome}
        status.tool_called(run_id, call)
        current_node_run_id.reset(token)

    expected = [
        "Node 'last' runs again and may repeat what it already did with mail/send (2 calls)"
    ]
    assert uc.get_run(ctx, run_id).resume_warnings == expected
    assert uc.resume_run(ctx, run_id).warnings == expected
