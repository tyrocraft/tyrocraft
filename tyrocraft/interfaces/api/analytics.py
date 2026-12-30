"""Analytics and the recommendations Inbox."""

from typing import Optional

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ...application import analytics as analytics_uc
from ...application import learning as learning_uc
from ...application.errors import BadRequest, Invalid, NotFound
from ...application.models import (
    AcknowledgeRequest,
    AnalyticsOverview,
    ApplyPromptRequest,
    DecisionList,
    DismissRequest,
    ExtraCheckEstimate,
    LearningReport,
    NodeAnalysis,
    PromptApplied,
    ProposeRecommendationRequest,
    RecommendationItem,
    RecommendationList,
    ShowAgainRequest,
    WorkflowAnalytics,
    WorkflowHistory,
    WorkflowRecommendations,
    dump,
)
from .base import Ctx, body, request_model, returns

router = APIRouter(prefix="/api", tags=["analytics"])

#: ``?last=`` of the history, node analysis and recommendations: runs, or ``all``
Last = Query("200", description="How many runs (from 1), or all")


def history_range(last: str) -> Optional[int]:
    """``?last=``: a number of runs, or ``all`` (None)."""
    if last == "all":
        return None
    if last.isdigit() and int(last) >= 1:
        return int(last)
    raise BadRequest("last must be a whole number from 1, or all")


@router.get("/analytics/workflows", **returns(AnalyticsOverview))
async def analytics_overview(ctx: Ctx) -> AnalyticsOverview:
    """Every workflow with counted runs and its KPIs, degrading ones first, and how many
    recommendations its Inbox item holds."""
    return await run_in_threadpool(analytics_uc.analytics_overview, ctx)


@router.get("/analytics/workflows/{workflow_id}", **returns(WorkflowAnalytics))
async def workflow_analytics(
    workflow_id: str,
    ctx: Ctx,
    run_id: Optional[str] = None,
    last: Optional[str] = Query(None, description="How many runs (from 1); default: settings"),
) -> WorkflowAnalytics:
    """KPIs of a workflow (all versions) over its last runs; ``run_id``: compare a run."""
    if last is not None and not (last.isdigit() and int(last) >= 1):
        raise BadRequest("last must be a whole number from 1")
    return await run_in_threadpool(
        analytics_uc.workflow_analytics,
        ctx,
        workflow_id,
        run_id,
        int(last) if last is not None else None,
    )


@router.get("/analytics/workflows/{workflow_id}/history", **returns(WorkflowHistory))
async def workflow_history(workflow_id: str, ctx: Ctx, last: str = Last) -> WorkflowHistory:
    """A workflow's KPIs over a rolling window of runs."""
    return await run_in_threadpool(
        analytics_uc.workflow_history, ctx, workflow_id, history_range(last)
    )


@router.get(
    "/analytics/workflows/{workflow_id}/recommendations", **returns(WorkflowRecommendations)
)
async def workflow_recommendations(
    workflow_id: str, ctx: Ctx, last: str = Last
) -> WorkflowRecommendations:
    """The workflow's recommendations over ``?last=`` runs, without the dismissed ones."""
    return await run_in_threadpool(
        analytics_uc.workflow_recommendations, ctx, workflow_id, history_range(last)
    )


@router.get("/recommendations", **returns(RecommendationList))
async def list_recommendations(
    ctx: Ctx,
    status: Optional[str] = Query(None, description="open,acknowledged,closed"),
) -> RecommendationList:
    """The workflows' recommendations Inbox items and ``open_count``."""
    return await run_in_threadpool(analytics_uc.list_recommendations, ctx, status)


@router.post(
    "/recommendations/{workflow_id}",
    **returns(RecommendationItem),
    openapi_extra=body(ProposeRecommendationRequest),
)
async def propose_recommendation(
    workflow_id: str, request: Request, ctx: Ctx
) -> RecommendationItem:
    """Recommend a change of a node's system prompt or output schema, for a person to apply
    or dismiss."""
    refused = BadRequest(
        "Send a JSON object with node_id, kind, change, reason, proposed_by and, for some, "
        "system_prompt"
    )
    new = await request_model(request, ProposeRecommendationRequest, refused)
    return await run_in_threadpool(
        analytics_uc.propose_recommendation,
        ctx,
        workflow_id,
        new.node_id,
        new.kind,
        new.change,
        new.reason,
        new.proposed_by,
        new.system_prompt,
    )


@router.get("/analytics/learning", **returns(LearningReport))
async def learning_report(ctx: Ctx, names: bool = False) -> LearningReport:
    """Does learning work in this project? To share: ``names`` adds the workflows' IDs."""
    return await run_in_threadpool(learning_uc.learning_report, ctx, names)


@router.get("/decisions", **returns(DecisionList))
async def list_decisions(
    ctx: Ctx,
    workflow_id: Optional[str] = None,
    limit: int = Query(50, ge=1, description="How many decisions"),
) -> DecisionList:
    """What people decided on lessons and recommendations, newest first, with the effect of
    applied recommendations and the acceptance rates."""
    return await run_in_threadpool(analytics_uc.list_decisions, ctx, workflow_id, limit)


@router.post("/decisions/show-again", **returns(DecisionList), openapi_extra=body(ShowAgainRequest))
async def show_again(request: Request, ctx: Ctx) -> DecisionList:
    """Show the held back suggestions of a source in the Inbox again, and count the decisions
    on them afresh."""
    refused = BadRequest("Send a JSON object with workflow_id, about, kind, source and responder")
    new = await request_model(request, ShowAgainRequest, refused)
    return await run_in_threadpool(
        analytics_uc.show_again,
        ctx,
        new.workflow_id,
        new.about,
        new.kind,
        new.source,
        new.responder,
    )


@router.post(
    "/recommendations/{workflow_id}/apply",
    **returns(PromptApplied),
    openapi_extra=body(ApplyPromptRequest),
)
async def apply_prompt(workflow_id: str, request: Request, ctx: Ctx) -> PromptApplied:
    """Save a recommended prompt in the asset store and use it in the nodes that have the old
    one. 409 with ``used_by`` if another prompt is at that path, unless ``overwrite``."""
    new = await request_model(request, ApplyPromptRequest)
    return await run_in_threadpool(
        analytics_uc.apply_prompt,
        ctx,
        workflow_id,
        new.id,
        new.prompt_file,
        new.responder,
        None if new.nodes is None else [dump(n) for n in new.nodes],
        new.overwrite,
    )


@router.get("/extra-checks", **returns(ExtraCheckEstimate))
async def extra_checks(ctx: Ctx) -> ExtraCheckEstimate:
    """How many cases extra checks of the limits would pick from, for the Settings page."""
    return await run_in_threadpool(analytics_uc.extra_checks, ctx)


@router.post(
    "/recommendations/{workflow_id}/{verb}",
    **returns(RecommendationItem),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            AcknowledgeRequest.model_json_schema(),
                            DismissRequest.model_json_schema(),
                        ]
                    }
                }
            },
        }
    },
)
async def recommendation_action(
    workflow_id: str, verb: str, request: Request, ctx: Ctx
) -> RecommendationItem:
    """``acknowledge`` ``{"responder"}`` closes the Inbox item until a new recommendation
    comes; ``mark-applied`` ``{"responder", "id"}`` records that the change was made, ``dismiss``
    that it won't be, and hides the recommendation until its evidence moves."""
    if verb == "acknowledge":
        ack = await request_model(
            request, AcknowledgeRequest, Invalid("A responder name is required")
        )
        return await run_in_threadpool(analytics_uc.acknowledge, ctx, workflow_id, ack.responder)
    decide = {"mark-applied": analytics_uc.mark_applied, "dismiss": analytics_uc.dismiss}.get(verb)
    if decide is not None:
        new = await request_model(request, DismissRequest)
        return await run_in_threadpool(decide, ctx, workflow_id, new.id, new.responder, new.value)
    raise NotFound(f"Unknown action '{verb}'")


@router.get("/analytics/workflows/{workflow_id}/nodes/{node_id}", **returns(NodeAnalysis))
async def node_analysis(workflow_id: str, node_id: str, ctx: Ctx, last: str = Last) -> NodeAnalysis:
    """A node's executions compared by segment, and its top errors."""
    return await run_in_threadpool(
        analytics_uc.node_analysis, ctx, workflow_id, node_id, history_range(last)
    )
