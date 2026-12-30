"""Analytics and recommendations use cases, shared by the Studio API and the CLI.

Every function takes the :class:`~tyrocraft.application.context.AppContext`
first, applies its analytics settings (``analytics_options()``,
``recommendation_options()``) and returns a model of :mod:`.models`; failures raise
:mod:`~tyrocraft.application.errors`.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..core import analytics as core
from ..core import decisions as log
from ..core import recommendations as recs
from ..core.decision_limits import extra_check_at
from ..core.escalations import PATH, EscalationStore
from ..core.status_logger import DRY_RUN_TAG, WorkflowStatusLogger
from .context import AppContext
from .errors import Conflict, Invalid, NotFound
from .models import (
    AcceptanceRate,
    AnalyticsOverview,
    DecisionList,
    ExtraCheckEstimate,
    ExtraCheckStep,
    ListedDecision,
    NodeAnalysis,
    OverviewRow,
    PromptApplied,
    Recommendation,
    RecommendationItem,
    RecommendationList,
    WorkflowAnalytics,
    WorkflowHistory,
    WorkflowRecommendations,
    dump,
)
from .prompt_uses import PromptUses
from .roles import signed
from .visibility import HIDDEN, rule
from .workflows import by_id_and_version

#: The days that the estimate of extra checks looks back
ESTIMATE_DAYS = 30


def kpis(
    ctx: AppContext,
    logger: WorkflowStatusLogger,
    workflow_id: str,
    run_id: Optional[str] = None,
    last: Optional[int] = None,
) -> WorkflowAnalytics:
    """The workflow's KPIs over its last runs, with the analytics settings, on an open logger."""
    return WorkflowAnalytics.model_validate(
        core.workflow_analytics(logger, workflow_id, run_id=run_id, **ctx.analytics_options(last))
    )


def analytics_overview(ctx: AppContext) -> AnalyticsOverview:
    """Every workflow with counted runs and its KPIs, degrading ones first.

    Each row's ``recommendations`` is how many its Inbox item holds.
    """
    with ctx.status(everything=True) as logger:  # totals: they name no run
        rows = core.analytics_overview(logger, **ctx.analytics_options())
    with ctx.status() as logger:
        items = {i.workflow_id: i for i in _inbox_items(ctx, logger)}
    for row in rows:
        item = items.get(row["workflow_id"])
        row["recommendations"] = len(item.recommendations) if item else 0
    return AnalyticsOverview(workflows=[OverviewRow.model_validate(row) for row in rows])


def workflow_analytics(
    ctx: AppContext, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
) -> WorkflowAnalytics:
    """The workflow's KPIs (all versions) over its last runs; ``run_id``: compare a run."""
    with ctx.status() as logger:
        if run_id is not None and logger.get_run(run_id, include_nodes=False) is None:
            run_id = None
    with ctx.status(everything=True) as logger:
        return kpis(ctx, logger, workflow_id, run_id, last)


def workflow_history(ctx: AppContext, workflow_id: str, last: Optional[int]) -> WorkflowHistory:
    """The workflow's KPIs over a rolling window of its last ``last`` runs (None: all)."""
    with ctx.status(everything=True) as logger:
        history = WorkflowHistory.model_validate(
            core.workflow_history(logger, workflow_id, last=last, **ctx.lessons_options())
        )
    if rule(ctx) == HIDDEN:  # the numbers, not whose run they end with
        for point in [*history.workflow, *(p for node in history.nodes for p in node.points)]:
            point.run_id = None
    return history


def node_analysis(
    ctx: AppContext, workflow_id: str, node_id: str, last: Optional[int]
) -> NodeAnalysis:
    """A node's executions compared by segment, and its top errors, and whether its lessons
    help, over ``last`` runs."""
    options = ctx.lessons_options()
    with ctx.status() as logger:
        analysis = core.node_analysis(logger, workflow_id, node_id, last, **options)
    if rule(ctx) == HIDDEN:  # like the workflow's: totals of all runs, which name none
        with ctx.status(everything=True) as logger:
            every = core.node_analysis(logger, workflow_id, node_id, last, **options)
        analysis["lessons"] = every["lessons"]
    return NodeAnalysis.model_validate(analysis)


def _definition(
    ctx: AppContext, logger: WorkflowStatusLogger, workflow_id: str
) -> Optional[Dict[str, Any]]:
    """The version of the workflow that ran last, if a listed file has it."""
    for run in logger.query(workflow_id=workflow_id, limit=1):
        entry = by_id_and_version(ctx.workflow_files()).get((workflow_id, str(run.version)))
        return entry["definition"] if entry else None
    return None


def workflow_recommendations(
    ctx: AppContext, workflow_id: str, last: Optional[int]
) -> WorkflowRecommendations:
    """The workflow's recommendations over ``last`` runs, without the dismissed ones. Those
    held back are included, but the ``item`` is as the Inbox shows it."""
    options = ctx.recommendation_options()
    with ctx.status() as logger:
        options["definition"] = _definition(ctx, logger, workflow_id)
        found = recs.recommendations(logger, workflow_id, last=last, **options)
        item = recs.recommendation_item(logger, workflow_id)
        shown = recs.without_dismissed(
            logger, workflow_id, found, item.dismissed if item else {}, last=last, **options
        )
        held = log.held_back(logger.store, workflow_id, **ctx.hold_back_options())
    listed = [Recommendation.model_validate(r) for r in shown]
    listed += (item.proposed if item else None) or []
    if any(r.replaces for r in listed):
        PromptUses(ctx).add_to(workflow_id, listed)
    return WorkflowRecommendations(
        workflow_id=workflow_id,
        last=last,
        recommendations=listed,
        dismissed=len({r["id"] for r in found} - {r["id"] for r in shown}),
        item=recs.without_held_back(item, held.get(workflow_id, ())) if item else None,
    )


def list_recommendations(ctx: AppContext, status: Optional[str] = None) -> RecommendationList:
    """The recommendations Inbox items (``status``: comma-separated) and the open count,
    without the recommendations of sources that are held back."""
    with ctx.status() as logger:
        items = _inbox_items(ctx, logger)
    listed = [i for i in items if not status or i.status in status.split(",")]
    if any(r.replaces for i in listed for r in i.recommendations):
        uses = PromptUses(ctx)
        for item in listed:
            uses.add_to(item.workflow_id, item.recommendations)
    return RecommendationList(
        items=listed,
        open_count=sum(i.status == recs.OPEN for i in items),
    )


def _inbox_items(ctx: AppContext, logger: WorkflowStatusLogger) -> List[RecommendationItem]:
    """The workflows' items without what is held back."""
    held = log.held_back(logger.store, **ctx.hold_back_options())
    return [
        recs.without_held_back(item, held.get(item.workflow_id, ()))
        for item in recs.recommendation_items(logger)
    ]


def extra_checks(ctx: AppContext) -> ExtraCheckEstimate:
    """How many cases of the last 30 days the limits of the project's workflows asked nobody
    about, by step: what the setting ``recommendation_extra_check_share`` picks from. Too
    many rather than too few: those that the random checks of a changed limit cover count too."""
    now = datetime.now(UTC)
    since = (now - timedelta(days=ESTIMATE_DAYS)).isoformat()
    found: Dict[Tuple[str, str], Tuple[Optional[str], int]] = {}
    with ctx.status(everything=True) as logger:
        recent = {"started_at": {"$gte": since}}
        runs = logger.store.find(logger.runs_collection, recent)
        dry = [run["run_id"] for run in runs if DRY_RUN_TAG in run.get("tags", ())]
        for file, entry in ctx.workflow_files().items():
            if entry["error"] is not None:
                continue
            definition = entry["definition"]
            try:
                nodes = {node["node_id"]: node for node in definition["nodes"]}
                people = {n: extra_check_at(node, nodes) for n, node in nodes.items()}
            except Exception:  # a definition that no run would accept
                logging.getLogger(__name__).warning("%s can't be read", file, exc_info=True)
                continue
            for node_id, person in people.items():
                key = (definition["workflow_id"], node_id)
                if person is not None and key not in found:  # else of another version
                    cases = _unasked(logger, *key, person, since, dry)
                    name = definition.get("workflow_name")
                    found[key] = (name if isinstance(name, str) else None, cases)
    first = min((run["started_at"] for run in runs), default=since)
    days = min(ESTIMATE_DAYS, max(7, (now - datetime.fromisoformat(first)).days + 1))
    steps = [
        ExtraCheckStep(
            workflow_id=workflow_id,
            workflow_name=name,
            node_id=node_id,
            cases_per_week=round(cases * 7 / days, 1),
        )
        for (workflow_id, node_id), (name, cases) in found.items()
        if cases
    ]
    return ExtraCheckEstimate(
        days=days,
        cases_per_week=round(sum(cases for _, cases in found.values()) * 7 / days, 1),
        steps=sorted(steps, key=lambda step: (-step.cases_per_week, step.workflow_id)),
    )


def _unasked(
    logger: WorkflowStatusLogger,
    workflow_id: str,
    node_id: str,
    person: str,
    since: str,
    dry: List[str],
) -> int:
    """How often a conditional ran without asking the ``person``, but for random checks."""
    store, escalations = logger.store, EscalationStore(logger.store).escalations_collection
    ran = {"workflow_id": workflow_id, "node_id": node_id, "started_at": {"$gte": since}}
    cases = store.count(logger.nodes_collection, ran)
    if cases and dry:
        cases -= store.count(logger.nodes_collection, {**ran, "run_id": {"$in": dry}})
    asked = store.find(
        escalations,
        {
            "workflow_id": workflow_id,
            "node_id": person,
            "kind": "human_task",
            "created_at": {"$gte": since},
        },
    )
    here = [node_id, person]
    cases -= sum(not e.get("control") and str(e.get(PATH)).split("/")[-2:] == here for e in asked)
    return max(0, cases)


def responder_name(responder: Any, proposal: bool = False) -> str:
    """``responder``, if it is a non-blank name.

    Raises:
        Invalid: Not a non-blank string
    """
    responder = signed(responder, proposal)
    if not isinstance(responder, str) or not responder.strip():
        raise Invalid("A responder name is required")
    return responder


def acknowledge(ctx: AppContext, workflow_id: str, responder: Any) -> RecommendationItem:
    """Close the workflow's Inbox item until a new recommendation comes.

    Raises:
        Invalid: No responder name
        NotFound: The workflow has no recommendations item
    """
    responder = responder_name(responder)
    with ctx.escalations() as store:
        try:
            held = log.held_back(store.store, workflow_id, **ctx.hold_back_options())
            item = recs.acknowledge_recommendations(
                WorkflowStatusLogger(store=store.store),
                workflow_id,
                responder,
                held.get(workflow_id, ()),
            )
        except KeyError:
            raise NotFound(f"No such recommendation of '{workflow_id}'") from None
    return item


def dismiss(
    ctx: AppContext,
    workflow_id: str,
    recommendation_id: str,
    responder: Any,
    value: Optional[float] = None,
) -> RecommendationItem:
    """Dismiss one recommendation until its value moves on (``value``: the one dismissed).

    Raises:
        Invalid: No responder name
        NotFound: The workflow has no such recommendation
    """
    return _decide(
        ctx, recs.dismiss_recommendation, workflow_id, recommendation_id, responder, value
    )


def mark_applied(
    ctx: AppContext,
    workflow_id: str,
    recommendation_id: str,
    responder: Any,
    value: Optional[float] = None,
) -> RecommendationItem:
    """Record that the recommended change was made, which hides the recommendation until
    later runs speak for it again (``value``: as for :func:`dismiss`, like the errors)."""
    return _decide(ctx, recs.mark_applied, workflow_id, recommendation_id, responder, value)


def apply_prompt(
    ctx: AppContext,
    workflow_id: str,
    recommendation_id: str,
    prompt_file: str,
    responder: Any,
    nodes: Optional[List[Dict[str, str]]] = None,
    overwrite: bool = False,
) -> PromptApplied:
    """Save a recommended prompt in the asset store and use it in the nodes that have the old
    one: ``nodes`` (each ``workflow_id`` and ``node_id``; default: those with the same output
    schema). Records the recommendation as applied once no node has the old prompt.

    Raises:
        Invalid: No responder name, no nodes, or a workflow to change isn't valid
        NotFound: The workflow has no such recommendation of a new prompt
        BadRequest: The assets are files, or the prompt can't be saved at that path
        Conflict: Another prompt is there and not ``overwrite`` (``used_by``: the workflow files
            that refer to it), a node to change has another prompt by now, one left out would
            change too, or a workflow pins the version of one to change
    """
    responder = responder_name(responder)
    with ctx.escalations() as store:
        item = recs.recommendation_item(WorkflowStatusLogger(store=store.store), workflow_id)
        found = [r for r in (item.recommendations if item else []) if r.id == recommendation_id]
        PromptUses(ctx).add_to(workflow_id, found)
        if not found or found[0].uses is None or found[0].system_prompt is None:
            raise NotFound(f"No such recommendation of a prompt for '{workflow_id}'")
        [recommendation], uses = found, found[0].uses
        if nodes is None:
            chosen = [u for u in uses if u.same_schema]
        else:
            keys = {(n.get("workflow_id"), n.get("node_id")) for n in nodes}
            chosen = [u for u in uses if (u.workflow_id, u.node_id) in keys]
            if len(chosen) != len(keys):
                raise Conflict("Some of these nodes don't have the old prompt any more: reload")
        if not chosen:
            raise Invalid("Choose at least one node")
        if kept := [u for u in uses if u not in chosen and u.prompt_file == prompt_file]:
            names = ", ".join(f"{u.workflow_id} / {u.node_id}" for u in kept)
            raise Conflict(f"'{prompt_file}' is also the prompt of {names}: choose another path")
        saved, files = PromptUses(ctx).replace(
            recommendation.system_prompt or "", prompt_file, chosen, overwrite, responder
        )
        PromptUses(ctx).add_to(workflow_id, [recommendation])
        if applied := not recommendation.uses:
            mark_applied(ctx, workflow_id, recommendation_id, responder)
    return PromptApplied(
        prompt_file=saved.path, revision=saved.revision, workflows=files, applied=applied
    )


def _decide(
    ctx: AppContext,
    decide: Callable[..., RecommendationItem],
    workflow_id: str,
    recommendation_id: str,
    responder: Any,
    value: Optional[float],
) -> RecommendationItem:
    responder = responder_name(responder)
    with ctx.escalations() as store:
        status = WorkflowStatusLogger(store=store.store)
        try:
            return decide(status, workflow_id, recommendation_id, responder, value)
        except KeyError:
            raise NotFound(f"No such recommendation of '{workflow_id}'") from None


def propose_recommendation(
    ctx: AppContext,
    workflow_id: str,
    node_id: str,
    kind: str,
    change: str,
    reason: str,
    proposed_by: Any,
    system_prompt: Optional[str] = None,
) -> RecommendationItem:
    """Recommend a change of a task node's system prompt or output schema, for a person to
    apply or dismiss (see :func:`~tyrocraft.core.recommendations.propose_recommendation`).

    Raises:
        NotFound: No such task node ran in the workflow
        Conflict: Another recommendation of that kind for the node waits
        Invalid: A request that doesn't fit the kind, or no name of who proposes it
    """
    proposed_by = responder_name(proposed_by, proposal=True)
    with ctx.escalations() as store:
        status = WorkflowStatusLogger(store=store.store)
        replaces = None
        if kind == "prompt":
            ran = _definition(ctx, status, workflow_id)
            replaces = PromptUses(ctx).hash_of(workflow_id, node_id, ran)
        try:
            return recs.propose_recommendation(
                status,
                workflow_id,
                node_id,
                kind,
                change,
                reason,
                proposed_by,
                system_prompt,
                replaces,
            )
        except KeyError:
            raise NotFound(f"No task node '{node_id}' ran in workflow '{workflow_id}'") from None
        except recs.RecommendationConflict as error:
            raise Conflict(str(error)) from None
        except ValueError as error:
            raise Invalid(str(error)) from None


def list_decisions(
    ctx: AppContext, workflow_id: Optional[str] = None, limit: int = 50
) -> DecisionList:
    """The newest ``limit`` decisions of people on proposed lessons, lesson changes and
    recommendations, of every workflow or one, with the ``effect`` of applied
    recommendations, and the acceptance rates of all of them, for one workflow with whether
    the source is ``held_back``."""
    with ctx.status() as logger:
        found = log.decisions(logger.store, workflow_id)
        listed = [
            ListedDecision.model_validate(
                {
                    **dump(d),
                    **(
                        {"effect": recs.applied_effect(logger, d)}
                        if d.about == log.RECOMMENDATION and d.accepted
                        else {}
                    ),
                }
            )
            for d in found[:limit]
        ]
        held: Dict[str, Set[log.Proposer]] = {}
        if workflow_id is not None:
            held = log.held_back(logger.store, workflow_id, **ctx.hold_back_options())
    keys = held.get(workflow_id or "", set())
    rates = [
        AcceptanceRate.model_validate(
            {**rate, "held_back": (rate["about"], rate["kind"], rate["source"]) in keys}
        )
        for rate in log.acceptance_rates(found)
    ]
    return DecisionList(decisions=listed, total=len(found), rates=rates)


def show_again(
    ctx: AppContext, workflow_id: str, about: str, kind: str, source: str, responder: Any
) -> DecisionList:
    """Show a source's suggestions of one kind in the Inbox again, and count the decisions on
    them afresh; the workflow's decisions as :func:`list_decisions` gives them.

    Raises:
        Invalid: No responder name
        Conflict: They are not held back in that workflow
    """
    responder = responder_name(responder)
    with ctx.escalations() as escalations:
        store = escalations.store
        with store.transaction():
            held = log.held_back(store, workflow_id, **ctx.hold_back_options())
            if (about, kind, source) not in held.get(workflow_id, ()):
                raise Conflict(f"Suggestions of '{source}' are not held back in '{workflow_id}'")
            log.show_again(store, workflow_id, (about, kind, source), responder)
    return list_decisions(ctx, workflow_id)
