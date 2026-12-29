"""Escalation use cases: list, read and act on the questions human nodes ask.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~tyrocraft.application.context.AppContext` first and returns
a model of :mod:`.models`; failures raise :mod:`~tyrocraft.application.errors`.

Reads first mark the escalations of suspended runs whose process stopped as
abandoned, so nobody answers a question no run waits for.
"""

import logging
from typing import TYPE_CHECKING, Any, List, Optional

from ..core.escalations import (
    ACTIVE,
    EscalationConflict,
    EscalationNotFound,
    EscalationStore,
    EscalationValidationError,
)
from ..runtime.worker import JobQueue
from ..visualization import input_rejected, node_status
from .errors import Conflict, Invalid, NotFound
from .models import Escalation, EscalationDetail, EscalationList, RunSummary, dump
from .roles import caller, signed
from .visibility import check_may_act, for_caller, may_act
from .workflows import by_id_and_version, diagram, graph

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

#: What :func:`act_on_escalation` can do
VERBS = ("claim", "release", "resolve", "take-over")


def _mark_abandoned(ctx: "AppContext") -> None:
    with ctx.escalations() as store:
        # runs whose process stopped while they waited, unless a worker resumes them
        store.mark_abandoned(resumable=JobQueue(store.store).pending)


def list_escalations(
    ctx: "AppContext",
    status: Optional[List[str]] = None,
    run_id: Optional[str] = None,
    claimed_by: Optional[str] = None,
    unclaimed: bool = False,
    limit: Optional[int] = None,
) -> EscalationList:
    """The matching escalations, and how many are active (``open_count``)."""
    _mark_abandoned(ctx)
    with ctx.status() as logger:
        store = EscalationStore(logger.store)
        found = store.query(
            status=status, run_id=run_id, claimed_by=claimed_by, unclaimed=unclaimed, limit=limit
        )
        open_count = len(store.query(status=ACTIVE))
    return EscalationList(escalations=found, open_count=open_count)


def get_escalation(ctx: "AppContext", escalation_id: str) -> EscalationDetail:
    """One escalation with its ``events``, ``run`` (without nodes), ``workflow_file``,
    ``graph`` and ``diagram`` (None when the workflow is not in the catalog).

    Raises:
        NotFound: No such escalation
    """
    _mark_abandoned(ctx)
    with ctx.status() as logger:
        store = EscalationStore(logger.store)
        escalation = store.get(escalation_id)
        if escalation is None:
            raise NotFound(f"No escalation '{escalation_id}'")
        stored = logger.store.find_one(
            store.escalations_collection, {"escalation_id": escalation_id}
        )
        events = store.events(escalation_id)
        run = logger.get_run(escalation.run_id)
    summary = run and RunSummary.model_validate(
        {k: v for k, v in dump(run).items() if k != "nodes"}
    )
    entry = (
        by_id_and_version(ctx.workflow_files()).get((run.workflow_id, str(run.version)))
        if run
        else None
    )
    statuses = node_status(run.nodes) if run else {}
    rejected = input_rejected(run.nodes) if run else set()
    return EscalationDetail.model_validate(
        {
            **dump(escalation),
            "events": events,
            "may_act": may_act(ctx, stored or {}),
            "run": summary,
            "workflow_file": entry["file"] if entry else None,
            "graph": graph(entry["definition"], statuses, rejected) if entry else None,
            "diagram": diagram(entry["definition"], statuses, rejected) if entry else None,
        }
    )


def act_on_escalation(
    ctx: "AppContext",
    escalation_id: str,
    verb: str,
    responder: str = "",
    action: str = "",
    response: Any = None,
    idempotency_key: Optional[str] = None,
    holder: Optional[str] = None,
) -> Escalation:
    """Claim, release or resolve an escalation; returns it as it is now. A creator can also
    ``take-over`` the claim of ``holder``, who may be away.

    ``action``, ``response`` and ``idempotency_key`` apply to ``resolve`` only;
    repeating a resolution with the same key returns the stored one.

    Raises:
        NotFound: Unknown verb or escalation
        Conflict: Its state doesn't allow this (resolved, claimed by someone else, ...)
        Forbidden: Only creators and admins take over
        Invalid: Unknown action, no responder, or a response failing the
            action's schema (``errors`` lists why)
    """
    if verb not in VERBS:
        raise NotFound(f"Unknown action '{verb}'")
    responder = signed(responder)
    try:
        with ctx.escalations() as store:
            asked = for_caller(ctx, store.store).find_one(
                store.escalations_collection, {"escalation_id": escalation_id}
            )
            if asked is None:
                raise EscalationNotFound(f"No escalation '{escalation_id}'")
            check_may_act(ctx, asked)
            if verb == "claim":
                changed = store.claim(escalation_id, responder)
            elif verb == "take-over":
                caller().check("take_over_claim", ctx.group)
                changed = store.take_over(escalation_id, responder, holder)
            elif verb == "release":
                changed = store.release(escalation_id, responder)
            else:
                changed = store.resolve(escalation_id, action, response, responder, idempotency_key)
    except EscalationNotFound as e:
        raise NotFound(str(e)) from e
    except EscalationConflict as e:
        raise Conflict(str(e)) from e
    except EscalationValidationError as e:
        raise Invalid(str(e), e.errors) from e
    did = {
        "claim": "claimed",
        "release": "released",
        "resolve": "answered",
        "take-over": "taken over",
    }[verb]
    logger.info(
        "Inbox item %s %s by %s",
        changed.title or escalation_id,
        did,
        responder,
        extra={"status_event": {"run_id": changed.run_id, "node_run_id": changed.node_run_id}},
    )
    return changed
