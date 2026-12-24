"""Improvement use cases: what to review next, the evidence, and that it was reviewed.

The prebuilt improvement workflows call them over MCP. Every use case takes the
:class:`~agent_framework.application.context.AppContext` first and returns a model of
:mod:`.models`; failures raise :mod:`~agent_framework.application.errors`. What is a
target, and what is known about it: :mod:`agent_framework.core.improvement`.
"""

from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional

from ..core.agent_memory import checked_lesson
from ..core.analytics import DRY_RUN_TAG
from ..core.improvement import Improvement, takes_part
from ..core.status_logger import WorkflowStatusLogger
from ..core.workflow_export import UnresolvedReferences, inline_references
from .context import AppContext
from .errors import Invalid, NotFound
from .models import (
    ImprovementEvidence,
    ImprovementReview,
    ImprovementTarget,
    ImprovementTargetList,
)
from .workflows import by_id_and_version


def list_improvement_targets(ctx: AppContext, limit: int = 20) -> ImprovementTargetList:
    """The workflows with something to improve since their last review, the weakest first.

    A workflow takes part if a listed file has the version it ran last, with agent memory
    on and ``global_config.memory.improve`` not off.
    """
    with ctx.status() as logger:
        found = Improvement(logger, _definitions(ctx, logger)).targets()
    return ImprovementTargetList(
        targets=[ImprovementTarget.model_validate(t) for t in found[: max(limit, 0)]],
        total=len(found),
    )


def improvement_evidence(ctx: AppContext, target_id: str) -> ImprovementEvidence:
    """What is known about a target's nodes: prompt, output schema, rates, errors, lessons
    and earlier decisions; no data of the runs.

    Raises:
        NotFound: No such target, or it takes no part
    """
    with ctx.status() as logger, _known(target_id):
        definitions = _definitions(ctx, logger, inline=target_id)
        nodes = Improvement(logger, definitions).evidence(target_id)
    return ImprovementEvidence(target_id=target_id, nodes=nodes)


def record_improvement_review(ctx: AppContext, target_id: str, summary: str) -> ImprovementReview:
    """Record that a target was reviewed: it is listed again once there is something new.

    Raises:
        NotFound: No such target, or it takes no part
        Invalid: An empty or too long summary
    """
    try:
        summary = checked_lesson(summary, "summary")
    except ValueError as error:
        raise Invalid(str(error)) from None
    status = WorkflowStatusLogger(store=ctx.run_store())
    with _known(target_id):
        review = Improvement(status, _definitions(ctx, status)).reviewed(target_id, summary)
    return ImprovementReview.model_validate(review)


@contextmanager
def _known(target_id: str) -> Iterator[None]:
    try:
        yield
    except KeyError:
        raise NotFound(f"No improvement target '{target_id}'") from None


def _definitions(
    ctx: AppContext, status: WorkflowStatusLogger, inline: Optional[str] = None
) -> Dict[str, Dict[str, Any]]:
    """The version each workflow ran last, if a listed file has it and it takes part;
    ``inline``: with prompts and schemas of the target's workflows in place."""
    ran: Dict[str, Any] = {}
    for run in status.store.find(status.runs_collection, {}):
        latest = ran.get(run["workflow_id"])
        if DRY_RUN_TAG in (run.get("tags") or []):
            continue
        if latest is None or run["started_at"] > latest["started_at"]:
            ran[run["workflow_id"]] = run
    files = by_id_and_version(ctx.workflow_files())
    found = {}
    for workflow_id, run in ran.items():
        entry = files.get((workflow_id, str(run.get("version"))))
        if entry is not None and takes_part(entry["definition"]):
            found[workflow_id] = entry["definition"]
    if inline is not None:
        assets = ctx.catalog()
        for workflow_id in found:
            if inline == f"workflow:{workflow_id}":
                try:
                    found[workflow_id] = inline_references(
                        found[workflow_id], ctx.schema_loader(assets), ctx.prompt_loader(assets)
                    )
                except UnresolvedReferences as error:
                    raise Invalid("Some references can't be resolved", error.missing) from None
    return found
