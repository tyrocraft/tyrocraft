"""Events: the store's log of run, node and escalation changes (:mod:`agent_framework.core.events`).

Read by the API's Server-Sent Events streams (:func:`list_events`, ...) and, on
the ``Client`` protocol, page by page (:func:`events`, :func:`run_events`).
"""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, List, Optional

from ..core import events as event_log
from ..core.events import Event, events_after, last_seq
from ..core.leases import Lease, default_holder
from ..core.status_logger import ABANDONED, CANCELLED, FAILED, SUCCEEDED
from . import models
from .errors import NotFound

if TYPE_CHECKING:
    from .context import AppContext

#: Run statuses after which a run has no more events
FINISHED = frozenset({SUCCEEDED, FAILED, CANCELLED, ABANDONED})
#: How many events :func:`events` returns by default
EVENTS_LIMIT = 100
#: Days the log keeps events by default (setting ``event_retention_days``)
EVENT_RETENTION_DAYS = 30
#: The lease that lets one process at a time prune, at most every ``PRUNE_SECONDS``
PRUNE_LEASE = "event-retention"
PRUNE_SECONDS = 3600.0
#: Build record statuses after which a ``builds-workflow`` run's build has ended
_BUILD_PENDING = frozenset({"waiting", "building"})


def latest_event(ctx: "AppContext") -> int:
    """The ``seq`` of the store's latest event (0 if there is none)."""
    store = ctx.run_store()
    store.refresh()
    return last_seq(store)


def list_events(
    ctx: "AppContext", after: int = 0, run_id: Optional[str] = None, limit: Optional[int] = None
) -> List[Event]:
    """The events after ``after`` (of the run ``run_id`` if given), oldest first, at
    most ``limit``."""
    store = ctx.run_store()
    store.refresh()  # see what other processes wrote
    if last_seq(store) <= after:
        return []
    return events_after(store, after, run_id, limit)


def run_finished(ctx: "AppContext", run_id: str) -> bool:
    """Whether the run ended (no more events will follow): its status is final and
    so is its chained build's, if any (a ``builds-workflow`` run's build events
    come after the run's own end). An ``abandoned`` run builds nothing more.

    Raises:
        NotFound: No such run
    """
    from .runs import BUILDS_COLLECTION  # runs imports much more than this module

    with ctx.status() as status:
        run = status.get_run(run_id, include_nodes=False)
    if run is None:
        raise NotFound(f"No run '{run_id}'")
    if run.get("status") not in FINISHED:
        return False
    if run.get("status") == ABANDONED:
        return True
    build = ctx.run_store().find_one(BUILDS_COLLECTION, {"run_id": run_id})
    return build is None or build.get("status") not in _BUILD_PENDING


def events(ctx: "AppContext", after: int = 0, limit: int = EVENTS_LIMIT) -> models.EventPage:
    """Every run's events after the cursor ``after``, oldest first, at most ``limit``;
    pass ``next_after`` as ``after`` for the next page."""
    found = list_events(ctx, after, limit=max(1, limit))
    return models.EventPage(
        events=[models.Event.model_validate(e) for e in found],
        next_after=int(found[-1]["seq"]) if found else after,
    )


def run_events(ctx: "AppContext", run_id: str, after: int = 0) -> models.RunEventPage:
    """The run's events after the cursor ``after``, oldest first. ``finished``: the
    run has ended, so ``events`` holds all of them (follow until it is true).

    Raises:
        NotFound: No such run
    """
    finished = run_finished(ctx, run_id)  # before reading: no event is missed
    found = list_events(ctx, after, run_id)
    return models.RunEventPage(
        run_id=run_id,
        events=[models.Event.model_validate(e) for e in found],
        next_after=int(found[-1]["seq"]) if found else after,
        finished=finished,
    )


def prune_events(ctx: "AppContext", days: Optional[int] = None) -> int:
    """Delete the events older than ``days`` (default: the setting
    ``event_retention_days``, else 30), except those of runs not finished yet;
    returns how many. Numbering and cursors are unaffected. Workers and the Studio's
    scheduler leader call it through :func:`prune_events_due`.
    """
    days = days or ctx.settings.event_retention_days or EVENT_RETENTION_DAYS
    before = (datetime.now(UTC) - timedelta(days=days)).isoformat()

    def going(run_id: Optional[str]) -> bool:
        if run_id is None:
            return False
        try:
            return not run_finished(ctx, run_id)
        except NotFound:  # the run was deleted
            return False

    store = ctx.run_store()
    store.refresh()
    return event_log.prune_events(store, before, keep=going)


def prune_events_due(ctx: "AppContext", every: float = PRUNE_SECONDS) -> Optional[int]:
    """:func:`prune_events` unless some process (worker or scheduler leader) did in
    the last ``every`` seconds; how many it deleted, None if it was not due.

    Whoever takes the store's ``PRUNE_LEASE`` prunes and keeps it until it expires
    (each call is a new holder), so one process at a time prunes, at most every
    ``every`` seconds across all of them (also after a failed attempt).
    """
    lease = Lease(ctx.run_store(), PRUNE_LEASE, default_holder("pruner"), every)
    if not lease.acquire():
        return None
    return prune_events(ctx)
