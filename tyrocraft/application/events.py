"""Events: the store's log of run, node and escalation changes (:mod:`tyrocraft.core.events`).

Read by the API's Server-Sent Events streams (:func:`list_events`, ...) and, on
the ``Client`` protocol, page by page (:func:`events`, :func:`run_events`).
"""

import logging
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, List, Optional

from ..core import events as event_log
from ..core.checkpoints import CheckpointStore
from ..core.events import Event, events_after, last_seq
from ..core.status_logger import ABANDONED, CANCELLED, FAILED, SUCCEEDED
from ..runtime.leases import Lease, default_holder
from . import logs, models, uses
from .errors import NotFound
from .roles import DEFAULT_GROUP
from .visibility import for_caller

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

#: Run statuses after which a run has no more events
FINISHED = frozenset({SUCCEEDED, FAILED, CANCELLED, ABANDONED})
#: How many events :func:`events` returns by default
EVENTS_LIMIT = 100
#: Days the log keeps events by default (setting ``event_retention_days``)
EVENT_RETENTION_DAYS = 30
#: Days a run that didn't succeed can be resumed (setting ``checkpoint_retention_days``)
CHECKPOINT_RETENTION_DAYS = 30
#: The lease that lets one process at a time prune, at most every ``PRUNE_SECONDS``
PRUNE_LEASE = "event-retention"
PRUNE_SECONDS = 3600.0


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
    return events_after(for_caller(ctx, store), after, run_id, limit)


def run_finished(ctx: "AppContext", run_id: str) -> bool:
    """Whether the run ended (no more events will follow): its status is final.

    Raises:
        NotFound: No such run
    """
    with ctx.status() as status:
        run = status.get_run(run_id, include_nodes=False)
    if run is None:
        raise NotFound(f"No run '{run_id}'")
    return run.status in FINISHED


def events(ctx: "AppContext", after: int = 0, limit: int = EVENTS_LIMIT) -> models.EventPage:
    """Every run's events after the cursor ``after``, oldest first, at most ``limit``;
    pass ``next_after`` as ``after`` for the next page."""
    found = list_events(ctx, after, limit=max(1, limit))
    return models.EventPage(
        events=found,
        next_after=found[-1].seq if found else after,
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
        events=found,
        next_after=found[-1].seq if found else after,
        finished=finished,
    )


def prune_events(ctx: "AppContext", days: Optional[int] = None) -> int:
    """Delete the events older than ``days`` (default: the setting
    ``event_retention_days``, else 30), except those of runs not finished yet;
    returns how many. Numbering and cursors are unaffected. Workers and the Studio's
    scheduler leader call it through :func:`prune_events_due`.
    """
    days = days or ctx.settings.event_retention_days or EVENT_RETENTION_DAYS
    store = ctx.run_store()
    store.refresh()
    return event_log.prune_events(store, _days_ago(days), keep=partial(_going, ctx))


def _prune_checkpoints(ctx: "AppContext") -> int:
    """Delete the checkpoints of runs that ended longer ago than the setting
    ``checkpoint_retention_days`` (else 30): they can't be resumed any more;
    returns how many runs. Called through :func:`prune_events_due` too."""
    days = ctx.settings.checkpoint_retention_days or CHECKPOINT_RETENTION_DAYS
    store = ctx.run_store()
    store.refresh()
    return CheckpointStore(store).prune(_days_ago(days), keep=partial(_going, ctx))


def _prune_logs(ctx: "AppContext") -> int:
    """Delete the log records older than the setting ``log_retention_days`` (else 30),
    also those of runs still going; returns how many. Called through
    :func:`prune_events_due` too."""
    days = ctx.settings.log_retention_days or logs.LOG_RETENTION_DAYS
    return logs.prune(ctx.run_store(), _days_ago(days))


def _days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _going(ctx: "AppContext", run_id: Optional[str]) -> bool:
    """Whether the run has not ended (false for a deleted one)."""
    if run_id is None:
        return False
    try:
        return not run_finished(ctx, run_id)
    except NotFound:
        return False


def prune_events_due(ctx: "AppContext", every: float = PRUNE_SECONDS) -> Optional[int]:
    """Prune the log records, the checkpoints and the events (:func:`prune_events`) and
    optimize the store, unless some process (worker or scheduler leader) did in the
    last ``every`` seconds; how many events it deleted, None if it was not due.

    Whoever takes the store's ``PRUNE_LEASE`` prunes and keeps it until it expires
    (each call is a new holder), so one process at a time prunes, at most every
    ``every`` seconds across all of them (also after a failed attempt).
    """
    lease = Lease(ctx.run_store(), PRUNE_LEASE, default_holder("pruner"), every)
    if not lease.acquire():
        return None
    _prune_checkpoints(ctx)
    _prune_logs(ctx)
    if ctx.group == DEFAULT_GROUP:  # the users are those of all groups
        try:
            if users := ctx.access.store():
                with users.transaction():
                    uses.prune(users)
        except Exception:  # the rest is pruned all the same
            logger.exception("Where logins were used can't be pruned")
    pruned = prune_events(ctx)
    ctx.run_store().optimize()
    return pruned
