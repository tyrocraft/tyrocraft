"""Recommendations: what to change in a workflow, from its recorded runs.

:func:`recommendations` applies five rules to each node's executions over the
last runs (see :func:`~agent_framework.core.analytics.node_analysis`):

- ``error``: the same validation error (field and rule) in at least
  ``error_share`` (20%) of the node's executions, and in ``min_executions``
  of them: tighten the system prompt or the output schema for that field.
- ``model``: under otherwise equal settings, another model has a first-pass or
  failure rate better by ``delta`` than the model in use: switch to it.
- ``capping``: executions whose ``max_tokens`` the token budget lowered do worse
  by ``delta`` than the others: raise the budget.
- ``lessons``: executions with lessons in their prompt do worse by ``delta``,
  and by more than chance, than the control group without: none for the node.
- ``change``: the node's newest system prompt, workflow version or tool
  definitions do worse by ``delta`` than the ones before: review or revert it.

A comparison needs ``min_executions`` on both sides. ``delta`` and
``min_executions`` are the trend thresholds of
:func:`~agent_framework.core.analytics.workflow_analytics`. Each recommendation
has a stable ``id``, its ``evidence``, the ``value`` it rests on (a rate
difference, or an error's share) and, where the change is clear, an
``action``: ``changes`` to a copy of the workflow definition (``path`` from the
definition or, with ``node_id``, from that node; ``value`` to set, or ``scale``
to multiply a number by).

People and MCP clients can add their own (:func:`propose_recommendation`): a change of
a node's system prompt (kind ``prompt``) or output schema (``schema``), which stays
until a person applies or dismisses it.

The recommendations of a workflow are kept as one Inbox item in the status
store (:func:`refresh_recommendations`, which the engine calls after each run
if its ``recommendations`` argument says so): ``open`` while it holds recommendations not yet
acknowledged, ``acknowledged`` once a person has seen them, ``closed`` when
none are left. A dismissed recommendation stays hidden until its ``value``
moves by ``delta`` from the dismissed one, an applied one (:func:`accept_recommendation`)
until the runs since then speak for it again. Both go to the decision log
(:mod:`.decisions`); :func:`applied_effect` compares the node before and after.
"""

import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Sequence

from .agent_memory import CONTROL_GROUP, LESSONS_GROUP, checked_lesson
from .analytics import (
    DEFAULT_DELTA,
    DEFAULT_MIN_EXECUTIONS,
    _analyze_node,
    _node_executions,
    _node_kpis,
    _runs,
    _segments,
    _settings,
)
from .assets import content_hash
from .decisions import RECOMMENDATION, RULES, record_decision, source_of
from .records import Decision, RecommendationItem
from .status_logger import WorkflowStatusLogger

RECOMMENDATIONS_COLLECTION = "workflow_recommendations"
DEFAULT_RANGE = 200
DEFAULT_ERROR_SHARE = 0.20
#: Runs before and after an applied recommendation that :func:`applied_effect` compares
EFFECT_RUNS = 50
OPEN, ACKNOWLEDGED, CLOSED = "open", "acknowledged", "closed"
#: What :func:`propose_recommendation` can change of a node, and in words
PROPOSALS = {"prompt": "system prompt", "schema": "output schema"}
MAX_PROMPT_LENGTH = 50_000


class RecommendationConflict(ValueError):
    """Another proposal for the same part of the node waits for a person."""


Record = Dict[str, Any]
_EPSILON = 1e-9
#: How sure the ``lessons`` rule must be (2.6: 1 in 200 without any effect). It is
#: applied after every run, so chance has many tries
MIN_Z_SCORE = 2.6


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _gap(
    worse: Record, better: Record, delta: float, min_executions: int
) -> Optional[Dict[str, Any]]:
    """How much ``worse`` trails ``better`` (segment KPIs), if by ``delta`` or more."""
    if worse["executions"] < min_executions or better["executions"] < min_executions:
        return None
    found = None
    for metric, sign in (("first_pass_rate", 1), ("failure_rate", -1)):
        a, b = worse.get(metric), better.get(metric)
        if a is None or b is None:
            continue
        difference = (b - a) * sign
        if difference >= delta - _EPSILON and (found is None or difference > found["value"]):
            found = {"metric": metric, "value": difference}
    return found


def _kpis(segment: Record) -> Dict[str, Any]:
    return {k: segment.get(k) for k in ("executions", "first_pass_rate", "failure_rate")}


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
        "node_id": node_id,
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


def _model_rule(
    node_id: str, comparisons: List[Record], delta: float, min_executions: int
) -> List[Dict[str, Any]]:
    found = []
    for comparison in comparisons:
        segments = {s["value"]: s for s in comparison["segments"]}
        current = segments.get(comparison["latest"])
        if current is None:
            continue
        best = None
        for candidate in comparison["segments"]:
            if candidate is current:
                continue
            gap = _gap(current, candidate, delta, min_executions)
            if gap and (best is None or gap["value"] > best[1]["value"]):
                best = (candidate, gap)
        if best is None:
            continue
        candidate, gap = best
        metric = gap["metric"]
        found.append(
            _rec(
                "model",
                node_id,
                f"{current['value']}->{candidate['value']}",
                f"Switch {node_id} from {current['value']} to {candidate['value']}",
                f"With the same prompt, parameters and tools, {candidate['value']} has a "
                f"{_metric_text(metric)} of {_percent(candidate[metric])} against "
                f"{_percent(current[metric])}; tokens p50 {candidate['tokens']['p50']} "
                f"against {current['tokens']['p50']}.",
                gap["value"],
                {
                    "metric": metric,
                    "current": current[metric],
                    "better": candidate[metric],
                    "held": comparison["held"],
                    "segments": {s["value"]: _kpis(s) for s in (current, candidate)},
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
    node_id: str, comparisons: List[Record], delta: float, min_executions: int
) -> List[Dict[str, Any]]:
    for comparison in comparisons:
        segments = {s["value"]: s for s in comparison["segments"]}
        capped, free = segments.get("capped"), segments.get("not capped")
        gap = capped and free and _gap(capped, free, delta, min_executions)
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


def _lessons_rule(
    node_id: str, comparisons: List[Record], delta: float, min_executions: int
) -> List[Dict[str, Any]]:
    for comparison in comparisons:
        groups = {s["value"]: s for s in comparison["segments"]}
        taught, control = groups[LESSONS_GROUP], groups[CONTROL_GROUP]
        gap = _gap(taught, control, delta, min_executions)
        if not gap or not _significant(gap["metric"], taught, control):
            continue
        metric = gap["metric"]
        return [
            _rec(
                "lessons",
                node_id,
                "",
                f"Switch agent memory off for {node_id}",
                f"With lessons in its prompt, {node_id}'s {_metric_text(metric)} was "
                f"{_percent(taught[metric])} against {_percent(control[metric])} in the control "
                "group, which ran without them. Switch memory off for the node, or delete the "
                "lessons that mislead it.",
                gap["value"],
                {
                    "metric": metric,
                    "segments": {k: _kpis(s) for k, s in groups.items()},
                },
                {
                    "label": "Switch memory off for the node",
                    "changes": [
                        {"node_id": node_id, "path": "agent_component.memory", "value": False}
                    ],
                },
            )
        ]
    return []


def _significant(metric: str, a: Record, b: Record) -> bool:
    """Whether two segments' rates differ by more than chance (two-proportion z-test)."""
    n, m = a["executions"], b["executions"]
    pooled = (a[metric] * n + b[metric] * m) / (n + m)
    error = math.sqrt(pooled * (1 - pooled) * (1 / n + 1 / m))
    return bool(abs(a[metric] - b[metric]) > MIN_Z_SCORE * error)


def _change_rule(
    node_id: str,
    what: str,
    comparisons: List[Record],
    delta: float,
    min_executions: int,
) -> List[Dict[str, Any]]:
    """The newest value of ``what`` against the one before it, in its largest comparison."""
    for comparison in comparisons:
        segments = comparison["segments"]  # ordered by when each value was first seen
        before, newest = segments[-2], segments[-1]
        if newest["value"] != comparison["latest"]:
            continue  # the newest value is no longer in use
        gap = _gap(newest, before, delta, min_executions)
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


def recommendations(
    status: WorkflowStatusLogger,
    workflow_id: str,
    last: Optional[int] = DEFAULT_RANGE,
    delta: float = DEFAULT_DELTA,
    min_executions: int = DEFAULT_MIN_EXECUTIONS,
    error_share: float = DEFAULT_ERROR_SHARE,
    since: str = "",
) -> List[Dict[str, Any]]:
    """The workflow's recommendations from its last ``last`` counted runs (None: all),
    or those of them started ``since`` a time."""
    _, _, counted = _runs(status, workflow_id, last)
    counted = [r for r in counted if r["started_at"] >= since]
    versions = {r["run_id"]: str(r.get("version")) for r in counted}
    by_node: Dict[str, List[Record]] = defaultdict(list)
    for node in sorted(_node_executions(status, counted), key=lambda n: n.get("started_at") or ""):
        by_node[node["node_id"]].append(node)

    found: List[Dict[str, Any]] = []
    for node_id, executions in by_node.items():
        analysis = _analyze_node(executions, versions, 1, top=50)
        segments = analysis["segments"]
        found += _error_rules(node_id, analysis, min_executions, error_share)
        found += _model_rule(node_id, segments["model"]["comparisons"], delta, min_executions)
        found += _capping_rule(node_id, segments["capped"]["comparisons"], delta, min_executions)
        found += _lessons_rule(node_id, segments["lessons"]["comparisons"], delta, min_executions)
        found += _change_rule(
            node_id,
            "system_prompt",
            segments["system_prompt"]["comparisons"],
            delta,
            min_executions,
        )
        found += _change_rule(
            node_id, "tools", _first_seen_segments(executions, "tools"), delta, min_executions
        )
        found += _change_rule(
            node_id, "version", _version_segments(executions, versions), delta, min_executions
        )
    return found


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
        kpis = _node_kpis(records, [], 1)
        segments.append({"value": version, "label": version, **kpis})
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

    return [r for r in found if not hidden(r)]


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
) -> RecommendationItem:
    """Recommend to change a task node's system prompt or output schema; the workflow's
    Inbox item. It stays until a person applies or dismisses it; the same proposal is not
    made again then (the item is returned as it is).

    Args:
        kind: ``prompt`` or ``schema``
        change: What to change, in words
        reason: The evidence, for the person who decides
        proposed_by: Who proposes it (``mcp`` or ``mcp:<name>``: an MCP client)
        system_prompt: With ``prompt``, the whole new prompt, to open a copy of the
            workflow with

    Raises:
        KeyError: No task node of that ID ran in the workflow
        RecommendationConflict: Another proposal of that kind for the node waits
        ValueError: Another kind, or an empty or too long text
    """
    if kind not in PROPOSALS:
        raise ValueError(f"kind must be one of {', '.join(PROPOSALS)}")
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
    proposal = {
        "id": f"{kind}:{node_id}:{key}",
        "kind": kind,
        "node_id": node_id,
        "title": f"Change the {PROPOSALS[kind]} of {node_id}",
        "detail": change,
        "reason": reason,
        "action": action,
        "source": source_of(proposed_by),
        "proposed_at": now,
        **({} if system_prompt is None else {"system_prompt": system_prompt}),
    }
    with status.store.transaction():
        item = _item(status, workflow_id) or _new_item(status, workflow_id)
        waiting = item.get("proposed") or []
        if proposal["id"] not in (item.get("dismissed") or {}) and all(
            p["id"] != proposal["id"] for p in waiting
        ):
            if any((p["kind"], p["node_id"]) == (kind, node_id) for p in waiting):
                raise RecommendationConflict(
                    f"Another proposal for the {PROPOSALS[kind]} of '{node_id}' waits for a person"
                )
            update = {
                "proposed": [*waiting, proposal],
                "recommendations": [*item["recommendations"], proposal],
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


def acknowledge_recommendations(
    status: WorkflowStatusLogger, workflow_id: str, responder: str
) -> RecommendationItem:
    """Mark the workflow's recommendations as seen: the item closes until a new one comes.

    Raises:
        KeyError: The workflow has no recommendations item
    """
    with status.store.transaction():
        item = _item(status, workflow_id)
        if item is None:
            raise KeyError(workflow_id)
        status.store.update(
            RECOMMENDATIONS_COLLECTION,
            {"workflow_id": workflow_id},
            {
                "status": ACKNOWLEDGED if item.get("recommendations") else CLOSED,
                "acknowledged_ids": [r["id"] for r in item.get("recommendations") or []],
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


def accept_recommendation(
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
    """The node's executions, first-pass and failure rate in the :data:`EFFECT_RUNS` runs
    ``before`` a decision and the first ones ``after`` it (rates None without executions)."""
    _, _, counted = _runs(status, decision.workflow_id, None)
    after = [r for r in counted if r["started_at"] >= decision.at][-EFFECT_RUNS:]
    before = [r for r in counted if r["started_at"] < decision.at][:EFFECT_RUNS]

    def kpis(runs: List[Record]) -> Dict[str, Any]:
        executions = _node_executions(status, runs)
        return _kpis(_node_kpis([n for n in executions if n["node_id"] == decision.node_id], [], 1))

    return {"before": kpis(before), "after": kpis(after)}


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
    "accept_recommendation",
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
]
