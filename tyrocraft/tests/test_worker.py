"""Durable runs: the job queue, workers in other processes, crash recovery, cancel."""

import asyncio
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set

import pytest

from tyrocraft.application import escalations as escalations_uc
from tyrocraft.application import runs as runs_uc
from tyrocraft.application import workflows as workflows_uc
from tyrocraft.application.context import AppContext
from tyrocraft.application.models import Escalation
from tyrocraft.core import recommendations
from tyrocraft.core.nosql_engine import SQLiteEngine, TinyDBEngine
from tyrocraft.core.status_logger import WorkflowStatusLogger
from tyrocraft.runtime.worker import CLAIMED, DONE, QUEUED, JobQueue, Worker
from tyrocraft.tests.records import plain
from tyrocraft.tests.test_example_workflows import schema_driven_llm

EXAMPLES = Path(__file__).parents[1] / "workflows" / "templates"
SUMMARY, APPROVAL = "single_task_summary.json", "approval.json"
#: A model endpoint nothing calls: the approval workflow has only its human node
MODEL = ["--base-url", "http://127.0.0.1:9/v1", "--model", "m"]


def _wait_for(check: Callable[[], Any], timeout: float = 30) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)
    return value


def _finished_job(ctx: AppContext, run_id: str) -> Dict[str, Any]:
    """The run's job once its worker finished it: the worker marks the job done only
    after the run's terminal status is written, so wait rather than read once."""
    store = ctx.run_store()
    return _wait_for(
        lambda: (j := store.find_one("jobs", {"run_id": run_id})) and j["status"] == DONE and j
    )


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


def test_a_second_stop_doesnt_cancel_a_job_again(queue: JobQueue, monkeypatch: Any) -> None:
    """The Studio stops its workers when it hands their runs back, and when it closes."""
    monkeypatch.setattr("tyrocraft.runtime.worker.CANCEL_SECONDS", 0.2)
    started = threading.Event()
    seen: List[str] = []

    async def execute(job: Any) -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            seen.append("cancelled")
            await asyncio.sleep(1)  # it records something
            seen.append("recorded")
            raise

    job_id = queue.enqueue("r1", "run", {})
    worker = Worker(queue.store, execute)
    worker.start()
    assert started.wait(10)
    worker.stop(release=True)
    worker.stop(release=True)
    worker.join(10)
    assert seen == ["cancelled", "recorded"]
    assert (queue.get(job_id) or {})["status"] == QUEUED


def test_a_worker_executes_jobs_and_renews_their_lease(tmp_path: Path) -> None:
    store = SQLiteEngine(str(tmp_path / "jobs.db"))
    done: List[Dict[str, Any]] = []

    async def execute(job: Dict[str, Any]) -> None:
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


def test_a_worker_runs_its_maintenance_every_interval(tmp_path: Path) -> None:
    store = SQLiteEngine(str(tmp_path / "jobs.db"))
    calls: List[float] = []

    def maintain() -> None:
        calls.append(time.monotonic())
        if len(calls) == 1:
            raise RuntimeError("logged, tried again")

    async def execute(job: Dict[str, Any]) -> None:
        pass

    started = time.monotonic()
    worker = Worker(
        store, execute, poll_seconds=0.02, maintenance=maintain, maintenance_seconds=0.1
    )
    worker.start()
    try:
        _wait_for(lambda: len(calls) >= 3, timeout=5)
    finally:
        worker.stop()
        worker.join(5)
    assert calls[0] - started >= 0.1  # not at the start: short-lived workers don't prune
    assert all(b - a >= 0.09 for a, b in zip(calls, calls[1:], strict=False))
    store.close()


def test_a_worker_takes_at_most_max_jobs_at_a_time(tmp_path: Path) -> None:
    store = SQLiteEngine(str(tmp_path / "jobs.db"))
    started: List[str] = []
    finish: Set[str] = set()
    waiting: Set[str] = set()

    async def execute(job: Dict[str, Any]) -> None:
        started.append(job["run_id"])
        await asyncio.to_thread(_wait_for, lambda: job["run_id"] in finish)

    worker = Worker(
        store,
        execute,
        poll_seconds=0.02,
        max_jobs=2,
        waiting=lambda run_ids: len(waiting.intersection(run_ids)),
    )
    for n in range(5):
        worker.queue.enqueue(f"r{n}", "run", {})
    worker.start()
    try:
        _wait_for(lambda: len(started) == 2 and worker.full)
        time.sleep(0.1)  # several polls
        assert len(started) == 2
        finish.add(started[0])  # a finished job makes room for one
        _wait_for(lambda: len(started) == 3 and worker.full)
        waiting.add(started[1])  # so does one that waits for a person
        _wait_for(lambda: len(started) == 4 and worker.full)
        waiting.clear()  # answered: more than max_jobs, no other is taken
        time.sleep(0.1)
        assert len(started) == 4
        worker.max_jobs = None
        _wait_for(lambda: len(started) == 5 and not worker.full)
    finally:
        finish.update(f"r{n}" for n in range(5))
        worker.stop()
        worker.join(5)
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
    """Starts ``tyrocraft worker`` on the project's store in another process."""
    processes: List[subprocess.Popen[bytes]] = []

    def start() -> "subprocess.Popen[bytes]":
        command = "from tyrocraft.cli import main; main()"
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
    example: Dict[str, Any] = workflows_uc.get_workflow(ctx, file).run.input
    return example


def _status(ctx: AppContext, run_id: str) -> str:
    return str(runs_uc.get_run(ctx, run_id).status)


def _open_escalations(ctx: AppContext, run_id: str) -> List[Escalation]:
    found = escalations_uc.list_escalations(ctx, status=["open"], run_id=run_id)
    return list(found.escalations)


def test_a_run_started_in_one_process_finishes_in_a_worker_in_another(
    ctx: AppContext, worker_process: Callable[[], Any]
) -> None:
    run_id = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY), dry_run=True)
    assert _status(ctx, run_id) == "queued"
    assert runs_uc.list_runs(ctx).runs[0].run_id == run_id

    worker_process()

    _wait_for(lambda: _status(ctx, run_id) == "succeeded")
    assert _finished_job(ctx, run_id)["attempts"] == 1


def test_runs_of_a_worker_refresh_the_recommendations(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run of a worker without a Studio, as CLI, MCP server, schedules and builds queue it."""
    refreshed: List[str] = []
    monkeypatch.setattr(
        recommendations,
        "refresh_recommendations",
        lambda status, flow, definition: refreshed.append(flow),
    )
    workflow = json.loads((EXAMPLES / SUMMARY).read_text())
    ctx.llm_client = schema_driven_llm(workflow)
    run_id = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY))
    assert refreshed == []

    ctx.worker(poll_seconds=0.05)

    _wait_for(lambda: refreshed)
    assert _status(ctx, run_id) == "succeeded"
    assert refreshed == [workflow["workflow_id"]]


def test_cancelling_from_another_process(
    ctx: AppContext, worker_process: Callable[[], Any]
) -> None:
    run_id = runs_uc.start_run(ctx, APPROVAL, _example(ctx, APPROVAL))
    worker_process()
    _wait_for(lambda: _open_escalations(ctx, run_id))

    assert runs_uc.cancel_run(ctx, run_id, "kim").escalations_cancelled == 1

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id)).status == "cancelled" and r)
    assert run.error == "Cancelled by kim"


def test_a_queued_run_cancelled_before_a_worker_claims_it_never_starts(
    ctx: AppContext,
) -> None:
    run_id = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY), dry_run=True)
    runs_uc.cancel_run(ctx, run_id, "kim")
    ctx.run_worker = True
    ctx.worker()

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id)).status == "cancelled" and r)
    assert run.error == "Cancelled by kim" and run.nodes == []


def test_a_run_whose_worker_was_killed_resumes_in_another_worker(
    ctx: AppContext, worker_process: Callable[[], Any]
) -> None:
    run_id = runs_uc.start_run(ctx, APPROVAL, _example(ctx, APPROVAL))
    process = worker_process()
    lost = _wait_for(lambda: _open_escalations(ctx, run_id))
    process.kill()  # mid-run: suspended at its human node
    process.wait()
    # Answered while no worker runs it: the resumed run uses that answer
    escalations_uc.act_on_escalation(
        ctx, lost[0].escalation_id, "resolve", "alex", "approve", None, None
    )

    ctx.run_worker = True
    ctx.worker(poll_seconds=0.1)  # claims the job once the dead worker's lease expired

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id)).status == "succeeded" and r)
    assert _finished_job(ctx, run_id)["attempts"] == 2
    with ctx.status() as status:
        assert isinstance(status, WorkflowStatusLogger)
        nodes = plain(status.get_node_runs(run_id))
    # The lost attempt's human node was closed, then it ran again on the same escalation
    human = [n for n in nodes if n["node_type"] == "human"]
    assert [n["status"] for n in human] == ["failed", "succeeded"]
    assert human[0]["error_cause"] == "WorkerStopped"
    assert run.graph is not None
    drawn = {n["node_id"]: n["status"] for n in plain(run.graph)["nodes"]}
    assert drawn["review_reply"] == "succeeded"
    escalation = escalations_uc.get_escalation(ctx, lost[0].escalation_id)
    assert escalation.status == "resolved"
    assert escalation.node_run_id == human[1]["node_run_id"]
    assert [e.event for e in escalation.events][-1] == "resumed"
    assert len(escalations_uc.list_escalations(ctx, run_id=run_id).escalations) == 1
    assert run.error is None


def test_a_suspended_run_whose_job_is_not_done_is_not_abandoned(ctx: AppContext) -> None:
    """Whatever the job lease (``--lease-seconds`` > the 60 s heartbeat age), a run a
    worker will resume stays suspended; one without a job left is abandoned."""
    store = ctx.run_store()
    old = "2000-01-01T00:00:00+00:00"
    for run_id in ("resumable", "lost"):
        store.insert(
            "workflow_runs",
            {
                "run_id": run_id,
                "workflow_id": "w",
                "status": "suspended",
                "heartbeat_at": old,
                "started_at": old,
            },
        )
    JobQueue(store).enqueue("resumable", "run", {})
    done = JobQueue(store).enqueue("lost", "run", {})
    store.update("jobs", {"job_id": done}, {"status": DONE})

    escalations_uc.list_escalations(ctx)  # marks abandoned runs first

    assert _status(ctx, "resumable") == "suspended"
    assert _status(ctx, "lost") == "abandoned"


def test_a_resumed_run_does_not_repeat_its_finished_nodes(
    ctx: AppContext, worker_process: Callable[[], Any], tmp_path: Path
) -> None:
    approval = json.loads((tmp_path / "workflows" / APPROVAL).read_text())
    second = {**approval["nodes"][0], "node_id": "second", "dependencies": ["first"]}
    first = {**approval["nodes"][0], "node_id": "first"}
    first.pop("output_mapping", None)
    approval.update(workflow_id="two_approvals", nodes=[first, second])
    (tmp_path / "workflows" / "two.json").write_text(json.dumps(approval))

    def approve(escalation: Escalation) -> None:
        escalations_uc.act_on_escalation(
            ctx, escalation.escalation_id, "resolve", "alex", "approve", None, None
        )

    run_id = runs_uc.start_run(ctx, "two.json", _example(ctx, APPROVAL))
    process = worker_process()
    approve(_wait_for(lambda: _open_escalations(ctx, run_id))[0])
    lost = _wait_for(lambda: _open_escalations(ctx, run_id))
    process.kill()  # mid-run: the first node finished, suspended at the second
    process.wait()

    ctx.run_worker = True
    ctx.worker(poll_seconds=0.1)
    # The resumed run waits on the escalation its lost attempt opened
    _wait_for(
        lambda: (
            escalations_uc.get_escalation(ctx, lost[0].escalation_id).events[-1].event == "resumed"
        )
    )
    approve(lost[0])

    run = _wait_for(lambda: (r := runs_uc.get_run(ctx, run_id)).status == "succeeded" and r)
    assert run.error is None
    # The first node ran once; only the second, running when the worker died, ran again
    statuses = [(n.node_id, n.status) for n in run.nodes]
    assert statuses == [("first", "succeeded"), ("second", "failed"), ("second", "succeeded")]
    assert ctx.run_store().find("run_checkpoints") == []
    assert len(escalations_uc.list_escalations(ctx, run_id=run_id).escalations) == 2


@pytest.mark.parametrize("flags, runs_worker", [([], True), (["--no-worker"], False)])
def test_the_studio_runs_a_worker_unless_told_not_to(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flags: List[str], runs_worker: bool
) -> None:
    from tyrocraft import cli

    served: List[Any] = []
    monkeypatch.setattr(cli, "_serve", lambda app, *_, **kwargs: served.append(app))
    SQLiteEngine(str(tmp_path / "status.db")).close()
    cli.main(["studio", "--store", str(tmp_path / "status.db"), *flags])
    assert served[0].state.ctx.run_worker is runs_worker


def test_the_context_worker_prunes_the_event_log(ctx: AppContext) -> None:
    from tyrocraft.application import events as events_uc

    worker = ctx.worker()
    assert getattr(worker.maintenance, "func", None) is events_uc.prune_events_due


def test_runs_waiting_for_a_person_leave_room_for_others(ctx: AppContext) -> None:
    ctx.run_worker = True
    ctx.settings.max_jobs = 1
    ctx.worker(poll_seconds=0.05)
    waiting = runs_uc.start_run(ctx, APPROVAL, _example(ctx, APPROVAL))
    _wait_for(lambda: _status(ctx, waiting) == "suspended")
    other = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY), dry_run=True)
    _wait_for(lambda: _status(ctx, other) == "succeeded")
    assert _status(ctx, waiting) == "suspended"


def test_starting_a_run_does_not_wait_for_a_full_worker(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    async def execute(ctx: AppContext, job: Dict[str, Any]) -> None:
        await asyncio.to_thread(release.wait, 30)

    monkeypatch.setattr(runs_uc, "execute_job", execute)
    ctx.run_worker = True
    ctx.settings.max_jobs = 1
    worker = ctx.worker(poll_seconds=0.05)
    worker.queue.enqueue("busy", "run", {})
    worker.wake()
    try:
        _wait_for(lambda: worker.full)
        started = time.monotonic()
        run_id = runs_uc.start_run(ctx, SUMMARY, _example(ctx, SUMMARY), dry_run=True)
        assert time.monotonic() - started < 10  # not RUN_START_TIMEOUT_SECONDS
        assert _status(ctx, run_id) == "queued"
    finally:
        release.set()


@pytest.mark.parametrize(
    "setting, flags, limit",
    [(None, [], None), (3, [], 3), (3, ["--max-jobs", "2"], 2), (None, ["--max-jobs", "2"], 2)],
)
def test_the_worker_command_limits_its_runs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    setting: Optional[int],
    flags: List[str],
    limit: Optional[int],
) -> None:
    from tyrocraft.cli import main

    workers: List[Worker] = []
    # Never alive, so the command ends
    monkeypatch.setattr(Worker, "start", lambda worker: workers.append(worker))
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"store": "status.sqlite", "max_jobs": setting}))
    main(["worker", "--settings", str(settings), *flags])
    (worker,) = workers
    worker.maintenance.args[0].close()  # type: ignore[union-attr]  # the command's context
    assert worker.max_jobs == limit


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "many"])
def test_max_jobs_is_a_whole_number_from_1(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    from tyrocraft.cli import main

    with pytest.raises(SystemExit):
        main(["worker", f"--max-jobs={value}"])
    assert "must be a whole number from 1" in capsys.readouterr().err


def _unfinished_run(store: Any) -> Any:
    """A run whose child run is under way, and its job, claimed by the worker a."""
    status = WorkflowStatusLogger(store=store)
    for run_id, parent in (("r", None), ("child", ("r", "nr"))):
        status.workflow_started(run_id, {"workflow_id": "w", "nodes": []}, parent)
    status.node_started("child", "nc", {"node_id": "n", "node_type": "task"})
    queue = JobQueue(store)
    queue.enqueue("r", "run", {})
    return queue, queue.claim("a", lease_seconds=0.05)


def _recorded(store: Any, run_id: str) -> Any:
    run = WorkflowStatusLogger(store=store).get_run(run_id)
    assert run is not None
    return run.status, [node.status for node in run.nodes], run.error


def test_a_run_whose_job_ended_with_an_error_fails_with_its_child_runs(tmp_path: Path) -> None:
    with SQLiteEngine(str(tmp_path / "s.sqlite")) as store:
        _, job = _unfinished_run(store)
        runs_uc._fail_unfinished(store, job, "the store was gone")
        assert _recorded(store, "r") == ("failed", [], "the store was gone")
        assert _recorded(store, "child") == ("failed", ["failed"], "the store was gone")


def test_a_child_run_doesnt_outlive_a_run_that_has_ended(tmp_path: Path) -> None:
    with SQLiteEngine(str(tmp_path / "s.sqlite")) as store:
        _, job = _unfinished_run(store)
        WorkflowStatusLogger(store=store).workflow_finished("r", True)  # the child's end was lost
        runs_uc._fail_unfinished(store, job, "the store was gone")
        assert _recorded(store, "r") == ("succeeded", [], None)
        assert _recorded(store, "child") == ("failed", ["failed"], "the store was gone")


def test_a_run_that_another_worker_took_over_goes_on(tmp_path: Path) -> None:
    with SQLiteEngine(str(tmp_path / "s.sqlite")) as store:
        queue, job = _unfinished_run(store)
        time.sleep(0.1)
        assert queue.claim("b")["job_id"] == job["job_id"]
        runs_uc._fail_unfinished(store, job, "the store was gone")
        assert _recorded(store, "r") == ("running", [], None)
        assert _recorded(store, "child") == ("running", ["running"], None)
