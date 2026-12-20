"""The run use cases: start (dry runs, refusals), read and cancel runs."""

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from agent_framework.application import runs as uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import Conflict, Invalid, NotFound, Unavailable
from agent_framework.core.status_logger import WorkflowStatusLogger

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "workflows"
FILE = "single_task_summary.json"


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    (tmp_path / "workflows").mkdir()
    shutil.copy(EXAMPLE / FILE, tmp_path / "workflows" / FILE)
    ctx = AppContext.from_settings(tmp_path / "store.json", workflows_dir=tmp_path / "workflows")
    yield ctx
    ctx.close()


def _example(ctx: AppContext) -> Dict[str, Any]:
    example: Dict[str, Any] = workflows_uc.get_workflow(ctx, FILE)["run"]["input"]
    return example


def _finished(ctx: AppContext, run_id: str, timeout: float = 10) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    while (run := uc.get_run(ctx, run_id))["status"] in ("running", "suspended"):
        assert time.monotonic() < deadline, "the run did not finish"
        time.sleep(0.01)
    return run


def test_dry_run_starts_in_the_background_and_is_listed(ctx: AppContext) -> None:
    run_id = uc.start_run(ctx, FILE, _example(ctx), dry_run=True)
    run = _finished(ctx, run_id)
    assert run["status"] == "succeeded" and "dry-run" in run["tags"]
    assert run["workflow_file"] == FILE and run["graph"] is not None
    listed = uc.list_runs(ctx)
    assert [r["run_id"] for r in listed["runs"]] == [run_id]
    assert listed["workflow_ids"] == [run["workflow_id"]]
    node = run["nodes"][0]
    assert uc.get_node_run(ctx, run_id, node["node_run_id"])["lessons"] is None


def test_preflight_refusal_names_the_problems(ctx: AppContext) -> None:
    with pytest.raises(Invalid) as refused:
        uc.start_run(ctx, FILE, {}, dry_run=True)
    assert refused.value.message == "The run can't start" and refused.value.errors
    with pytest.raises(NotFound):
        uc.start_run(ctx, "missing.json", {}, dry_run=True)
    assert uc.list_runs(ctx)["runs"] == []


def test_no_model_available(ctx: AppContext) -> None:
    assert ctx.llm_client is None
    with pytest.raises(Unavailable, match="No model configured"):
        uc.start_run(ctx, FILE, _example(ctx))
    with pytest.raises(Invalid, match="Not a clarified task"):
        uc.start_build(ctx, {}, dry_run=True)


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


def test_a_reclaimed_finished_conversation_only_builds_again(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#261: its worker stopped during the chained build; the next one builds again."""
    store = ctx.run_store()
    status = WorkflowStatusLogger(store=store)
    definition = {"workflow_id": "build_a_workflow", "nodes": []}
    status.workflow_queued("r1", definition)
    status.workflow_started("r1", definition)
    status.workflow_finished("r1", True)
    task = {"task": "summarize"}
    store.insert(uc.BUILDS_COLLECTION, {"run_id": "r1", "status": "building", "task": task})
    built = []

    def build(engine: Any, clarified: Any, models: Any, run_id: Any = None) -> Dict[str, Any]:
        built.append((clarified, models))
        return {"status": "succeeded", "error": None}

    monkeypatch.setattr(uc, "_build", build)
    spec = {"definition": definition, "workflow_input": {}, "models": [], "dry_run": True}
    asyncio.run(uc.execute_job(ctx, {"run_id": "r1", "kind": "run", "spec": spec}))

    assert built == [(task, [])]
    run = uc.get_run(ctx, "r1")
    assert run["status"] == "succeeded" and run["nodes"] == []  # not executed again
    assert run["build"]["status"] == "succeeded" and "task" not in run["build"]
    # Without a build in progress (or for a run that builds nothing) nothing happens
    asyncio.run(uc.execute_job(ctx, {"run_id": "r1", "kind": "run", "spec": spec}))
    assert len(built) == 1
