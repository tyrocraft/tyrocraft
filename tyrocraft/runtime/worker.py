"""Durable jobs and the worker that executes them.

A job is a document in the store's ``jobs`` collection, written in the same
transaction as the queued run it executes (see
:func:`tyrocraft.application.runs.start_run`). A :class:`Worker` claims
queued jobs with a lease (:class:`~tyrocraft.runtime.leases.Lease` on the
job document's ``holder``/``expires_at``/``token``), renews the lease while it
works, and marks the job done at the end. A job whose lease expired (its worker died) is claimed again
by any worker. On SQLite (WAL) several processes can share the queue: a claim
is one ``BEGIN IMMEDIATE`` transaction. TinyDB is safe within one process only.
"""

import asyncio
import logging
import os
import socket
import threading
import uuid
from contextvars import Context
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from typing import Any, Awaitable, Callable, Collection, Dict, List, Optional, Tuple

from ..core.nosql_engine import NoSQLEngine
from .leases import EXPIRES_AT, HOLDER, TOKEN, Lease, expired

#: Where jobs live, in the store runs write to
JOBS_COLLECTION = "jobs"
#: Job statuses: waiting for a worker, claimed by one, finished
QUEUED, CLAIMED, DONE = "queued", "claimed", "done"
#: Defaults: how long a claim lasts unless renewed, how often idle workers look
LEASE_SECONDS = 30.0
POLL_SECONDS = 1.0
#: Default: how often a worker calls its ``maintenance``
MAINTENANCE_SECONDS = 600.0
#: How long a worker that gives its jobs back waits for their tasks to end
CANCEL_SECONDS = 3.0
#: Set in a job whose task is cancelled because another worker goes on with it
HANDED_OVER = "handed_over"

logger = logging.getLogger(__name__)

Job = Dict[str, Any]


def _now(offset: float = 0.0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=offset)).isoformat(timespec="microseconds")


class JobQueue:
    """The jobs in ``store``: enqueue, claim with a lease, renew, finish, release."""

    def __init__(self, store: NoSQLEngine, collection: str = JOBS_COLLECTION):
        self.store, self.collection = store, collection

    def _lease(self, job_id: str, worker: str, lease_seconds: float = LEASE_SECONDS) -> Lease:
        """``worker``'s lease on a job: the job document's lease fields."""
        return Lease(self.store, job_id, worker, lease_seconds, self.collection, key="job_id")

    def enqueue(self, run_id: str, kind: str, spec: Dict[str, Any]) -> str:
        """Add a job for ``run_id``; its id. Call it in the run's transaction."""
        job_id = uuid.uuid4().hex
        self.store.insert(
            self.collection,
            {
                "job_id": job_id,
                "run_id": run_id,
                "kind": kind,
                "spec": spec,
                "status": QUEUED,
                "attempts": 0,
                HOLDER: None,
                EXPIRES_AT: None,
                TOKEN: 0,
                "created_at": _now(),
            },
        )
        return job_id

    def claim(
        self,
        worker: str,
        lease_seconds: float = LEASE_SECONDS,
        run_ids: Optional[Collection[str]] = None,
    ) -> Optional[Job]:
        """The oldest queued job, or one whose lease expired, now claimed by ``worker``
        (its ``holder``); with ``run_ids``, only one of these runs."""
        runs = {} if run_ids is None else {"run_id": {"$in": list(run_ids)}}
        with self.store.transaction():
            self.store.refresh()  # see what other processes wrote
            job = self.store.find_one(
                self.collection, {"status": QUEUED, **runs}
            ) or self.store.find_one(self.collection, {"status": CLAIMED, **expired(), **runs})
            if job is None or not self._lease(job["job_id"], worker, lease_seconds).acquire():
                return None
            claim = {
                "status": CLAIMED,
                "attempts": int(job.get("attempts") or 0) + 1,
                "claimed_at": _now(),
            }
            self.store.update(self.collection, {"job_id": job["job_id"]}, claim)
            return self.store.find_one(self.collection, {"job_id": job["job_id"]})

    def renew(self, job_id: str, worker: str, lease_seconds: float = LEASE_SECONDS) -> bool:
        """Extend ``worker``'s lease; False if it lost the job (expired and claimed again)."""
        return self._lease(job_id, worker, lease_seconds).renew()

    def finish(self, job_id: str, worker: str, error: Optional[str] = None) -> None:
        """Mark ``worker``'s job done (``error``: it raised)."""
        with self.store.transaction():
            self.store.update(
                self.collection,
                {"job_id": job_id, HOLDER: worker},
                {"status": DONE, "finished_at": _now(), "error": error},
            )

    def release(self, job_id: str, worker: str) -> None:
        """Give ``worker``'s job back to the queue (the worker stops)."""
        with self.store.transaction():
            self.store.update(
                self.collection,
                {"job_id": job_id, HOLDER: worker, "status": CLAIMED},
                {"status": QUEUED},
            )
            self._lease(job_id, worker).release()

    def pending(self, run_id: str) -> bool:
        """Whether the run has a job not done yet (a worker will run or resume it)."""
        query = {"run_id": run_id, "status": {"$in": [QUEUED, CLAIMED]}}
        return self.store.find_one(self.collection, query) is not None

    def get(self, job_id: str) -> Optional[Job]:
        """A job by its id."""
        self.store.refresh()
        return self.store.find_one(self.collection, {"job_id": job_id})


class Worker:
    """Claims jobs from a :class:`JobQueue` and awaits ``execute(job)`` for each.

    Jobs run as ``asyncio`` tasks on the worker's event loop, any number at a
    time (``max_jobs``: at most that many). While a job runs its lease is
    renewed every third of ``lease_seconds``; if the worker loses the job,
    the task is cancelled. :meth:`start` runs the loop in a daemon thread (the
    in-process worker of the Studio and the CLI), :meth:`run` in the caller's
    thread (``tyrocraft worker``).

    Args:
        store: The store with the jobs (and the runs)
        execute: Executes a job; its exceptions are logged and end the job
        name: Identifies the worker in the jobs it claims (default: host, pid, random)
        lease_seconds: How long a claim lasts without renewal
        poll_seconds: How often an idle worker looks for jobs (:meth:`wake`: at once)
        max_jobs: Most jobs at a time (None: no limit); may be changed while it runs
        waiting: Called (in a thread) with the run IDs of the jobs once they reach
            ``max_jobs``: how many of them don't count, as they wait for a person. A run
            goes on as soon as it is answered, so more may be active for a while
        run_ids: The runs whose jobs it claims, may grow while it runs; None: any
        maintenance: Called (in a thread, between claims) every ``maintenance_seconds``,
            the first time one interval after the start (e.g. event log retention,
            which decides itself whether it is due); errors are logged
        full_elsewhere: Called (in a thread) before each claim: whether other workers of the
            process leave no room, as they share a limit. They may exceed it for a moment
        context: The context variables of its thread (default: none)
    """

    def __init__(
        self,
        store: NoSQLEngine,
        execute: Callable[[Job], Awaitable[None]],
        name: Optional[str] = None,
        lease_seconds: float = LEASE_SECONDS,
        poll_seconds: float = POLL_SECONDS,
        max_jobs: Optional[int] = None,
        waiting: Optional[Callable[[List[str]], int]] = None,
        run_ids: Optional[Collection[str]] = None,
        maintenance: Optional[Callable[[], Any]] = None,
        maintenance_seconds: float = MAINTENANCE_SECONDS,
        full_elsewhere: Optional[Callable[[], bool]] = None,
        context: Optional[Context] = None,
    ):
        self.queue = JobQueue(store)
        self.execute = execute
        self.name = name or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.lease_seconds, self.poll_seconds, self.max_jobs = lease_seconds, poll_seconds, max_jobs
        self.waiting, self.run_ids = waiting, run_ids
        self.full_elsewhere, self.context = full_elsewhere, context or Context()
        self.full = False  # whether max_jobs kept it from claiming when it last looked
        self.maintenance, self.maintenance_seconds = maintenance, maintenance_seconds
        self.jobs: Dict[str, Tuple[Job, asyncio.Task[None]]] = {}  # by job id, while they run
        self._stopping = False
        self._releasing = False  # whether stop(release=True) gives the jobs back
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wakeup: Optional[asyncio.Event] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Run the worker in a daemon thread."""
        self._thread = threading.Thread(
            target=self.context.run, args=(self.run,), name=f"worker-{self.name}", daemon=True
        )
        self._thread.start()

    def run(self) -> None:
        """Run the worker in this thread until :meth:`stop`."""
        asyncio.run(self._main())

    def wake(self) -> None:
        """Look for jobs now (a job was just queued)."""
        loop, wakeup = self._loop, self._wakeup
        if loop is not None and wakeup is not None:
            try:
                loop.call_soon_threadsafe(wakeup.set)
            except RuntimeError:  # the loop has closed
                pass

    def stop(self, release: bool = False) -> None:
        """Stop claiming jobs; the worker ends once its jobs are done.

        ``release``: cancel the running jobs and give them back to the queue, for
        another worker (the process is about to exit). Returns once they are back;
        what a job does in a thread can't be cancelled and may still finish.
        """
        self._releasing = self._releasing or release
        self._stopping = True
        self.wake()
        if not release or self._loop is None:
            return
        running = dict(self.jobs)
        for job, execution in running.values():
            if job.get(HANDED_OVER):
                continue  # cancelled already: a second time would disturb how it ends
            job[HANDED_OVER] = True
            try:
                self._loop.call_soon_threadsafe(execution.cancel)
            except RuntimeError:  # the loop has closed
                pass
        deadline = monotonic() + CANCEL_SECONDS
        while monotonic() < deadline and any(job_id in self.jobs for job_id in running):
            sleep(0.01)
        for job_id in running:
            self.queue.release(job_id, self.name)

    def is_alive(self) -> bool:
        """Whether the thread :meth:`start` started is running."""
        return self._thread is not None and self._thread.is_alive()

    def join(self, timeout: Optional[float] = None) -> None:
        """Wait for the thread :meth:`start` started."""
        if self._thread is not None:
            self._thread.join(timeout)

    async def _main(self) -> None:
        self._loop, self._wakeup = asyncio.get_running_loop(), asyncio.Event()
        tasks: Dict[asyncio.Task[None], str] = {}  # with the run ID of each
        maintained = monotonic()
        while not self._stopping:
            self._wakeup.clear()
            try:
                while not self._stopping:
                    self.full = await self._is_full(list(tasks.values()))
                    if self.full:
                        break
                    job = await asyncio.to_thread(
                        self.queue.claim, self.name, self.lease_seconds, self.run_ids
                    )
                    if job is None:
                        break
                    if self._releasing:  # stopped while it claimed
                        await asyncio.to_thread(self.queue.release, job["job_id"], self.name)
                        break
                    task = asyncio.create_task(self._work(job), name=f"job-{job['job_id']}")
                    tasks[task] = job["run_id"]
                    task.add_done_callback(tasks.pop)
                    task.add_done_callback(self._job_done)
            except Exception:  # e.g. the store is unavailable for a moment
                logger.exception("Worker %s could not claim a job", self.name)
            if (
                self.maintenance is not None
                and monotonic() - maintained >= self.maintenance_seconds
            ):
                maintained = monotonic()
                try:
                    await asyncio.to_thread(self.maintenance)
                except Exception:  # retried after maintenance_seconds
                    logger.exception("Worker %s maintenance failed", self.name)
            try:
                async with asyncio.timeout(self.poll_seconds):
                    await self._wakeup.wait()
            except TimeoutError:
                pass
        if tasks:
            await asyncio.wait(tasks)

    async def _is_full(self, run_ids: List[str]) -> bool:
        """Whether the jobs of ``run_ids``, those running, leave no room for another."""
        if self.full_elsewhere is not None and await asyncio.to_thread(self.full_elsewhere):
            return True
        limit = self.max_jobs
        if limit is None or len(run_ids) < limit:
            return False
        if self.waiting is None:
            return True
        return len(run_ids) - await asyncio.to_thread(self.waiting, run_ids) >= limit

    def _job_done(self, task: "asyncio.Task[None]") -> None:
        if self._wakeup is not None:  # room for another job
            self._wakeup.set()

    async def _work(self, job: Job) -> None:
        """Execute ``job`` and renew its lease. When it is given up, to another worker, its
        ``handed_over`` is set, so that nothing records the cancelled task as the run's end."""
        job_id = job["job_id"]
        execution = asyncio.create_task(self._execute(job))
        self.jobs[job_id] = (job, execution)
        lost = False
        try:
            while not execution.done():
                await asyncio.wait({execution}, timeout=self.lease_seconds / 3)
                if execution.done() or self._releasing:
                    continue
                if not await asyncio.to_thread(
                    self.queue.renew, job_id, self.name, self.lease_seconds
                ):
                    lost = True
                    job[HANDED_OVER] = True
                    logger.warning("Worker %s lost job %s: cancelling it", self.name, job_id)
                    execution.cancel()
                    await asyncio.wait({execution})
            error = None if execution.cancelled() else execution.exception()
            if not lost and not (self._releasing and execution.cancelled()):
                await asyncio.to_thread(
                    self.queue.finish, job_id, self.name, None if error is None else str(error)
                )
        finally:
            self.jobs.pop(job_id, None)

    async def _execute(self, job: Job) -> None:
        try:
            await self.execute(job)
        except Exception:
            logger.exception("Job %s (run %s) failed", job["job_id"], job.get("run_id"))
            raise
