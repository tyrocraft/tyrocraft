"""Evaluations of the bundled cases, for admins."""

from typing import Optional

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ...application import evaluations as evaluations_uc
from ...application.models import (
    CancelEvaluationRequest,
    ContinueEvaluationRequest,
    Deleted,
    EvaluationDetail,
    EvaluationItem,
    EvaluationList,
    StartEvaluationRequest,
)
from .base import Ctx, body, request_model, returns

router = APIRouter(prefix="/api/analytics/evaluations", tags=["evaluations"])


@router.get("", **returns(EvaluationList))
async def list_evaluations(ctx: Ctx) -> EvaluationList:
    """The evaluations, newest first, and the bundled cases to start one with."""
    return await run_in_threadpool(evaluations_uc.list_evaluations, ctx)


@router.post(
    "", **returns(EvaluationItem), status_code=201, openapi_extra=body(StartEvaluationRequest)
)
async def start_evaluation(request: Request, ctx: Ctx) -> EvaluationItem:
    """Queue an evaluation. It costs answers of the model: ``runs`` confirms how many runs."""
    new = await request_model(request, StartEvaluationRequest)
    return await run_in_threadpool(
        evaluations_uc.start_evaluation,
        ctx,
        new.runs,
        new.cases,
        new.model,
        new.repeat,
        new.kind,
    )


@router.get("/{evaluation_id}", **returns(EvaluationDetail))
async def get_evaluation(
    evaluation_id: str, ctx: Ctx, compare: Optional[str] = None
) -> EvaluationDetail:
    """An evaluation with its report; ``compare``: another one to compare it with."""
    return await run_in_threadpool(evaluations_uc.get_evaluation, ctx, evaluation_id, compare)


@router.post(
    "/{evaluation_id}/continue",
    **returns(EvaluationItem),
    openapi_extra=body(ContinueEvaluationRequest),
)
async def continue_evaluation(evaluation_id: str, request: Request, ctx: Ctx) -> EvaluationItem:
    """Queue what is missing of a failed or cancelled evaluation; ``runs`` confirms how many."""
    new = await request_model(request, ContinueEvaluationRequest)
    return await run_in_threadpool(evaluations_uc.continue_evaluation, ctx, evaluation_id, new.runs)


@router.post(
    "/{evaluation_id}/cancel",
    **returns(EvaluationItem),
    openapi_extra=body(CancelEvaluationRequest),
)
async def cancel_evaluation(evaluation_id: str, request: Request, ctx: Ctx) -> EvaluationItem:
    """Stop an evaluation after the run in progress."""
    await request_model(request, CancelEvaluationRequest)
    return await run_in_threadpool(evaluations_uc.cancel_evaluation, ctx, evaluation_id)


@router.delete("/{evaluation_id}", **returns(Deleted))
async def delete_evaluation(evaluation_id: str, ctx: Ctx) -> Deleted:
    """Delete an evaluation that has ended, with its report."""
    return await run_in_threadpool(evaluations_uc.delete_evaluation, ctx, evaluation_id)
