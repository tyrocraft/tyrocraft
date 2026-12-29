"""Escalations: a workflow run waits for a person's decision (human-in-the-loop).

An escalation is created by a node that needs a person: a ``human`` task node
(see the workflow definition docs). It lists the **actions** the person may
take, each with an optional ``response_schema`` and an ``outcome`` that tells
the engine how the run continues. The node's thread then blocks in
:meth:`EscalationStore.wait` until someone resolves it, the run is cancelled,
or the escalation's own timeout passes.

The escalations live in a :class:`~tyrocraft.core.nosql_engine.NoSQLEngine`
(normally the status logger's store), so the engine, the Workflow Studio and
any other application sharing the store use the same records::

    escalations = EscalationStore(store)
    engine = WorkflowEngine(llm_client, status_logger=WorkflowStatusLogger(store),
                            escalations=escalations)
    # elsewhere, e.g. another thread or process sharing the store:
    for escalation in escalations.query(status="open"):
        escalations.resolve(escalation.escalation_id, "approve", responder="alex")

Every change is also appended to an event history that is never modified.
Resolution is idempotent: repeating it with the same ``idempotency_key``
returns the stored resolution, and any other second resolution is refused.

Check-and-write steps (claim, resolve, cancel) are atomic within one process
(under the store's lock), and across processes on a SQLite store. A TinyDB
file may only be used by one process.

A run lives only in the process that executes it. While it waits, the engine
refreshes the run's ``heartbeat_at``; :meth:`EscalationStore.mark_abandoned`
turns suspended runs without a recent heartbeat (their process died) into
``abandoned`` ones and cancels their escalations, unless a worker will resume
them (the ``resumable`` check, e.g. the run's job is not done).

A run that resumes after its worker stopped keeps the escalations its open
nodes asked (:meth:`EscalationStore.keep_for_resume`): the restarted node asks
again and gets the same escalation back (:meth:`EscalationStore.resume`), still
open or already answered, instead of a new one.
"""

import asyncio
import contextlib
import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from .events import CLAIM, STARTER, record_event, starter_of
from .nosql_engine import NoSQLEngine
from .records import Escalation, EscalationEvent, Resolution
from .schema_validator import SchemaValidator
from .status_logger import ABANDONED, DEFAULT_REDACT_KEYS, SUSPENDED, _public, _redact
from .workflow_exceptions import WorkflowCancelledError

#: Internal flag of an escalation kept for a resumed run (hidden by ``_public``)
RESUMABLE = "_resumable"
#: Internal field: the checkpoint path of the node that asked (matches kept ones, #306)
PATH = "_path"
#: Internal field: the fingerprint of each known call in ``calls``, by node ID
FINGERPRINTS = "_fingerprints"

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


class _Wakeup(threading.Event):
    """An event that also wakes tasks waiting for it (:meth:`wait_async`) on their loops."""

    def __init__(self) -> None:
        super().__init__()
        self._waiters: Set[asyncio.Future[None]] = set()

    def set(self) -> None:
        super().set()
        for waiter in list(self._waiters):
            with contextlib.suppress(RuntimeError):  # its loop has closed
                waiter.get_loop().call_soon_threadsafe(_settle, waiter)

    async def wait_async(self, seconds: float) -> None:
        """Return once the event is set, or after ``seconds``."""
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            if not self.is_set():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(seconds):
                        await waiter
        finally:
            self._waiters.discard(waiter)


def _settle(waiter: "asyncio.Future[None]") -> None:
    if not waiter.done():
        waiter.set_result(None)


# Wakes threads and tasks waiting in this process as soon as an escalation changes
_wakeups: Dict[str, _Wakeup] = {}
_wakeups_lock = threading.Lock()


def _wakeup(escalation_id: str) -> _Wakeup:
    with _wakeups_lock:
        return _wakeups.setdefault(escalation_id, _Wakeup())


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
        checks_collection: When the extra checks of the last seven days were reserved
    """

    def __init__(
        self,
        store: NoSQLEngine,
        escalations_collection: str = "workflow_escalations",
        events_collection: str = "workflow_escalation_events",
        runs_collection: str = "workflow_runs",
        redact_keys: Iterable[str] = DEFAULT_REDACT_KEYS,
        poll_seconds: float = 1.0,
        checks_collection: str = "workflow_extra_checks",
        may_claim: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
    ):
        #: The name under which a request is claimed for whom a run says (``events.CLAIM``); None:
        #: they can't answer any more. Without it, every request starts open
        self.may_claim = may_claim
        self.store = store
        self.escalations_collection = escalations_collection
        self.events_collection = events_collection
        self.runs_collection = runs_collection
        self.checks_collection = checks_collection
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
        path: Optional[str] = None,
        message: str = "",
        severity: str = "medium",
        context: Any = None,
        timeout_seconds: Optional[float] = None,
        on_timeout: Optional[str] = None,
        calls: Iterable[Dict[str, Any]] = (),
        control: bool = False,
        checked_field: Optional[str] = None,
    ) -> Escalation:
        """Open an escalation.

        Args:
            kind: What raised it (``human_task``, ...)
            title: One line for the inbox
            actions: ``{id, label, outcome, response_schema?, description?}``
                each; ``response_schema`` is a resolved JSON Schema (or None)
            run_id: The run that waits for it
            path: The asking node's checkpoint path (default: ``node_id``); a
                resumed run takes it over by path and kind (:meth:`resume`)
            context: JSON shown to the person (redacted with ``redact_keys``)
            timeout_seconds: Resolve with ``on_timeout`` after this long
            on_timeout: The action taken when the timeout passes
            calls: The tool calls that actions approve (their ``approves``), shown to
                the person: ``{node_id, server, tool, arguments}`` each, redacted like
                ``context``; ``arguments`` None: not known yet (see :meth:`use_approval`)
            control: Asked only as a random check of a condition's limit
            checked_field: The empty field for which the node rejects without asking
                (``auto_reject``): asked as a random check of that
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
        escalation_id = uuid.uuid4().hex
        calls = list(calls)
        escalation = {
            "escalation_id": escalation_id,
            "kind": kind,
            "severity": severity,
            "title": title,
            "message": message,
            "workflow_id": workflow_id,
            "version": version,
            "run_id": run_id,
            "node_id": node_id,
            "node_run_id": node_run_id,
            PATH: path or node_id,
            "context": _redact(context, self.redact_keys),
            "actions": actions,
            "calls": [_redact(call, self.redact_keys) for call in calls],
            FINGERPRINTS: {
                call["node_id"]: _fingerprint(escalation_id, call)
                for call in calls
                if call["arguments"] is not None
            },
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
            STARTER: starter_of(self.store, run_id),
            **({"control": True} if control else {}),
            **({"checked_field": checked_field} if checked_field else {}),
        }
        with self.store.transaction():
            # In one step: nobody sees it open, or is faster
            holder = self._claimed_for(run_id)
            if holder is not None:
                escalation.update(status=CLAIMED, claimed_by=holder, claimed_at=created.isoformat())
            status = escalation["status"]
            self.store.insert(self.escalations_collection, escalation)
            self._event(escalation_id, "created", None, run_id=run_id, status=status)
            if holder is not None:
                self._event(escalation_id, "claimed", holder, run_id=run_id, status=status)
        return Escalation.model_validate(_public(escalation))

    def _claimed_for(self, run_id: str) -> Optional[str]:
        if self.may_claim is None:
            return None
        run = self.store.find_one(self.runs_collection, {"run_id": run_id}) or {}
        return self.may_claim(run[CLAIM]) if run.get(CLAIM) else None

    # ------------------------------------------------------------------ read

    def get(self, escalation_id: str) -> Optional[Escalation]:
        """The escalation, or None."""
        document = self._find(escalation_id)
        return Escalation.model_validate(document) if document else None

    def _find(self, escalation_id: str) -> Optional[Dict[str, Any]]:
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
    ) -> List[Escalation]:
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
        found = [
            Escalation.model_validate(_public(e))
            for e in self.store.find(self.escalations_collection, filters or None)
        ]
        if unclaimed:
            found = [e for e in found if e.claimed_by is None]
        found.sort(key=lambda e: e.created_at or "", reverse=True)
        return found[:limit] if limit else found

    def events(self, escalation_id: str) -> List[EscalationEvent]:
        """The escalation's history, oldest first."""
        found = [
            EscalationEvent.model_validate(_public(e))
            for e in self.store.find(self.events_collection, {"escalation_id": escalation_id})
        ]
        found.sort(key=lambda e: e.at)
        return found

    # ------------------------------------------------------------------ act

    def claim(self, escalation_id: str, responder: str) -> Escalation:
        """Take an open escalation, so nobody else resolves it meanwhile.

        Claiming one you already hold changes nothing.

        Raises:
            EscalationConflict: If someone else holds it, or it is no longer active
        """
        responder = _responder(responder)
        with self.store.transaction():
            escalation = self._get(escalation_id)
            if escalation["status"] == CLAIMED and escalation["claimed_by"] == responder:
                return Escalation.model_validate(escalation)
            if escalation["status"] != OPEN:
                raise EscalationConflict(_state(escalation))
            update = {"status": CLAIMED, "claimed_by": responder, "claimed_at": _now().isoformat()}
            self._update(
                escalation_id, update, "claimed", responder, None, escalation.get("run_id")
            )
        return Escalation.model_validate({**escalation, **update})

    def release(self, escalation_id: str, responder: str) -> Escalation:
        """Give back an escalation you claimed (an open one stays as it is).

        Raises:
            EscalationConflict: If someone else holds it, or it is no longer active
        """
        responder = _responder(responder)
        with self.store.transaction():
            escalation = self._get(escalation_id)
            if escalation["status"] == OPEN:
                return Escalation.model_validate(escalation)
            if escalation["status"] != CLAIMED or escalation["claimed_by"] != responder:
                raise EscalationConflict(_state(escalation))
            update = {"status": OPEN, "claimed_by": None, "claimed_at": None}
            self._update(
                escalation_id, update, "released", responder, None, escalation.get("run_id")
            )
        return Escalation.model_validate({**escalation, **update})

    def take_over(self, escalation_id: str, responder: str, holder: Optional[str]) -> Escalation:
        """Claim an escalation that somebody else holds. ``holder``: who, as the caller last saw
        it, so that of two who take over at once the second learns who has it now.

        Raises:
            EscalationConflict: If ``holder`` doesn't hold it (any more), or it is not active
        """
        responder = _responder(responder)
        with self.store.transaction():
            escalation = self._get(escalation_id)
            if escalation["status"] not in ACTIVE or escalation["claimed_by"] != holder:
                raise EscalationConflict(_state(escalation))
            if holder == responder:
                return Escalation.model_validate(_public(escalation))
            update = {"status": CLAIMED, "claimed_by": responder, "claimed_at": _now().isoformat()}
            event, data = ("taken_over", {"from": holder}) if holder else ("claimed", None)
            self._update(escalation_id, update, event, responder, data, escalation.get("run_id"))
        return Escalation.model_validate(_public({**escalation, **update}))

    def release_claims(self, responder: str, by: str) -> int:
        """Open every escalation that ``responder`` holds, who can't answer any more."""
        with self.store.transaction():
            held = self.store.find(
                self.escalations_collection, {"claimed_by": responder, "status": CLAIMED}
            )
            for escalation in held:
                update = {"status": OPEN, "claimed_by": None, "claimed_at": None}
                self._update(
                    escalation["escalation_id"],
                    update,
                    "released",
                    by,
                    {"from": responder},
                    escalation.get("run_id"),
                )
        return len(held)

    def resolve(
        self,
        escalation_id: str,
        action: str,
        response: Any = None,
        responder: str = "",
        idempotency_key: Optional[str] = None,
    ) -> Escalation:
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
        return Escalation.model_validate(
            self._resolve(escalation_id, action, response, responder, idempotency_key)
        )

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
            held = escalation["status"] == CLAIMED and escalation["claimed_by"] != responder
            if held and status != EXPIRED:  # a timeout counts, whoever claimed it
                raise EscalationConflict(_state(escalation))
            chosen = next((a for a in escalation["actions"] if a.get("id") == action), None)
            if chosen is None:
                ids = [a.get("id") for a in escalation["actions"]]
                raise EscalationValidationError(f"Unknown action '{action}' (actions: {ids})")
            schema = chosen.get("response_schema")
            if schema is None or status == EXPIRED:  # nobody filled in the form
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

    def use_approval(
        self, run_ids: Iterable[str], approvers: Iterable[str], path: str, call: Dict[str, Any]
    ) -> Optional[Escalation]:
        """Use up a person's approval of exactly this tool call; None if there is none.

        Only the latest question of each human node counts, answered by a person (not by
        its timeout) with an action that approves the node, in the same loop iteration. An
        approval is used once, whatever becomes of the call; its history gets
        ``approval_used``.

        Args:
            run_ids: The run, and the runs it resumes
            approvers: The human nodes that can approve calls of the node
            path: The checkpoint path of the calling node
            call: ``{node_id, server, tool, arguments}``
        """
        node_id = call["node_id"]
        query = {"run_id": {"$in": list(run_ids)}, "node_id": {"$in": list(approvers)}}
        with self.store.transaction():
            latest: Dict[str, Dict[str, Any]] = {}
            asked = self.store.find(self.escalations_collection, {**query, "kind": "human_task"})
            for escalation in sorted(asked, key=lambda e: str(e["created_at"])):
                if f"{path}/".startswith(_iteration(escalation[PATH])):
                    latest[escalation[PATH]] = escalation
            for escalation in latest.values():
                escalation_id = escalation["escalation_id"]
                shown = next(
                    (c for c in escalation.get("calls") or [] if c["node_id"] == node_id), None
                )
                if (
                    shown is None
                    or shown.get("used_at")
                    or escalation["status"] != RESOLVED
                    or not _approves(escalation, node_id)
                    or escalation[FINGERPRINTS].get(node_id) != _fingerprint(escalation_id, call)
                ):
                    continue
                calls = [
                    {**c, "used_at": _now().isoformat()} if c is shown else c
                    for c in escalation["calls"]
                ]
                self.store.update(
                    self.escalations_collection, {"escalation_id": escalation_id}, {"calls": calls}
                )
                self._event(
                    escalation_id,
                    "approval_used",
                    None,
                    {"node_id": node_id},
                    escalation["run_id"],
                    RESOLVED,
                )
                return Escalation.model_validate(_public({**escalation, "calls": calls}))
        return None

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

    def keep_for_resume(self, run_id: str, node_run_ids: Iterable[str], by: str) -> int:
        """Keep the escalations of the node executions a lost worker left open for
        the resumed run (:meth:`resume`); cancel the run's other active ones.

        Cancelled escalations are not kept. Returns how many were cancelled.
        """
        with self.store.transaction():
            ids = list(node_run_ids)
            if ids:
                for escalation in self.store.find(
                    self.escalations_collection,
                    {"run_id": run_id, "node_run_id": {"$in": ids}},
                ):
                    if escalation["status"] != CANCELLED:
                        self.store.update(
                            self.escalations_collection,
                            {"escalation_id": escalation["escalation_id"]},
                            {RESUMABLE: True},
                        )
            return self._cancel_escalations(run_id, _responder(by), keep_resumable=True)

    def resume(
        self, run_id: str, path: str, kind: str, node_run_id: Optional[str]
    ) -> Optional[Escalation]:
        """Take over the oldest escalation kept for the run (:meth:`keep_for_resume`)
        that the node at the same checkpoint path asked with the same kind; None if
        there is none. Not matched by title: one built from LLM output may differ
        on the rerun.

        It now belongs to ``node_run_id`` and is no longer kept; its history
        gets ``resumed``.
        """
        query = {"run_id": run_id, PATH: path, "kind": kind}
        with self.store.transaction():
            kept = self.store.find(self.escalations_collection, {**query, RESUMABLE: True})
            if not kept:
                return None
            escalation = min(kept, key=lambda e: e["created_at"])
            update = {RESUMABLE: False, "node_run_id": node_run_id}
            self.store.update(
                self.escalations_collection,
                {"escalation_id": escalation["escalation_id"]},
                update,
            )
            self._event(
                escalation["escalation_id"], "resumed", None, None, run_id, escalation["status"]
            )
        return Escalation.model_validate(_public({**escalation, **update}))

    def was_asked(self, run_id: str, path: str, kind: str) -> bool:
        """Whether the node at this checkpoint path asked a person in this run before: before
        the run was resumed, or in an earlier attempt of the nodes around it."""
        query = {"run_id": run_id, PATH: path, "kind": kind}
        return self.store.find_one(self.escalations_collection, query) is not None

    def reserve_check(self, per_week: int, case: str) -> bool:
        """Whether one more extra check (:class:`~.decision_limits.ExtraChecks`) may be asked:
        fewer than ``per_week`` were reserved in the last seven days, or this ``case`` was.
        Reserves it, so that cases running at the same time don't exceed the number."""
        now = _now()
        with self.store.transaction():
            outdated = {"at": {"$lt": (now - timedelta(days=7)).isoformat()}}
            self.store.delete(self.checks_collection, outdated)
            if self.store.find_one(self.checks_collection, {"case": case}):
                return True
            if self.store.count(self.checks_collection) >= per_week:
                return False
            self.store.insert(self.checks_collection, {"case": case, "at": now.isoformat()})
        return True

    def drop_resumable(self, run_id: str) -> int:
        """Cancel the active escalations still kept for a finished run (its resumed
        nodes didn't ask them again) and stop keeping the others; how many were
        cancelled."""
        with self.store.transaction():
            kept = self.store.find(self.escalations_collection, {"run_id": run_id, RESUMABLE: True})
            for escalation in kept:
                self.store.update(
                    self.escalations_collection,
                    {"escalation_id": escalation["escalation_id"]},
                    {RESUMABLE: False},
                )
            active = [e for e in kept if e["status"] in ACTIVE]
            for escalation in active:
                self._update(
                    escalation["escalation_id"],
                    {"status": CANCELLED},
                    "cancelled",
                    "run",
                    None,
                    run_id,
                )
            return len(active)

    def cancel_requested(self, run_id: str) -> Optional[str]:
        """Who asked to cancel the run, or None if nobody did."""
        run = self.store.find_one(self.runs_collection, {"run_id": run_id}) or {}
        return str(run.get("cancelled_by") or "unknown") if run.get("cancel_requested") else None

    def heartbeat(self, run_id: str) -> None:
        """Record that the run's process is alive (while it waits)."""
        self.store.update(
            self.runs_collection, {"run_id": run_id}, {"heartbeat_at": _now().isoformat()}
        )

    def mark_abandoned(
        self,
        max_heartbeat_age_seconds: float = 60,
        resumable: Optional[Callable[[str], bool]] = None,
    ) -> List[str]:
        """Mark suspended runs whose process stopped (no recent heartbeat) as abandoned.

        Their active escalations are cancelled. Returns the IDs of those runs.

        Args:
            resumable: Runs for which it returns True are left alone: a worker
                will resume them (e.g. their job is not done); a workflow node's
                child run goes with the run at the top of its parent runs
        """
        cutoff = (_now() - timedelta(seconds=max_heartbeat_age_seconds)).isoformat()
        abandoned: List[str] = []
        with self.store.transaction():
            for run in self.store.find(self.runs_collection, {"status": SUSPENDED}):
                if (run.get("heartbeat_at") or run.get("started_at") or "") >= cutoff:
                    continue
                if resumable is not None and resumable(self._root_run_id(run)):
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

    def _root_run_id(self, run: Dict[str, Any]) -> str:
        """The run at the top of a run's parent runs (workflow nodes' child runs)."""
        seen = {run["run_id"]}
        while (parent_id := run.get("parent_run_id")) and parent_id not in seen:
            parent = self.store.find_one(self.runs_collection, {"run_id": parent_id})
            if parent is None:
                break
            run = parent
            seen.add(parent_id)
        return str(run["run_id"])

    # ------------------------------------------------------------------ wait

    def wait(
        self,
        escalation_id: str,
        heartbeat_seconds: Optional[float] = None,
        on_heartbeat: Optional[Callable[[], None]] = None,
        cancelled: Optional[Callable[[], Optional[str]]] = None,
    ) -> Resolution:
        """Block until the escalation is resolved; return its resolution.

        A timeout that passes resolves it with its ``on_timeout`` action
        (status ``expired``, responder ``"timeout"``).

        Args:
            heartbeat_seconds: Call ``on_heartbeat`` this often while waiting
            on_heartbeat: E.g. refresh the run's heartbeat
            cancelled: Checked on every poll: who cancelled the waiter (e.g. its
                run's attempt was lost), else None
        Raises:
            WorkflowCancelledError: If the escalation or its run is cancelled, or
                ``cancelled`` returns someone
        """
        wakeup = _wakeup(escalation_id)
        beats = [0.0]
        try:
            while True:
                wakeup.clear()
                resolution, pause = self._poll(
                    escalation_id, beats, heartbeat_seconds, on_heartbeat, cancelled
                )
                if resolution is not None:
                    return Resolution.model_validate(resolution)
                wakeup.wait(pause)
        finally:
            with _wakeups_lock:
                _wakeups.pop(escalation_id, None)

    async def wait_async(
        self,
        escalation_id: str,
        heartbeat_seconds: Optional[float] = None,
        on_heartbeat: Optional[Callable[[], None]] = None,
        cancelled: Optional[Callable[[], Optional[str]]] = None,
    ) -> Resolution:
        """:meth:`wait`, awaited: the store is read in a thread, and no thread is held
        while it waits. Cancelling the awaiting task stops the wait."""
        wakeup = _wakeup(escalation_id)
        beats = [0.0]
        try:
            while True:
                wakeup.clear()
                resolution, pause = await asyncio.to_thread(
                    self._poll, escalation_id, beats, heartbeat_seconds, on_heartbeat, cancelled
                )
                if resolution is not None:
                    return Resolution.model_validate(resolution)
                await wakeup.wait_async(pause)
        finally:
            with _wakeups_lock:
                _wakeups.pop(escalation_id, None)

    # ------------------------------------------------------------------ internals

    def _poll(
        self,
        escalation_id: str,
        beats: List[float],
        heartbeat_seconds: Optional[float],
        on_heartbeat: Optional[Callable[[], None]],
        cancelled: Optional[Callable[[], Optional[str]]],
    ) -> Tuple[Optional[Dict[str, Any]], float]:
        """One look at a waited-for escalation (see :meth:`wait`): its resolution, or
        None and how long to wait before the next look. ``beats[0]``: the last heartbeat."""
        while True:
            escalation = self._get(escalation_id)
            if escalation["status"] in (RESOLVED, EXPIRED):
                return dict(escalation["resolution"]), 0.0
            if escalation["status"] == CANCELLED:
                raise WorkflowCancelledError(
                    escalation.get("workflow_id"),
                    self.cancel_requested(escalation["run_id"]) or "abandoned",
                )
            cancelled_by = (cancelled and cancelled()) or self.cancel_requested(
                escalation["run_id"]
            )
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
                if monotonic - beats[0] >= heartbeat_seconds:
                    on_heartbeat()
                    beats[0] = monotonic
            pause = self.poll_seconds
            if timeout_at is not None:
                left = (datetime.fromisoformat(timeout_at) - now).total_seconds()
                pause = min(pause, max(left, 0.0))
            return None, pause

    def _get(self, escalation_id: str) -> Dict[str, Any]:
        escalation = self._find(escalation_id)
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

    def _cancel_escalations(self, run_id: str, by: str, keep_resumable: bool = False) -> int:
        active = self.query(status=ACTIVE, run_id=run_id)
        if keep_resumable:
            kept = self.store.find(self.escalations_collection, {"run_id": run_id, RESUMABLE: True})
            kept_ids = {e["escalation_id"] for e in kept}
            active = [e for e in active if e.escalation_id not in kept_ids]
        for escalation in active:
            self._update(
                escalation.escalation_id, {"status": CANCELLED}, "cancelled", by, None, run_id
            )
        return len(active)


def _responder(responder: Any) -> str:
    if not isinstance(responder, str) or not responder.strip():
        raise EscalationValidationError("A responder name is required")
    return responder.strip()


def _fingerprint(escalation_id: str, call: Dict[str, Any]) -> str:
    """Identifies a call without storing its redacted arguments (salted with the ID)."""
    parts = [escalation_id, *(call[key] for key in ("node_id", "server", "tool", "arguments"))]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _approves(escalation: Dict[str, Any], node_id: str) -> bool:
    """Whether the action a person took approves the node's call."""
    taken = escalation["resolution"]["action"]
    return any(
        action["id"] == taken and node_id in (action.get("approves") or [])
        for action in escalation["actions"]
    )


def _iteration(path: str) -> str:
    """The path of the innermost loop iteration a node is in, with a final ``/`` (``""``:
    none). Only an iteration's segment is a number: node IDs start with a letter."""
    segments = path.split("/")
    while segments and not segments[-1].isdigit():
        segments.pop()
    return "".join(f"{segment}/" for segment in segments)


def _state(escalation: Dict[str, Any]) -> str:
    status = escalation["status"]
    if status == CLAIMED:
        return (
            f"Escalation '{escalation['escalation_id']}' is claimed by {escalation['claimed_by']}"
        )
    return f"Escalation '{escalation['escalation_id']}' is {status}"
