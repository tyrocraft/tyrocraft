"""The event log: one document per run, node and escalation state change.

Writers call :func:`record_event` inside the transaction that makes the change,
so the log and the records never disagree. Each event gets the next ``seq`` of
the store (1, 2, 3, ...; a counter document in ``events_seq``), so readers
resume after the last ``seq`` they saw (:func:`events_after`); the Studio API
streams them as Server-Sent Events. Like leases, the log is process state: a
store copy leaves it out (``nosql_engine.NOT_COPIED``) and the new store starts
its own sequence.

Retention: :func:`prune_events` deletes events older than a moment, except those
of runs that are kept (still going); the ``seq`` counter is untouched, so
numbering continues and cursors stay valid (a cursor before the pruned events
just skips them).

An event: ``{"seq", "kind" ("run" | "node" | "escalation"), "run_id",
"status", "at", ...}``; node events add ``node_run_id`` and ``node_id``, escalation
events ``escalation_id`` and ``event`` (created, claimed, released, resolved,
expired, cancelled). A cancel request is a run event with ``event``
``cancel_requested`` and ``cancelled_by`` (``status``: the run's, unchanged).
"""

import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from .nosql_engine import NoSQLEngine
from .records import Event

#: Where events live (both in nosql_engine.NOT_COPIED)
EVENTS_COLLECTION = "events"
SEQ_COLLECTION = "events_seq"


#: Internal field of runs, escalations and events: the ID of the user who started the run at the
#: top. Runs also have the name, ``started_by``. None without a login
STARTER = "_starter"
#: Its value for the runs of schedules, which are nobody's
SCHEDULE = "schedule"
#: Internal field of runs: for whom their requests are claimed, with the limits of their login
CLAIM = "_claim"
#: Internal field of runs: the ID of the personal token that whoever started them was logged in with
STARTED_WITH = "_token"
_starters: "OrderedDict[str, Tuple[Optional[str], float]]" = OrderedDict()  # of the runs last seen
_starters_guard = threading.Lock()


def starter_of(store: NoSQLEngine, run_id: str) -> Optional[str]:
    """The ID of the user who started the run (:data:`STARTER`). It is remembered, not read for
    each event; that there is none only for a moment, as runs of earlier versions may be marked."""
    with _starters_guard:
        starter, until = _starters.get(run_id, (None, 0.0))
    if starter is not None or time.monotonic() < until:
        return starter
    run = store.find_one("workflow_runs", {"run_id": run_id})
    if run is None:
        return None
    starter = run.get(STARTER)
    with _starters_guard:
        _starters[run_id] = starter, time.monotonic() + 2
        while len(_starters) > 1000:
            _starters.popitem(last=False)
    return starter


def forget_starters() -> None:
    """Read them again: runs were marked."""
    with _starters_guard:
        _starters.clear()


def record_event(
    store: NoSQLEngine, kind: str, run_id: Optional[str], status: Optional[str], **fields: Any
) -> Event:
    """Add an event with the store's next ``seq`` (in its own transaction, which
    joins the caller's); returns it."""
    with store.transaction():
        if run_id is not None and (starter := starter_of(store, run_id)):
            fields[STARTER] = starter
        seq = last_seq(store) + 1
        if seq == 1:
            store.insert(SEQ_COLLECTION, {"name": EVENTS_COLLECTION, "value": seq})
        else:
            store.update(SEQ_COLLECTION, {"name": EVENTS_COLLECTION}, {"value": seq})
        event = {
            "seq": seq,
            "kind": kind,
            "run_id": run_id,
            "status": status,
            "at": datetime.now(UTC).isoformat(),
            **fields,
        }
        store.insert(EVENTS_COLLECTION, event)
    return Event.model_validate({k: v for k, v in event.items() if not k.startswith("_")})


def last_seq(store: NoSQLEngine) -> int:
    """The ``seq`` of the latest event (0 if there is none)."""
    counter = store.find_one(SEQ_COLLECTION, {"name": EVENTS_COLLECTION})
    return int(counter["value"]) if counter else 0


def events_after(
    store: NoSQLEngine, after: int = 0, run_id: Optional[str] = None, limit: Optional[int] = None
) -> List[Event]:
    """The events with ``seq`` > ``after`` (of one run if ``run_id``), oldest first, at
    most ``limit`` (in the store query: events are inserted in ``seq`` order, as
    :func:`record_event` numbers and inserts them in one transaction)."""
    query: Dict[str, Any] = {"seq": {"$gt": after}}
    if run_id is not None:
        query = {"run_id": run_id, **query}
    found = store.find(EVENTS_COLLECTION, query, limit=limit)
    events = [
        Event.model_validate({k: v for k, v in e.items() if not k.startswith("_")}) for e in found
    ]
    return sorted(events, key=lambda e: e.seq)


def prune_events(
    store: NoSQLEngine, before: str, keep: Callable[[Optional[str]], bool] = lambda run_id: False
) -> int:
    """Delete the events recorded before ``before`` (ISO time) of every run (by ID;
    ``None``: events without a run) for which ``keep`` is false; returns how many."""
    old = {"at": {"$lt": before}}
    run_ids = {event.get("run_id") for event in store.find(EVENTS_COLLECTION, old)}
    return sum(
        store.delete(EVENTS_COLLECTION, {"run_id": run_id, **old})
        for run_id in run_ids
        if not keep(run_id)
    )
