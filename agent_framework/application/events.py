"""Events: the store's log of run, node and escalation changes (:mod:`agent_framework.core.events`).

Read by the API's Server-Sent Events streams; not on the ``Client`` protocol.
"""

from typing import TYPE_CHECKING, List, Optional

from ..core.events import Event, events_after, last_seq
from ..core.status_logger import ABANDONED, CANCELLED, FAILED, SUCCEEDED
from .errors import NotFound

if TYPE_CHECKING:
    from .context import AppContext

#: Run statuses after which a run has no more events
FINISHED = frozenset({SUCCEEDED, FAILED, CANCELLED, ABANDONED})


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
