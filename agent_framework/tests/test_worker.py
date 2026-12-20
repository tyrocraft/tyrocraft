"""Durable runs: the job queue, workers in other processes, crash recovery, cancel."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List

import pytest

from agent_framework.application import escalations as escalations_uc
from agent_framework.application import runs as runs_uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.core.nosql_engine import SQLiteEngine, TinyDBEngine
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.runtime.worker import CLAIMED, DONE, QUEUED, JobQueue, Worker

EXAMPLES = Path(__file__).parents[1] / "examples" / "workflows"
SUMMARY, APPROVAL = "single_task_summary.json", "approval.json"
#: A model endpoint nothing calls: the approval workflow has only its human node
MODEL = ["--base-url", "http://127.0.0.1:9/v1", "--model", "m"]


def _wait_for(check: Callable[[], Any], timeout: float = 30) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)
    return value


# ------------------------------------------------------------------ job queue


@pytest.fixture(params=["sqlite", "tinydb"])
def queue(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[JobQueue]:
    store = (
        SQLiteEngine(str(tmp_path / "jobs.db"))
        if request.param == "sqlite"
        else TinyDBEngine(str(tmp_path / "jobs.json"))
    )
    yield JobQueue(store)
    store.close()


def test_jobs_are_claimed_oldest_first_and_once(queue: JobQueue) -> None:
    first = queue.enqueue("r1", "run", {"n": 1})
    queue.enqueue("r2", "run", {"n": 2})

    claimed = queue.claim("w1", lease_seconds=30)
    assert claimed is not None and claimed["job_id"] == first
    assert claimed["status"] == CLAIMED and claimed["attempts"] == 1 and claimed["spec"] == {"n": 1}
    other = queue.claim("w2", lease_seconds=30)
    assert other is not None and other["run_id"] == "r2"
    assert queue.claim("w3") is None

    queue.finish(first, "w1")
    assert (queue.get(first) or {})["status"] == DONE


def test_an_expired_lease_is_claimed_again_and_the_old_worker_loses_it(queue: JobQueue) -> None:
    job_id = queue.enqueue("r1", "run", {})
    assert queue.claim("dead", lease_seconds=0.05)
    time.sleep(0.1)

    again = queue.claim("w2", lease_seconds=30)
    assert again is not None and again["job_id"] == job_id and again["attempts"] == 2
    assert not queue.renew(job_id, "dead")
    assert queue.renew(job_id, "w2")
    assert again["holder"] == "w2" and again["token"] == 2  # fenced: one more per claim


def test_a_released_job_is_queued_again(queue: JobQueue) -> None:
    job_id = queue.enqueue("r1", "run", {})
    assert queue.claim("w1")
    queue.release(job_id, "w1")
    assert (queue.get(job_id) or {})["status"] == QUEUED
    assert (queue.claim("w2") or {})["job_id"] == job_id


def test_a_worker_executes_jobs_and_renews_their_lease(tmp_path: Path) -> None:
    store = SQLiteEngine(str(tmp_path / "jobs.db"))
    done: List[Dict[str, Any]] = []

    async def execute(job: Dict[str, Any]) -> None:
        import asyncio

        await asyncio.sleep(0.3)  # longer than the lease: renewed meanwhile
        done.append(job)

    worker = Worker(store, execute, name="w", lease_seconds=0.15, poll_seconds=0.05)
    worker.queue.enqueue("r1", "run", {})
    worker.start()
    try:
        _wait_for(lambda: done)
        job = _wait_for(lambda: (j := store.find_one("jobs", {})) and j["status"] == DONE and j)
    finally:
        worker.stop()
        worker.join(5)
    assert job["attempts"] == 1 and job["error"] is None
    store.close()


# ------------------------------------------------------- runs across processes


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    """A project on SQLite whose own process runs no worker."""
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    shutil.copy(EXAMPLES / SUMMARY, workflows / SUMMARY)
    approval = json.loads((EXAMPLES / "reply_approval.json").read_text())
    human = approval["nodes"][1]
    human.update(dependencies=[], input_mapping={"message": {"from": "workflow_input.message"}})
    approval["nodes"] = [human]
    (workflows / APPROVAL).write_text(json.dumps(approval))
    ctx = AppContext.from_settings(
        tmp_path / "status.sqlite", workflows_dir=workflows, base_url=MODEL[1], default_model="m"
    )
    ctx.run_worker = False
    yield ctx
    ctx.close()


@pytest.fixture
def worker_process(tmp_path: Path) -> Iterator[Callable[[], "subprocess.Popen[bytes]"]]:
    """Starts ``agent-framework worker`` on the project's store in another process."""
    processes: List[subprocess.Popen[bytes]] = []

    def start() -> "subprocess.Popen[bytes]":
        command = "from agent_framework.cli import main; main()"
        args = [
            "worker",
            "--store",
            str(tmp_path / "status.sqlite"),
            "--lease-seconds",
            "1",
            *MODEL,
        ]
        process = subprocess.Popen([sys.executable, "-c", command, *args], cwd=tmp_path)
        processes.append(process)
        return process

    yield start
    for process in processes:
        process.kill()
        process.wait()


def _example(ctx: AppContext, file: str) -> Dict[str, Any]:
    example: Dict[str, Any] = workflows_uc.get_workflow(ctx, file)["run"]["input"]
    return example


def _status(ctx: AppContext, run_id: str) -> str:
    return str(runs_uc.get_run(ctx, run_id)["status"])


def _open_escalations(ctx: AppContext, run_id: str) -> List[Dict[str, Any]]:
    found = escalations_uc.list_escalations(ctx, status=["open"], run_id=run_id)
    return list(found["escalations"])


def test_a_run_started_in_one_process_finishes_in_a_worker_in_another(
    ctx: AppContext, worker_process: Callable[[], Any]
) -> None:
    run_id = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY), dry_run=True)
    assert _status(ctx, run_id) == "queued"
    assert runs_uc.list_runs(ctx)["runs"][0]["run_id"] == run_id

    worker_process()

    _wait_for(lambda: _status(ctx, run_id) == "succeeded")
    job = ctx.run_store().find_one("jobs", {"run_id": run_id})
    assert job is not None and job["status"] == DONE and job["attempts"] == 1


def test_cancelling_from_another_process(
    ctx: AppContext, worker_process: Callable[[], Any]
) -> None:
    run_id = runs_uc.start_run(ctx, APPROVAL, _example(ctx, APPROVAL))
    worker_process()
    _wait_for(lambda: _open_escalations(ctx, run_id))

    assert runs_uc.cancel_run(ctx, run_id, "kim")["escalations_cancelled"] == 1

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id))["status"] == "cancelled" and r)
    assert run["error"] == "Cancelled by kim"


def test_a_queued_run_cancelled_before_a_worker_claims_it_never_starts(
    ctx: AppContext,
) -> None:
    run_id = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY), dry_run=True)
    runs_uc.cancel_run(ctx, run_id, "kim")
    ctx.run_worker = True
    ctx.worker()

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id))["status"] == "cancelled" and r)
    assert run["error"] == "Cancelled by kim" and run["nodes"] == []


def test_a_run_whose_worker_was_killed_resumes_in_another_worker(
    ctx: AppContext, worker_process: Callable[[], Any]
) -> None:
    run_id = runs_uc.start_run(ctx, APPROVAL, _example(ctx, APPROVAL))
    process = worker_process()
    lost = _wait_for(lambda: _open_escalations(ctx, run_id))
    process.kill()  # mid-run: suspended at its human node
    process.wait()

    ctx.run_worker = True
    ctx.worker(poll_seconds=0.1)  # claims the job once the dead worker's lease expired
    escalation = _wait_for(
        lambda: [
            e
            for e in _open_escalations(ctx, run_id)
            if e["escalation_id"] != lost[0]["escalation_id"]
        ]
    )[0]
    escalations_uc.act_on_escalation(
        ctx, escalation["escalation_id"], "resolve", "alex", "approve", None, None
    )

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id))["status"] == "succeeded" and r)
    job = ctx.run_store().find_one("jobs", {"run_id": run_id})
    assert job is not None and job["attempts"] == 2 and job["status"] == DONE
    with ctx.status() as status:
        assert isinstance(status, WorkflowStatusLogger)
        nodes = status.get_node_runs(run_id)
    # The lost attempt's human node was closed, then it ran again
    assert [n["status"] for n in nodes if n["node_type"] == "human"] == ["failed", "succeeded"]
    lost_now = escalations_uc.get_escalation(ctx, lost[0]["escalation_id"])
    assert lost_now["status"] == "cancelled"
    assert run["error"] is None


def test_a_resumed_run_does_not_repeat_its_finished_nodes(
    ctx: AppContext, worker_process: Callable[[], Any], tmp_path: Path
) -> None:
    approval = json.loads((tmp_path / "workflows" / APPROVAL).read_text())
    second = {**approval["nodes"][0], "node_id": "second", "dependencies": ["first"]}
    first = {**approval["nodes"][0], "node_id": "first"}
    first.pop("output_mapping", None)
    approval.update(workflow_id="two_approvals", nodes=[first, second])
    (tmp_path / "workflows" / "two.json").write_text(json.dumps(approval))

    def approve(escalation: Dict[str, Any]) -> None:
        escalations_uc.act_on_escalation(
            ctx, escalation["escalation_id"], "resolve", "alex", "approve", None, None
        )

    run_id = runs_uc.start_run(ctx, "two.json", _example(ctx, APPROVAL))
    process = worker_process()
    approve(_wait_for(lambda: _open_escalations(ctx, run_id))[0])
    lost = _wait_for(lambda: _open_escalations(ctx, run_id))
    process.kill()  # mid-run: the first node finished, suspended at the second
    process.wait()

    ctx.run_worker = True
    ctx.worker(poll_seconds=0.1)
    approve(
        _wait_for(
            lambda: [
                e
                for e in _open_escalations(ctx, run_id)
                if e["escalation_id"] != lost[0]["escalation_id"]
            ]
        )[0]
    )

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id))["status"] == "succeeded" and r)
    assert run["error"] is None
    # The first node ran once; only the second, running when the worker died, ran again
    statuses = [(n["node_id"], n["status"]) for n in run["nodes"]]
    assert statuses == [("first", "succeeded"), ("second", "failed"), ("second", "succeeded")]
    assert ctx.run_store().find("run_checkpoints") == []


@pytest.mark.parametrize("flags, runs_worker", [([], True), (["--no-worker"], False)])
def test_the_studio_runs_a_worker_unless_told_not_to(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flags: List[str], runs_worker: bool
) -> None:
    import uvicorn

    from agent_framework.cli import main

    served: List[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: served.append(app))
    SQLiteEngine(str(tmp_path / "status.db")).close()
    main(["studio", "--store", str(tmp_path / "status.db"), *flags])
    assert served[0].state.ctx.run_worker is runs_worker
