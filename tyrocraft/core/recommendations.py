"""Recommendations: what to change in a workflow, from its recorded runs.

:func:`recommendations` applies its rules to each node's executions over the
last runs (see :func:`~tyrocraft.core.analytics.node_analysis`):

- ``error``: the same validation error (field and rule) in at least
  ``error_share`` (20%) of the node's executions, and in ``min_executions``
  of them: tighten the system prompt or the output schema for that field.
- ``model``: under otherwise equal settings, another model has a first-pass or
  failure rate better by ``delta`` than the model in use: switch to it. These rates say
  whether answers were valid, not whether they were good. With the ``definition``, it isn't
  recommended if people rejected or edited its answers more often, by ``delta`` and more
  than chance.
- ``capping``: executions whose ``max_tokens`` the token budget lowered do worse
  by ``delta`` than the others: raise the budget.
- ``lessons``: executions with lessons in their prompt do worse by half of ``delta``
  than the control group without: none for the node. It looks at the executions with the
  node's newest settings among its last :data:`LESSONS_RANGE`, whatever the number of runs,
  and its test allows for looking after every run
  (:func:`~tyrocraft.core.lessons_effect.repeated_z`).
- ``change``: the node's newest system prompt, workflow version or tool
  definitions do worse by ``delta`` than the ones before: review or revert it.
- ``tool`` (only with the ``definition``): a tool node often gets the same kind of error,
  such as a timeout, by the thresholds of ``error``: decide what happens then
  (:mod:`~tyrocraft.core.tool_failures`).
- ``speed`` (only with the workflow's ``definition``): a run would take less time, by
  ``delta`` of it and :data:`MIN_GAIN_MS`, if nodes that don't depend on each other ran at
  the same time, a node on the critical path didn't wait for one whose output it never
  reads, or a ``for_each`` loop ran several iterations, or a ``sequential`` group its
  members, at the same time, also inside other nodes. The estimate is an upper limit, from
  the nodes' median durations (:func:`~tyrocraft.core.analytics.node_durations`).
- ``limit`` (only with the ``definition``): a condition asks a person beyond a limit, and
  people nearly always approve up to another one: move it there. Or they don't approve too
  many of the random checks since then: move it back. With ``extra_check_share``, also a
  stricter limit
  (:mod:`~tyrocraft.core.decision_limits`).
- ``category`` (only with the ``definition``): the same for a switch that sends a category
  to a person (:mod:`~tyrocraft.core.decision_categories`).

A comparison needs ``min_executions`` on both sides, and for ``model``, ``capping``,
``change`` and ``lessons`` a difference beyond chance (``certainty``). ``delta`` and
``min_executions`` are the trend thresholds of
:func:`~tyrocraft.core.analytics.workflow_analytics`. Each recommendation
has a stable ``id``, its ``evidence`` (with the thresholds it met, in words, as ``needs``), the ``value`` it rests on (a rate
difference, an error's share, the share of the run time to gain, or how far a limit
moves, as a share of it) and, where the change is clear, an
``action``: ``changes`` to a copy of the workflow definition (``path`` from the
definition or, with ``node_id``, from that node; ``value`` to set, ``scale``
to multiply a number by, what to ``add`` to a list or ``remove`` from it, or the entries
to ``merge`` into an object, None to take one out). Where a person has to choose, it has
``options`` instead, each with a ``label`` and its ``changes``.

People and MCP clients can add their own (:func:`propose_recommendation`): a change of
a node's system prompt (kind ``prompt``) or output schema (``schema``), which stays
until a person applies or dismisses it.

The recommendations of a workflow are kept as one Inbox item in the status
store (:func:`refresh_recommendations`, which the engine calls after each run
if its ``recommendations`` argument says so): ``open`` while it holds recommendations not yet
acknowledged, ``acknowledged`` once a person has seen them, ``closed`` when
none are left. A dismissed recommendation stays hidden until its ``value``
moves by ``delta`` from the dismissed one, an applied one (:func:`mark_applied`)
until the runs since then speak for it again. Both go to the decision log
(:mod:`.decisions`); :func:`applied_effect` compares the node before and after, and for
``speed`` the run time.
"""

import json
import logging
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any, Collection, Dict, List, Optional, Sequence, Set, Tuple

from .agent_memory import (
    CONTROL_GROUP,
    LESSONS_GROUP,
    checked_lesson,
    source_nodes,
)
from .analytics import (
    DEFAULT_CERTAINTY,
    DEFAULT_DELTA,
    DEFAULT_MIN_EXECUTIONS,
    _counted_runs,
    _finished,
    _node_records,
    _percentile,
    _segments,
    _settings,
    _short,
    _waited,
    _whole_executions,
    analyze_node,
    execution_kpis,
    last_runs,
    lessons_group,
    node_durations,
)
from .assets import content_hash
from .auto_reject import rejects
from .decision_categories import category_findings
from .decision_limits import (
    DEFAULT_CHECK_SHARE,
    DEFAULT_EXTRA_CHECKS,
    DEFAULT_LIMIT_CASES,
    DEFAULT_LIMIT_SHARE,
    decisions_at,
    limit_findings,
    takes_part,
)
from .decisions import RECOMMENDATION, RULES, Proposer, record_decision, source_of
from .dependency_graph import DependencyGraph, get_child_node_ids
from .lessons_effect import repeated_z, weighted_rates, z_score
from .records import Decision, Recommendation, RecommendationItem
from .rejection_reasons import DEFAULT_REASON_CASES, DEFAULT_REASON_SHARE, reason_findings
from .status_logger import REDACTED, SUCCEEDED, WorkflowStatusLogger
from .tool_failures import tool_findings

logger = logging.getLogger(__name__)

RECOMMENDATIONS_COLLECTION = "workflow_recommendations"
DEFAULT_RANGE = 200
#: The newest executions of a node that the ``lessons`` rule looks at
LESSONS_RANGE = 2000
#: The part of ``delta`` that is enough for it: of real differences of ``delta``, half are
#: measured as less
LESSONS_DELTA = 0.5
#: The part of the false alarms that the failure rate may add to those of the first-pass rate
FAILURE_CHANCE = 0.2
DEFAULT_ERROR_SHARE = 0.20
#: Runs before and after an applied recommendation that :func:`applied_effect` compares
EFFECT_RUNS = 50
OPEN, ACKNOWLEDGED, CLOSED = "open", "acknowledged", "closed"
#: What :func:`propose_recommendation` can change of a node, and in words
PROPOSABLE = {"prompt": "system prompt", "schema": "output schema"}
MAX_PROMPT_LENGTH = 50_000
#: The least time per run that a ``speed`` recommendation must promise
MIN_GAIN_MS = 500
#: The ``max_parallel_iterations`` that the ``speed`` rule recommends and estimates with
PARALLEL_ITERATIONS = 3


class RecommendationConflict(ValueError):
    """Another recommendation for the same part of the node waits for a person."""


Record = Dict[str, Any]
_EPSILON = 1e-9


def check_certainty(certainty: Any) -> None:
    """Raise ``ValueError`` for what is no ``certainty``, such as a percentage."""
    if type(certainty) not in (int, float) or not 0 <= certainty < 1:
        raise ValueError(
            f"certainty is a fraction from 0 to below 1, such as 0.95, not {certainty!r}"
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


#: Rates that are compared, and whether higher is better (1) or worse (-1)
OUTCOMES = (("first_pass_rate", 1), ("failure_rate", -1))
PEOPLE = (("corrected_rate", -1),)


def rate_gap(
    worse: Record,
    better: Record,
    delta: float,
    min_executions: int,
    min_z: float,
    metrics: Sequence[Tuple[str, int]] = OUTCOMES,
) -> Optional[Dict[str, Any]]:
    """How much ``worse`` trails ``better`` (segment KPIs), if by ``delta`` or more and by
    more than chance."""
    found = None
    for metric, sign in metrics:
        a, b = worse.get(metric), better.get(metric)
        if a is None or b is None:
            continue
        if min(_size(metric, worse), _size(metric, better)) < min_executions:
            continue
        difference = (b - a) * sign
        if difference < delta - _EPSILON or not _significant(metric, worse, better, min_z):
            continue
        if found is None or difference > found["value"]:
            found = {"metric": metric, "value": difference}
    return found


def _size(metric: str, segment: Record) -> int:
    """How many executions a rate is of: a first-pass rate leaves out those without an answer."""
    size: int = segment["executions"]
    return size if metric != "first_pass_rate" else segment.get("answered", size)


def _kpis(segment: Record) -> Dict[str, Any]:
    kpis = {k: segment.get(k) for k in ("executions", "first_pass_rate", "failure_rate")}
    # What the first-pass rate is of, where some executions may have no answer
    return {**kpis, "answered": segment["answered"]} if "answered" in segment else kpis


def _percent(rate: Optional[float]) -> str:
    return "–" if rate is None else f"{round(rate * 100)}%"


def _metric_text(metric: str) -> str:
    return "first-pass rate" if metric == "first_pass_rate" else "failure rate"


def _rec(
    kind: str,
    node_id: str,
    key: str,
    title: str,
    detail: str,
    value: float,
    evidence: Dict[str, Any],
    action: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "id": f"{kind}:{node_id}:{key}" if key else f"{kind}:{node_id}",
        "kind": kind,
        "node_id": node_id or None,  # "": the whole workflow
        "title": title,
        "detail": detail,
        "value": value,
        "evidence": evidence,
        "action": action,
    }


def _error_rules(
    node_id: str, analysis: Dict[str, Any], min_executions: int, error_share: float
) -> List[Dict[str, Any]]:
    found = []
    seen = set()
    for error in analysis["errors"]:
        if error["source"] == "failure":
            continue
        if error["executions"] < min_executions or error["share"] < error_share - _EPSILON:
            continue
        if (error["field"], error["rule"]) in seen:
            continue  # the same error of the last response and of the one before
        seen.add((error["field"], error["rule"]))
        where = f"'{error['field']}'" if error["field"] else "the output"
        found.append(
            _rec(
                "error",
                node_id,
                f"{error['source']}:{error['field']}:{error['rule']}",
                f"Tighten the prompt or schema for {where} ({error['rule']})",
                f"{error['executions']} of {analysis['executions']} executions "
                f"({_percent(error['share'])}) got this validation error"
                + (" and tried again." if error["source"] == "correction" else ".")
                + (
                    f" {error['with_lessons']} of them had lessons in the prompt: they don't "
                    "prevent it, so change the prompt or schema itself."
                    if error["with_lessons"] >= min_executions
                    else ""
                ),
                error["share"],
                {
                    k: error[k]
                    for k in (
                        "source",
                        "field",
                        "rule",
                        "executions",
                        "share",
                        "with_lessons",
                        "example",
                    )
                },
            )
        )
    return found


def _corrections(
    status: WorkflowStatusLogger,
    definition: Dict[str, Any],
    by_node: Dict[str, List[Record]],
    last: Optional[int],
    since: str,
) -> Dict[str, bool]:
    """Whether people rejected or edited what a node execution wrote, by ``node_run_id``.

    Only what a human node showed them of that node alone, and only for nodes that ran once
    in the run: else it isn't clear which execution it is about."""
    found: Dict[str, bool] = {}
    for person in definition.get("nodes", []):
        if person.get("node_type") != "human":
            continue
        try:
            mapping = person.get("input_mapping") or {}
            sources = source_nodes(mapping)
            if len(sources) != 1 or not takes_part(person):
                continue
            # Not what else was shown, such as the workflow's input
            mapping = {name: m for name, m in mapping.items() if source_nodes({name: m})}
            ran: Dict[str, List[str]] = defaultdict(list)
            for node in by_node.get(sources.pop(), []):
                ran[node["run_id"]].append(node["node_run_id"])
            asked = decisions_at(status.store, definition.get("workflow_id"), person, last, since)
            for record in asked:
                if len(ran.get(record["run_id"], [])) != 1:
                    continue
                [node_run_id] = ran[record["run_id"]]
                shown = record.get("context") or {}
                if not shown.keys() & mapping.keys():
                    continue  # an earlier version of the node showed something else
                answer = record["resolution"]
                corrected = (
                    rejects(answer)
                    or answer.get("outcome") != "continue"
                    or _edited(mapping, shown, answer.get("response"))
                )
                found[node_run_id] = found.get(node_run_id, False) or corrected
        except Exception:  # an invalid node of a file nobody ran yet
            logger.warning(f"Node {person.get('node_id')}: reading decisions failed", exc_info=True)
    return found


def _edited(mapping: Record, shown: Record, response: Any) -> bool:
    """Whether a response changes a field that was shown; filling an empty one is no edit."""
    return isinstance(response, dict) and any(
        name in response and shown.get(name) not in (None, "", [], {}, REDACTED, response[name])
        for name in mapping
    )


def _corrected(
    comparison: Record, executions: List[Record], corrections: Dict[str, bool]
) -> Dict[str, Record]:
    """How often people rejected or edited the answers of each model in a comparison."""
    decided: Dict[str, List[bool]] = defaultdict(list)
    for node in executions:
        if node["node_run_id"] in corrections and isinstance(node.get("llm_parameters"), dict):
            settings = _settings(node)
            if all(_short(name, settings[name]) == v for name, v in comparison["held"].items()):
                decided[settings["model"]].append(corrections[node["node_run_id"]])
    return {
        segment["value"]: {
            "executions": len(answers := decided[segment["value"]]),
            "corrected_rate": sum(answers) / len(answers) if answers else None,
        }
        for segment in comparison["segments"]
    }


def _model_rule(
    node_id: str,
    comparisons: List[Record],
    delta: float,
    min_executions: int,
    min_z: float,
    executions: List[Record],
    corrections: Dict[str, bool],
) -> List[Dict[str, Any]]:
    found = []
    for comparison in comparisons:
        segments = {s["value"]: s for s in comparison["segments"]}
        current = segments.get(comparison["latest"])
        if current is None:
            continue
        people = _corrected(comparison, executions, corrections)
        best = None
        for candidate in comparison["segments"]:
            if candidate is current:
                continue
            liked, new = people[current["value"]], people[candidate["value"]]
            # Who asks for more certainty wants fewer recommendations, not fewer objections
            veto_z = min(min_z, z_score(DEFAULT_CERTAINTY))
            if rate_gap(new, liked, delta, min_executions, veto_z, PEOPLE):
                continue  # valid more often perhaps, but people like it less
            gap = rate_gap(current, candidate, delta, min_executions, min_z)
            if gap and (best is None or gap["value"] > best[1]["value"]):
                best = (candidate, gap)
        if best is None:
            continue
        candidate, gap = best
        metric = gap["metric"]
        # What people think of one model says little without the other
        compared = {s["value"]: people[s["value"]] for s in (current, candidate)}
        if not all(k["executions"] for k in compared.values()):
            compared = {}
        found.append(
            _rec(
                "model",
                node_id,
                f"{current['value']}->{candidate['value']}",
                f"Switch {node_id} from {current['value']} to {candidate['value']}",
                f"With the same prompt, parameters and tools, {candidate['value']} has a "
                f"{_metric_text(metric)} of {_percent(candidate[metric])} against "
                f"{_percent(current[metric])}; tokens p50 {candidate['tokens']['p50']} "
                f"against {current['tokens']['p50']}. This says how often the answers were "
                "valid, not how good they were"
                + (
                    ": people rejected or edited "
                    + " and ".join(
                        f"{_percent(k['corrected_rate'])} of {k['executions']} by {model}"
                        for model, k in compared.items()
                    )
                    if compared
                    else ""
                )
                + ". Read some answers of both before you switch.",
                gap["value"],
                {
                    "metric": metric,
                    "current": current[metric],
                    "better": candidate[metric],
                    "held": comparison["held"],
                    "segments": {s["value"]: _kpis(s) for s in (current, candidate)},
                    **({"people": compared} if compared else {}),
                },
                {
                    "label": f"Try {candidate['value']}",
                    "changes": [
                        {
                            "node_id": node_id,
                            "path": "agent_component.model_requirements.selected_model",
                            "value": candidate["value"],
                        }
                    ],
                },
            )
        )
    return found


def _capping_rule(
    node_id: str, comparisons: List[Record], delta: float, min_executions: int, min_z: float
) -> List[Dict[str, Any]]:
    for comparison in comparisons:
        segments = {s["value"]: s for s in comparison["segments"]}
        capped, free = segments.get("capped"), segments.get("not capped")
        gap = capped and free and rate_gap(capped, free, delta, min_executions, min_z)
        if gap:
            assert capped is not None and free is not None
            metric = gap["metric"]
            return [
                _rec(
                    "capping",
                    node_id,
                    "",
                    "Raise the token budget",
                    f"When the token budget lowered {node_id}'s max_tokens, its "
                    f"{_metric_text(metric)} was {_percent(capped[metric])} against "
                    f"{_percent(free[metric])} without.",
                    gap["value"],
                    {
                        "metric": metric,
                        "segments": {"capped": _kpis(capped), "not capped": _kpis(free)},
                    },
                    {
                        "label": "Raise token_budget by 50%",
                        "changes": [{"path": "inherited_constraints.token_budget", "scale": 1.5}],
                    },
                )
            ]
    return []


#: Of a rate, per share of the control group: matching and all, with and without lessons
_Counts = Tuple[float, float, float, float]


def lessons_gap(
    strata: Dict[str, List[_Counts]], delta: float, min_executions: int, certainty: float
) -> Optional[Dict[str, Any]]:
    """By how much executions do worse with lessons (as :func:`rate_gap`), if by enough and by
    more than chance, all looks together. ``strata``: of each rate of :data:`OUTCOMES`."""
    found: Optional[Dict[str, Any]] = None
    for metric, sign in OUTCOMES:
        counts = strata[metric]
        if min(sum(c[1] for c in counts), sum(c[3] for c in counts)) < max(1, min_executions):
            continue
        # The failure rate is a second try for chance, so it must be surer
        chance = (1 - certainty) * (1 if metric == "first_pass_rate" else FAILURE_CHANCE)
        difference, z = repeated_z(counts)
        worse = -difference * sign
        if worse < delta * LESSONS_DELTA - _EPSILON:
            continue
        if -z * sign <= (z_score(1 - chance) if certainty else 0):
            continue
        if found is None or worse > found["value"]:
            found = {"metric": metric, "value": worse}
    return found


def _lessons_executions(
    status: WorkflowStatusLogger, workflow_id: str, node_id: str, since: str
) -> List[Record]:
    """The node's executions with and without lessons that have the model, prompt, output schema,
    parameters and tools of its newest one: of its last :data:`LESSONS_RANGE` executions, those in
    counted runs ``since`` a time."""
    query = {"workflow_id": workflow_id, "node_id": node_id}
    latest = status.store.find_latest(status.nodes_collection, query, "started_at", LESSONS_RANGE)
    grouped = [
        n
        for n in _finished(latest)
        if isinstance(n.get("llm_parameters"), dict)
        and lessons_group(n) in (LESSONS_GROUP, CONTROL_GROUP)
    ]
    in_runs = {"run_id": {"$in": list({n["run_id"] for n in grouped})}}
    counted = {
        r["run_id"]
        for r in status.store.find(
            status.runs_collection, {**_counted_runs(workflow_id), **in_runs}
        )
        if r["started_at"] >= since
    }
    grouped = [n for n in grouped if n["run_id"] in counted]

    def compared_by(node: Record) -> Any:
        settings = _settings(node)
        del settings["control_share"]  # compared within each, see _lessons_rule
        return settings, node["memory"].get("fingerprint")

    newest = compared_by(grouped[0]) if grouped else None
    return [n for n in grouped if compared_by(n) == newest]


def _lessons_rule(
    node_id: str,
    executions: List[Record],
    delta: float,
    min_executions: int,
    certainty: float,
) -> List[Dict[str, Any]]:
    """Whether ``executions`` (:func:`_lessons_executions`) do worse with lessons. Compared
    within periods with the same share of the control group, and by a test that allows for
    looking after every run."""
    by_share: Dict[Any, Dict[str, List[Record]]] = defaultdict(
        lambda: {LESSONS_GROUP: [], CONTROL_GROUP: []}
    )
    for node in executions:
        by_share[node["memory"].get("share")][lessons_group(node) or ""].append(node)
    periods = [p for p in by_share.values() if p[LESSONS_GROUP] and p[CONTROL_GROUP]]
    kpis = [{group: _segment(records) for group, records in p.items()} for p in periods]
    segments: Dict[str, Record] = {
        group: {size: sum(k[group][size] for k in kpis) for size in ("executions", "answered")}
        for group in (LESSONS_GROUP, CONTROL_GROUP)
    }
    strata: Dict[str, List[_Counts]] = {}
    for metric, _ in OUTCOMES:
        sizes = [[_size(metric, k[g]) for g in (LESSONS_GROUP, CONTROL_GROUP)] for k in kpis]
        strata[metric] = [
            (k[LESSONS_GROUP][metric] * n, n, k[CONTROL_GROUP][metric] * m, m)
            for k, (n, m) in zip(kpis, sizes, strict=True)
            if n and m
        ]
        rates = weighted_rates(strata[metric]) if strata[metric] else (None, None)
        segments[LESSONS_GROUP][metric], segments[CONTROL_GROUP][metric] = rates
    gap = lessons_gap(strata, delta, min_executions, certainty)
    if gap is None:
        return []
    metric = gap["metric"]
    taught, control = (_percent(segments[g][metric]) for g in (LESSONS_GROUP, CONTROL_GROUP))
    return [
        _rec(
            "lessons",
            node_id,
            "",
            f"Switch agent memory off for {node_id}",
            f"With lessons in its prompt, {node_id}'s {_metric_text(metric)} was "
            f"{taught} against {control} in the control "
            "group, which ran without them. Switch memory off for the node, or delete the "
            "lessons that mislead it.",
            gap["value"],
            {"metric": metric, "segments": {k: _kpis(s) for k, s in segments.items()}},
            {
                "label": "Switch memory off for the node",
                "changes": [{"node_id": node_id, "path": "agent_component.memory", "value": False}],
            },
        )
    ]


def _segment(records: List[Record]) -> Record:
    """The KPIs of some executions, with how many were ``answered``."""
    answered = sum(n.get("llm_attempts") is not None for n in records)
    return {**execution_kpis(records, [], 1), "answered": answered}


def _significant(metric: str, a: Record, b: Record, min_z: float) -> bool:
    """Whether two segments' rates differ by more than chance (two-proportion z-test)."""
    n, m = _size(metric, a), _size(metric, b)
    pooled = (a[metric] * n + b[metric] * m) / (n + m)
    error = math.sqrt(pooled * (1 - pooled) * (1 / n + 1 / m))
    return bool(abs(a[metric] - b[metric]) > min_z * error)


def _change_rule(
    node_id: str,
    what: str,
    comparisons: List[Record],
    delta: float,
    min_executions: int,
    min_z: float,
) -> List[Dict[str, Any]]:
    """The newest value of ``what`` against the one before it, in its largest comparison."""
    for comparison in comparisons:
        segments = comparison["segments"]  # ordered by when each value was first seen
        before, newest = segments[-2], segments[-1]
        if newest["value"] != comparison["latest"]:
            continue  # the newest value is no longer in use
        gap = rate_gap(newest, before, delta, min_executions, min_z)
        if not gap:
            return []
        metric = gap["metric"]
        names = {
            "system_prompt": "system prompt",
            "version": "version",
            "tools": "tool definitions",
        }
        return [
            _rec(
                "change",
                node_id,
                f"{what}:{newest['value']}",
                f"Review the {names[what]} change of {node_id}",
                f"Since the {names[what]} changed ({before['label']} → {newest['label']}), "
                f"{node_id}'s {_metric_text(metric)} is {_percent(newest[metric])} against "
                f"{_percent(before[metric])} before. Review the change or revert it.",
                gap["value"],
                {
                    "metric": metric,
                    "what": what,
                    "before": {"label": before["label"], **_kpis(before)},
                    "after": {"label": newest["label"], **_kpis(newest)},
                },
            )
        ]
    return []


def _seconds(ms: float) -> str:
    return f"{ms / 1000:.1f} s"


def _speed_rules(
    status: WorkflowStatusLogger,
    definition: Dict[str, Any],
    runs: List[Record],
    records: List[Record],
    delta: float,
    min_executions: int,
) -> List[Dict[str, Any]]:
    """What would shorten the chain of top-level nodes that determines the run time, also
    inside these nodes.

    Without durations of all of them, nothing: the longest may be missing.
    """
    workflow = DependencyGraph(definition)
    graph = workflow.scheduling_graph()
    times = node_durations(status, definition, runs, records, min_executions)
    if not graph.nodes or any(node_id not in times for node_id in graph.nodes):
        return []
    times = {node_id: times[node_id] for node_id in graph.nodes}
    waits = {node_id: set(deps) for node_id, deps in graph.dependencies.items()}
    strategy = definition.get("execution_strategy", "sequential")
    at_once = (definition.get("global_config") or {}).get("max_parallel_nodes")
    one_by_one = strategy == "sequential" or at_once == 1

    def run_ms(waits: Dict[str, Set[str]], times: Dict[str, float]) -> float:
        if one_by_one:
            return sum(times.values())
        return sum(times[n] for n in _critical_path(waits, times))

    path = graph.get_execution_order() if one_by_one else _critical_path(waits, times)
    total = run_ms(waits, times)
    found: List[Dict[str, Any]] = []

    def add(
        node_id: str,
        key: str,
        title: str,
        detail: str,
        estimated_ms: float,
        evidence: Dict[str, Any],
        action: Optional[Dict[str, Any]] = None,
    ) -> None:
        gain = total - estimated_ms
        if gain < MIN_GAIN_MS or gain / total < delta - _EPSILON:
            return
        share = {n: times[n] / total for n in path}
        shares = " → ".join(f"{n} {_percent(share[n])}" for n in path if share[n] >= 0.01)
        detail = (
            f"{detail} Estimated from median durations: {_seconds(estimated_ms)} instead of "
            f"{_seconds(total)} per run ({shares}), at best."
        )
        evidence = {
            "run_ms": total,
            "estimated_ms": estimated_ms,
            "critical_path": [
                {"node_id": n, "duration_ms": times[n], "share": share[n]} for n in path
            ],
            **evidence,
        }
        found.append(_rec("speed", node_id, key, title, detail, gain / total, evidence, action))

    named = _named(workflow, waits)
    order = graph.get_execution_order()
    if (
        strategy == "sequential"
        and at_once != 1
        # Else a node may read an output that is there only because of the order
        and all(
            named[node_id] & set(order[:position]) <= _upstream(waits, node_id)
            for position, node_id in enumerate(order)
        )
    ):
        add(
            "",
            "dag",
            "Run nodes that don't depend on each other at the same time",
            "The workflow runs one node after the other, but not all of them depend on each "
            "other. With the execution strategy dag, the others run at the same time. Check "
            "first whether some have side effects (such as writing or sending something) that "
            "must happen in the order of today.",
            sum(times[n] for n in _critical_path(waits, times)),
            {},
            {
                "label": "Try the strategy dag",
                "changes": [{"path": "execution_strategy", "value": "dag"}],
            },
        )
    for before, node_id in zip(path, path[1:], strict=False):
        if one_by_one or before in named[node_id]:
            continue
        # What the node reads further up it still has to wait for
        others = waits[node_id] - {before} | named[node_id] & _upstream(waits, node_id)
        add(
            node_id,
            f"waits:{before}",
            f"Check whether {node_id} has to wait for {before}",
            f"{node_id} depends on {before} but doesn't seem to read its output, and both are on "
            "the critical path. Keep the dependency if it is there on purpose, for example "
            f"because {node_id} has to run last, or only after {before} succeeded.",
            run_ms({**waits, node_id: others}, times),
            {"waits_for": before},
        )
    inside = _InnerTimes(status, workflow, runs, records, min_executions)
    for top in path:
        contained = workflow.get_contained_node_ids(top)
        for node_id in [top, *(n for n in workflow.nodes if n in contained)]:
            iterations = _iterations(workflow, node_id, records)
            members = [] if at_once == 1 else _independent_members(workflow, node_id)
            if iterations < 2 and not members:
                continue
            kept = math.ceil(iterations / PARALLEL_ITERATIONS) / iterations if iterations else 1.0
            saved = inside.saved_share(top, node_id, kept, members)
            estimated_ms = run_ms(waits, {**times, top: times[top] * (1 - saved)})
            effects = _side_effects(workflow, node_id)
            if iterations >= 2:
                add(
                    node_id,
                    "iterations",
                    f"Check whether {node_id} can run iterations at the same time"
                    if effects
                    else f"Run iterations of {node_id} at the same time",
                    f"The loop runs its iterations (median: {iterations}) one after the other. "
                    f"loop_config.max_parallel_iterations: {PARALLEL_ITERATIONS} runs that many "
                    "at a time. "
                    + (
                        f"Only do so if the side effects of {', '.join(effects)} may happen in "
                        "any order."
                        if effects
                        else "Its nodes read nothing of the iteration before, and none calls "
                        "tools or functions, which could have side effects."
                    ),
                    estimated_ms,
                    {"iterations": iterations, "side_effects": effects},
                    None
                    if effects
                    else {
                        "label": f"Try {PARALLEL_ITERATIONS} iterations at a time",
                        "changes": [
                            {
                                "node_id": node_id,
                                "path": "loop_config.max_parallel_iterations",
                                "value": PARALLEL_ITERATIONS,
                            }
                        ],
                    },
                )
                continue
            ordered = _declared_order(workflow, members)
            checks = [f"{after} depends on {before}" for after, before in ordered]
            if effects:
                checks.append(f"{', '.join(effects)} may have side effects")
            add(
                node_id,
                "members",
                f"Check whether {node_id} can run its members at the same time"
                if checks
                else f"Run the members of {node_id} at the same time",
                f"The group runs {', '.join(members)} one after the other, but none seems to read "
                "another's output. With group_execution: parallel they run at the same time, "
                "and one that fails no longer keeps the later ones from running. "
                + (
                    f"Only do so if their order doesn't matter: {'; '.join(checks)}."
                    if checks
                    else "None calls tools or functions, which could have side effects."
                ),
                estimated_ms,
                {
                    "members": members,
                    "side_effects": effects,
                    "depends": [{"node_id": a, "waits_for": b} for a, b in ordered],
                },
                None
                if checks
                else {
                    "label": "Try the members in parallel",
                    "changes": [
                        {"node_id": node_id, "path": "group_execution", "value": "parallel"}
                    ],
                },
            )
    return found


class _InnerTimes:
    """How much of a top-level node's time a faster node inside it would save."""

    def __init__(
        self,
        status: WorkflowStatusLogger,
        workflow: DependencyGraph,
        runs: List[Record],
        records: List[Record],
        min_executions: int,
    ) -> None:
        self._workflow = workflow
        definition = {"nodes": list(workflow.nodes.values())}
        self._outer = _whole_executions(status, definition, runs, records)
        self._min_executions = min_executions
        #: The time of each node in each run, over all its executions there
        self._ms: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for record in records:
            self._ms[record["run_id"]][record["node_id"]] += record.get("duration_ms") or 0
        #: The children that each container runs itself: not those a listed one runs
        self._children = {
            node_id: _run_children(workflow, get_child_node_ids(node))
            for node_id, node in workflow.nodes.items()
        }

    def saved_share(self, top: str, node_id: str, kept: float, members: List[str]) -> float:
        """The share of ``top``'s time that is saved if ``node_id``, which it runs (or is),
        takes only as long as the longest of its ``members`` or, without any, ``kept`` of
        its time. 0 if it ran in fewer than ``min_executions`` runs; runs in which it
        didn't run count as well."""
        times = self._outer[top][0]
        if sum(node_id in self._ms[run_id] for run_id in times) < self._min_executions:
            return 0.0
        gain = 0.0
        for run_id in times:
            ms = self._ms[run_id]
            together = [ms.get(n, 0.0) for n in members]
            saved = sum(together) - max(together) if members else ms.get(node_id, 0.0) * (1 - kept)
            gain += self._passed_on(top, node_id, saved, ms)
        total = sum(times.values())
        return gain / total if total else 0.0

    def _passed_on(self, top: str, node_id: str, gain: float, ms: Dict[str, float]) -> float:
        """What is left for ``top`` of the time that ``node_id`` takes less in a run."""
        while node_id != top:
            containers = [n for n, children in self._children.items() if node_id in children]
            if len(containers) != 1:
                return 0.0  # its time is not that of one place
            [container] = containers
            children = self._children[container]
            if self._workflow.get_node(container).get("group_execution") == "parallel":
                # The group still waits for its longest member
                longest = max((ms.get(n, 0.0) for n in children if n != node_id), default=0.0)
                gain = max(0.0, min(gain, ms.get(node_id, 0.0) - longest))
            elif together := sum(ms.get(n, 0.0) for n in children):
                # Less if the loop already runs iterations at the same time
                gain *= min(1.0, ms.get(container, 0.0) / together)
            node_id = container
        return gain


def _run_children(workflow: DependencyGraph, listed: List[str]) -> List[str]:
    """The nodes a container runs of those it lists: as in the engine, without those that
    another listed one runs."""
    nested = {inner for n in listed for inner in workflow.get_contained_node_ids(n)}
    return [n for n in dict.fromkeys(listed) if n in workflow and n not in nested]


def _independent_members(workflow: DependencyGraph, node_id: str) -> List[str]:
    """The members of a group that runs them one after the other although none seems to
    read another's output; none for any other node."""
    node = workflow.get_node(node_id)
    if workflow.get_node_type(node_id) != "group" or node.get("group_execution") == "parallel":
        return []
    members = _run_children(workflow, node.get("group_nodes", []))
    before = {n: set(members[:position]) for position, n in enumerate(members)}
    return [] if len(members) < 2 or any(_named(workflow, before).values()) else members


def _declared_order(workflow: DependencyGraph, members: List[str]) -> List[Tuple[str, str]]:
    """Which of a group's members depend on which others, themselves or by a node they run."""
    family = {n: {n, *workflow.get_contained_node_ids(n)} for n in members}
    return [
        (member, other)
        for member in members
        for other in members
        if member != other
        and any(family[other] & set(workflow.dependencies.get(n, [])) for n in family[member])
    ]


def _critical_path(waits: Dict[str, Set[str]], times: Dict[str, float]) -> List[str]:
    nodes = [{"node_id": n, "dependencies": [d for d in waits if d in waits[n]]} for n in waits]
    return DependencyGraph({"nodes": nodes}).get_critical_path(times)


def _upstream(waits: Dict[str, Set[str]], node_id: str) -> Set[str]:
    """All that must be done before the node starts."""
    found: Set[str] = set()
    pending = [node_id]
    while pending:
        new = waits[pending.pop()] - found
        found |= new
        pending += new
    return found


def _named(workflow: DependencyGraph, waits: Dict[str, Set[str]]) -> Dict[str, Set[str]]:
    """For each node of ``waits`` (the top-level ones, or a group's members), the others
    whose output it, or a node it runs, may read: those it names, and upstream model
    recommenders, whose choice a task takes over."""
    family = {n: [n, *workflow.get_contained_node_ids(n)] for n in waits}
    owner = {member: n for n, members in family.items() for member in members}
    recommenders = {
        owner[n]
        for n in owner
        if n in workflow
        and "model_recommend" in json.dumps(workflow.nodes[n].get("agent_component"))
    }
    named: Dict[str, Set[str]] = {}
    for node_id, members in family.items():
        nodes = [m for m in members if m in workflow]
        found = {owner[name] for m in nodes for name in workflow.named_nodes(m) if name in owner}
        if any(workflow.get_node_type(m) == "task" for m in nodes):
            found |= recommenders & _upstream(waits, node_id)
        named[node_id] = found - {node_id}
    return named


def _iterations(workflow: DependencyGraph, node_id: str, records: List[Record]) -> int:
    """The median number of iterations of a ``for_each`` loop that runs them one after the
    other although none reads an output of the one before; 0 for any other node."""
    config = workflow.get_node(node_id).get("loop_config") or {}
    if (
        workflow.get_node_type(node_id) != "loop"
        or config.get("condition_type") != "for_each"
        or config.get("max_parallel_iterations", 1) > 1
    ):
        return 0
    body: List[str] = []  # in the order in which the nodes run
    pending = list(reversed(config.get("loop_body", [])))
    while pending:
        child = pending.pop()
        if child in workflow and child not in body:
            body.append(child)
            pending += reversed(get_child_node_ids(workflow.get_node(child)))
    for position, child in enumerate(body):
        if workflow.named_nodes(child) & set(body[position:]):
            return 0  # its own or a later node's output: the iteration's before
    counts: Dict[str, Set[int]] = defaultdict(set)
    for record in records:
        if record.get("parent_node_id") == node_id and record.get("loop_iteration") is not None:
            counts[record["run_id"]].add(record["loop_iteration"])
    return int(_percentile([len(c) for c in counts.values()], 0.5)) if counts else 0


def _side_effects(workflow: DependencyGraph, node_id: str) -> List[str]:
    """The nodes a loop or group runs that may do more than return an
    output, in definition order."""
    inside = workflow.get_contained_node_ids(node_id)
    return [
        n
        for n, node in workflow.nodes.items()
        if n in inside
        and (
            workflow.get_node_type(n) in ("tool", "function", "workflow")
            or (node.get("agent_component") or {}).get("tools")
        )
    ]


def recommendations(
    status: WorkflowStatusLogger,
    workflow_id: str,
    last: Optional[int] = DEFAULT_RANGE,
    delta: float = DEFAULT_DELTA,
    min_executions: int = DEFAULT_MIN_EXECUTIONS,
    error_share: float = DEFAULT_ERROR_SHARE,
    since: str = "",
    definition: Optional[Dict[str, Any]] = None,
    limit_cases: int = DEFAULT_LIMIT_CASES,
    limit_share: float = DEFAULT_LIMIT_SHARE,
    check_share: float = DEFAULT_CHECK_SHARE,
    reason_cases: int = DEFAULT_REASON_CASES,
    reason_share: float = DEFAULT_REASON_SHARE,
    extra_check_share: float = 0,
    extra_checks_per_week: int = DEFAULT_EXTRA_CHECKS,
    without: Collection[str] = (),
    certainty: float = DEFAULT_CERTAINTY,
) -> List[Dict[str, Any]]:
    """The workflow's recommendations from its last ``last`` counted runs (None: all),
    or those of them started ``since`` a time. ``speed``, ``tool``, ``limit``, ``category``
    and ``reason`` need the workflow's ``definition``.

    ``certainty`` (from 0, no test, to below 1) is how sure ``model``, ``capping``, ``lessons`` and
    ``change`` must be that a difference isn't chance, at each look: they look after every run, so chance has
    more tries than one. For ``lessons`` it is about all looks together, and ``last`` only says
    which nodes to look at: it takes the last :data:`LESSONS_RANGE` executions of each.

    ``limit`` and ``reason`` look at the last ``last`` decisions at each human node instead. A
    new limit needs ``limit_cases`` of them, ``limit_share`` of them approvals, and still sends
    ``check_share`` of the cases it exempts to a person. A reason for rejection needs
    ``reason_cases`` of them, and ``reason_share`` of all. With an
    ``extra_check_share`` stricter limits are recommended too: the engine sends that share of the
    cases that a limit asks nobody about to a person, at most ``extra_checks_per_week``.
    A stricter limit takes the place of other recommendations for the limit, unless its ID is in
    ``without``."""
    check_certainty(certainty)
    min_z = z_score(certainty)
    counted = last_runs(status, workflow_id, last)
    counted = [r for r in counted if r["started_at"] >= since]
    versions = {r["run_id"]: str(r.get("version")) for r in counted}
    by_node: Dict[str, List[Record]] = defaultdict(list)
    records = _node_records(status, counted)
    for node in sorted(_finished(records), key=lambda n: n.get("started_at") or ""):
        by_node[node["node_id"]].append(node)

    corrections = {}
    if definition is not None:
        named = {**definition, "workflow_id": workflow_id}
        corrections = _corrections(status, named, by_node, last, since)
    found: List[Dict[str, Any]] = []
    for node_id, executions in by_node.items():
        analysis = analyze_node(executions, versions, 1, top=50)
        segments = analysis["segments"]
        found += _error_rules(node_id, analysis, min_executions, error_share)
        compared_by = (delta, min_executions, min_z)
        models = segments["model"]["comparisons"]
        found += _model_rule(node_id, models, *compared_by, executions, corrections)
        found += _capping_rule(node_id, segments["capped"]["comparisons"], *compared_by)
        if any(lessons_group(n) for n in executions):
            measured = _lessons_executions(status, workflow_id, node_id, since)
            found += _lessons_rule(node_id, measured, delta, min_executions, certainty)
        found += _change_rule(
            node_id,
            "system_prompt",
            segments["system_prompt"]["comparisons"],
            *compared_by,
        )
        found += _change_rule(
            node_id, "tools", _first_seen_segments(executions, "tools"), *compared_by
        )
        found += _change_rule(
            node_id, "version", _version_segments(executions, versions), *compared_by
        )
    if definition is not None:
        found += _speed_rules(status, definition, counted, records, delta, min_executions)
        definition = {**definition, "workflow_id": workflow_id}
        limits = (last, since, limit_cases, limit_share, check_share)
        moved = limit_findings(status.store, definition, *limits, extra_check_share > 0, without)
        spared = category_findings(status.store, definition, *limits)
        reasons = reason_findings(
            status.store,
            definition,
            last,
            since,
            reason_cases,
            reason_share,
            limit_share,
            check_share,
        )
        tools = []
        if any(node.get("node_type") == "tool" for node in definition["nodes"]):
            in_runs = {"run_id": {"$in": list(versions)}}
            calls = status.store.find(status.tool_calls_collection, in_runs)
            tools = tool_findings(definition, by_node, calls, min_executions, error_share)
        found += [_rec(**finding) for finding in [*moved, *spared, *reasons, *tools]]
    compared = f"{min_executions} executions on each side and a difference of {_points(delta)}"
    beyond_chance = compared
    if certainty:
        beyond_chance += f", by more than chance ({certainty * 100:g}% certain)"
    same_error = f"{min_executions} executions with the error and {error_share * 100:g}% of all"
    needs = {
        **dict.fromkeys(("model", "capping", "change"), beyond_chance),
        "lessons": beyond_chance.replace(_points(delta), _points(delta * LESSONS_DELTA)),
        "error": same_error,
        "tool": same_error,
        "speed": f"{min_executions} executions of each step, and {delta * 100:g}% and "
        f"{_seconds(MIN_GAIN_MS)} of the run time to gain",
    }
    for recommendation in found:  # the thresholds it met, in words
        kind, evidence = recommendation["kind"], recommendation["evidence"]
        evidence.setdefault("needs", needs.get(kind, compared))
    return found


def _points(delta: float) -> str:
    return f"{delta * 100:g} percentage points"


def _first_seen_segments(executions: List[Record], dimension: str) -> List[Record]:
    """Comparisons of a dimension's values in the order they were first seen, the other
    settings held equal."""
    tasks = [n for n in executions if isinstance(n.get("llm_parameters"), dict)]
    value = lambda n: json.dumps(_settings(n)[dimension])  # noqa: E731
    order = {v: i for i, v in enumerate(dict.fromkeys(value(n) for n in tasks))}
    held: Sequence[str] = [
        s for s in ("model", "system_prompt", "parameters", "tools") if s != dimension
    ]
    labels = {v: ", ".join(json.loads(v)) or "no tools" for v in order}
    return list(_segments(tasks, dimension, value, held, labels, order.get, 1)["comparisons"])


def _version_segments(executions: List[Record], versions: Dict[str, str]) -> List[Record]:
    """One comparison of the node's executions by workflow version (first seen order)."""
    by_version: Dict[str, List[Record]] = defaultdict(list)
    for node in executions:
        by_version[versions.get(node["run_id"], "?")].append(node)
    if len(by_version) < 2:
        return []
    segments = []
    for version, records in by_version.items():  # insertion order: first seen
        kpis = execution_kpis(records, [], 1)
        answered = sum(n.get("llm_attempts") is not None for n in records)
        segments.append({"value": version, "label": version, **kpis, "answered": answered})
    return [{"segments": segments, "latest": versions.get(executions[-1]["run_id"], "?")}]


# ------------------------------------------------------------------ Inbox item


def _item(status: WorkflowStatusLogger, workflow_id: str) -> Optional[Record]:
    return status.store.find_one(RECOMMENDATIONS_COLLECTION, {"workflow_id": workflow_id})


def _public(item: Record) -> Record:
    return {k: v for k, v in item.items() if not k.startswith("_") and k != "doc_id"}


def without_dismissed(
    status: WorkflowStatusLogger,
    workflow_id: str,
    found: List[Record],
    dismissed: Dict[str, Record],
    **options: Any,
) -> List[Record]:
    """``found`` (with ``options``, see :func:`recommendations`) but those dismissed whose
    value is still within ``delta`` of the dismissed one, and those applied that the runs
    since then don't speak for."""
    delta = options.get("delta", DEFAULT_DELTA)

    def hidden(recommendation: Record) -> bool:
        dismissal = dismissed.get(recommendation["id"])
        if not dismissal:
            return False
        if dismissal.get("accepted"):
            since = recommendations(status, workflow_id, **{**options, "since": dismissal["at"]})
            return all(r["id"] != recommendation["id"] for r in since)
        return bool(abs(recommendation["value"] - dismissal["value"]) < delta - _EPSILON)

    shown = [r for r in found if not hidden(r)]
    dismissed_ids = {i for i, dismissal in dismissed.items() if not dismissal.get("accepted")}
    stood_in = {r["id"] for r in found if r["id"].split(":")[-2:-1] == ["stricter"]}
    if (without := (stood_in & dismissed_ids) - {r["id"] for r in shown}) and not options.get(
        "without"
    ):  # what it stood in for may be shown now
        options["without"] = without
        found = recommendations(status, workflow_id, **options)
        return without_dismissed(status, workflow_id, found, dismissed, **options)
    return shown


def recommendation_item(
    status: WorkflowStatusLogger, workflow_id: str
) -> Optional[RecommendationItem]:
    """The workflow's recommendations Inbox item, or None."""
    item = _item(status, workflow_id)
    return RecommendationItem.model_validate(_public(item)) if item else None


def refresh_recommendations(
    status: WorkflowStatusLogger, workflow_id: str, **options: Any
) -> Optional[RecommendationItem]:
    """Recompute the workflow's recommendations into its Inbox item.

    Dismissed and applied ones are left out (:func:`without_dismissed`). The item opens when it holds a recommendation that was
    not there when it was last acknowledged, and closes when none are left; no
    item is created while there is nothing to recommend.

    Returns:
        The item, or None if there is none
    """
    found = recommendations(status, workflow_id, **options)
    with status.store.transaction():
        item = _item(status, workflow_id)
        if item is None and not found:
            return None
        dismissed = dict((item or {}).get("dismissed") or {})
        shown = without_dismissed(status, workflow_id, found, dismissed, **options)
        for recommendation in shown:
            dismissed.pop(recommendation["id"], None)  # the evidence moved: shown again
        shown += (item or {}).get("proposed") or []
        seen = set((item or {}).get("acknowledged_ids") or [])
        previous = (item or {}).get("status")
        if not shown:
            state = CLOSED
        elif any(r["id"] not in seen for r in shown):
            state = OPEN
        else:
            state = ACKNOWLEDGED if previous in (ACKNOWLEDGED, CLOSED) else previous or OPEN
        update = {
            "workflow_id": workflow_id,
            "status": state,
            "recommendations": shown,
            "dismissed": dismissed,
            "updated_at": _now(),
        }
        if state == OPEN and previous != OPEN:
            update["opened_at"] = update["updated_at"]
        if item is None:
            status.store.insert(RECOMMENDATIONS_COLLECTION, {**update, "acknowledged_ids": []})
        else:
            status.store.update(RECOMMENDATIONS_COLLECTION, {"workflow_id": workflow_id}, update)
        result = _item(status, workflow_id)
    return RecommendationItem.model_validate(_public(result)) if result else None


def propose_recommendation(
    status: WorkflowStatusLogger,
    workflow_id: str,
    node_id: str,
    kind: str,
    change: str,
    reason: str,
    proposed_by: Optional[str] = None,
    system_prompt: Optional[str] = None,
    replaces: Optional[str] = None,
) -> RecommendationItem:
    """Recommend to change a task node's system prompt or output schema; the workflow's
    Inbox item. It stays until a person applies or dismisses it; the same one is not
    made again then (the item is returned as it is).

    Args:
        kind: ``prompt`` or ``schema``
        change: What to change, in words
        reason: The evidence, for the person who decides
        proposed_by: Who proposes it (``mcp`` or ``mcp:<name>``: an MCP client)
        system_prompt: With ``prompt``, the whole new prompt, to open a copy of the
            workflow with
        replaces: With ``prompt``, the hash of the present prompt, to find its uses by

    Raises:
        KeyError: No task node of that ID ran in the workflow
        RecommendationConflict: Another recommendation of that kind for the node waits
        ValueError: Another kind, or an empty or too long text
    """
    if kind not in PROPOSABLE:
        raise ValueError(f"kind must be one of {', '.join(PROPOSABLE)}")
    change, reason = checked_lesson(change, "change"), checked_lesson(reason, "reason")
    if system_prompt is not None:
        if kind != "prompt":
            raise ValueError("A system_prompt goes with the kind prompt")
        if not system_prompt.strip() or len(system_prompt) > MAX_PROMPT_LENGTH:
            raise ValueError(f"A system_prompt has 1 to {MAX_PROMPT_LENGTH} characters")
    node = {"workflow_id": workflow_id, "node_id": node_id, "node_type": "task"}
    if status.store.find_one(status.nodes_collection, node) is None:
        raise KeyError(node_id)
    now = _now()
    action = None
    if system_prompt is not None:
        prompt = {"source_type": "inline", "inline": system_prompt}
        path = "agent_component.system_prompt"
        action = {
            "label": "Try this prompt",
            "changes": [{"node_id": node_id, "path": path, "value": prompt}],
        }
    key = content_hash(json.dumps([change, system_prompt]))[:12]
    proposed = {
        "id": f"{kind}:{node_id}:{key}",
        "kind": kind,
        "node_id": node_id,
        "title": f"Change the {PROPOSABLE[kind]} of {node_id}",
        "detail": change,
        "reason": reason,
        "action": action,
        "source": source_of(proposed_by),
        "proposed_at": now,
        **({} if system_prompt is None else {"system_prompt": system_prompt}),
        **({} if replaces is None else {"replaces": replaces}),
    }
    with status.store.transaction():
        item = _item(status, workflow_id) or _new_item(status, workflow_id)
        waiting = item.get("proposed") or []
        if proposed["id"] not in (item.get("dismissed") or {}) and all(
            p["id"] != proposed["id"] for p in waiting
        ):
            if any((p["kind"], p["node_id"]) == (kind, node_id) for p in waiting):
                raise RecommendationConflict(
                    f"Another recommendation for the {PROPOSABLE[kind]} of '{node_id}' waits for a person"
                )
            update = {
                "proposed": [*waiting, proposed],
                "recommendations": [*item["recommendations"], proposed],
                "status": OPEN,
                "updated_at": now,
                "opened_at": item["opened_at"] if item["status"] == OPEN else now,
            }
            status.store.update(RECOMMENDATIONS_COLLECTION, {"workflow_id": workflow_id}, update)
        return RecommendationItem.model_validate(_public(_item(status, workflow_id) or {}))


def _new_item(status: WorkflowStatusLogger, workflow_id: str) -> Record:
    """Store an item without recommendations."""
    item = {
        "workflow_id": workflow_id,
        "status": CLOSED,
        "recommendations": [],
        "dismissed": {},
        "acknowledged_ids": [],
        "updated_at": _now(),
    }
    status.store.insert(RECOMMENDATIONS_COLLECTION, dict(item))
    return item


def without_held_back(item: RecommendationItem, held: Collection[Proposer]) -> RecommendationItem:
    """The item as the Inbox shows it: without the recommendations of the sources ``held``
    back (:func:`~tyrocraft.core.decisions.held_back`), and with the status that the
    others give it."""

    def shown(found: List[Recommendation]) -> List[Recommendation]:
        return [r for r in found if (RECOMMENDATION, r.kind, r.source or RULES) not in held]

    left = shown(item.recommendations)
    state = item.status
    if any(r.id not in item.acknowledged_ids for r in left):
        state = OPEN  # also one that was held back when the item was acknowledged
    elif len(left) < len(item.recommendations):
        state = ACKNOWLEDGED if left else CLOSED
    update: Dict[str, Any] = {"recommendations": left, "status": state}
    if item.proposed is not None:
        update["proposed"] = shown(item.proposed)
    return item.model_copy(update=update)


def acknowledge_recommendations(
    status: WorkflowStatusLogger,
    workflow_id: str,
    responder: str,
    held: Collection[Proposer] = (),
) -> RecommendationItem:
    """Mark the workflow's recommendations as seen: the item closes until a new one comes.
    Those of the sources ``held`` back were not shown: they stay unseen.

    Raises:
        KeyError: The workflow has no recommendations item
    """
    with status.store.transaction():
        item = _item(status, workflow_id)
        if item is None:
            raise KeyError(workflow_id)
        seen = without_held_back(RecommendationItem.model_validate(_public(item)), held)
        status.store.update(
            RECOMMENDATIONS_COLLECTION,
            {"workflow_id": workflow_id},
            {
                "status": ACKNOWLEDGED if item.get("recommendations") else CLOSED,
                "acknowledged_ids": [r.id for r in seen.recommendations],
                "acknowledged_by": responder,
                "acknowledged_at": _now(),
            },
        )
        return RecommendationItem.model_validate(_public(_item(status, workflow_id) or {}))


def dismiss_recommendation(
    status: WorkflowStatusLogger,
    workflow_id: str,
    recommendation_id: str,
    responder: str,
    value: Optional[float] = None,
) -> RecommendationItem:
    """Hide a recommendation until its evidence moves by the threshold.

    ``value``: the recommendation's value, for one that is not in the workflow's
    item (e.g. computed over another range of runs); the item is created if need be.

    Raises:
        KeyError: No such recommendation in the workflow's item, and no ``value``
    """
    return _decide(status, workflow_id, recommendation_id, responder, value, accepted=False)


def mark_applied(
    status: WorkflowStatusLogger,
    workflow_id: str,
    recommendation_id: str,
    responder: str,
    value: Optional[float] = None,
) -> RecommendationItem:
    """Record that a person made the recommended change: it is hidden until the runs from
    now on speak for it again. ``value`` and errors as for :func:`dismiss_recommendation`."""
    return _decide(status, workflow_id, recommendation_id, responder, value, accepted=True)


def _decide(
    status: WorkflowStatusLogger,
    workflow_id: str,
    recommendation_id: str,
    responder: str,
    value: Optional[float],
    accepted: bool,
) -> RecommendationItem:
    with status.store.transaction():
        item = _item(status, workflow_id)
        shown = (item or {}).get("recommendations") or []
        target = next((r for r in shown if r["id"] == recommendation_id), None)
        if target is None and value is None:
            raise KeyError(recommendation_id)
        if item is None:
            item = _new_item(status, workflow_id)
        remaining = [r for r in shown if r["id"] != recommendation_id]
        dismissed = dict(item.get("dismissed") or {})
        value = target.get("value") if target is not None else value
        now = _now()
        dismissed[recommendation_id] = {"by": responder, "at": now, "value": value}
        if accepted:
            dismissed[recommendation_id]["accepted"] = True
        kind, node_id = [*recommendation_id.split(":"), ""][:2]
        record_decision(
            status.store,
            RECOMMENDATION,
            kind,
            (target or {}).get("source") or RULES,
            accepted,
            responder,
            workflow_id,
            node_id or None,
            recommendation_id,
            text=_words(target) if target is not None else None,
            reason=(target or {}).get("reason"),
            value=value,
            at=now,
        )
        seen = set(item.get("acknowledged_ids") or [])
        state = (
            CLOSED
            if not remaining
            else OPEN
            if any(r["id"] not in seen for r in remaining)
            else ACKNOWLEDGED
        )
        status.store.update(
            RECOMMENDATIONS_COLLECTION,
            {"workflow_id": workflow_id},
            {
                "recommendations": remaining,
                "proposed": [p for p in item.get("proposed") or [] if p["id"] != recommendation_id],
                "dismissed": dismissed,
                "status": state,
            },
        )
        return RecommendationItem.model_validate(_public(_item(status, workflow_id) or {}))


def _words(recommendation: Record) -> str:
    """What was recommended, for the decision log."""
    proposed = recommendation.get("source")
    return str(recommendation["detail" if proposed else "title"])


def applied_effect(status: WorkflowStatusLogger, decision: Decision) -> Dict[str, Any]:
    """The node's executions (all nodes' if the decision is on the whole workflow),
    how many of them were ``answered``, first-pass and failure rate in the
    :data:`EFFECT_RUNS` runs ``before`` a decision and the first ones ``after`` it (rates None
    without executions).

    For ``speed`` also ``run_ms``, the median duration of the ``timed_runs`` among them:
    those that succeeded (a failed run may have stopped early), waited for no person and
    ran as a whole, not resumed after a stop."""
    store, collection = status.store, status.runs_collection
    counted = _counted_runs(decision.workflow_id)
    earlier = {**counted, "started_at": {"$lt": decision.at}}
    later = {**counted, "started_at": {"$gte": decision.at}}
    newer = max(0, store.count(collection, later) - EFFECT_RUNS)  # than the first ones after
    before = store.find_latest(collection, earlier, "started_at", EFFECT_RUNS)
    after = store.find_latest(collection, later, "started_at", EFFECT_RUNS, skip=newer)

    def kpis(runs: List[Record]) -> Dict[str, Any]:
        records = _node_records(status, runs)
        executions = [n for n in _finished(records) if decision.node_id in (None, n.get("node_id"))]
        rates = _kpis(_segment(executions))
        if decision.kind != "speed":
            return rates
        times = _run_times(status, runs, records)
        run_ms = _percentile(times, 0.5) if times else None
        return {**rates, "timed_runs": len(times), "run_ms": run_ms}

    return {"before": kpis(before), "after": kpis(after)}


def _run_times(
    status: WorkflowStatusLogger, runs: List[Record], records: List[Record]
) -> List[float]:
    """How long the succeeded ones of some runs took, without those whose duration is not
    the workflow's (see :func:`~tyrocraft.core.analytics.node_durations`)."""
    left_out = {n["run_id"] for n in _waited(status, records)}
    started = Counter(
        (n["run_id"], n["node_id"]) for n in records if n.get("parent_node_id") is None
    )
    left_out |= {run_id for (run_id, _), times in started.items() if times > 1}
    return [
        r["duration_ms"]
        for r in runs
        if r["status"] == SUCCEEDED
        and r["run_id"] not in left_out
        and not r.get("resumed_from")
        and r.get("duration_ms") is not None
    ]


def recommendation_items(
    logger: WorkflowStatusLogger, status: Optional[str] = None
) -> List[RecommendationItem]:
    """The workflows' recommendations items, most recently updated first.

    Args:
        status: Only items with this status (``open``, ``acknowledged``,
            ``closed``; comma-separated for several)
    """
    items = logger.store.find(RECOMMENDATIONS_COLLECTION, {})
    if status:
        allowed = set(status.split(","))
        items = [i for i in items if i.get("status") in allowed]
    found = [RecommendationItem.model_validate(_public(i)) for i in items]
    return sorted(found, key=lambda i: i.updated_at or "", reverse=True)


__all__ = [
    "mark_applied",
    "acknowledge_recommendations",
    "applied_effect",
    "dismiss_recommendation",
    "propose_recommendation",
    "RecommendationConflict",
    "recommendation_items",
    "recommendations",
    "recommendation_item",
    "refresh_recommendations",
    "without_dismissed",
    "without_held_back",
]
