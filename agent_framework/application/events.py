"""Events: the store's log of run, node and escalation changes (:mod:`agent_framework.core.events`).

Read by the API's Server-Sent Events streams (:func:`list_events`, ...) and, on
the ``Client`` protocol, page by page (:func:`events`, :func:`run_events`).
"""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ..core import events as event_log
from ..core.events import Event, events_after, last_seq
from ..core.status_logger import ABANDONED, CANCELLED, FAILED, SUCCEEDED
from .errors import NotFound

if TYPE_CHECKING:
    from .context import AppContext

#: Run statuses after which a run has no more events
FINISHED = frozenset({SUCCEEDED, FAILED, CANCELLED, ABANDONED})
#: How many events :func:`events` returns by default
EVENTS_LIMIT = 100
#: Days the log keeps events by default (setting ``event_retention_days``)
EVENT_RETENTION_DAYS = 30


def latest_event(ctx: "AppContext") -> int:
    """The ``seq`` of the store's latest event (0 if there is none)."""
    store = ctx.run_store()
    store.refresh()
    return last_seq(store)


def list_events(ctx: "AppContext", after: int = 0, run_id: Optional[str] = None) -> List[Event]:
    """The events after ``after`` (of the run ``run_id`` if given), oldest first."""
    store = ctx.run_store()
    store.refresh()  # see what other processes wrote
    if last_seq(store) <= after:
        return []
    return events_after(store, after, run_id)


def run_finished(ctx: "AppContext", run_id: str) -> bool:
    """Whether the run ended (no more events will follow).

    Raises:
        NotFound: No such run
    """
    with ctx.status() as status:
        run = status.get_run(run_id, include_nodes=False)
    if run is None:
        raise NotFound(f"No run '{run_id}'")
    return run.get("status") in FINISHED


def events(ctx: "AppContext", after: int = 0, limit: int = EVENTS_LIMIT) -> Dict[str, Any]:
    """Every run's events after the cursor ``after``, oldest first, at most ``limit``:
    ``{"events", "next_after"}``; pass ``next_after`` as ``after`` for the next page."""
    found = list_events(ctx, after)[: max(1, limit)]
    return {"events": found, "next_after": int(found[-1]["seq"]) if found else after}


def run_events(ctx: "AppContext", run_id: str, after: int = 0) -> Dict[str, Any]:
    """The run's events after the cursor ``after``, oldest first:
    ``{"run_id", "events", "next_after", "finished"}``. ``finished``: the run has
    ended, so ``events`` holds all of them (follow until it is true).

    Raises:
        NotFound: No such run
    """
    finished = run_finished(ctx, run_id)  # before reading: no event is missed
    found = list_events(ctx, after, run_id)
    return {
        "run_id": run_id,
        "events": found,
        "next_after": int(found[-1]["seq"]) if found else after,
        "finished": finished,
    }


def prune_events(ctx: "AppContext", days: Optional[int] = None) -> int:
    """Delete the events older than ``days`` (default: the setting
    ``event_retention_days``, else 30), except those of runs not finished yet;
    returns how many. Numbering and cursors are unaffected. The Studio's scheduler
    leader calls it (:class:`~agent_framework.core.schedules.Scheduler` maintenance).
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
