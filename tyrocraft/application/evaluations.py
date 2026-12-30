"""Evaluation use cases: start, follow, cancel, continue, read and delete the project's
evaluations of the bundled cases (:mod:`~tyrocraft.application.evaluation`).

An evaluation is a job of the project's workers, one at a time. Its runs, lessons and results
are in the project's store, but in collections of their own (:class:`PartOfStore`), so they
appear in none of the project's lists, analytics and lessons.
"""

import asyncio
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Optional

from ..core.nosql_engine import NoSQLEngine
from ..runtime.leases import HOLDER, TOKEN
from ..runtime.worker import CLAIMED, JOBS_COLLECTION, JobQueue
from .errors import ApplicationError, Conflict, Invalid, NotFound, Unavailable
from .evaluation import (
    BUNDLED_CASES,
    DEFAULT_REPEAT,
    IMPROVEMENTS,
    LESSONS,
    CaseSet,
    Evaluation,
    PartOfStore,
    as_markdown,
    load_case_sets,
    most_runs,
)
from .evaluation_improvements import ImprovementEvaluation
from .logs import current_project
from .models import (
    Deleted,
    EvaluationCases,
    EvaluationDetail,
    EvaluationItem,
    EvaluationList,
)
from .roles import caller

if TYPE_CHECKING:
    from .context import AppContext

Record = Dict[str, Any]

EVALUATIONS_COLLECTION = "evaluations"
#: The kind of its jobs (:class:`~tyrocraft.runtime.worker.JobQueue`)
JOB_KIND = "evaluation"
MAX_REPEAT = 20
QUEUED, RUNNING, SUCCEEDED = "queued", "running", "succeeded"
FAILED, CANCELLED = "failed", "cancelled"
ACTIVE = (QUEUED, RUNNING)


def list_evaluations(ctx: "AppContext") -> EvaluationList:
    """The evaluations, newest first, and the bundled cases to start one with."""
    with ctx.status(everything=True) as logger:
        found = logger.store.find(EVALUATIONS_COLLECTION, {})
    found.sort(key=lambda e: str(e["created_at"]), reverse=True)
    return EvaluationList(
        evaluations=[_item(e) for e in found],
        cases=[
            EvaluationCases(
                name=each.name,
                title=str(each.definition.get("workflow_name") or each.name),
                training=len(each.training),
                test=len(each.test),
            )
            for each in load_case_sets(BUNDLED_CASES)
        ],
        model=ctx.default_model if ctx.llm_client is not None else None,
        repeat=DEFAULT_REPEAT,
        max_repeat=MAX_REPEAT,
    )


def get_evaluation(
    ctx: "AppContext", evaluation_id: str, compare: Optional[str] = None
) -> EvaluationDetail:
    """An evaluation with its report, as soon as it has ended; ``compare``: another one that
    the report as text is compared with.

    Raises:
        NotFound: No such evaluation, or the other one has no report
    """
    with ctx.status(everything=True) as logger:
        found = _find(logger.store, evaluation_id)
        other = _find(logger.store, compare).get("report") if compare else None
    if compare and other is None:
        raise NotFound("The evaluation to compare with has no report")
    report = found.get("report")
    markdown = as_markdown(report, other) if report else None
    return EvaluationDetail(**dict(_item(found)), report=report, markdown=markdown)


def start_evaluation(
    ctx: "AppContext",
    runs: int,
    cases: Optional[List[str]] = None,
    model: Optional[str] = None,
    repeat: int = DEFAULT_REPEAT,
    kind: str = LESSONS,
) -> EvaluationItem:
    """Queue an evaluation of the bundled ``cases`` (default: all). ``runs`` confirms the most
    runs that it takes, as each costs answers of the model.

    Raises:
        Unavailable: No model is configured
        NotFound: No such cases
        Invalid: Another number of ``runs`` than it takes, or an impossible ``repeat``
        Conflict: Another evaluation hasn't ended
    """
    model = (model or "").strip() or ctx.default_model
    if ctx.llm_client is None or not model:
        raise Unavailable("No model is configured: set the base URL and the model in the settings")
    if not 1 <= repeat <= MAX_REPEAT:
        raise Invalid(f"repeat must be from 1 to {MAX_REPEAT}")
    if kind not in (LESSONS, IMPROVEMENTS):
        raise Invalid(f"kind must be {LESSONS} or {IMPROVEMENTS}")
    if cases is not None and not cases:
        raise Invalid("Choose at least one of the cases")
    chosen = load_case_sets(BUNDLED_CASES, cases or ())
    total = most_runs(chosen, repeat, kind)
    if runs != total:
        raise Invalid(f"This evaluation takes up to {total} runs: confirm that with runs={total}")
    evaluation_id = f"evaluation-{uuid.uuid4().hex}"
    store = ctx.run_store()
    _check_starter(ctx)
    with store.transaction():
        store.refresh()
        _check_none_active(store)
        record: Record = {
            "evaluation_id": evaluation_id,
            "status": QUEUED,
            "created_at": _now(),
            "started_by": caller().name,
            "kind": kind,
            "token_id": caller().token_id,
            "model": model,
            "cases": [each.name for each in chosen],
            "repeat": repeat,
            "done": 0,
            "total": total,
        }
        record["job_id"] = JobQueue(store).enqueue(evaluation_id, JOB_KIND, {})
        store.insert(EVALUATIONS_COLLECTION, record)
    _started(ctx, evaluation_id)
    return _item(record)


def continue_evaluation(ctx: "AppContext", evaluation_id: str, runs: int) -> EvaluationItem:
    """Queue what is missing of an evaluation that was cancelled or failed; ``runs`` confirms
    the most runs that are left.

    Raises:
        NotFound: No such evaluation
        Invalid: Another number of ``runs`` than are left
        Unavailable: No model is configured
        Conflict: It is not one of these, another one hasn't ended, or its model's server, its
            cases or the version are no longer the same
    """
    store = ctx.run_store()
    _check_starter(ctx)
    with store.transaction():
        store.refresh()
        found = _find(store, evaluation_id)
        if found["status"] not in (FAILED, CANCELLED):
            raise Conflict(f"Only a failed or cancelled evaluation goes on: {found['status']}")
        _check_none_active(store)
        left = found["total"] - found["done"]
        if runs != left:
            raise Invalid(f"Up to {left} runs are left: confirm that with runs={left}")
        _open(ctx, store, found)
        changes = {
            **{"status": QUEUED, "error": None, "cancelled": None, "finished_at": None},
            "token_id": caller().token_id,
            # Only this job goes on with it: an earlier one may still be there
            "job_id": JobQueue(store).enqueue(evaluation_id, JOB_KIND, {}),
        }
        store.update_one(EVALUATIONS_COLLECTION, {"evaluation_id": evaluation_id}, changes)
    _started(ctx, evaluation_id)
    return _item({**found, **changes})


def cancel_evaluation(ctx: "AppContext", evaluation_id: str) -> EvaluationItem:
    """Stop an evaluation after the run in progress; what is done is kept.

    Raises:
        NotFound: No such evaluation
        Conflict: It has ended
    """
    store = ctx.run_store()
    with store.transaction():
        store.refresh()
        found = _find(store, evaluation_id)
        if not _stop(store, evaluation_id):
            raise Conflict(f"The evaluation has ended already: {found['status']}")
        return _item(_find(store, evaluation_id))


def _stop(store: NoSQLEngine, evaluation_id: str) -> bool:
    """Ask an evaluation to stop, unless there is none or it has ended; whether it was asked."""
    key = {"evaluation_id": evaluation_id}
    with store.transaction():
        found = store.find_one(EVALUATIONS_COLLECTION, key)
        if found is None or found["status"] not in ACTIVE:
            return False
        changes: Record = {"cancelled": True}
        working = {"job_id": found["job_id"], "status": CLAIMED}
        # Else nobody works on it, also after a worker that stopped or couldn't record its end
        if store.find_one(JOBS_COLLECTION, working) is None:
            changes = {**changes, "status": CANCELLED, "finished_at": _now()}
        store.update_one(EVALUATIONS_COLLECTION, key, changes)
    return True


def _active(store: NoSQLEngine, token_ids: Optional[List[str]] = None) -> List[Record]:
    """The evaluations that haven't ended (``token_ids``: started with one of these), as the
    runs that stand for them where people look for what is going on."""
    query: Record = {"status": {"$in": list(ACTIVE)}}
    if token_ids is not None:
        query["token_id"] = {"$in": token_ids}
    return [
        {
            "run_id": found["evaluation_id"],
            "workflow_name": "Evaluation",
            "status": found["status"],
            "started_at": found["created_at"],
        }
        for found in store.find(EVALUATIONS_COLLECTION, query)
    ]


def delete_evaluation(ctx: "AppContext", evaluation_id: str) -> Deleted:
    """Delete an evaluation that has ended, with its runs, lessons and report.

    Raises:
        NotFound: No such evaluation
        Conflict: It hasn't ended
    """
    store = ctx.run_store()
    with store.transaction():
        store.refresh()
        if _find(store, evaluation_id)["status"] in ACTIVE:
            raise Conflict("Cancel the evaluation first")
        part = _part(store, evaluation_id)
        for collection in part.list_collections():
            part.drop_collection(collection)
        store.delete(EVALUATIONS_COLLECTION, {"evaluation_id": evaluation_id})
    return Deleted(deleted=True)


async def execute_evaluation(ctx: "AppContext", job: Record) -> None:
    """Work on an evaluation's job until it ends or, if the worker stops or loses the job, the
    run in progress is done: the next worker goes on from there."""
    stop = threading.Event()
    try:
        await asyncio.to_thread(_work, ctx, job, stop)
    finally:
        stop.set()


def _work(ctx: "AppContext", job: Record, stop: threading.Event) -> None:
    store, evaluation_id = ctx.run_store(), job["run_id"]
    key = {"evaluation_id": evaluation_id}

    def own() -> Optional[Record]:
        """The evaluation, unless it has ended or another job goes on with it."""
        found = store.find_one(EVALUATIONS_COLLECTION, key)
        if stop.is_set() or found is None or found["status"] not in ACTIVE:
            return None
        if found["job_id"] != job["job_id"]:
            return None
        # Nor once the lease was over and another worker claimed the same job
        claim = store.find_one(JOBS_COLLECTION, {"job_id": job["job_id"]}) or {}
        same = all(claim.get(k) == job.get(k) for k in ("status", HOLDER, TOKEN))
        return found if same else None

    def check() -> None:
        if own() is None:
            raise Conflict("Another worker goes on with this evaluation, or it has ended")

    def update(**changes: Any) -> bool:
        """Record how it goes; whether to go on."""
        with store.transaction():
            store.refresh()
            found = own()
            if found is None:
                return False
            store.update_one(EVALUATIONS_COLLECTION, key, changes)
            return not found.get("cancelled")

    if not update(status=RUNNING):
        update(status=CANCELLED, finished_at=_now())
        return
    evaluation, error, status = None, None, SUCCEEDED
    try:
        ctx.refresh_settings()
        evaluation = _open(ctx, store, _find(store, evaluation_id), check)
        with _apart_from_the_logs():
            for done, _, doing in evaluation.run():
                if not update(done=done, doing=doing):
                    status = CANCELLED
                    break
    except Exception as e:  # shown with the evaluation, which can go on later
        status, error = FAILED, e.message if isinstance(e, ApplicationError) else str(e)
    report = evaluation.report() if evaluation is not None else None
    if report and status == SUCCEEDED and report["runs"]["done"] < report["runs"]["expected"]:
        missing = report["runs"]["expected"] - report["runs"]["done"]
        status, error = FAILED, f"{missing} runs got no answer from the model"
    ended = {"status": status, "error": error, "doing": None, "finished_at": _now()}
    update(**ended, **({"report": report} if report else {}))


@contextmanager
def _apart_from_the_logs() -> Iterator[None]:
    """A block whose runs are in no project's logs: they would lead to runs that it hasn't."""
    token = current_project.set(None)
    try:
        yield
    finally:
        current_project.reset(token)


def _open(
    ctx: "AppContext",
    store: NoSQLEngine,
    found: Record,
    check: Callable[[], None] = lambda: None,
) -> Evaluation:
    """The evaluation of a record, as far as it is."""
    if ctx.llm_client is None:
        raise Unavailable("No model is configured: set the base URL and the model in the settings")
    chosen: List[CaseSet] = load_case_sets(BUNDLED_CASES, found["cases"])
    part = _part(store, found["evaluation_id"], check)
    server = ctx.settings.base_url
    evaluation = ImprovementEvaluation if found.get("kind") == IMPROVEMENTS else Evaluation
    return evaluation(part, chosen, ctx.llm_client, found["model"], found["repeat"], server)


def _part(
    store: NoSQLEngine, evaluation_id: str, check: Callable[[], None] = lambda: None
) -> PartOfStore:
    return PartOfStore(store, f"{evaluation_id}/", check)


def _find(store: NoSQLEngine, evaluation_id: str) -> Record:
    found = store.find_one(EVALUATIONS_COLLECTION, {"evaluation_id": evaluation_id})
    if found is None:
        raise NotFound("No such evaluation")
    return found


def _check_none_active(store: NoSQLEngine) -> None:
    if store.find_one(EVALUATIONS_COLLECTION, {"status": {"$in": list(ACTIVE)}}):
        raise Conflict("Another evaluation hasn't ended: wait for it, or cancel it")


def _check_starter(ctx: "AppContext") -> None:
    """Raise unless the caller of a request still may start evaluations."""
    if (again := caller().again) is not None:
        again().check("start_evaluation", ctx.group)


def _started(ctx: "AppContext", evaluation_id: str) -> None:
    """Have this process's worker, if it runs one, look for the job now."""
    try:
        _check_starter(ctx)  # once more, now that whoever ends the login finds it
    except Exception:
        _stop(ctx.run_store(), evaluation_id)
        raise
    if ctx.own_runs is not None:
        ctx.own_runs.add(evaluation_id)
    if ctx.run_worker:
        ctx.worker().wake()


def _item(found: Record) -> EvaluationItem:
    fields = {name: found.get(name) for name in EvaluationItem.model_fields}
    fields["kind"] = found.get("kind", LESSONS)  # the only kind at first, so not recorded
    cancelling = bool(found.get("cancelled")) and found["status"] in ACTIVE
    title = (found.get("report") or {}).get("title")
    return EvaluationItem.model_validate({**fields, "cancelling": cancelling, "title": title})


def _now() -> str:
    return datetime.now(UTC).isoformat()
