"""Escalations: a workflow run waits for a person's decision (human-in-the-loop).

An escalation is created by a node that needs a person: a ``human`` task node
(see the workflow definition docs). It lists the **actions** the person may
take, each with an optional ``response_schema`` and an ``outcome`` that tells
the engine how the run continues. The node's thread then blocks in
:meth:`EscalationStore.wait` until someone resolves it, the run is cancelled,
or the escalation's own timeout passes.

The escalations live in a :class:`~agent_framework.core.nosql_engine.NoSQLEngine`
(normally the status logger's store), so the engine, the Workflow Studio and
any other application sharing the store use the same records::

    escalations = EscalationStore(store)
    engine = WorkflowEngine(llm_client, status_logger=WorkflowStatusLogger(store),
                            escalations=escalations)
    # elsewhere, e.g. another thread or process sharing the store:
    for escalation in escalations.query(status="open"):
        escalations.resolve(escalation["escalation_id"], "approve", responder="alex")

Every change is also appended to an event history that is never modified.
Resolution is idempotent: repeating it with the same ``idempotency_key``
returns the stored resolution, and any other second resolution is refused.

Check-and-write steps (claim, resolve, cancel) are atomic within one process
(under the store's lock). Processes sharing a TinyDB file each check under
their own lock, so two processes resolving the same escalation at the same
instant could both pass the check; use one process to resolve per store, or
a database with atomic updates, if that matters.

A run lives only in the process that executes it. While it waits, the engine
refreshes the run's ``heartbeat_at``; :meth:`EscalationStore.mark_abandoned`
turns suspended runs without a recent heartbeat (their process died) into
``abandoned`` ones and cancels their escalations.
"""

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

from .events import record_event
from .nosql_engine import NoSQLEngine
from .schema_validator import SchemaValidator
from .status_logger import ABANDONED, DEFAULT_REDACT_KEYS, SUSPENDED, _public, _redact
from .workflow_exceptions import WorkflowCancelledError

__all__ = [
    "ACTIVE",
    "CANCELLED",
    "CLAIMED",
    "EXPIRED",
    "OPEN",
    "OUTCOMES",
    "RESOLVED",
    "SEVERITIES",
    "EscalationConflict",
    "EscalationError",
    "EscalationNotFound",
    "EscalationStore",
    "EscalationValidationError",
]

OPEN = "open"
CLAIMED = "claimed"
RESOLVED = "resolved"
CANCELLED = "cancelled"
EXPIRED = "expired"
#: Escalation statuses in which a person can still act
ACTIVE = (OPEN, CLAIMED)

#: What the engine does after an action of a human task node
OUTCOMES = ("continue", "skip", "fail")
SEVERITIES = ("low", "medium", "high", "critical")

#: Who resolves an escalation whose timeout passed (with its ``on_timeout`` action)
TIMEOUT_RESPONDER = "timeout"

# Wakes threads waiting in this process as soon as an escalation changes
_wakeups: Dict[str, threading.Event] = {}
_wakeups_lock = threading.Lock()


def _wakeup(escalation_id: str) -> threading.Event:
    with _wakeups_lock:
        return _wakeups.setdefault(escalation_id, threading.Event())


def _now() -> datetime:
    return datetime.now(UTC)


class EscalationError(Exception):
    """Base class of the errors the escalation store raises."""


class EscalationNotFound(EscalationError):
    """No escalation with this ID."""


class EscalationConflict(EscalationError):
    """The escalation's state doesn't allow this (already resolved, claimed by someone else, ...)."""


class EscalationValidationError(EscalationError):
    """An unknown action, a missing responder, or a response that fails the action's schema."""

    def __init__(self, message: str, errors: Optional[List[str]] = None):
        self.errors = errors or [message]
        super().__init__(message)


class EscalationStore:
    """Escalations and their event history in a NoSQL store.

    Args:
        store: The store (normally the status logger's, so runs and their
            escalations are together)
        escalations_collection: One document per escalation
        events_collection: One document per change of an escalation
        runs_collection: The status logger's runs (cancel requests, heartbeats)
        redact_keys: Keys whose values an escalation's ``context`` stores as
            ``"[redacted]"`` (as the status logger's payloads)
        poll_seconds: How often :meth:`wait` checks the store for changes made
            by other processes (changes made in this process wake it at once)
    """

    def __init__(
        self,
        store: NoSQLEngine,
        escalations_collection: str = "workflow_escalations",
        events_collection: str = "workflow_escalation_events",
        runs_collection: str = "workflow_runs",
        redact_keys: Iterable[str] = DEFAULT_REDACT_KEYS,
        poll_seconds: float = 1.0,
    ):
        self.store = store
        self.escalations_collection = escalations_collection
        self.events_collection = events_collection
        self.runs_collection = runs_collection
        self.redact_keys = frozenset(key.lower() for key in redact_keys)
        self.poll_seconds = poll_seconds

    # ------------------------------------------------------------------ create

    def create(
        self,
        kind: str,
        title: str,
        actions: List[Dict[str, Any]],
        *,
        run_id: str,
        workflow_id: Optional[str] = None,
        version: Optional[str] = None,
        node_id: Optional[str] = None,
        node_run_id: Optional[str] = None,
        message: str = "",
        severity: str = "medium",
        context: Any = None,
        timeout_seconds: Optional[float] = None,
        on_timeout: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Open an escalation.

        Args:
            kind: What raised it (``human_task``, ...)
            title: One line for the inbox
            actions: ``{id, label, outcome, response_schema?, description?}``
                each; ``response_schema`` is a resolved JSON Schema (or None)
            run_id: The run that waits for it
            context: JSON shown to the person (redacted with ``redact_keys``)
            timeout_seconds: Resolve with ``on_timeout`` after this long
            on_timeout: The action taken when the timeout passes
        Raises:
            ValueError: If the actions are empty or not unique, ``on_timeout``
                names no action, or a timeout has no ``on_timeout``
        """
        ids = [action.get("id") for action in actions]
        if not ids or len(set(ids)) != len(ids):
            raise ValueError(f"An escalation needs actions with unique IDs, got {ids}")
        if (timeout_seconds is None) != (on_timeout is None):
            raise ValueError("timeout_seconds and on_timeout go together")
        if on_timeout is not None and on_timeout not in ids:
            raise ValueError(f"on_timeout '{on_timeout}' is not one of the actions {ids}")
        created = _now()
        escalation = {
            "escalation_id": uuid.uuid4().hex,
            "kind": kind,
            "severity": severity,
            "title": title,
            "message": message,
            "workflow_id": workflow_id,
            "version": version,
            "run_id": run_id,
            "node_id": node_id,
            "node_run_id": node_run_id,
            "context": _redact(context, self.redact_keys),
            "actions": actions,
            "status": OPEN,
            "created_at": created.isoformat(),
            "timeout_at": (
                (created + timedelta(seconds=timeout_seconds)).isoformat()
                if timeout_seconds is not None
                else None
            ),
            "on_timeout": on_timeout,
            "claimed_by": None,
            "claimed_at": None,
            "resolution": None,
        }
        with self.store.transaction():
            self.store.insert(self.escalations_collection, escalation)
            self._event(escalation["escalation_id"], "created", None, run_id=run_id)
        return escalation

    # ------------------------------------------------------------------ read

    def get(self, escalation_id: str) -> Optional[Dict[str, Any]]:
        """The escalation, or None."""
        document = self.store.find_one(
            self.escalations_collection, {"escalation_id": escalation_id}
        )
        return _public(document) if document else None

    def query(
        self,
        status: Union[None, str, Iterable[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Escalations, most recent first.

        Args:
            status: One status or several (e.g. ``ACTIVE``)
            run_id: Only this run's
            claimed_by: Only those claimed by this responder
            unclaimed: Only those nobody claimed
        """
        filters: Dict[str, Any] = {}
        if status is not None:
            filters["status"] = status if isinstance(status, str) else {"$in": list(status)}
        if run_id is not None:
            filters["run_id"] = run_id
        if claimed_by is not None:
            filters["claimed_by"] = claimed_by
        found = [_public(e) for e in self.store.find(self.escalations_collection, filters or None)]
        if unclaimed:
            found = [e for e in found if e.get("claimed_by") is None]
        found.sort(key=lambda e: e["created_at"], reverse=True)
        return found[:limit] if limit else found

    def events(self, escalation_id: str) -> List[Dict[str, Any]]:
        """The escalation's history, oldest first."""
        found = [
            _public(e)
            for e in self.store.find(self.events_collection, {"escalation_id": escalation_id})
        ]
        found.sort(key=lambda e: e["at"])
        return found

    # ------------------------------------------------------------------ act

    def claim(self, escalation_id: str, responder: str) -> Dict[str, Any]:
        """Take an open escalation, so nobody else resolves it meanwhile.

        Claiming one you already hold changes nothing.

        Raises:
            EscalationConflict: If someone else holds it, or it is no longer active
        """
        responder = _responder(responder)
        with self.store.transaction():
            escalation = self._get(escalation_id)
            if escalation["status"] == CLAIMED and escalation["claimed_by"] == responder:
                return escalation
            if escalation["status"] != OPEN:
                raise EscalationConflict(_state(escalation))
            update = {"status": CLAIMED, "claimed_by": responder, "claimed_at": _now().isoformat()}
            self._update(
                escalation_id, update, "claimed", responder, None, escalation.get("run_id")
            )
        return {**escalation, **update}

    def release(self, escalation_id: str, responder: str) -> Dict[str, Any]:
        """Give back an escalation you claimed (an open one stays as it is).

        Raises:
            EscalationConflict: If someone else holds it, or it is no longer active
        """
        responder = _responder(responder)
        with self.store.transaction():
            escalation = self._get(escalation_id)
            if escalation["status"] == OPEN:
                return escalation
            if escalation["status"] != CLAIMED or escalation["claimed_by"] != responder:
                raise EscalationConflict(_state(escalation))
            update = {"status": OPEN, "claimed_by": None, "claimed_at": None}
            self._update(
                escalation_id, update, "released", responder, None, escalation.get("run_id")
            )
        return {**escalation, **update}

    def resolve(
        self,
        escalation_id: str,
        action: str,
        response: Any = None,
        responder: str = "",
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Take one of the escalation's actions; the waiting run continues.

        Args:
            action: The ID of one of its actions
            response: Checked against the action's ``response_schema``; ignored
                (stored as None) for an action without one
            responder: Who decided (recorded)
            idempotency_key: Repeating a resolution with the same key returns
                the stored one instead of failing
        Returns:
            The resolved escalation
        Raises:
            EscalationValidationError: Unknown action, no responder, or a
                response that fails the action's schema
            EscalationConflict: Already resolved (with another key), cancelled,
                expired, or claimed by someone else
        """
        return self._resolve(escalation_id, action, response, responder, idempotency_key)

    def _resolve(
        self,
        escalation_id: str,
        action: str,
        response: Any,
        responder: str,
        idempotency_key: Optional[str],
        status: str = RESOLVED,
    ) -> Dict[str, Any]:
        responder = _responder(responder)
        with self.store.transaction():
            escalation = self._get(escalation_id)
            resolution = escalation.get("resolution")
            if (
                resolution is not None
                and idempotency_key is not None
                and resolution.get("idempotency_key") == idempotency_key
            ):
                return escalation
            if escalation["status"] not in ACTIVE:
                raise EscalationConflict(_state(escalation))
            if escalation["status"] == CLAIMED and escalation["claimed_by"] != responder:
                raise EscalationConflict(_state(escalation))
            chosen = next((a for a in escalation["actions"] if a.get("id") == action), None)
            if chosen is None:
                ids = [a.get("id") for a in escalation["actions"]]
                raise EscalationValidationError(f"Unknown action '{action}' (actions: {ids})")
            schema = chosen.get("response_schema")
            if schema is None:
                response = None
            else:
                valid, errors = SchemaValidator.validate(response, schema)
                if not valid:
                    raise EscalationValidationError(
                        f"The response doesn't match the schema of action '{action}'", errors
                    )
            update = {
                "status": status,
                "resolution": {
                    "action": action,
                    "outcome": chosen.get("outcome"),
                    "response": response,
                    "responder": responder,
                    "resolved_at": _now().isoformat(),
                    "idempotency_key": idempotency_key,
                },
            }
            self._update(
                escalation_id,
                update,
                "expired" if status == EXPIRED else "resolved",
                responder,
                {"action": action},
                escalation.get("run_id"),
            )
        return {**escalation, **update}

    # ------------------------------------------------------------------ runs

    def cancel_run(self, run_id: str, by: str) -> int:
        """Ask a run to stop and cancel its active escalations.

        The run stops at its next node boundary, or at once if it is waiting
        here; a running engine also aborts its in-flight LLM requests and tool
        calls (``WorkflowEngine.execute_async``). Logs a ``run`` event
        ``cancel_requested`` (with the run's current status). Returns the number of
        escalations cancelled.
        """
        by = _responder(by)
        with self.store.transaction():
            self.store.update(
                self.runs_collection,
                {"run_id": run_id},
                {"cancel_requested": True, "cancelled_by": by},
            )
            run = self.store.find_one(self.runs_collection, {"run_id": run_id}) or {}
            record_event(
                self.store,
                "run",
                run_id,
                run.get("status"),
                event="cancel_requested",
                cancelled_by=by,
            )
            return self._cancel_escalations(run_id, by)

    def cancel_escalations(self, run_id: str, by: str) -> int:
        """Cancel a run's active escalations, not the run; how many."""
        with self.store.transaction():
            return self._cancel_escalations(run_id, _responder(by))

    def cancel_requested(self, run_id: str) -> Optional[str]:
        """Who asked to cancel the run, or None if nobody did."""
        run = self.store.find_one(self.runs_collection, {"run_id": run_id}) or {}
        return str(run.get("cancelled_by") or "unknown") if run.get("cancel_requested") else None

    def heartbeat(self, run_id: str) -> None:
        """Record that the run's process is alive (while it waits)."""
        self.store.update(
            self.runs_collection, {"run_id": run_id}, {"heartbeat_at": _now().isoformat()}
        )

    def mark_abandoned(self, max_heartbeat_age_seconds: float = 60) -> List[str]:
        """Mark suspended runs whose process stopped (no recent heartbeat) as abandoned.

        Their active escalations are cancelled. Returns the IDs of those runs.
        """
        cutoff = (_now() - timedelta(seconds=max_heartbeat_age_seconds)).isoformat()
        abandoned: List[str] = []
        with self.store.transaction():
            for run in self.store.find(self.runs_collection, {"status": SUSPENDED}):
                if (run.get("heartbeat_at") or run.get("started_at") or "") >= cutoff:
                    continue
                self.store.update(
                    self.runs_collection,
                    {"run_id": run["run_id"]},
                    {
                        "status": ABANDONED,
                        "finished_at": _now().isoformat(),
                        "error": "The process running it stopped while it waited",
                    },
                )
                record_event(self.store, "run", run["run_id"], ABANDONED)
                self._cancel_escalations(run["run_id"], "abandoned")
                abandoned.append(run["run_id"])
        return abandoned

    # ------------------------------------------------------------------ wait

    def wait(
        self,
        escalation_id: str,
        heartbeat_seconds: Optional[float] = None,
        on_heartbeat: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        """Block until the escalation is resolved; return its resolution.

        A timeout that passes resolves it with its ``on_timeout`` action
        (status ``expired``, responder ``"timeout"``).

        Args:
            heartbeat_seconds: Call ``on_heartbeat`` this often while waiting
            on_heartbeat: E.g. refresh the run's heartbeat
        Raises:
            WorkflowCancelledError: If the escalation or its run is cancelled
        """
        wakeup = _wakeup(escalation_id)
        last_beat = 0.0
        try:
            while True:
                wakeup.clear()
                escalation = self._get(escalation_id)
                if escalation["status"] in (RESOLVED, EXPIRED):
                    return dict(escalation["resolution"])
                if escalation["status"] == CANCELLED:
                    raise WorkflowCancelledError(
                        escalation.get("workflow_id"),
                        self.cancel_requested(escalation["run_id"]) or "abandoned",
                    )
                cancelled_by = self.cancel_requested(escalation["run_id"])
                if cancelled_by is not None:
                    raise WorkflowCancelledError(escalation.get("workflow_id"), cancelled_by)
                now = _now()
                timeout_at = escalation.get("timeout_at")
                if timeout_at is not None and now.isoformat() >= timeout_at:
                    try:
                        self._resolve(
                            escalation_id,
                            escalation["on_timeout"],
                            None,
                            TIMEOUT_RESPONDER,
                            None,
                            status=EXPIRED,
                        )
                    except EscalationError:
                        pass  # resolved meanwhile: read it on the next pass
                    continue
                if on_heartbeat is not None and heartbeat_seconds is not None:
                    monotonic = now.timestamp()
                    if monotonic - last_beat >= heartbeat_seconds:
                        on_heartbeat()
                        last_beat = monotonic
                pause = self.poll_seconds
                if timeout_at is not None:
                    left = (datetime.fromisoformat(timeout_at) - now).total_seconds()
                    pause = min(pause, max(left, 0.0))
                wakeup.wait(pause)
        finally:
            with _wakeups_lock:
                _wakeups.pop(escalation_id, None)

    # ------------------------------------------------------------------ internals

    def _get(self, escalation_id: str) -> Dict[str, Any]:
        escalation = self.get(escalation_id)
        if escalation is None:
            raise EscalationNotFound(f"No escalation '{escalation_id}'")
        return escalation

    def _update(
        self,
        escalation_id: str,
        update: Dict[str, Any],
        event: str,
        by: Optional[str],
        data: Optional[Dict[str, Any]] = None,
        run_id: Optional[str] = None,
    ) -> None:
        self.store.update(self.escalations_collection, {"escalation_id": escalation_id}, update)
        self._event(escalation_id, event, by, data, run_id, update.get("status"))
        with _wakeups_lock:
            waiting = _wakeups.get(escalation_id)
        if waiting is not None:
            waiting.set()

    def _event(
        self,
        escalation_id: str,
        event: str,
        by: Optional[str],
        data: Optional[Dict[str, Any]] = None,
        run_id: Optional[str] = None,
        status: Optional[str] = OPEN,
    ) -> None:
        """Add to the escalation's history and to the store's event log (in the caller's
        transaction)."""
        record_event(
            self.store, "escalation", run_id, status, escalation_id=escalation_id, event=event
        )
        self.store.insert(
            self.events_collection,
            {
                "escalation_id": escalation_id,
                "event": event,
                "by": by,
                "at": _now().isoformat(),
                "data": data or {},
            },
        )

    def _cancel_escalations(self, run_id: str, by: str) -> int:
        active = self.query(status=ACTIVE, run_id=run_id)
        for escalation in active:
            self._update(
                escalation["escalation_id"],
                {"status": CANCELLED},
                "cancelled",
                by,
                None,
                escalation.get("run_id"),
            )
        return len(active)


def _responder(responder: Any) -> str:
    if not isinstance(responder, str) or not responder.strip():
        raise EscalationValidationError("A responder name is required")
    return responder.strip()


def _state(escalation: Dict[str, Any]) -> str:
    status = escalation["status"]
    if status == CLAIMED:
        return (
            f"Escalation '{escalation['escalation_id']}' is claimed by {escalation['claimed_by']}"
        )
    return f"Escalation '{escalation['escalation_id']}' is {status}"
