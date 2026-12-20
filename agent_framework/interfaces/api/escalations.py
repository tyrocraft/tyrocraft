"""Escalations: the Inbox of human tasks."""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ...application import escalations as escalations_uc
from ...application.errors import BadRequest
from ...application.models import (
    Escalation,
    EscalationActionRequest,
    EscalationDetail,
    EscalationList,
)
from .base import Ctx, body, json_body, returns

router = APIRouter(prefix="/api", tags=["escalations"])


@router.get("/escalations", **returns(EscalationList))
async def list_escalations(
    ctx: Ctx,
    status: Optional[str] = Query(None, description="Comma-separated statuses"),
    claimed_by: Optional[str] = None,
    unclaimed: Optional[str] = Query(None, description="1: only unclaimed ones"),
    run_id: Optional[str] = None,
    limit: Optional[str] = None,
) -> Dict[str, Any]:
    """Escalations and ``open_count``; suspended runs whose process stopped are marked
    abandoned first."""
    return await run_in_threadpool(
        escalations_uc.list_escalations,
        ctx,
        status=[s for s in (status or "").split(",") if s] or None,
        run_id=run_id or None,
        claimed_by=claimed_by or None,
        unclaimed=unclaimed == "1",
        limit=int(limit) if limit and limit.isdigit() else None,
    )


@router.get("/escalations/{escalation_id}", **returns(EscalationDetail))
async def get_escalation(escalation_id: str, ctx: Ctx) -> Dict[str, Any]:
    """One escalation with its events, run and the run's graph and diagram."""
    return await run_in_threadpool(escalations_uc.get_escalation, ctx, escalation_id)


@router.post(
    "/escalations/{escalation_id}/{verb}",
    **returns(Escalation),
    openapi_extra=body(EscalationActionRequest),
)
async def act_on_escalation(
    escalation_id: str, verb: str, request: Request, ctx: Ctx
) -> Dict[str, Any]:
    """``claim``, ``release`` or ``resolve`` an escalation."""
    document = await json_body(request)
    if not isinstance(document, dict):
        raise BadRequest("Send a JSON object")
    return await run_in_threadpool(
        escalations_uc.act_on_escalation,
        ctx,
        escalation_id,
        verb,
        document.get("responder", ""),
        document.get("action", ""),
        document.get("response"),
        document.get("idempotency_key"),
    )
