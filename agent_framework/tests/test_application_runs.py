"""The run use cases: start (dry runs, refusals), read and cancel runs."""

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from agent_framework.application import runs as uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import Conflict, Invalid, NotFound, Unavailable

EXAMPLE = Path(__file__).resolve().parent.parent / "workflows" / "templates"
FILE = "single_task_summary.json"


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    (tmp_path / "workflows").mkdir()
    shutil.copy(EXAMPLE / FILE, tmp_path / "workflows" / FILE)
    ctx = AppContext.from_settings(tmp_path / "store.json", workflows_dir=tmp_path / "workflows")
    yield ctx
    ctx.close()


def _example(ctx: AppContext) -> Dict[str, Any]:
    example: Dict[str, Any] = workflows_uc.get_workflow(ctx, FILE).run.input
    return example


def _finished(ctx: AppContext, run_id: str, timeout: float = 60) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while (run := uc.get_run(ctx, run_id)).status in ("queued", "running", "suspended"):
        assert time.monotonic() < deadline, "the run did not finish"
        time.sleep(0.01)
    return run


def test_dry_run_starts_in_the_background_and_is_listed(ctx: AppContext) -> None:
    run_id = uc.start_run(ctx, FILE, _example(ctx), dry_run=True)
    run = _finished(ctx, run_id)
    assert run.status == "succeeded" and "dry-run" in run.tags
    assert run.workflow_file == FILE and run.graph is not None
    listed = uc.list_runs(ctx)
    assert [r.run_id for r in listed.runs] == [run_id]
    assert listed.workflow_ids == [run.workflow_id]
    node = run.nodes[0]
    assert uc.get_node_run(ctx, run_id, node.node_run_id).lessons is None


def test_preflight_refusal_names_the_problems(ctx: AppContext) -> None:
    with pytest.raises(Invalid) as refused:
        uc.start_run(ctx, FILE, {}, dry_run=True)
    assert refused.value.message == "The run can't start" and refused.value.errors
    with pytest.raises(NotFound):
        uc.start_run(ctx, "missing.json", {}, dry_run=True)
    assert uc.list_runs(ctx).runs == []


def test_no_model_available(ctx: AppContext) -> None:
    assert ctx.llm_client is None
    run = workflows_uc.get_workflow(ctx, FILE).run
    assert run.needs_model and not run.available
    with pytest.raises(Unavailable, match="No model configured, but task node '.+' needs one"):
        uc.start_run(ctx, FILE, _example(ctx))
    with pytest.raises(Unavailable, match="No model configured"):
        uc.start_build(ctx, uc.given_task("Task", "Do something useful with the input", []))
    with pytest.raises(Invalid, match="Not a clarified task"):
        uc.start_build(ctx, {}, dry_run=True)


#: Runs with the built-in function ``first_given`` alone: needs no model (#519)
MODEL_FREE: Dict[str, Any] = {
    "workflow_id": "model_free",
    "workflow_name": "Model Free",
    "version": "1.0.0",
    "execution_strategy": "sequential",
    "workflow_input": {
        "schema": {"source_type": "inline", "inline": {"type": "object"}},
        "examples": [{"given": {"a": 1}}],
    },
    "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
    "nodes": [
        {
            "node_id": "pick",
            "node_type": "function",
            "dependencies": [],
            "input_mapping": {"given": {"from": "workflow_input.given"}},
            "function_config": {"function": "first_given"},
        }
    ],
}


def test_a_workflow_without_task_nodes_runs_without_a_model(ctx: AppContext) -> None:
    directory = Path(str(ctx.workflows_dir))
    (directory / "free.json").write_text(json.dumps(MODEL_FREE))
    form = workflows_uc.get_workflow(ctx, "free.json").run
    assert form.available and not form.needs_model

    run = _finished(ctx, uc.start_run(ctx, "free.json", {"given": {"a": 1}}))
    assert run.status == "succeeded" and run.tags == [], run.error
    assert run.nodes[0].node_id == "pick"

    # One that runs a workflow with a task node needs a model too
    call = {
        "node_id": "call",
        "node_type": "workflow",
        "dependencies": [],
        "input_mapping": {},
        "workflow_config": {"workflow": FILE},
    }
    parent = {**MODEL_FREE, "workflow_id": "parent", "nodes": [call]}
    (directory / "parent.json").write_text(json.dumps(parent))
    form = workflows_uc.get_workflow(ctx, "parent.json").run
    assert form.needs_model and not form.available
    with pytest.raises(Unavailable, match="task node 'call > "):
        uc.start_run(ctx, "parent.json", {})


def test_cancelling_a_finished_run_is_a_conflict(ctx: AppContext) -> None:
    run_id = uc.start_run(ctx, FILE, _example(ctx), dry_run=True)
    _finished(ctx, run_id)
    with pytest.raises(Conflict, match="nothing to cancel"):
        uc.cancel_run(ctx, run_id, "ana")
    with pytest.raises(Invalid):
        uc.cancel_run(ctx, run_id, " ")
    with pytest.raises(NotFound):
        uc.cancel_run(ctx, "no-such-run", "ana")
    with pytest.raises(NotFound):
        uc.get_run(ctx, "no-such-run")
