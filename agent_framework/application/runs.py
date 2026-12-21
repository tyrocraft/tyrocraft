"""Run and build use cases: list, read, start and cancel workflow runs.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~agent_framework.application.context.AppContext` first and returns
a model of :mod:`.models` (``start_run``/``start_build``: the run ID); failures raise :mod:`~agent_framework.application.errors`.

Starting a run or build records it as ``queued`` with a durable job
(:func:`launch`, the one place that starts execution); a worker
(:mod:`agent_framework.runtime.worker`) executes the job (:func:`execute_job`).
"""

import asyncio
import logging
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from jsonschema import Draft7Validator

from ..core import get_workflow_builder_definition
from ..core.agent_component import ChatCompletionsClient
from ..core.agent_memory import NodeMemory
from ..core.checkpoints import CheckpointStore
from ..core.escalations import EscalationStore
from ..core.events import record_event
from ..core.log_handler import StoreLogHandler, log_records
from ..core.model_discovery import client_endpoint
from ..core.nosql_engine import NoSQLEngine
from ..core.schema_loader import SchemaLoader
from ..core.status_logger import (
    FAILED,
    QUEUED,
    RUNNING,
    SUSPENDED,
    WAITING,
    WorkflowStatusLogger,
)
from ..core.workflow_engine import WorkflowEngine
from ..dry_run import DryRunClient
from ..runtime.worker import JobQueue
from ..visualization import input_rejected, node_status
from . import analytics as analytics_uc
from .errors import Conflict, Invalid, NotFound, Unavailable
from .models import Lessons, NodeRun, Payload, Run, RunCancelled, RunList, RunRecord, dump
from .workflows import by_id_and_version, diagram, graph

if TYPE_CHECKING:
    from .context import AppContext

#: Longest wait for this process's worker to start a queued run (then it stays queued)
RUN_START_TIMEOUT_SECONDS = 30
#: The status logger's node executions (a lost worker's are closed)
NODES_COLLECTION = "workflow_node_runs"
#: Tag of the prebuilt workflows whose successful run builds a workflow
BUILDS_WORKFLOW_TAG = "builds-workflow"
#: Where builds are recorded, by the run ID of the run that builds
BUILDS_COLLECTION = "studio_builds"

logger = logging.getLogger(__name__)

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
    """Records a run, with payloads, and reports each run ID once recorded.

    ``on_start`` may be set between runs of the same engine (the chained
    build of a ``builds-workflow`` run).
    """

    def __init__(self, store: NoSQLEngine, on_start: Optional[Callable[[str], None]] = None):
        super().__init__(store=store, capture_payloads=True)
        self.on_start: Callable[[str], None] = on_start or (lambda run_id: None)

    def workflow_started(
        self, run_id: str, workflow_definition: Record, parent: Optional[Tuple[str, str]] = None
    ) -> None:
        try:
            super().workflow_started(run_id, workflow_definition, parent)
        finally:
            if parent is None:  # a workflow node's child run is not the run started
                self.on_start(run_id)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# The run executing in this context (parallel nodes copy it): a run's log
# handler keeps only its own records while other runs execute in other tasks
_current_run: ContextVar[Optional[object]] = ContextVar("studio_run", default=None)


async def _execute(
    run: Callable[[], Awaitable[None]], store: NoSQLEngine, log_level: Optional[str] = None
) -> None:
    """Await ``run()`` (``_execute_run`` or ``_execute_build``) in this task's context.

    With ``log_level``, the run's log records from that level up, of any logger,
    are stored with it (``StoreLogHandler``), as are those of the build that follows.
    """
    if log_level is None:
        return await run()
    marker = object()
    _current_run.set(marker)
    handler = StoreLogHandler(store, level=log_level)
    handler.addFilter(lambda record: _current_run.get() is marker)
    root = logging.getLogger()
    if root.getEffectiveLevel() > handler.level:  # else the root logger drops them first
        root.setLevel(handler.level)
    root.addHandler(handler)
    try:
        await run()
    finally:
        root.removeHandler(handler)


def launch(
    ctx: "AppContext",
    run_id: str,
    kind: str,
    spec: Record,
    definition: Record,
    build: Optional[Record] = None,
) -> None:
    """Queue a run: its record (``queued``), its job and its ``build`` record, in one
    transaction (the one place that starts execution).

    A worker executes the job (:func:`execute_job`); the context's own worker is
    started and woken unless ``ctx.run_worker`` is off.
    """
    store = ctx.run_store()
    with store.transaction():
        WorkflowStatusLogger(store=store).workflow_queued(run_id, definition)
        if build is not None:
            store.insert(BUILDS_COLLECTION, {"run_id": run_id, **build})
            record_event(store, "build", run_id, build.get("status"))
        JobQueue(store).enqueue(run_id, kind, spec)
    if ctx.run_worker:
        ctx.worker().wake()


def _wait_until_started(ctx: "AppContext", run_id: str) -> Optional[RunRecord]:
    """With this process's worker, wait until a worker started the run (as starting a
    run did before jobs); the run, or None without a worker or after the timeout."""
    if not ctx.run_worker:
        return None
    status = WorkflowStatusLogger(store=ctx.run_store())
    deadline = time.monotonic() + RUN_START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        run = status.get_run(run_id, include_nodes=False)
        if run is not None and run.status != QUEUED:
            return run
        time.sleep(0.01)
    return None


def _fail_if_queued(store: NoSQLEngine, run_id: str, error: str) -> None:
    """Record a run that ended before it started as failed."""
    status = WorkflowStatusLogger(store=store)
    run = status.get_run(run_id, include_nodes=False)
    if run is not None and run.status == QUEUED:
        status.workflow_finished(run_id, False, error=error)


def _forget_lost_attempt(store: NoSQLEngine, run_id: str) -> None:
    """Close the node records a lost worker left open; the run resumes from its
    checkpoints (those nodes restart). Their escalations are kept for the
    restarted nodes (``EscalationStore.keep_for_resume``), the run's other
    active ones cancelled."""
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


async def execute_job(ctx: "AppContext", job: Record) -> None:
    """Execute a job :func:`launch` queued (the worker's ``execute``).

    A run already finished is left alone; one cancelled while queued is
    recorded as cancelled. A job claimed again after its worker stopped resumes
    its run under the same run ID: nodes that had finished are restored from
    their checkpoints, nodes that were running restart (a suspended human node
    on its existing escalation, an answer given meanwhile included). A ``builds-workflow`` run that had finished while
    its chained build was in progress only builds again (:func:`_resume_build`).
    """
    run_id, spec = job["run_id"], job["spec"]
    store = ctx.run_store()
    run = await asyncio.to_thread(
        WorkflowStatusLogger(store=store).get_run, run_id, include_nodes=False
    )
    if run is None or run.status not in (QUEUED, RUNNING, SUSPENDED):
        if run is not None and job["kind"] != "build":
            await _resume_build(ctx, run_id, spec)
        return
    cancelled_by = await asyncio.to_thread(EscalationStore(store).cancel_requested, run_id)
    if cancelled_by is not None:
        await asyncio.to_thread(
            WorkflowStatusLogger(store=store).workflow_finished,
            run_id,
            False,
            error=f"Cancelled by {cancelled_by}",
            cancelled=True,
        )
        return
    if run.status != QUEUED:
        await asyncio.to_thread(_forget_lost_attempt, store, run_id)
    try:
        run_logger = RunLogger(store)
        run_engine = engine(ctx, bool(spec.get("dry_run")), run_logger)

        async def run_it() -> None:
            if job["kind"] == "build":
                await _execute_build(run_engine, run_logger, run_id, spec["task"], spec["models"])
            else:
                await _execute_run(
                    run_engine,
                    run_logger,
                    run_id,
                    spec["definition"],
                    spec["workflow_input"],
                    spec.get("models"),
                )

        await _execute(run_it, store, ctx.settings.log_level)
    except Exception as e:  # e.g. no model any more
        await asyncio.to_thread(_fail_if_queued, store, run_id, str(e))
        raise


async def _execute_run(
    engine: WorkflowEngine,
    run_logger: "RunLogger",
    run_id: str,
    definition: Record,
    workflow_input: Any,
    build_models: Optional[List[Record]] = None,
) -> None:
    """Run a workflow; the engine records the outcome.

    With ``build_models`` (a prebuilt ``builds-workflow`` workflow), the run has
    a record in ``BUILDS_COLLECTION`` (``waiting``). If it succeeds,
    ``engine.build()`` of its output, the clarified task, follows as a run of its
    own (``building``, then ``succeeded`` or ``failed``); otherwise the record
    says why nothing was built (``skipped``). ``[]`` means the engine's models
    (its registry's and its server's, else its default model).
    """
    store = run_logger.store
    error: Optional[str] = None
    try:
        result = await engine.execute_async(definition, workflow_input, run_id=run_id)
    except Exception as e:  # recorded as a failed run by the engine's status logger
        logger.exception("Studio run of workflow %s failed", definition.get("workflow_id"))
        result = None
        error = str(e)
        _fail_if_queued(store, run_id, error)
    if build_models is None:
        return

    def record(update: Record) -> None:
        _update_build(store, run_id, update)

    if result is None or not result.success:
        reason = error if result is None else result.error
        record({"status": "skipped", "error": f"Nothing was built: the run failed ({reason})"})
        return
    # The clarified task is kept: a worker that re-claims the job builds again
    record({"status": "building", "started_at": _now(), "task": result.output})
    run_logger.on_start = lambda build_run_id: record({"build_run_id": build_run_id})
    outcome = await asyncio.to_thread(_build, engine, result.output, build_models)
    record({**outcome, "finished_at": _now()})


async def _resume_build(ctx: "AppContext", run_id: str, spec: Record) -> None:
    """Build again for a ``builds-workflow`` run that finished while its chained
    build was in progress (its worker stopped): from the clarified task in the
    run's build record; the conversation is not repeated, the build starts over."""
    store = ctx.run_store()
    build = await asyncio.to_thread(
        store.find_one, BUILDS_COLLECTION, {"run_id": run_id, "status": "building"}
    )
    if build is None or build.get("task") is None or spec.get("models") is None:
        return
    run_logger = RunLogger(store)
    run_engine = engine(ctx, bool(spec.get("dry_run")), run_logger)

    def record(update: Record) -> None:
        _update_build(store, run_id, update)

    run_logger.on_start = lambda build_run_id: record({"build_run_id": build_run_id})
    outcome = await asyncio.to_thread(_build, run_engine, build["task"], spec["models"])
    await asyncio.to_thread(record, {**outcome, "finished_at": _now()})


def _update_build(store: NoSQLEngine, run_id: str, update: Record) -> None:
    """Change the run's ``BUILDS_COLLECTION`` record and log a ``build`` event
    (the record's status, and ``build_run_id`` once the build runs)."""
    with store.transaction():
        store.update(BUILDS_COLLECTION, {"run_id": run_id}, update)
        build = store.find_one(BUILDS_COLLECTION, {"run_id": run_id}) or {}
        extra = {"build_run_id": build["build_run_id"]} if build.get("build_run_id") else {}
        record_event(store, "build", run_id, build.get("status"), **extra)


def _build(
    engine: WorkflowEngine, task: Record, build_models: List[Record], run_id: Optional[str] = None
) -> Record:
    """``engine.build()`` of a clarified task: the outcome for its ``BUILDS_COLLECTION`` record."""
    try:
        built = engine.build(task, available_models=build_models or None, run_id=run_id)
    except Exception as e:  # no models, unreachable MCP servers, ...
        logger.exception("Studio build failed")
        return {"status": "failed", "error": str(e)}
    output = built.output or {}
    return {
        "status": "succeeded" if built.success else "failed",
        "workflow_definition": output.get("workflow_definition"),
        "validation": output.get("validation"),
        "error": built.error,
    }


async def _execute_build(
    engine: WorkflowEngine,
    run_logger: "RunLogger",
    run_id: str,
    task: Record,
    build_models: List[Record],
) -> None:
    """Build a workflow from a clarified task as the run ``run_id``.

    The run's ``BUILDS_COLLECTION`` record (``building``) gets the outcome
    (``succeeded`` or ``failed``). A build that fails before its run starts
    (MCP servers, ...) fails the run too.
    """
    outcome = await asyncio.to_thread(_build, engine, task, build_models, run_id)
    store = run_logger.store
    _update_build(store, run_id, {**outcome, "finished_at": _now()})
    _fail_if_queued(store, run_id, outcome.get("error") or "The build did not start")


def list_runs(
    ctx: "AppContext",
    workflow_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[int] = None,
) -> RunList:
    """Runs, most recent first (``runs``), and every workflow ID with runs (``workflow_ids``)."""
    with ctx.status() as status_logger:
        runs = status_logger.query(workflow_id=workflow_id, status=status, limit=limit)
        workflow_ids = sorted({run.workflow_id for run in status_logger.query()})
    return RunList(runs=list(runs), workflow_ids=workflow_ids)


def get_run(ctx: "AppContext", run_id: str) -> Run:
    """One run with its nodes, tool calls, logs, payloads, escalations, build, analytics
    and workflow diagram.

    Raises:
        NotFound: No such run
    """
    with ctx.status() as status_logger:
        record = status_logger.get_run(run_id)
        if record is None:
            raise NotFound(f"No run '{run_id}'")
        tool_calls = status_logger.get_tool_calls(run_id)
        logs = log_records(status_logger.store, run_id)  # from a StoreLogHandler, if any
        # The run's own payloads; a node's come with its node execution (kind and size only)
        payloads = status_logger.get_payloads(run_id)
        nodes = [
            node.model_copy(
                update={
                    "payloads": [
                        Payload(kind=p.kind, size_bytes=p.size_bytes, truncated=p.truncated)
                        for p in payloads
                        if p.node_run_id == node.node_run_id
                    ]
                }
            )
            for node in record.nodes
        ]
        children = status_logger.child_runs(run_id)
        # The run's questions, then those its child runs (and theirs) wait for
        descendants, pending = [], list(children)
        while pending:
            descendants.append(child := pending.pop(0))
            pending += status_logger.child_runs(child.run_id)
        escalation_store = EscalationStore(status_logger.store)
        escalations = escalation_store.query(run_id=run_id) + [
            e for child in descendants for e in escalation_store.query(run_id=child.run_id)
        ]
        build = status_logger.store.find_one(BUILDS_COLLECTION, {"run_id": run_id})
        if build is not None:
            build.pop("task", None)  # kept for a re-claimed job only
        analytics = analytics_uc.kpis(ctx, status_logger, record.workflow_id, run_id)
    entry = by_id_and_version(ctx.workflow_files()).get((record.workflow_id, str(record.version)))
    statuses, rejected = node_status(nodes), input_rejected(nodes)
    asks = presentations(entry["definition"]) if entry else {}
    built = (build or {}).get("workflow_definition")
    if build is not None and built:
        build["graph"] = graph(built)
    return Run.model_validate(
        {
            **dump(record),
            "nodes": nodes,
            "tool_calls": tool_calls,
            "logs": logs,
            "payloads": [p for p in payloads if p.node_run_id is None],
            "escalations": [
                e.model_copy(update={"presentation": asks.get(e.node_id or "", "form")})
                for e in escalations
            ],
            "children": children,
            "build": build,
            "analytics": analytics,
            "workflow_file": entry["file"] if entry else None,
            "diagram": diagram(entry["definition"], statuses, rejected) if entry else None,
            "graph": graph(entry["definition"], statuses, rejected) if entry else None,
        }
    )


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
    lessons = (
        Lessons(used=memory.used, learned=memory.learned, attempts=memory.attempts)
        if memory
        else None
    )
    return NodeRun.model_validate(
        {**dump(node), "payloads": payloads, "tool_call_records": tool_calls, "lessons": lessons}
    )


def engine(
    ctx: "AppContext", dry_run: bool, run_logger: Optional[RunLogger] = None
) -> WorkflowEngine:
    """An engine for a run (with ``run_logger``) or for its preflight.

    Raises:
        Unavailable: No model configured and not a dry run
    """
    client: Optional[ChatCompletionsClient] = DryRunClient() if dry_run else ctx.llm_client
    if client is None:
        raise Unavailable(
            "No model configured: start the studio with --base-url "
            "(and --model), or start a dry run"
        )
    return WorkflowEngine(
        llm_client=client,
        default_model="dry-run" if dry_run else ctx.default_model,
        status_logger=run_logger,
        assets=(assets := ctx.catalog()),
        schema_dirs=None if assets else ctx.schema_dirs,
        prompt_dirs=None if assets else ctx.prompt_dirs,
        workflows_dir=None if assets else ctx.workflows_dir,
        escalations=EscalationStore(ctx.run_store()),
        mcp_servers=ctx.mcp_servers,
        model_registry_path=str(ctx.model_registry_path) if ctx.model_registry_path else None,
        # Lessons from real runs only: a dry run's placeholder outputs teach nothing
        memory=None if dry_run or run_logger is None else NodeMemory(store=ctx.run_store()),
        recommendations=ctx.recommendation_options(),
        # A run re-claimed by a worker resumes from its finished nodes
        checkpoints=None if run_logger is None else CheckpointStore(ctx.run_store()),
    )


def checked_workflow(
    ctx: "AppContext", file: str, workflow_input: Record, run_engine: WorkflowEngine
) -> Record:
    """The listed workflow file's entry, if a run of it with this input can start.

    Raises:
        NotFound: The file isn't listed
        Invalid: It isn't a workflow, or preflight problems (``errors``)
    """
    entry = ctx.workflow_files().get(file)  # only listed files
    if entry is None:
        raise NotFound(f"No workflow file '{file}'")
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
) -> str:
    """Queue a run of a listed workflow file for a worker; its run ID.

    ``wait``: with this process's worker, return once the run started (off for
    the scheduler, which launches inside a store transaction).

    Raises:
        Unavailable: No model (and not a dry run)
        NotFound: No such workflow file
        Invalid: Preflight problems
    """
    run_engine = engine(ctx, dry_run)
    entry = checked_workflow(ctx, file, workflow_input, run_engine)
    definition = entry["definition"]
    build_models: Optional[List[Record]] = None
    if entry.get("prebuilt") and BUILDS_WORKFLOW_TAG in (definition.get("tags") or []):
        build_models = []  # the engine's: registry, discovered, default model
    return _queue_run(ctx, definition, workflow_input, dry_run, tags, build_models, wait)


def start_draft_run(ctx: "AppContext", definition: Record, workflow_input: Record) -> str:
    """Queue a dry run of an unsaved definition (the Studio's draft); its run ID.

    Tagged ``dry-run`` and ``draft``. Only dry runs: a draft needs no model, and
    a run with one is of a saved workflow.

    Raises:
        Invalid: Preflight problems
    """
    errors = engine(ctx, True).preflight(definition, workflow_input)
    if errors:
        raise Invalid("The run can't start", errors)
    return _queue_run(ctx, definition, workflow_input, True, ["draft"])


def _queue_run(
    ctx: "AppContext",
    definition: Record,
    workflow_input: Record,
    dry_run: bool,
    tags: Sequence[str] = (),
    build_models: Optional[List[Record]] = None,
    wait: bool = True,
) -> str:
    """Launch a checked run of ``definition`` with ``tags`` added; its run ID."""
    # Recorded with the run: dry runs' placeholder outputs are recognised, scheduled runs found
    tags = [*tags, *(["dry-run"] if dry_run else [])]
    if tags:
        definition = {**definition, "tags": [*definition.get("tags", []), *tags]}

    run_id = uuid.uuid4().hex
    spec = {
        "definition": definition,
        "workflow_input": workflow_input,
        "dry_run": dry_run,
        "models": build_models,
    }
    waiting = {"status": "waiting", "build_run_id": None}
    launch(ctx, run_id, "run", spec, definition, None if build_models is None else waiting)
    if wait:
        _wait_until_started(ctx, run_id)
    return run_id


def start_build(ctx: "AppContext", task: Record, dry_run: bool = False) -> str:
    """Queue a build of a workflow from a clarified task for a worker; its run ID.

    A build that fails before its run starts (MCP servers, ...) is a failed run
    whose build failed; with this process's worker, that raises ``Invalid``.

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
    engine(ctx, dry_run)  # raises Unavailable without a model
    if not (
        dry_run or ctx.default_model or ctx.model_registry_path or client_endpoint(ctx.llm_client)
    ):
        raise Unavailable("No models to build with: set a model or a model registry")
    build_models: List[Record] = []  # the engine's: registry, discovered, default model

    run_id = uuid.uuid4().hex
    builder = get_workflow_builder_definition()
    building = {"status": "building", "build_run_id": run_id, "started_at": _now()}
    spec = {"task": task, "dry_run": dry_run, "models": build_models}
    launch(ctx, run_id, "build", spec, builder, building)
    run = _wait_until_started(ctx, run_id)
    if run is not None and run.status == FAILED and not run.nodes_executed:
        build = ctx.run_store().find_one(BUILDS_COLLECTION, {"run_id": run_id}) or {}
        if build.get("status") == "failed" and build.get("finished_at"):
            raise Invalid(build.get("error") or "The build did not start")
    return run_id


def cancel_run(ctx: "AppContext", run_id: str, responder: Any) -> RunCancelled:
    """Cancel a queued, running or suspended run and its open escalations.

    The cancel request is a flag on the run: the worker running it stops
    before its next node; a queued run is cancelled when a worker claims it.

    Raises:
        Invalid: No responder name
        NotFound: No such run
        Conflict: The run is no longer queued, running or suspended
    """
    if not isinstance(responder, str) or not responder.strip():
        raise Invalid("A responder name is required")
    with ctx.escalations() as store:
        run = store.store.find_one(store.runs_collection, {"run_id": run_id})
        if run is None:
            raise NotFound(f"No run '{run_id}'")
        if run.get("status") not in (QUEUED, RUNNING, SUSPENDED):
            raise Conflict(f"Run '{run_id}' is {run.get('status')}: nothing to cancel")
        cancelled = store.cancel_run(run_id, responder)
    return RunCancelled(run_id=run_id, escalations_cancelled=cancelled)
