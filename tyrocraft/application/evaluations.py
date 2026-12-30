"""Evaluation use cases: start, follow, cancel, continue, read and delete the project's
evaluations of the bundled cases (:mod:`~tyrocraft.application.evaluation`).

An evaluation is a job of the project's workers, one at a time. Its runs, lessons and results
are in the project's store, but in collections of their own (:class:`PartOfStore`), so they
appear in none of the project's lists, analytics and lessons.
"""

import asyncio
import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ContextManager, Dict, List, Optional

from ..core.nosql_engine import NoSQLEngine
from ..runtime.worker import JobQueue
from .errors import ApplicationError, Conflict, Invalid, NotFound, Unavailable
from .evaluation import (
    BUNDLED_CASES,
    DEFAULT_REPEAT,
    CaseSet,
    Evaluation,
    as_markdown,
    load_case_sets,
    most_runs,
)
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


class PartOfStore(NoSQLEngine):
    """Collections of a store that only this part of it sees: their names have a prefix."""

    def __init__(self, whole: NoSQLEngine, prefix: str):
        self.whole, self.prefix = whole, prefix

    def _of(self, collection: str) -> str:
        return f"{self.prefix}{collection}"

    def insert(self, collection: str, document: Record) -> str:
        return self.whole.insert(self._of(collection), document)

    def insert_many(
        self, collection: str, documents: List[Record], keep_metadata: bool = False
    ) -> List[str]:
        return self.whole.insert_many(self._of(collection), documents, keep_metadata)

    def find(
        self,
        collection: str,
        query: Optional[Record] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None,
    ) -> List[Record]:
        return self.whole.find(self._of(collection), query, limit, skip)

    def find_one(self, collection: str, query: Record) -> Optional[Record]:
        return self.whole.find_one(self._of(collection), query)

    def update(self, collection: str, query: Record, update_data: Record) -> int:
        return self.whole.update(self._of(collection), query, update_data)

    def update_one(self, collection: str, query: Record, update_data: Record) -> bool:
        return self.whole.update_one(self._of(collection), query, update_data)

    def delete(self, collection: str, query: Record) -> int:
        return self.whole.delete(self._of(collection), query)

    def delete_one(self, collection: str, query: Record) -> bool:
        return self.whole.delete_one(self._of(collection), query)

    def count(self, collection: str, query: Optional[Record] = None) -> int:
        return self.whole.count(self._of(collection), query)

    def drop_collection(self, collection: str) -> bool:
        return self.whole.drop_collection(self._of(collection))

    def list_collections(self) -> List[str]:
        own = (c for c in self.whole.list_collections() if c.startswith(self.prefix))
        return [name[len(self.prefix) :] for name in own]

    def transaction(self) -> ContextManager[Any]:
        return self.whole.transaction()

    def snapshot(self) -> Optional[ContextManager[Any]]:
        return self.whole.snapshot()

    def undone(self, error: BaseException) -> bool:
        return self.whole.undone(error)

    def refresh(self) -> None:
        self.whole.refresh()

    def close(self) -> None:
        """The whole store stays open: others use it."""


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
    if cases is not None and not cases:
        raise Invalid("Choose at least one of the cases")
    chosen = load_case_sets(BUNDLED_CASES, cases or ())
    total = most_runs(chosen, repeat)
    if runs != total:
        raise Invalid(f"This evaluation takes up to {total} runs: confirm that with runs={total}")
    evaluation_id = f"evaluation-{uuid.uuid4().hex}"
    store = ctx.run_store()
    with store.transaction():
        store.refresh()
        _check_none_active(store)
        record: Record = {
            "evaluation_id": evaluation_id,
            "status": QUEUED,
            "created_at": _now(),
            "started_by": caller().name,
            "model": model,
            "cases": [each.name for each in chosen],
            "repeat": repeat,
            "done": 0,
            "total": total,
        }
        store.insert(EVALUATIONS_COLLECTION, record)
        JobQueue(store).enqueue(evaluation_id, JOB_KIND, {})
    _work_on(ctx, evaluation_id)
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
        changes = {"status": QUEUED, "error": None, "cancelled": None, "finished_at": None}
        store.update_one(EVALUATIONS_COLLECTION, {"evaluation_id": evaluation_id}, changes)
        JobQueue(store).enqueue(evaluation_id, JOB_KIND, {})
    _work_on(ctx, evaluation_id)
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
        if found["status"] not in ACTIVE:
            raise Conflict(f"The evaluation has ended already: {found['status']}")
        changes: Record = {"cancelled": True}
        # Nobody works on it, also after a worker that couldn't record its end
        if found["status"] == QUEUED or not JobQueue(store).pending(evaluation_id):
            changes = {**changes, "status": CANCELLED, "finished_at": _now()}
        store.update_one(EVALUATIONS_COLLECTION, {"evaluation_id": evaluation_id}, changes)
    return _item({**found, **changes})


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
        await asyncio.to_thread(_work, ctx, job["run_id"], stop)
    finally:
        stop.set()


def _work(ctx: "AppContext", evaluation_id: str, stop: threading.Event) -> None:
    store = ctx.run_store()
    key = {"evaluation_id": evaluation_id}

    def update(**changes: Any) -> bool:
        """Record how it goes, unless it was given to another worker, or has ended."""
        with store.transaction():
            store.refresh()
            found = store.find_one(EVALUATIONS_COLLECTION, key)
            if stop.is_set() or found is None or found["status"] not in ACTIVE:
                return False
            store.update_one(EVALUATIONS_COLLECTION, key, changes)
            return not found.get("cancelled")

    if not update(status=RUNNING):
        update(status=CANCELLED, finished_at=_now())
        return
    evaluation, error, status = None, None, SUCCEEDED
    try:
        ctx.refresh_settings()
        evaluation = _open(ctx, store, _find(store, evaluation_id))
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


def _open(ctx: "AppContext", store: NoSQLEngine, found: Record) -> Evaluation:
    """The evaluation of a record, as far as it is."""
    if ctx.llm_client is None:
        raise Unavailable("No model is configured: set the base URL and the model in the settings")
    chosen: List[CaseSet] = load_case_sets(BUNDLED_CASES, found["cases"])
    part = _part(store, found["evaluation_id"])
    server = ctx.settings.base_url
    return Evaluation(part, chosen, ctx.llm_client, found["model"], found["repeat"], server)


def _part(store: NoSQLEngine, evaluation_id: str) -> PartOfStore:
    return PartOfStore(store, f"{evaluation_id}/")


def _find(store: NoSQLEngine, evaluation_id: str) -> Record:
    found = store.find_one(EVALUATIONS_COLLECTION, {"evaluation_id": evaluation_id})
    if found is None:
        raise NotFound("No such evaluation")
    return found


def _check_none_active(store: NoSQLEngine) -> None:
    if store.find_one(EVALUATIONS_COLLECTION, {"status": {"$in": list(ACTIVE)}}):
        raise Conflict("Another evaluation hasn't ended: wait for it, or cancel it")


def _work_on(ctx: "AppContext", evaluation_id: str) -> None:
    """Have this process's worker, if it runs one, look for the job now."""
    if ctx.own_runs is not None:
        ctx.own_runs.add(evaluation_id)
    if ctx.run_worker:
        ctx.worker().wake()


def _item(found: Record) -> EvaluationItem:
    fields = {name: found.get(name) for name in EvaluationItem.model_fields}
    cancelling = bool(found.get("cancelled")) and found["status"] in ACTIVE
    title = (found.get("report") or {}).get("title")
    return EvaluationItem.model_validate({**fields, "cancelling": cancelling, "title": title})


def _now() -> str:
    return datetime.now(UTC).isoformat()
