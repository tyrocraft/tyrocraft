"""What the improvement workflows review, and the evidence for it."""

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ...application import improvement as improvement_uc
from ...application.errors import BadRequest
from ...application.models import (
    ImprovementEvidence,
    ImprovementReview,
    ImprovementReviewRequest,
    ImprovementTargetList,
)
from .base import Ctx, body, request_model, returns

router = APIRouter(prefix="/api/improvement", tags=["improvement"])


@router.get("/targets", **returns(ImprovementTargetList))
async def list_improvement_targets(
    ctx: Ctx,
    scope: str = Query("workflows", description="workflows, or nodes: those several share"),
    limit: int = Query(20, ge=1, description="How many targets"),
) -> ImprovementTargetList:
    """The workflows (or shared nodes) with something to improve since their last review,
    the weakest first."""
    return await run_in_threadpool(improvement_uc.list_improvement_targets, ctx, scope, limit)


@router.get("/targets/{target_id}", **returns(ImprovementEvidence))
async def improvement_evidence(target_id: str, ctx: Ctx) -> ImprovementEvidence:
    """What is known about a target's nodes, without data of the runs."""
    return await run_in_threadpool(improvement_uc.improvement_evidence, ctx, target_id)


@router.post(
    "/targets/{target_id}/review",
    **returns(ImprovementReview),
    openapi_extra=body(ImprovementReviewRequest),
)
async def record_improvement_review(
    target_id: str, request: Request, ctx: Ctx
) -> ImprovementReview:
    """Record that a target was reviewed: it is listed again once there is something new."""
    refused = BadRequest("Send a JSON object with summary")
    new = await request_model(request, ImprovementReviewRequest, refused)
    return await run_in_threadpool(
        improvement_uc.record_improvement_review, ctx, target_id, new.summary
    )
