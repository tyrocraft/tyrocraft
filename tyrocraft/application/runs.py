"""Run and build use cases: list, read, start and cancel workflow runs.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~tyrocraft.application.context.AppContext` first and returns
a model of :mod:`.models` (``start_run``/``start_build``: the run ID); failures raise :mod:`~tyrocraft.application.errors`.

Starting a run or build records it as ``queued`` with a durable job
(:func:`launch`, the one place that starts execution); a worker
(:mod:`tyrocraft.runtime.worker`) executes the job (:func:`execute_job`).
"""

import asyncio
import hashlib
import json
import logging
import math
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from jsonschema import Draft7Validator
from pydantic import BaseModel

from ..core import get_workflow_builder_definition
from ..core.agent_memory import NodeMemory
from ..core.builder_workflows import MAX_BUILDER_WORKFLOWS
from ..core.checkpoints import CheckpointStore
from ..core.escalations import EscalationStore
from ..core.events import CLAIM, SCHEDULE, STARTED_WITH, record_event, starter_of
from ..core.log_handler import log_records
from ..core.mcp_tools import TOOL_DENIED
from ..core.model_discovery import client_endpoint
from ..core.nodes.base import NodeExecutionResult
from ..core.nosql_engine import NoSQLEngine
from ..core.records import WORKER_STOPPED
from ..core.resume import Plan
from ..core.schema_loader import SchemaLoader
from ..core.schema_resolver import SchemaResolver
from ..core.status_logger import (
    ABANDONED,
    CANCELLED,
    FAILED,
    QUEUED,
    RUNNING,
    SUCCEEDED,
    SUSPENDED,
    WAITING,
    WorkflowStatusLogger,
)
from ..core.workflow_engine import WorkflowEngine
from ..core.workflow_exceptions import WorkflowCancelledError, WorkflowError, root_cause
from ..dry_run import DryRunClient
from ..runtime.leases import HOLDER, TOKEN, expired
from ..runtime.worker import CLAIMED, DONE, HANDED_OVER, JOBS_COLLECTION, JobQueue
from ..visualization import input_rejected, node_status
from . import analytics as analytics_uc
from . import evaluations, run_tokens
from .access import claims_by_default
from .errors import ApplicationError, Conflict, Invalid, NotFound, Unavailable
from .logs import current_project
from .models import (
    LastDay,
    Lessons,
    ListedRun,
    NodeRun,
    Payload,
    ResumePlan,
    ResumeRequest,
    Run,
    RunAccepted,
    RunCancelled,
    RunCounts,
    RunList,
    RunRecord,
    RunResumed,
    RunsOverview,
    RunSummary,
    StartBuildRequest,
    StartRunRequest,
    ToolCall,
    dump,
)
from .roles import caller, signed
from .visibility import check_may_act, for_caller, may_act
from .workflows import by_id_and_version, diagram, graph

if TYPE_CHECKING:
    from .context import AppContext

#: Longest wait for this process's worker to start a queued run (then it stays queued)
RUN_START_TIMEOUT_SECONDS = 30
#: The status logger's node executions (a lost worker's are closed)
NODES_COLLECTION = "workflow_node_runs"
#: The prebuilt workflow builder's workflow ID: a run of it, or a run whose workflow
#: node runs it (e.g. ``prebuilt:clarify_and_build.json``), builds a workflow
BUILDER_WORKFLOW_ID = "workflow_builder"

logger = logging.getLogger(__name__)

#: Every status a run can have
RUN_STATUSES = (QUEUED, RUNNING, SUSPENDED, SUCCEEDED, FAILED, CANCELLED, ABANDONED)

#: The tag of runs whose task nodes answered with placeholders
DRY_RUN_TAG = "dry-run"

Record = Dict[str, Any]


def presentations(definition: Record) -> Dict[str, str]:
    """How the run page asks at each human node (``human_config.presentation``)."""
    nodes = definition.get("nodes")
    return {
        node["node_id"]: node["human_config"].get("presentation", "form")
        for node in (nodes if isinstance(nodes, list) else [])
        if isinstance(node, dict) and isinstance(node.get("human_config"), dict)
    }


class RunLogger(WorkflowStatusLogger):
    """Records a run, with payloads, and reports its run ID once recorded. When the ``job``
    that executes it is handed over to another worker, neither the run nor its open nodes
    have ended: that its task was cancelled isn't recorded as their end."""

    def __init__(
        self,
        store: NoSQLEngine,
        on_start: Optional[Callable[[str], None]] = None,
        job: Optional[Record] = None,
    ):
        super().__init__(store=store, capture_payloads=True)
        self.job = job or {}
        self.on_start: Callable[[str], None] = on_start or (lambda run_id: None)

    def workflow_started(
        self,
        run_id: str,
        workflow_definition: Record,
        parent: Optional[Tuple[str, str]] = None,
        resumed_from: Optional[str] = None,
    ) -> None:
        try:
            super().workflow_started(run_id, workflow_definition, parent, resumed_from)
        finally:
            if parent is None:  # a workflow node's child run is not the run started
                self.on_start(run_id)

    def workflow_finished(self, *args: Any, **kwargs: Any) -> None:
        if not (kwargs.get("cancelled") and self.job.get(HANDED_OVER)):
            super().workflow_finished(*args, **kwargs)

    def node_finished(
        self,
        node_run_id: str,
        result: Optional[NodeExecutionResult] = None,
        error: Optional[BaseException] = None,
        only_if_open: bool = False,
    ) -> None:
        if error is not None:
            cause: Optional[str] = type(root_cause(error)).__name__
        else:
            cause = str((result.metadata or {}).get("error_cause")) if result else None
        cancelled = cause in (asyncio.CancelledError.__name__, WorkflowCancelledError.__name__)
        if not (cancelled and self.job.get(HANDED_OVER)):
            super().node_finished(node_run_id, result, error, only_if_open)


def _now() -> str:
    return datetime.now(UTC).isoformat()


#: Whether the run being started claims its requests for its starter (:func:`claiming`)
_claims: ContextVar[bool] = ContextVar("claims", default=False)


@contextmanager
def claiming(ctx: "AppContext", asked: Optional[bool]) -> Iterator[None]:
    """A block in which a request starts a run: whether its requests are claimed for whoever
    asks (None: their preference).

    Raises:
        Invalid: They should be, but nobody is logged in
    """
    if asked and caller().user_id is None:
        raise Invalid("claim: only for somebody who is logged in")
    token = _claims.set(claims_by_default(ctx) if asked is None else asked)
    try:
        yield
    finally:
        _claims.reset(token)


def _may_claim(ctx: "AppContext", starter: Record) -> Optional[str]:
    """The name of a run's starter if they can answer its requests now, else None."""
    try:
        person = ctx.access.person(starter["user_id"], starter["only_group"], starter["max_role"])
        person.check("act_on_escalation", ctx.group)
    except ApplicationError:
        return None
    return person.name


def _starter(
    store: NoSQLEngine, started_by: Optional[Record], definition: Record, resumed: Optional[str]
) -> Optional[Tuple[str, Optional[str]]]:
    """Whose run it is (the ID that :mod:`.visibility` goes by), and the name of who starts it. A
    run that somebody else resumes stays whose it was: they want to see how it goes on."""
    name = started_by["name"] if started_by else None
    if resumed is not None and (whose := starter_of(store, resumed)) is not None:
        return whose, name
    if started_by is not None:
        return started_by["user_id"], name
    return (SCHEDULE, None) if SCHEDULED_TAG in definition.get("tags", []) else None


def launch(
    ctx: "AppContext",
    run_id: str,
    kind: str,
    spec: Record,
    definition: Record,
    resumes: Optional[Tuple[str, Plan]] = None,
) -> None:
    """Queue a run: its record (``queued``) and its job, in one transaction (the one
    place that starts execution); with ``resumes``, also its copy of the
    checkpoints of the run it resumes, by the plan. Who starts it, is the caller
    (:func:`~.roles.caller`), never what a request says.

    A worker executes the job (:func:`execute_job`); the context's own worker is
    started and woken unless ``ctx.run_worker`` is off.

    Raises:
        Unauthorized, Forbidden, NotFound: The login of who starts it ended while the run was
            prepared, or they may not start runs any more
    """
    _check_starter(ctx)
    store = ctx.run_store()
    with store.transaction():
        if store.find_one(JOBS_COLLECTION, {"run_id": run_id}) is not None:
            return  # started at the same time with the same key (once())
        started_by = run_tokens.starter(caller())
        WorkflowStatusLogger(store=store).workflow_queued(
            run_id,
            definition,
            resumes[0] if resumes else None,
            _starter(store, started_by, definition, resumes[0] if resumes else None),
            started_by if _claims.get() else None,
            started_by["token_id"] if started_by else None,
        )
        if resumes is not None:
            resumed_from, plan = resumes
            CheckpointStore(store).resume(
                resumed_from, run_id, plan.docs, plan.fresh, plan.repeated[resumed_from]
            )
        JobQueue(store).enqueue(run_id, kind, {**spec, "starter": started_by})
    try:
        # Once more, now that others see the run: whoever ends the login either finds the run
        # (access.revoke_token) or ended it before this
        _check_starter(ctx)
    except Exception:  # also if it can't be looked up now
        _cancel(ctx, run_id, caller().name)
        raise
    _work_on(ctx, run_id)


def _check_starter(ctx: "AppContext") -> None:
    """Raise unless the caller of a request still may start runs."""
    if (again := caller().again) is not None:
        again().check("start_run", ctx.group)


def _work_on(ctx: "AppContext", run_id: str) -> None:
    """Have this process's worker, if it runs one, look for the run's job now."""
    if ctx.own_runs is not None:
        ctx.own_runs.add(run_id)
    if ctx.run_worker:
        ctx.worker().wake()


def _wait_until_started(ctx: "AppContext", run_id: str) -> Optional[RunRecord]:
    """With this process's worker, wait until a worker started the run (as starting a
    run did before jobs); the run, or None without a worker, after the timeout or if it
    stays queued because the worker is full (``max_jobs``)."""
    if not ctx.run_worker:
        return None
    worker, status = ctx.worker(), WorkflowStatusLogger(store=ctx.run_store())
    deadline = time.monotonic() + RUN_START_TIMEOUT_SECONDS
    while ctx.run_worker and time.monotonic() < deadline:  # not once the server stops
        run = status.get_run(run_id, include_nodes=False)
        if run is not None and run.status != QUEUED:
            return run
        if worker.full and status.store.find_one(
            JOBS_COLLECTION, {"run_id": run_id, "status": QUEUED}
        ):
            return None
        time.sleep(0.01)
    return None


def _fail_unfinished(store: NoSQLEngine, job: Record, error: str) -> None:
    """Record the run of a job that ended with an error as failed, if nobody did: it never
    started, or the store was gone just then. Else it would be unfinished without a worker."""
    with store.transaction():
        store.refresh()
        claim = store.find_one(JOBS_COLLECTION, {"job_id": job.get("job_id")}) or {}
        if any(claim.get(k) != job.get(k) for k in ("status", HOLDER, TOKEN)):
            return  # the lease was over: another worker goes on with the run
        _record_failed(store, job["run_id"], error)


def _record_failed(store: NoSQLEngine, run_id: str, error: str) -> None:
    """Record a run that no worker executes as failed, and its child runs, if they haven't ended."""
    status = WorkflowStatusLogger(store=store)
    run = status.get_run(run_id, include_nodes=False)
    for child in _unfinished_children(store, run_id):  # also of a run whose own end was stored
        _record_failed(store, child.run_id, error)
    if run is None or run.status not in (QUEUED, RUNNING, SUSPENDED):
        return
    if run.status != QUEUED:
        _forget_lost_attempt(store, run_id)
        EscalationStore(store).drop_resumable(run_id)
    status.workflow_finished(run_id, False, error=error)


def _unfinished_children(store: NoSQLEngine, run_id: str) -> List[RunSummary]:
    """The runs that the run's workflow nodes run and that haven't ended."""
    children = WorkflowStatusLogger(store=store).child_runs(run_id)
    return [child for child in children if child.status in (QUEUED, RUNNING, SUSPENDED)]


def _forget_lost_attempt(store: NoSQLEngine, run_id: str) -> None:
    """Close the node records a lost worker left open; the run resumes from its
    checkpoints (those nodes restart). Their escalations are kept for the
    restarted nodes (``EscalationStore.keep_for_resume``), the run's other
    active ones cancelled. The same goes for its child runs, which go on with it."""
    for child in _unfinished_children(store, run_id):
        _forget_lost_attempt(store, child.run_id)
    with store.transaction():
        left_open = store.find(
            NODES_COLLECTION, {"run_id": run_id, "status": {"$in": [RUNNING, WAITING]}}
        )
        EscalationStore(store).keep_for_resume(
            run_id, [node["node_run_id"] for node in left_open], "worker"
        )
        for node in left_open:
            store.update(
                NODES_COLLECTION,
                {"node_run_id": node["node_run_id"]},
                {
                    "status": FAILED,
                    "error": "The worker running the run stopped",
                    "error_cause": WORKER_STOPPED,
                    "finished_at": _now(),
                },
            )
            record_event(
                store,
                "node",
                run_id,
                FAILED,
                node_run_id=node["node_run_id"],
                node_id=node.get("node_id"),
            )


def _record_cancelled(store: NoSQLEngine, run_id: str, by: str) -> None:
    """Record a run that no worker executes as cancelled, and its child runs."""
    for child in _unfinished_children(store, run_id):
        EscalationStore(store).cancel_run(child.run_id, by)
        _record_cancelled(store, child.run_id, by)
    _forget_lost_attempt(store, run_id)
    EscalationStore(store).drop_resumable(run_id)
    WorkflowStatusLogger(store=store).workflow_finished(
        run_id, False, error=f"Cancelled by {by}", cancelled=True
    )


def count_waiting(store: NoSQLEngine, run_ids: List[str]) -> int:
    """How many of the runs wait for a person (are suspended)."""
    runs = WorkflowStatusLogger(store=store).runs_collection
    return store.count(runs, {"run_id": {"$in": run_ids}, "status": SUSPENDED})


async def execute_job(ctx: "AppContext", job: Record) -> None:
    """Execute a job :func:`launch` queued (the worker's ``execute``).

    A run already finished is left alone; one cancelled while queued is
    recorded as cancelled. A job claimed again after its worker stopped resumes
    its run under the same run ID: nodes that had finished are restored from
    their checkpoints, nodes that were running restart (a suspended human node
    on its existing escalation, an answer given meanwhile included).
    """
    project = current_project.set(ctx)  # the run's log records are this project's
    try:
        if job.get("kind") == evaluations.JOB_KIND:
            return await evaluations.execute_evaluation(ctx, job)
        await _execute_job(ctx, job)
    except Exception as e:  # e.g. no model any more
        await asyncio.to_thread(_fail_unfinished, ctx.run_store(), job, str(e))
        raise
    finally:
        current_project.reset(project)


async def _execute_job(ctx: "AppContext", job: Record) -> None:
    run_id, spec = job["run_id"], job["spec"]
    store = ctx.run_store()
    await asyncio.to_thread(ctx.refresh_settings)
    run = await asyncio.to_thread(
        WorkflowStatusLogger(store=store).get_run, run_id, include_nodes=False
    )
    if run is None or run.status not in (QUEUED, RUNNING, SUSPENDED):
        return
    cancelled_by = await asyncio.to_thread(EscalationStore(store).cancel_requested, run_id)
    if cancelled_by is not None:
        await asyncio.to_thread(_record_cancelled, store, run_id, cancelled_by)
        return
    if run.status != QUEUED:
        await asyncio.to_thread(_forget_lost_attempt, store, run_id)
    token = await asyncio.to_thread(run_tokens.issue, ctx, run_id, spec.get("starter"))
    try:
        run_logger = RunLogger(store, job=job)
        run_engine = engine(ctx, bool(spec.get("dry_run")), run_logger, token)
        await asyncio.to_thread(check_model, run_engine, spec["definition"])
        await _execute_run(run_engine, run_logger, job, spec["definition"], spec["workflow_input"])
    finally:
        try:
            run_tokens.revoke(ctx, token)  # not in a thread: that would be cancelled with the job
        except Exception as e:  # the token is of no use either way: the run has ended
            logger.warning("The token of run %s wasn't deleted: %s", run_id, e)


async def _execute_run(
    engine: WorkflowEngine,
    run_logger: "RunLogger",
    job: Record,
    definition: Record,
    workflow_input: Any,
) -> None:
    """Run a workflow; the engine records the outcome."""
    try:
        await engine.execute_async(definition, workflow_input, run_id=job["run_id"])
    except Exception as e:  # recorded as a failed run by the engine's status logger
        logger.exception("Studio run of workflow %s failed", definition.get("workflow_id"))
        await asyncio.to_thread(_fail_unfinished, run_logger.store, job, str(e))
    else:
        lost = "The end of the run couldn't be recorded: the store was unavailable"
        await asyncio.to_thread(_fail_unfinished, run_logger.store, job, lost)


def list_runs(
    ctx: "AppContext",
    workflow_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[int] = None,
    route: bool = False,
    finished_after: Optional[str] = None,
    overview: bool = False,
    search: Optional[str] = None,
    since: Optional[str] = None,
    dry_runs: bool = True,
) -> RunList:
    """Runs, most recent first (``runs``), and every workflow ID with runs (``workflow_ids``);
    ``route``: each with the nodes it ran, as its graph shows them; ``finished_after``: only
    those that ended after this time (UTC, ISO 8601); ``overview``: figures over all runs of
    the workflow or of all workflows, whatever is listed.

    ``status``: one or several with commas; ``rejected`` are the failed runs that a person
    rejected, and ``failed`` then the others. ``search``: words that all occur in the run's ID,
    workflow or error; ``since``: only runs started after this time; ``dry_runs`` False: only
    real ones. With ``limit``, ``total`` says how many match."""
    with ctx.status() as status_logger:
        several = "," in (status or "") or status in (FAILED, "rejected")
        if search or since or not dry_runs or several:
            matching = _matching(
                status_logger, workflow_id, status, finished_after, since, dry_runs
            )
            words = (search or "").lower().split()
            matching = [run for run in matching if all(w in _searched(run) for w in words)]
            runs, total = matching[:limit], len(matching)
        else:
            runs = status_logger.query(
                workflow_id=workflow_id, status=status, limit=limit, finished_after=finished_after
            )
            of = {"workflow_id": workflow_id, "status": status}
            query: Record = {key: value for key, value in of.items() if value is not None}
            if finished_after is not None:
                query["finished_at"] = {"$gt": finished_after}
            total = status_logger.store.count(status_logger.runs_collection, query) if limit else 0
        store = status_logger.store
        workflow_ids = store.distinct(status_logger.runs_collection, "workflow_id")
        routes = _routes(status_logger, [run.run_id for run in runs]) if route else {}
        figures = _overview(status_logger, workflow_id) if overview else None
    listed = [
        ListedRun.model_validate(
            {**dump(run), **({"route": routes.get(run.run_id, [])} if route else {})}
        )
        for run in runs
    ]
    more: Record = {"overview": figures} if figures else {}
    if limit:
        more["total"] = total
    return RunList(runs=listed, workflow_ids=workflow_ids, **more)


def _matching(
    status: WorkflowStatusLogger,
    workflow_id: Optional[str],
    wanted: Optional[str],
    finished_after: Optional[str],
    since: Optional[str],
    dry_runs: bool,
) -> List[RunSummary]:
    statuses = [s for s in (wanted or "").split(",") if s]
    stored = {FAILED if s == "rejected" else s for s in statuses}
    runs = status.query(
        workflow_id=workflow_id,
        status=next(iter(stored)) if len(stored) == 1 else None,
        since=since,
        finished_after=finished_after,
    )
    return [
        run
        for run in runs
        if (not statuses or ("rejected" if run.rejected else run.status) in statuses)
        and (dry_runs or not run.dry_run)
    ]


def _searched(run: RunSummary) -> str:
    found = (run.run_id, run.workflow_id, run.workflow_name, run.error)
    return " ".join(str(text) for text in found if text).lower()


def _overview(status: WorkflowStatusLogger, workflow_id: Optional[str]) -> RunsOverview:
    """The figures above the run list, counted in the store."""
    store, collection = status.store, status.runs_collection
    of: Record = {} if workflow_id is None else {"workflow_id": workflow_id}
    real: Record = {**of, "dry_run": {"$exists": False}}

    def counts(query: Record) -> RunCounts:
        number = {s: store.count(collection, {**query, "status": s}) for s in RUN_STATUSES}
        rejected = store.count(collection, {**query, "status": FAILED, "rejected": True})
        # Recorded before a run said so itself
        older = store.find(collection, {**query, "status": FAILED, "rejected": {"$exists": False}})
        rejected += sum(bool(run["rejected"]) for run in status.with_rejections(older))
        number[FAILED] -= rejected
        return RunCounts(all=sum(number.values()) + rejected, rejected=rejected, **number)

    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    recent = status.with_rejections(store.find(collection, {**real, "started_at": {"$gte": since}}))
    rejected = sum(bool(run.get("rejected")) for run in recent)
    ended = [run for run in recent if run.get("status") in (SUCCEEDED, FAILED)]
    durations = sorted(run["duration_ms"] for run in ended if run.get("duration_ms") is not None)
    return RunsOverview(
        counts=counts(of),
        real_counts=counts(real),
        last_day=LastDay(
            runs=len(recent),
            succeeded=sum(run["status"] == SUCCEEDED for run in ended),
            failed=sum(run["status"] == FAILED for run in ended) - rejected,
            rejected=rejected,
            p95_ms=durations[math.ceil(0.95 * len(durations)) - 1] if durations else None,
        ),
    )


def _routes(status_logger: WorkflowStatusLogger, run_ids: List[str]) -> Dict[str, List[Record]]:
    """By run: its nodes in the order they first ran, each once, with the status its graph shows."""
    executions = status_logger.store.find(
        status_logger.nodes_collection, {"run_id": {"$in": run_ids}}
    )
    by_run: Dict[str, List[Record]] = {}
    for node in sorted(executions, key=lambda n: n.get("started_at") or ""):
        by_run.setdefault(node["run_id"], []).append(node)
    routes: Dict[str, List[Record]] = {}
    for run_id, nodes in by_run.items():
        types = {node["node_id"]: node.get("node_type", "task") for node in nodes}
        statuses = node_status(nodes)
        routes[run_id] = [
            {"node_id": node_id, "node_type": kind, "status": statuses[node_id]}
            for node_id, kind in types.items()
            if node_id in statuses
        ]
    return routes


def get_run(ctx: "AppContext", run_id: str) -> Run:
    """One run with its nodes, tool calls, logs, payloads, escalations, build, analytics
    and workflow diagram.

    Raises:
        NotFound: No such run
    """
    ctx.flush_logs()
    with ctx.status() as status_logger:
        record = status_logger.get_run(run_id)
        if record is None:
            raise NotFound(f"No run '{run_id}'")
        tool_calls = status_logger.get_tool_calls(run_id)
        logs = log_records(status_logger.store, run_id)
        # The run's own payloads; a node's come with its node execution (kind and size only)
        payloads = status_logger.get_payloads(run_id, own=True)
        sizes = status_logger.get_payload_sizes(run_id)
        nodes = [
            node.model_copy(
                update={
                    "payloads": [
                        Payload(kind=p.kind, size_bytes=p.size_bytes, truncated=p.truncated)
                        for p in sizes
                        if p.node_run_id == node.node_run_id
                    ]
                }
            )
            for node in record.nodes
        ]
        # The run's questions, then those its child runs (and theirs) wait for
        children, descendants = (
            status_logger.child_runs(run_id),
            _descendants(status_logger, run_id),
        )
        escalation_store = EscalationStore(status_logger.store)
        escalations = escalation_store.query(run_id=run_id) + [
            e for child in descendants for e in escalation_store.query(run_id=child.run_id)
        ]
        # What a resumed run restored: the answers and finished nodes of the runs it resumes
        # (not of those that run again, as its workflow changed)
        checkpoints = CheckpointStore(status_logger.store)
        restored: List[Any] = []
        earlier_family: List[RunSummary] = []
        again: Set[str] = set()
        resumer = record.run_id
        for run in _resumed_runs(status_logger, record):
            again |= set((checkpoints.resumes(resumer) or {}).get("repeated") or [])
            resumer = run.run_id
            family = [run] + [
                r
                for child in status_logger.child_runs(run.run_id)
                if child.parent_node_id not in again
                for r in [child, *_descendants(status_logger, child.run_id)]
            ]
            earlier_family += family
            escalations += [
                e
                for each in family
                for e in escalation_store.query(run_id=each.run_id)
                if e.resolution is not None and not (each is run and e.node_id in again)
            ]
            done = {n.node_id for n in nodes} | again
            restored += [n for n in run.nodes if n.status == SUCCEEDED and n.node_id not in done]
        start = (
            _checkpointed_start(status_logger.store, run_id)
            if _not_resumable(record) is None
            else None
        )
        warnings = []
        if start is not None:
            resumption = engine(ctx, True).resumption(checkpoints, status_logger)
            plan = resumption.plan(run_id, start["definition"])
            warnings = _resume_warnings(ctx, status_logger, record, plan)
        build = _build(status_logger, record, descendants)
        stored = status_logger.store.find_one(status_logger.runs_collection, {"run_id": run_id})
    with ctx.status(everything=True) as totals:
        analytics = analytics_uc.kpis(ctx, totals, record.workflow_id, run_id)
    definitions = by_id_and_version(ctx.workflow_files())
    entry = definitions.get((record.workflow_id, str(record.version)))
    statuses, rejected = node_status([*nodes, *restored]), input_rejected(nodes)
    # How each question is asked: at a human node of the run's workflow or a child run's
    asks = {
        run.run_id: presentations(found["definition"])
        for run in [record, *descendants, *earlier_family]
        if (found := definitions.get((run.workflow_id, str(run.version))))
    }
    if build is not None and build.get("workflow_definition"):
        build["graph"] = graph(build["workflow_definition"])
    return Run.model_validate(
        {
            **dump(record),
            "nodes": nodes,
            "tool_calls": tool_calls,
            "logs": logs,
            "payloads": payloads,
            "escalations": [
                e.model_copy(
                    update={"presentation": asks.get(e.run_id, {}).get(e.node_id or "", "form")}
                )
                for e in escalations
            ],
            "children": children,
            "resumable": start is not None,
            "resume_warnings": warnings,
            "build": build,
            "analytics": analytics,
            "may_act": may_act(ctx, stored or {}),
            "workflow_file": entry["file"] if entry else None,
            "diagram": diagram(entry["definition"], statuses, rejected) if entry else None,
            "graph": graph(entry["definition"], statuses, rejected) if entry else None,
            **(_payload_schemas(ctx, entry["definition"]) if entry and payloads else {}),
        }
    )


def _payload_schemas(
    ctx: "AppContext", definition: Record, node_id: Optional[str] = None
) -> Dict[str, Any]:
    """The resolved ``input_schema`` and ``output_schema`` of a workflow, or of its task
    node ``node_id``; without those it doesn't have or that can't be resolved."""
    if node_id is None:
        owner = {
            f"{kind}_schema": definition.get(f"workflow_{kind}", {}).get("schema")
            for kind in ("input", "output")
        }
    else:
        node: Record = next((n for n in definition["nodes"] if n.get("node_id") == node_id), {})
        owner = node.get("agent_component") or {}
    resolver = SchemaResolver(ctx.schema_loader(ctx.catalog()))
    schemas = {}
    for key in ("input_schema", "output_schema"):
        if owner.get(key):
            try:
                schemas[key] = resolver.resolve_schema(owner[key], node_id=node_id)
            except Exception as e:  # the page names the fields by their keys, or shows JSON
                logger.debug("No %s to show payloads with: %s", key, e)
    return schemas


def _descendants(status: WorkflowStatusLogger, run_id: str) -> List[RunSummary]:
    """The runs the run's workflow nodes run, and theirs."""
    descendants, pending = [], status.child_runs(run_id)
    while pending:
        descendants.append(child := pending.pop(0))
        pending += status.child_runs(child.run_id)
    return descendants


def _resumed_runs(status: WorkflowStatusLogger, record: RunSummary) -> List[RunRecord]:
    """The run this one resumes, the one that resumed, and so on."""
    runs: List[RunRecord] = []
    while record.resumed_from and (run := status.get_run(record.resumed_from)) is not None:
        runs.append(run)
        record = run
    return runs


def get_node_run(ctx: "AppContext", run_id: str, node_run_id: str) -> NodeRun:
    """One node execution of a run, with its payloads, tool calls and lessons.

    Raises:
        NotFound: No such node execution in the run
    """
    with ctx.status() as status_logger:
        node = status_logger.get_node_run(run_id, node_run_id)
        if node is None:
            raise NotFound(f"No node execution '{node_run_id}' in run '{run_id}'")
        payloads = status_logger.get_payloads(run_id, node_run_id)
        tool_calls = status_logger.get_tool_calls(run_id, node_run_id)
        memory = status_logger.get_node_memory(run_id, node_run_id)
        run = status_logger.get_run(run_id, include_nodes=False) if payloads else None
    entry = (
        by_id_and_version(ctx.workflow_files()).get((run.workflow_id, str(run.version)))
        if run
        else None
    )
    lessons = (
        Lessons(
            used=memory.used,
            learned=memory.learned,
            attempts=memory.attempts,
            group=memory.group,
        )
        if memory
        else None
    )
    return NodeRun.model_validate(
        {
            **dump(node),
            "payloads": payloads,
            "tool_call_records": tool_calls,
            "lessons": lessons,
            **(_payload_schemas(ctx, entry["definition"], node.node_id) if entry else {}),
        }
    )


def engine(
    ctx: "AppContext",
    dry_run: bool,
    run_logger: Optional[RunLogger] = None,
    run_token: Optional[str] = None,
) -> WorkflowEngine:
    """An engine for a run (with ``run_logger``) or for its preflight; without a model
    configured it only runs workflows that need none (:func:`check_model`)."""
    return WorkflowEngine(
        llm_client=DryRunClient() if dry_run else ctx.llm_client,
        default_model="dry-run" if dry_run else ctx.default_model,
        status_logger=run_logger,
        assets=(assets := ctx.catalog()),
        schema_dirs=None if assets else ctx.schema_dirs,
        prompt_dirs=None if assets else ctx.prompt_dirs,
        workflows_dir=None if assets else ctx.workflows_dir,
        escalations=EscalationStore(ctx.run_store(), may_claim=partial(_may_claim, ctx)),
        mcp_servers=ctx.mcp_config(run_token),
        unattended_tools=ctx.settings.unattended_tools,
        builder_workflows=ctx.settings.builder_workflows,
        max_builder_workflows=ctx.settings.max_builder_workflows or MAX_BUILDER_WORKFLOWS,
        model_registry_path=str(ctx.model_registry_path) if ctx.model_registry_path else None,
        # Lessons from real runs only: a dry run's placeholder outputs teach nothing
        memory=None if dry_run or run_logger is None else NodeMemory(store=ctx.run_store()),
        recommendations=ctx.recommendation_options(),
        # A run re-claimed by a worker resumes from its finished nodes
        checkpoints=None if run_logger is None else CheckpointStore(ctx.run_store()),
        **ctx.settings.run_limits(),
    )


def check_model(run_engine: WorkflowEngine, definition: Record) -> None:
    """Refuse a run that needs a model if the engine has none.

    Raises:
        Unavailable: A task node, also of a workflow it runs, has no model to call
    """
    if nodes := run_engine.nodes_without_client(definition):
        more = f" and {len(nodes) - 1} more" if len(nodes) > 1 else ""
        raise Unavailable(
            f"No model configured, but task node '{nodes[0]}'{more} needs one: set the base URL "
            "and model in the settings, start the studio with --base-url (and --model), "
            "or start a dry run"
        )


def checked_workflow(
    ctx: "AppContext", file: str, workflow_input: Record, run_engine: WorkflowEngine
) -> Record:
    """The listed workflow file's entry, if a run of it with this input can start.

    Raises:
        NotFound: The file isn't listed
        Unavailable: It needs a model and the engine has none
        Invalid: It isn't a workflow, or preflight problems (``errors``)
    """
    entry = ctx.workflow_files().get(file)  # only listed files
    if entry is None:
        raise NotFound(f"No workflow file '{file}'")
    if entry["error"] is None:
        check_model(run_engine, entry["definition"])
    errors = (
        [entry["error"]]
        if entry["error"] is not None
        else run_engine.preflight(entry["definition"], workflow_input)
    )
    if errors:
        raise Invalid("The run can't start", errors)
    return entry


def start_run(
    ctx: "AppContext",
    file: str,
    workflow_input: Record,
    dry_run: bool = False,
    tags: Sequence[str] = (),
    *,
    wait: bool = True,
    run_id: Optional[str] = None,
) -> str:
    """Queue a run of a listed workflow file for a worker; its run ID.

    ``wait``: with this process's worker, return once the run started (off for
    the scheduler, which launches inside a store transaction).

    Raises:
        Unavailable: It needs a model and there is none (and not a dry run)
        NotFound: No such workflow file
        Invalid: Preflight problems
    """
    run_engine = engine(ctx, dry_run)
    entry = checked_workflow(ctx, file, workflow_input, run_engine)
    definition = entry["definition"]
    return _queue_run(ctx, definition, workflow_input, dry_run, tags, wait, run_id=run_id)


def start_requested(ctx: "AppContext", asked: StartRunRequest) -> RunAccepted:
    """:func:`start_run` of a listed ``file``, or :func:`start_draft_run`, as the request says;
    :func:`once` with its ``idempotency_key``."""
    tags = [asked.started_by] if asked.started_by else []

    def start(run_id: str) -> RunAccepted:
        if asked.file is not None:
            started = start_run(ctx, asked.file, asked.input, asked.dry_run, tags, run_id=run_id)
        else:
            started = start_draft_run(ctx, asked.definition or {}, asked.input, tags, run_id)
        return RunAccepted(run_id=started)

    with claiming(ctx, asked.claim):
        return once(ctx, asked.idempotency_key, _request("run", asked), start)


def build_requested(ctx: "AppContext", asked: StartBuildRequest) -> RunAccepted:
    """:func:`start_build` as the request says; :func:`once` with its ``idempotency_key``."""
    tags = [asked.started_by] if asked.started_by else []

    def start(run_id: str) -> RunAccepted:
        started = start_build(
            ctx, asked.task, asked.dry_run, None, asked.without_model, tags, run_id
        )
        return RunAccepted(run_id=started)

    request = _request("build", asked)
    # When the task was described isn't what it asks for: the MCP server sets it on every call
    metadata = request["task"].get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("clarification_timestamp", None)
    with claiming(ctx, asked.claim):
        return once(ctx, asked.idempotency_key, request, start)


def resume_requested(ctx: "AppContext", run_id: str, asked: ResumeRequest) -> RunResumed:
    """:func:`resume_run` as the request says; :func:`once` with its ``idempotency_key``."""

    def start(new_run_id: str) -> RunAccepted:
        return resume_run(ctx, run_id, asked.file, asked.from_node, new_run_id, asked.claim)

    request = {"resume": run_id, **_request("resume", asked)}
    with claiming(ctx, asked.claim):
        accepted = once(ctx, asked.idempotency_key, request, start)
    if isinstance(accepted, RunResumed):
        return accepted
    return RunResumed(run_id=accepted.run_id, repeated=True, resumed_from=run_id)


def _request(kind: str, asked: BaseModel) -> Record:
    """What a repeated request has to have in common with the first."""
    request = {"kind": kind, **asked.model_dump(exclude={"idempotency_key"})}
    if request.get("claim") is None:  # keys from before there was the field
        request.pop("claim", None)
    return request


def start_draft_run(
    ctx: "AppContext",
    definition: Record,
    workflow_input: Record,
    tags: Sequence[str] = (),
    run_id: Optional[str] = None,
) -> str:
    """Queue a dry run of an unsaved definition (the Studio's draft); its run ID.

    Tagged ``dry-run`` and ``draft``. Only dry runs: a draft needs no model, and
    a run with one is of a saved workflow.

    Raises:
        Invalid: Preflight problems
    """
    errors = engine(ctx, True).preflight(definition, workflow_input)
    if errors:
        raise Invalid("The run can't start", errors)
    return _queue_run(ctx, definition, workflow_input, True, ["draft", *tags], run_id=run_id)


def start_definition(
    ctx: "AppContext", definition: Record, workflow_input: Record, dry_run: bool = False
) -> str:
    """Queue a run of a definition that isn't one of the project's workflows; its run ID.

    Raises:
        Unavailable: It needs a model and there is none (and not a dry run)
        Invalid: The definition isn't valid, or other preflight problems
    """
    run_engine = engine(ctx, dry_run)
    valid, errors = run_engine.validate(definition)
    if valid:
        check_model(run_engine, definition)
        errors = run_engine.preflight(definition, workflow_input)
    if errors:
        raise Invalid("The run can't start", errors)
    return _queue_run(ctx, definition, workflow_input, dry_run)


def _dry_run_tagged(definition: Record) -> Record:
    """``definition`` with the tag of a dry run."""
    tags = [tag for tag in definition.get("tags", []) if tag != DRY_RUN_TAG]
    return {**definition, "tags": [*tags, DRY_RUN_TAG]}


#: The collection of idempotency keys, each with the run it started
KEYS_COLLECTION = "idempotency_keys"
#: The tag of the runs of schedules
SCHEDULED_TAG = "scheduled"
#: The tag of runs that an MCP client started
MCP_TAG = "mcp"


def once(
    ctx: "AppContext", key: Optional[str], request: Record, start: Callable[[str], RunAccepted]
) -> RunAccepted:
    """What ``start`` returns for a new run ID; with a ``key`` used before, the run it started
    then (``repeated``) instead, so that a caller who got no answer can ask again.

    Raises:
        Conflict: The key was used for another ``request``
    """
    if key is None:
        return start(uuid.uuid4().hex)
    store = ctx.run_store()
    asked = hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()
    if (user_id := caller().user_id) is not None:
        # Nobody learns of others' runs by a key they used. One from before there were users is
        # the same request again
        before = store.find_one(KEYS_COLLECTION, {"key": key, "request": asked})
        whose = starter_of(store, before["run_id"]) if before else user_id
        key = key if whose is None else f"{user_id}:{key}"
    with store.transaction():
        store.refresh()
        known = store.find_one(KEYS_COLLECTION, {"key": key})
        if known is None:
            # The run's ID is fixed before it starts: whatever happens then, one run has it
            record = {"key": key, "request": asked, "run_id": uuid.uuid4().hex}
            store.insert(KEYS_COLLECTION, record)
    if known is not None and known["request"] != asked:
        raise Conflict("This idempotency key was used for another request")
    run_id = (known or record)["run_id"]
    if known is not None and (running := _appears(ctx, key)):
        return RunAccepted(run_id=running, repeated=True)
    try:
        accepted = start(run_id)
    except ApplicationError:  # nothing was started: the corrected request may use the key
        if known is None:  # else it belongs to the request that recorded it
            with store.transaction():
                store.delete(KEYS_COLLECTION, {"key": key})
        raise
    if accepted.run_id != run_id:  # a run that was continued
        with store.transaction():
            store.update(KEYS_COLLECTION, {"key": key}, {"run_id": accepted.run_id})
    return accepted


def _appears(ctx: "AppContext", key: str) -> Optional[str]:
    """The key's run once it is recorded: another caller may be starting it, or going on with
    an earlier one. None if there is none for a while."""
    status, deadline = WorkflowStatusLogger(store=ctx.run_store()), time.monotonic() + 5
    while time.monotonic() < deadline:
        ctx.run_store().refresh()
        record = ctx.run_store().find_one(KEYS_COLLECTION, {"key": key})
        if record and status.get_run(record["run_id"], include_nodes=False) is not None:
            return str(record["run_id"])
        time.sleep(0.05)
    return None


def _queue_run(
    ctx: "AppContext",
    definition: Record,
    workflow_input: Record,
    dry_run: bool,
    tags: Sequence[str] = (),
    wait: bool = True,
    run_id: Optional[str] = None,
) -> str:
    """Launch a checked run of ``definition`` with ``tags`` added; its run ID (``run_id``, or
    a new one)."""
    # Recorded with the run: dry runs' placeholder outputs are recognised, scheduled runs found
    if tags:
        definition = {**definition, "tags": [*definition.get("tags", []), *tags]}
    if dry_run:
        definition = _dry_run_tagged(definition)

    run_id = run_id or uuid.uuid4().hex
    spec = {
        "definition": definition,
        "workflow_input": workflow_input,
        "dry_run": dry_run,
    }
    launch(ctx, run_id, "run", spec, definition)
    if wait:
        _wait_until_started(ctx, run_id)
    return run_id


def _not_resumable(run: RunSummary) -> Optional[str]:
    """Why the run can't be resumed whatever its checkpoints, if so."""
    if run.status not in (FAILED, CANCELLED, ABANDONED):
        return f"Run '{run.run_id}' is {run.status}: nothing to resume"
    if run.parent_run_id:
        return f"Run '{run.run_id}' is part of run '{run.parent_run_id}': resume that one"
    return None


def _checkpointed_start(store: NoSQLEngine, run_id: str) -> Optional[Record]:
    """What the run ran (``definition``, ``workflow_input``), kept with its checkpoints."""
    start = CheckpointStore(store).start(run_id)
    return start if start and start.get("definition") else None


def _resume_warnings(
    ctx: "AppContext", status: WorkflowStatusLogger, run: RunSummary, plan: Plan
) -> List[str]:
    """The calls of tools with side effects that resuming the run by ``plan`` may
    repeat: those of node executions that didn't succeed, in the run and its child
    runs, and of finished nodes that run again."""
    checkpoints = CheckpointStore(status.store)
    calls: Dict[Tuple[str, str], Set[Optional[str]]] = {}  # the IDs: runs can resume the same one
    servers = ctx.mcp_config()

    def repeated(call: ToolCall) -> bool:
        server = servers.get(call.server or "")
        return (
            call.status != TOOL_DENIED
            and server is not None
            # approved: the server's own hint may be why it had to be
            and (
                server.has_side_effects(call.tool or "")
                or bool(call.approved_by or call.unattended)
            )
        )

    def count(run_id: str, again: Callable[[str, bool], bool]) -> None:
        made = [c for c in status.get_tool_calls(run_id) if repeated(c)]
        nodes = status.get_node_runs(run_id) if made else []
        finished = {n.node_run_id for n in nodes if n.status == SUCCEEDED}
        for call in made:
            if again(str(call.node_id), call.node_run_id in finished):
                key = (str(call.node_id), f"{call.server}/{call.tool}")
                calls.setdefault(key, set()).add(call.tool_call_id)

    def visit(each: RunSummary, whole: bool) -> None:
        """``whole``: nothing of the run is reused."""
        nodes = plan.repeated.get(each.run_id, set())
        count(each.run_id, lambda node, finished: whole or not finished or node in nodes)
        for child in status.child_runs(each.run_id):
            visit(child, whole or child.parent_node_id in nodes)
        # Nodes that run again may have finished in a run this one resumed
        resumer = each.run_id
        while resumes := checkpoints.resumes(resumer):
            resumer = resumes["resumed_from"]
            count(resumer, lambda node, finished: finished and (whole or node in nodes))

    visit(run, False)
    return [
        f"Node '{node_id}' runs again and may repeat what it already did with {tool} "
        f"({len(made)} call{'s' if len(made) > 1 else ''})"
        for (node_id, tool), made in calls.items()
    ]


def _resume(
    ctx: "AppContext",
    run_id: str,
    file: Optional[str],
    from_node: Optional[str],
    dry_run: bool = True,
) -> Tuple[RunSummary, Record, Plan, List[str]]:
    """The run, what resuming it runs (``definition``, ``workflow_input``, ``dry_run``),
    what that reuses and its warnings; ``dry_run`` False: with the engine of the run."""
    store = ctx.run_store()
    store.refresh()
    status = WorkflowStatusLogger(store=for_caller(ctx, store))
    run = status.get_run(run_id, include_nodes=False)
    if run is None:
        raise NotFound(f"No run '{run_id}'")
    if problem := _not_resumable(run):
        raise Conflict(problem)
    start = _checkpointed_start(store, run_id)
    if start is None:
        raise Conflict(
            f"Run '{run_id}' has no checkpoints to resume from: it ended before its first node, "
            "or they were deleted (setting checkpoint_retention_days). Start a new run instead"
        )
    definition, workflow_input = start["definition"], start["workflow_input"]
    was_dry_run = DRY_RUN_TAG in run.tags
    run_engine = engine(ctx, dry_run or was_dry_run)
    if file is not None:
        changed = checked_workflow(ctx, file, workflow_input, run_engine)["definition"]
        if changed["workflow_id"] != definition["workflow_id"]:
            raise Invalid(
                f"'{file}' is workflow '{changed['workflow_id']}', "
                f"the run is of '{definition['workflow_id']}'"
            )
        # The tag says what kind of run it is, not what the workflow is
        definition = _dry_run_tagged(changed) if was_dry_run else changed
    else:
        check_model(run_engine, definition)
        if errors := run_engine.preflight(definition, workflow_input):
            raise Invalid("The run can't resume", errors)
    resumption = run_engine.resumption(CheckpointStore(store), status)
    try:
        plan = resumption.plan(run_id, definition, from_node)
    except WorkflowError as e:
        raise Invalid(str(e)) from e
    spec = {"definition": definition, "workflow_input": workflow_input, "dry_run": was_dry_run}
    return run, spec, plan, _resume_warnings(ctx, status, run, plan)


def resume_plan(
    ctx: "AppContext", run_id: str, file: Optional[str] = None, from_node: Optional[str] = None
) -> ResumePlan:
    """What :func:`resume_run` would reuse and run again, without starting anything.

    Raises:
        NotFound, Conflict, Invalid: As :func:`resume_run`
    """
    run, spec, plan, warnings = _resume(ctx, run_id, file, from_node)
    files = [
        {"file": name, "version": entry["definition"].get("version")}
        for name, entry in ctx.workflow_files().items()
        if entry["error"] is None and entry["definition"].get("workflow_id") == run.workflow_id
    ]
    return ResumePlan.model_validate(
        {
            "run_id": run_id,
            "file": file,
            "version": spec["definition"].get("version"),
            "files": files,
            "from_node": from_node,
            "from_nodes": plan.from_nodes,
            "nodes": plan.nodes,
            "warnings": warnings,
        }
    )


def _with_children(store: NoSQLEngine, run_id: str) -> List[str]:
    """The run and the unfinished runs of its workflow nodes, at any depth."""
    children = _unfinished_children(store, run_id)
    return [run_id, *(each for c in children for each in _with_children(store, c.run_id))]


def _continue(ctx: "AppContext", run_id: str, claim: Optional[bool] = None) -> bool:
    """Let this process's worker go on with an unfinished run that no worker executes;
    False: the run has ended (or there is none).

    Raises:
        Conflict: A worker executes it, or it waits for a person
    """
    store = ctx.run_store()
    store.refresh()
    status = WorkflowStatusLogger(store=store)
    run = status.get_run(run_id, include_nodes=False)
    if run is None or run.parent_run_id or run.status not in (QUEUED, RUNNING, SUSPENDED):
        return False
    with ctx.escalations() as escalations:
        waiting = [
            e
            for each in _with_children(store, run_id)
            for e in escalations.query(run_id=each)
            if e.status in ("open", "claimed")
        ]
    if waiting:
        questions = ", ".join(f"'{e.title}' ({e.escalation_id})" for e in waiting)
        raise Conflict(f"Run '{run_id}' waits for an answer to {questions}")
    job = store.find_one(JOBS_COLLECTION, {"run_id": run_id})
    if job is None or not (
        job["status"] == QUEUED
        or store.find_one(
            JOBS_COLLECTION, {"job_id": job["job_id"], "status": CLAIMED, **expired()}
        )
    ):
        raise Conflict(f"Run '{run_id}' is {run.status}: a worker is executing it")
    # Before a worker takes it: with a missing server or model the run would end
    spec = job["spec"]
    run_engine = engine(ctx, bool(spec.get("dry_run")))
    check_model(run_engine, spec["definition"])
    if errors := run_engine.preflight(spec["definition"], spec["workflow_input"]):
        raise Invalid("The run can't go on here", errors)
    if claim is not None:  # the run stays its starter's, its requests are for who goes on with it
        for each in _with_children(store, run_id):
            update = {CLAIM: run_tokens.starter(caller()) if claim else None}
            store.update(status.runs_collection, {"run_id": each}, update)
    _work_on(ctx, run_id)
    deadline = time.monotonic() + RUN_START_TIMEOUT_SECONDS
    while ctx.run_worker and time.monotonic() < deadline:
        now = status.get_run(run_id, include_nodes=False)
        claimed = store.find_one(JOBS_COLLECTION, {"job_id": job["job_id"]})
        if now is None or not claimed or claimed["status"] == DONE:
            break
        if claimed["status"] == CLAIMED and now.status != SUSPENDED:
            break
        time.sleep(0.01)
    return True


def resume_run(
    ctx: "AppContext",
    run_id: str,
    file: Optional[str] = None,
    from_node: Optional[str] = None,
    new_run_id: Optional[str] = None,
    claim: Optional[bool] = None,
) -> RunResumed:
    """Go on with a run whose process has ended, if everything it asked is answered; else
    queue a new run that resumes a failed, cancelled or abandoned one with the same
    input: the definition it ran, or the listed workflow ``file`` (a changed version of
    the same workflow). ``claim``: as asked for a run that goes on under its ID; a new one
    follows :func:`claiming`. What had finished is restored from its checkpoints unless it
    changed (:mod:`~tyrocraft.core.resume`) or is ``from_node`` (one of the plan's
    ``from_nodes``) or after it; the timeout and token budget are
    fresh. The original run stays as it is.

    Raises:
        NotFound: No such run or file
        Conflict: It didn't end that way, is a workflow node's run, or has no checkpoints
        Unavailable: It needs a model and there is none (and not a dry run)
        Invalid: The file is another workflow, preflight problems, or no such ``from_node``
    """
    stored = for_caller(ctx, ctx.run_store()).find_one("workflow_runs", {"run_id": run_id})
    if stored is not None:
        check_may_act(ctx, stored)
    if stored and file is None and from_node is None and _continue(ctx, run_id, claim):
        return RunResumed(run_id=run_id, resumed_from=run_id, warnings=[])
    _, spec, plan, warnings = _resume(ctx, run_id, file, from_node, dry_run=False)
    new_run_id = new_run_id or uuid.uuid4().hex
    launch(ctx, new_run_id, "run", spec, spec["definition"], resumes=(run_id, plan))
    _wait_until_started(ctx, new_run_id)
    return RunResumed(run_id=new_run_id, resumed_from=run_id, warnings=warnings)


def given_task(name: str, description: str, clarifications: List[Dict[str, str]]) -> Record:
    """Task clarifier output for a task given outright."""
    return {
        "task_specification": {
            "task_name": name,
            "task_description": description,
            "clarification_history": clarifications,
        },
        "readiness_assessment": {
            "is_complete": True,
            "completeness_score": 100,
            "confidence": "high",
        },
        "metadata": {
            "conversation_turns": max(1, len(clarifications)),
            "clarification_timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "clarifier_version": "1.0",
            "total_clarification_time": {"value": 0, "unit": "seconds"},
        },
    }


def start_build(
    ctx: "AppContext",
    task: Record,
    dry_run: bool = False,
    given: Optional[Record] = None,
    without_model: bool = False,
    tags: Sequence[str] = (),
    run_id: Optional[str] = None,
) -> str:
    """Queue a run of the prebuilt workflow builder on a clarified task; its run ID.

    With ``given`` (``execution_plan``, ``gaps``) the builder builds that plan instead of
    planning the task. ``without_model``: the workflow must run without a model, else the
    build fails.
    A build that fails before its first node (no models, MCP servers, ...) is a
    failed run; with this process's worker, that raises ``Invalid``.

    Raises:
        Invalid: Not task clarifier output (``errors``), or the build failed
            before its run started
        Unavailable: No model, or no models to build with
    """
    errors = [
        error.message
        for error in Draft7Validator(
            SchemaLoader().get_resolved_schema("task_clarifier_output_schema")
        ).iter_errors(task)
    ]
    if errors:
        raise Invalid("Not a clarified task", errors)
    builder = get_workflow_builder_definition()
    check_model(engine(ctx, dry_run), builder)
    if not (
        dry_run or ctx.default_model or ctx.model_registry_path or client_endpoint(ctx.llm_client)
    ):
        raise Unavailable("No models to build with: set a model or a model registry")
    run_id = _queue_run(
        ctx,
        builder,
        {
            "task_clarifier_output": task,
            **(given or {}),
            **({"without_model": True} if without_model else {}),
        },
        dry_run,
        tags,
        run_id=run_id,
    )
    run = WorkflowStatusLogger(store=ctx.run_store()).get_run(run_id, include_nodes=False)
    if run is not None and run.status == FAILED and not run.nodes_executed:
        raise Invalid(run.error or "The build did not start")
    return run_id


def _build(
    status: WorkflowStatusLogger, record: RunRecord, descendants: List[RunSummary]
) -> Optional[Record]:
    """The workflow a run builds (``GET /api/runs/{run_id}``'s ``build``): for a run of
    the prebuilt workflow builder, or one whose workflow node runs it, the builder
    run's status (``building``, ``succeeded`` or ``failed``) and, once it succeeded,
    its output (``workflow_definition``, ``validation``)."""
    builder: Optional[RunSummary] = (
        record
        if record.workflow_id == BUILDER_WORKFLOW_ID
        else next((r for r in descendants if r.workflow_id == BUILDER_WORKFLOW_ID), None)
    )
    if builder is None:
        return None
    build: Record = {
        "run_id": record.run_id,
        "build_run_id": builder.run_id,
        "started_at": builder.started_at,
        "finished_at": builder.finished_at,
        "status": "building" if builder.status in (QUEUED, RUNNING, SUSPENDED) else FAILED,
        "error": builder.error,
    }
    if builder.status == SUCCEEDED:
        output = next(
            (p.data for p in status.get_payloads(builder.run_id, own=True) if p.kind == "output"),
            None,
        )
        if isinstance(output, dict):
            build.update(
                status=SUCCEEDED,
                workflow_definition=output.get("workflow_definition"),
                validation=output.get("validation"),
            )
    return build


def cancel_run(ctx: "AppContext", run_id: str, responder: Any) -> RunCancelled:
    """Cancel a queued, running or suspended run and its open escalations.

    The cancel request is a flag on the run: the worker running it stops
    before its next node. A run that no worker executes is cancelled at once.

    Raises:
        Invalid: No responder name
        NotFound: No such run
        Conflict: The run is no longer queued, running or suspended
    """
    responder = signed(responder)
    if not isinstance(responder, str) or not responder.strip():
        raise Invalid("A responder name is required")
    with ctx.escalations() as store:
        run = for_caller(ctx, store.store).find_one(store.runs_collection, {"run_id": run_id})
        if run is None:
            raise NotFound(f"No run '{run_id}'")
        check_may_act(ctx, run)
        if run.get("status") not in (QUEUED, RUNNING, SUSPENDED):
            raise Conflict(f"Run '{run_id}' is {run.get('status')}: nothing to cancel")
    return RunCancelled(run_id=run_id, escalations_cancelled=_cancel(ctx, run_id, responder))


def _cancel(ctx: "AppContext", run_id: str, responder: str) -> int:
    """Ask a run to stop; how many of its escalations that cancelled."""
    run_store = ctx.run_store()
    cancelled = EscalationStore(run_store).cancel_run(run_id, responder)
    # Its worker reads the request; without one (its process has ended) it ends here
    queue, canceller = JobQueue(run_store), f"cancel:{uuid.uuid4().hex}"
    if (job := queue.claim(canceller, run_ids=[run_id])) is not None:
        _record_cancelled(run_store, run_id, responder)
        queue.finish(job["job_id"], canceller)
    return cancelled


def _stop_run(ctx: "AppContext", run_id: str, responder: str) -> bool:
    """Ask a run to stop, unless it has ended meanwhile; whether it was asked."""
    store = ctx.run_store()
    if evaluations._stop(store, run_id):
        return True
    with store.transaction():
        run = store.find_one("workflow_runs", {"run_id": run_id})
        if run is None or run.get("status") not in (QUEUED, RUNNING, SUSPENDED):
            return False
        _cancel(ctx, run_id, responder)
    return True


def _started_with(ctx: "AppContext", token_ids: List[str]) -> List[Record]:
    """The unfinished runs of the group that were started with one of the personal tokens, without
    those that belong to another run; and its evaluations."""
    store = ctx.run_store()
    store.refresh()
    active = {
        "status": {"$in": [QUEUED, RUNNING, SUSPENDED]},
        STARTED_WITH: {"$in": token_ids},
        "parent_run_id": {"$exists": False},
    }
    found = store.find(WorkflowStatusLogger(store=store).runs_collection, active)
    return found + evaluations._active(store, token_ids)
