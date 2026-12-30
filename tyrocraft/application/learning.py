"""What a project's own runs say about learning: do lessons and improvements help, and do
people agree with the suggestions?

The answers come from real runs, so they are weaker than those of an
:mod:`~tyrocraft.application.evaluation`: inputs change, and nobody knows the right answers.
By default the report is made to be shared: no names, prompts, lessons or data.
"""

import json
import logging
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence

from .. import __version__
from ..core import analytics, decisions
from ..core import recommendations as recs
from ..core.lessons_effect import (
    HARM,
    HELP,
    NO_DIFFERENCE,
    NOT_ENOUGH,
    newcombe_interval,
    verdict,
    z_score,
)
from ..core.records import Decision
from ..core.status_logger import WorkflowStatusLogger
from .context import AppContext
from .models import LearningReport

Record = Dict[str, Any]

logger = logging.getLogger(__name__)

#: What makes a project count as proof that learning is ready (#42)
GOAL_WEEKS, GOAL_DECISIONS, GOAL_ACCEPTED = 8, 20, 0.5
#: The source of the scheduled improvement's suggestions, unless its input says otherwise
IMPROVEMENT = f"{decisions.MCP}:improvement"
#: Whose suggestions they were, without the names that MCP clients give themselves
SOURCES = {
    decisions.RULES: "Rules",
    IMPROVEMENT: "Scheduled improvement",
    decisions.MCP: "Other assistants",
    decisions.PERSON: "People",
}
#: Recommendations that should make more first answers valid
_FOR_ANSWERS = {"error", "model", "capping", "lessons", "change", "prompt", "schema"}
BETTER, WORSE, SIMILAR, TOO_EARLY, OTHER = "better", "worse", "similar", "too_early", "other"
_EFFECTS = {HELP: BETTER, HARM: WORSE, NO_DIFFERENCE: SIMILAR, NOT_ENOUGH: TOO_EARLY}
_WORKFLOWS = Path(__file__).resolve().parent.parent / "workflows"


def learning_report(ctx: AppContext, names: bool = False) -> LearningReport:
    """How long the project has used learning, whether lessons and applied improvements help,
    and what people decided; ``names``: also for each workflow, by its ID."""
    options = ctx.lessons_options()
    with ctx.status(everything=True) as status:  # totals, whoever asks
        found = _report(status, options, names)
    return LearningReport.model_validate({**found, "markdown": _as_markdown(found)})


def _bundled() -> FrozenSet[str]:
    """The framework's own workflows: running them is no use of learning."""
    files = _WORKFLOWS.glob("*.json")
    return frozenset(json.loads(f.read_text(encoding="utf-8"))["workflow_id"] for f in files)


def _report(status: WorkflowStatusLogger, options: Record, names: bool) -> Record:
    thresholds = {
        "delta": options.get("delta", analytics.DEFAULT_DELTA),
        "min_executions": options.get("min_executions", analytics.DEFAULT_MIN_EXECUTIONS),
        "certainty": options.get("certainty", analytics.DEFAULT_CERTAINTY),
    }
    own = _bundled()
    ids = set(status.store.distinct(status.runs_collection, "workflow_id")) - own
    used: Dict[str, List[Record]] = {}  # the executions that had memory, by workflow
    for workflow_id in sorted(ids):
        runs = analytics.last_runs(status, workflow_id, None)
        nodes = analytics.node_executions(status, runs)
        if broken := sum(not n.get("node_id") for n in nodes):
            logger.warning("%d executions of %s have no node ID: left out", broken, workflow_id)
        with_memory = [n for n in nodes if isinstance(n.get("memory"), dict) and n.get("node_id")]
        if with_memory:
            # Steps of different workflows may have the same ID
            used[workflow_id] = [
                {**n, "node_id": f"{workflow_id}/{n['node_id']}"} for n in with_memory
            ]
    everything = [n for nodes in used.values() for n in nodes]
    decided = [d for d in decisions.decisions(status.store) if d.workflow_id not in own]
    usage = _usage(everything)
    accepted = _accepted(decided)
    report: Record = {
        "reported_at": datetime.now(UTC).isoformat(),
        "version": __version__,
        "usage": {**usage, "workflows": len(used)},
        "lessons": _lessons(everything, thresholds),
        "improvements": _improvements(status, decided, thresholds),
        "decisions": accepted,
        "criteria": _criteria(usage["weeks"], accepted),
        "workflows": None,
    }
    if names:
        report["workflows"] = [
            {
                "workflow_id": workflow_id,
                "weeks": _usage(nodes)["weeks"],
                "lessons": _lessons(nodes, thresholds),
                "decisions": sum(d.workflow_id == workflow_id for d in decided),
            }
            for workflow_id, nodes in used.items()
        ]
    return report


def _usage(executions: Sequence[Record]) -> Record:
    """Calendar weeks (UTC) in which steps ran with agent memory."""
    utc = sorted(t for n in executions if (t := _started(n)) is not None)
    return {
        "weeks": len({t.isocalendar()[:2] for t in utc}),
        "first": utc[0].date().isoformat() if utc else None,
        "last": utc[-1].date().isoformat() if utc else None,
        "executions": len(executions),
        "runs": len({n["run_id"] for n in executions}),
    }


def _started(node: Record) -> Optional[datetime]:
    """When an execution started, in UTC (the store's times without a zone are)."""
    try:
        at = datetime.fromisoformat(node["started_at"])
    except (KeyError, TypeError, ValueError):
        logger.warning("Execution %s has no valid start: no week of use", node.get("node_run_id"))
        return None
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _lessons(executions: List[Record], thresholds: Record) -> Record:
    """Whether lessons help, without the names of steps that the whole answer may have."""
    return analytics.lessons_answer(executions, **thresholds, limited=False, name_steps=False)


def _improvements(
    status: WorkflowStatusLogger, decided: Sequence[Decision], thresholds: Record
) -> Record:
    """What came of the applied recommendations: how many did better, worse, ..."""
    counts = dict.fromkeys((BETTER, WORSE, SIMILAR, TOO_EARLY, OTHER), 0)
    applied = [d for d in decided if d.about == decisions.RECOMMENDATION and d.accepted]
    for decision in applied:
        if decision.kind in _FOR_ANSWERS:
            counts[_effect(recs.applied_effect(status, decision), thresholds)] += 1
        else:
            counts[OTHER] += 1
    return {"applied": len(applied), **counts}


def _effect(effect: Record, thresholds: Record) -> str:
    after, before = effect["after"], effect["before"]
    if min(after["answered"], before["answered"]) < thresholds["min_executions"]:
        return TOO_EARLY
    if after["first_pass_rate"] is None or before["first_pass_rate"] is None:
        return TOO_EARLY
    low, high = newcombe_interval(
        after["first_pass_rate"],
        after["answered"],
        before["first_pass_rate"],
        before["answered"],
        z_score(thresholds["certainty"]),
    )
    return _EFFECTS[verdict(low, high, thresholds["delta"])]


def _accepted(decided: Sequence[Decision]) -> List[Record]:
    """How many suggestions of each source people accepted."""
    groups: Dict[str, List[bool]] = defaultdict(list)
    for decision in decided:
        source = decision.source if decision.source in SOURCES else decisions.MCP
        groups[source].append(decision.accepted)
    return [
        {
            "source": source,
            "title": title,
            "decisions": len(groups[source]),
            "accepted": sum(groups[source]),
            "rate": sum(groups[source]) / len(groups[source]) if groups[source] else None,
        }
        for source, title in SOURCES.items()
    ]


def _criteria(weeks: int, accepted: List[Record]) -> List[Record]:
    """Which criteria this project meets; ``met`` is None for what no store can tell."""
    [improvement] = [a for a in accepted if a["source"] == IMPROVEMENT]
    count, rate = improvement["decisions"], improvement["rate"]
    share = "" if rate is None else f", {rate:.0%} accepted"
    return [
        {
            "text": f"Learning used in at least {GOAL_WEEKS} weeks",
            "value": f"{weeks}",
            "met": weeks >= GOAL_WEEKS,
        },
        {
            "text": f"At least {GOAL_ACCEPTED:.0%} of the scheduled improvement's suggestions "
            f"accepted, over at least {GOAL_DECISIONS} decisions",
            "value": f"{count} decisions{share}",
            "met": count >= GOAL_DECISIONS and rate is not None and rate >= GOAL_ACCEPTED,
        },
        {"text": "Three projects do so", "value": "one project can't tell", "met": None},
        {
            "text": "Lessons and improvements work under equal conditions",
            "value": "an evaluation tells",
            "met": None,
        },
    ]


def _as_markdown(report: Record) -> str:
    """The report for people, to paste somewhere."""
    usage, lessons, applied = report["usage"], report["lessons"], report["improvements"]
    lines = ["# Does learning work in this project?", ""]
    if not usage["executions"]:
        lines += [
            "**No step has run with agent memory yet**, so there is nothing to report. "
            "Dry runs and the framework's own workflows don't count.",
            "",
        ]
    lines += ["| Criterion | Now | Met |", "|---|---|---|"]
    for found in report["criteria"]:
        met = {True: "yes", False: "not yet", None: "–"}[found["met"]]
        lines.append(f"| {found['text']} | {found['value']} | {met} |")
    lines += ["", "## Do lessons help?", "", f"**{lessons['title']}.** {lessons['text']}"]
    lines += ["", "## Do improvements help?", ""]
    lines.append(
        f"{applied['applied']} recommendations were applied. First answers were then valid more "
        f"often after {applied[BETTER]}, less often after {applied[WORSE]} and about as often "
        f"after {applied[SIMILAR]}; for {applied[TOO_EARLY]} there are too few runs before or "
        f"after to tell, and {applied[OTHER]} were about something else, such as speed or limits. "
        "Before and after is weaker evidence than a control group: other things may have changed."
    )
    lines += ["", "## Do people agree?", ""]
    lines += ["| Suggestions of | Decisions | Accepted |", "|---|---|---|"]
    for a in report["decisions"]:
        rate = "–" if a["rate"] is None else f"{a['accepted']} ({a['rate']:.0%})"
        lines.append(f"| {a['title']} | {a['decisions']} | {rate} |")
    if report["workflows"]:
        lines += ["", "## Workflows", "", "| | Weeks | Lessons | Decisions |", "|---|---|---|---|"]
        for w in report["workflows"]:
            title = w["lessons"]["title"]
            lines.append(f"| {w['workflow_id']} | {w['weeks']} | {title} | {w['decisions']} |")
    span = f" from {usage['first']} to {usage['last']}" if usage["first"] else ""
    lines += [
        "",
        "## What this is based on",
        "",
        f"- {usage['executions']:,} executions of steps with memory in {usage['runs']:,} runs of "
        f"{usage['workflows']} workflows{span}, in {usage['weeks']} calendar weeks (UTC).",
        "- Only what the store still has: runs and decisions that were deleted, or are in "
        "another store, are missing.",
        "- Valid isn't correct: whether answers were good, only people can say.",
        f"- Version {report['version']}, reported {report['reported_at']}.",
    ]
    return "\n".join(lines) + "\n"
