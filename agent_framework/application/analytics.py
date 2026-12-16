"""Analytics and recommendations use cases, shared by the Studio API and the CLI.

Every function takes the :class:`~agent_framework.application.context.AppContext`
first, applies its analytics settings (``analytics_options()``,
``recommendation_options()``) and returns plain data; failures raise
:mod:`~agent_framework.application.errors`.
"""

from typing import Any, Dict, Optional

from ..core import analytics as core
from ..core import recommendations as recs
from ..core.status_logger import WorkflowStatusLogger
from .context import AppContext
from .errors import Invalid, NotFound

Record = Dict[str, Any]


def kpis(
    ctx: AppContext,
    logger: WorkflowStatusLogger,
    workflow_id: str,
    run_id: Optional[str] = None,
    last: Optional[int] = None,
) -> Record:
    """The workflow's KPIs over its last runs, with the analytics settings, on an open logger."""
    return core.workflow_analytics(
        logger, workflow_id, run_id=run_id, **ctx.analytics_options(last)
    )


def analytics_overview(ctx: AppContext) -> Record:
    """Every workflow with counted runs and its KPIs, degrading ones first.

    Each row's ``recommendations`` is how many its Inbox item holds.
    """
    with ctx.status() as logger:
        rows = core.analytics_overview(logger, **ctx.analytics_options())
        items = {i["workflow_id"]: i for i in recs.recommendation_items(logger)}
    for row in rows:
        row["recommendations"] = len(items.get(row["workflow_id"], {}).get("recommendations") or [])
    return {"workflows": rows}


def workflow_analytics(
    ctx: AppContext, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
) -> Record:
    """The workflow's KPIs (all versions) over its last runs; ``run_id``: compare a run."""
    with ctx.status() as logger:
        return kpis(ctx, logger, workflow_id, run_id, last)


def workflow_history(ctx: AppContext, workflow_id: str, last: Optional[int]) -> Record:
    """The workflow's KPIs over a rolling window of its last ``last`` runs (None: all)."""
    with ctx.status() as logger:
        return core.workflow_history(logger, workflow_id, last=last)


def node_analysis(ctx: AppContext, workflow_id: str, node_id: str, last: Optional[int]) -> Record:
    """A node's executions compared by segment, and its top errors, over ``last`` runs."""
    with ctx.status() as logger:
        return core.node_analysis(logger, workflow_id, node_id, last)


def workflow_recommendations(ctx: AppContext, workflow_id: str, last: Optional[int]) -> Record:
    """The workflow's recommendations over ``last`` runs, without the dismissed ones."""
    options = ctx.recommendation_options()
    with ctx.status() as logger:
        found = recs.recommendations(logger, workflow_id, last=last, **options)
        item = recs.recommendation_item(logger, workflow_id)
    shown = recs.without_dismissed(
        found,
        (item or {}).get("dismissed") or {},
        **({"delta": options["delta"]} if "delta" in options else {}),
    )
    return {
        "workflow_id": workflow_id,
        "last": last,
        "recommendations": shown,
        "dismissed": len(found) - len(shown),
        "item": item,
    }


def list_recommendations(ctx: AppContext, status: Optional[str] = None) -> Record:
    """The recommendations Inbox items (``status``: comma-separated) and the open count."""
    with ctx.status() as logger:
        items = recs.recommendation_items(logger, status)
        open_count = len(recs.recommendation_items(logger, recs.OPEN))
    return {"items": items, "open_count": open_count}


def responder_name(responder: Any) -> str:
    """``responder``, if it is a non-blank name.

    Raises:
        Invalid: Not a non-blank string
    """
    if not isinstance(responder, str) or not responder.strip():
        raise Invalid("A responder name is required")
    return responder


def acknowledge(ctx: AppContext, workflow_id: str, responder: Any) -> Record:
    """Close the workflow's Inbox item until a new recommendation comes.

    Raises:
        Invalid: No responder name
        NotFound: The workflow has no recommendations item
    """
    responder = responder_name(responder)
    with ctx.escalations() as store:
        try:
            return recs.acknowledge_recommendations(
                WorkflowStatusLogger(store=store.store), workflow_id, responder
            )
        except KeyError:
            raise NotFound(f"No such recommendation of '{workflow_id}'") from None


def dismiss(
    ctx: AppContext,
    workflow_id: str,
    recommendation_id: str,
    responder: Any,
    value: Optional[float] = None,
) -> Record:
    """Dismiss one recommendation until its value moves on (``value``: the one dismissed).

    Raises:
        Invalid: No responder name
        NotFound: The workflow has no such recommendation
    """
    responder = responder_name(responder)
    with ctx.escalations() as store:
        try:
            return recs.dismiss_recommendation(
                WorkflowStatusLogger(store=store.store),
                workflow_id,
                recommendation_id,
                responder,
                value,
            )
        except KeyError:
            raise NotFound(f"No such recommendation of '{workflow_id}'") from None
