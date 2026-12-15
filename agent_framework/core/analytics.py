"""Workflow analytics: KPIs per workflow and node, their trends, and how a run compares.

:func:`workflow_analytics` reads the records of a
:class:`~agent_framework.core.status_logger.WorkflowStatusLogger` and computes,
over the last ``last`` finished runs of a workflow (all its versions):

- **Workflow**: success rate, run duration and tokens per run (p50, p95).
- **Each node** (every node execution counts, each loop iteration too):
  failure, skip and escalation rate, first-pass rate (succeeded with one LLM
  attempt in one node attempt), mean LLM attempts, correction rate (4+ LLM
  attempts), cap rate (``max_tokens`` lowered by the token budget), human
  review rate, mean confidence, duration and tokens (p50, p95), tool calls and
  their error rate.
- **Trends**: the newest ``recent`` runs against the older ones; a rate that
  moved by ``delta`` or more, with ``min_executions`` in both parts, is listed
  as ``better`` or ``worse``.
- **A run** (``run_id``, left out of its own baseline): its duration and tokens,
  and its node executions' duration, tokens and LLM attempts above the p95.

Counted are succeeded and failed runs; dry runs (tagged ``dry-run``),
cancelled, suspended and running ones are not, and abandoned runs are counted
apart. Below ``min_sample`` executions a rate or percentile is ``None``.

Example:
    >>> from agent_framework.core.analytics import workflow_analytics
    >>> kpis = workflow_analytics(status, "feedback_pipeline", last=50)
    >>> kpis["nodes"]["classify"]["first_pass_rate"]
"""

import math
from collections import defaultdict
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from .status_logger import ABANDONED, FAILED, SKIPPED, SUCCEEDED, WorkflowStatusLogger

DEFAULT_LAST_RUNS = 50
DEFAULT_MIN_SAMPLE = 5
DEFAULT_RECENT_RUNS = 10
DEFAULT_DELTA = 0.10
DEFAULT_MIN_EXECUTIONS = 10
DRY_RUN_TAG = "dry-run"

Record = Dict[str, Any]
# Rates whose rise is an improvement; the others (failure_rate) get worse as they rise
_HIGHER_IS_BETTER = {"success_rate", "first_pass_rate"}
_NODE_TREND_METRICS = ("failure_rate", "first_pass_rate")
_EPSILON = 1e-9  # a change of exactly delta counts despite float rounding


def _percentile(values: Sequence[float], share: float) -> float:
    """Nearest-rank percentile of non-empty values."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def _spread(values: List[float], min_sample: int) -> Dict[str, Optional[float]]:
    if len(values) < min_sample:
        return {"p50": None, "p95": None}
    return {"p50": _percentile(values, 0.5), "p95": _percentile(values, 0.95)}


def _rate(matching: int, total: int, min_sample: int) -> Optional[float]:
    return matching / total if total >= min_sample and total else None


def _mean(values: List[float], min_sample: int) -> Optional[float]:
    return sum(values) / len(values) if len(values) >= min_sample and values else None


def _count(records: Iterable[Record], test: Callable[[Record], bool]) -> int:
    return sum(1 for r in records if test(r))


def _first_pass(node: Record) -> bool:
    return (
        node.get("status") == SUCCEEDED
        and node.get("attempts", 1) == 1
        and node.get("llm_attempts") == 1
    )


def _node_kpis(
    executions: List[Record], tool_calls: List[Record], min_sample: int
) -> Dict[str, Any]:
    total = len(executions)
    tasks = [n for n in executions if n.get("llm_attempts") is not None]
    llm_attempts = [n["llm_attempts"] for n in tasks]
    reviewed = [n for n in executions if n.get("requires_human_review") is not None]
    confidence = [n["confidence"] for n in executions if n.get("confidence") is not None]

    def task_rate(test: Callable[[Record], bool]) -> Optional[float]:
        return _rate(_count(tasks, test), len(tasks), min_sample)

    return {
        "executions": total,
        "failure_rate": _rate(
            _count(executions, lambda n: n["status"] == FAILED), total, min_sample
        ),
        "skip_rate": _rate(_count(executions, lambda n: n["status"] == SKIPPED), total, min_sample),
        "escalation_rate": _rate(
            _count(executions, lambda n: bool(n.get("escalation_id"))), total, min_sample
        ),
        "first_pass_rate": task_rate(_first_pass),
        "mean_llm_attempts": _mean(llm_attempts, min_sample),
        "llm_attempts": _spread(llm_attempts, min_sample),
        "correction_rate": task_rate(lambda n: n["llm_attempts"] >= 4),
        "cap_rate": task_rate(lambda n: "max_tokens_configured" in n),
        "human_review_rate": _rate(
            _count(reviewed, lambda n: bool(n["requires_human_review"])), len(reviewed), min_sample
        ),
        "mean_confidence": _mean(confidence, min_sample),
        "duration_ms": _spread(
            [n["duration_ms"] for n in executions if n.get("duration_ms") is not None], min_sample
        ),
        "tokens": _spread(
            [n["total_tokens"] for n in executions if n.get("total_tokens") is not None],
            min_sample,
        ),
        "tool_calls": len(tool_calls),
        "tool_error_rate": _rate(
            _count(tool_calls, lambda c: c.get("status") != SUCCEEDED), len(tool_calls), min_sample
        ),
    }


def _node_rate(metric: str, executions: List[Record]) -> Optional[float]:
    """A node rate (``failure_rate``, ...) of some executions, whatever their number."""
    rate: Optional[float] = _node_kpis(executions, [], 1)[metric]
    return rate


def _trend(
    metric: str,
    recent: List[Record],
    earlier: List[Record],
    value: Callable[[List[Record]], Optional[float]],
    delta: float,
    min_executions: int,
) -> Optional[Dict[str, Any]]:
    """The metric's change from the earlier to the recent part, if it is large enough."""
    if len(recent) < min_executions or len(earlier) < min_executions:
        return None
    now, before = value(recent), value(earlier)
    if now is None or before is None or abs(now - before) < delta - _EPSILON:
        return None
    improved = (now > before) == (metric in _HIGHER_IS_BETTER)
    return {
        "metric": metric,
        "recent": now,
        "earlier": before,
        "direction": "better" if improved else "worse",
    }


def _above(value: Optional[float], spread: Dict[str, Optional[float]]) -> bool:
    p95 = spread.get("p95")
    return value is not None and p95 is not None and value > p95


def workflow_analytics(
    status: WorkflowStatusLogger,
    workflow_id: str,
    last: int = DEFAULT_LAST_RUNS,
    run_id: Optional[str] = None,
    recent: int = DEFAULT_RECENT_RUNS,
    delta: float = DEFAULT_DELTA,
    min_executions: int = DEFAULT_MIN_EXECUTIONS,
    min_sample: int = DEFAULT_MIN_SAMPLE,
) -> Dict[str, Any]:
    """KPIs of a workflow and its nodes over its last finished runs (see the module docs).

    Args:
        status: The status logger whose store holds the runs
        workflow_id: The workflow, all its versions
        last: How many of the most recent counted runs form the baseline
        run_id: A run to compare with the baseline; it is left out of it
        recent: How many of the newest baseline runs the trends compare
        delta: The change of a rate (0.10: 10 percentage points) that makes a trend
        min_executions: Executions (runs, for the workflow) each part of a trend needs
        min_sample: Executions a rate, mean or percentile needs

    Returns:
        ``runs``, ``abandoned``, ``versions`` (newest first: ``version``,
        ``runs``, ``since``), ``workflow`` and ``nodes`` (by node id) with
        their KPIs and ``trend``, and ``run``: ``marks`` of the run and
        ``nodes`` (by node execution id) of its marked executions, or None
        without ``run_id`` or when there is no such run
    """
    store = status.store
    all_runs = sorted(
        store.find(status.runs_collection, {"workflow_id": workflow_id}),
        key=lambda r: r["started_at"],
        reverse=True,
    )
    real = [r for r in all_runs if DRY_RUN_TAG not in (r.get("tags") or [])]
    counted = [r for r in real if r.get("status") in (SUCCEEDED, FAILED) and r["run_id"] != run_id][
        :last
    ]
    oldest = counted[-1]["started_at"] if counted else None
    abandoned = _count(
        real,
        lambda r: r.get("status") == ABANDONED and (oldest is None or r["started_at"] >= oldest),
    )

    versions: List[Dict[str, Any]] = []
    for entry in counted:
        version = str(entry.get("version"))
        if versions and versions[-1]["version"] == version:
            versions[-1]["runs"] += 1
            versions[-1]["since"] = entry["started_at"]
        else:
            versions.append({"version": version, "runs": 1, "since": entry["started_at"]})

    run_ids = [r["run_id"] for r in counted] + ([run_id] if run_id else [])
    nodes = [
        n
        for n in store.find(status.nodes_collection, {"run_id": {"$in": run_ids}})
        if n.get("status") in (SUCCEEDED, FAILED, SKIPPED)
    ]
    calls = store.find(status.tool_calls_collection, {"run_id": {"$in": run_ids}})
    calls_by_node: Dict[Optional[str], List[Record]] = defaultdict(list)
    for call in calls:
        calls_by_node[call.get("node_run_id")].append(call)
    by_run: Dict[str, List[Record]] = defaultdict(list)
    for node in nodes:
        by_run[node["run_id"]].append(node)

    def run_tokens(rid: str) -> float:
        return sum(n.get("total_tokens") or 0 for n in by_run.get(rid, []))

    def success_rate(runs: List[Record], sample: int = 1) -> Optional[float]:
        return _rate(_count(runs, lambda r: r["status"] == SUCCEEDED), len(runs), sample)

    recent_ids = {r["run_id"] for r in counted[:recent]}
    workflow: Dict[str, Any] = {
        "success_rate": success_rate(counted, min_sample),
        "duration_ms": _spread(
            [r["duration_ms"] for r in counted if r.get("duration_ms") is not None], min_sample
        ),
        "tokens": _spread([run_tokens(r["run_id"]) for r in counted], min_sample),
    }
    trend = _trend(
        "success_rate",
        [r for r in counted if r["run_id"] in recent_ids],
        [r for r in counted if r["run_id"] not in recent_ids],
        success_rate,
        delta,
        min_executions,
    )
    workflow["trend"] = [trend] if trend else []

    baseline_ids = {r["run_id"] for r in counted}
    executions: Dict[str, List[Record]] = defaultdict(list)
    for node in nodes:
        if node["run_id"] in baseline_ids:
            executions[node["node_id"]].append(node)
    node_kpis: Dict[str, Dict[str, Any]] = {}
    for node_id, records in executions.items():
        node_calls = [c for n in records for c in calls_by_node.get(n["node_run_id"], [])]
        kpis = _node_kpis(records, node_calls, min_sample)
        recent_part = [n for n in records if n["run_id"] in recent_ids]
        earlier_part = [n for n in records if n["run_id"] not in recent_ids]
        trends = [
            _trend(
                metric,
                recent_part,
                earlier_part,
                partial(_node_rate, metric),
                delta,
                min_executions,
            )
            for metric in _NODE_TREND_METRICS
        ]
        kpis["trend"] = [t for t in trends if t]
        node_kpis[node_id] = kpis

    viewed = next((r for r in all_runs if r["run_id"] == run_id), None) if run_id else None
    run: Optional[Dict[str, Any]] = None
    if viewed is not None:
        marks = [
            name
            for name, value in (
                ("duration_ms", viewed.get("duration_ms")),
                ("tokens", run_tokens(viewed["run_id"])),
            )
            if _above(value, workflow[name])
        ]
        marked: Dict[str, List[str]] = {}
        for node in by_run.get(viewed["run_id"], []):
            baseline = node_kpis.get(node["node_id"])
            if baseline is None:
                continue
            node_marks = [
                name
                for name, value in (
                    ("duration_ms", node.get("duration_ms")),
                    ("tokens", node.get("total_tokens")),
                    ("llm_attempts", node.get("llm_attempts")),
                )
                if _above(value, baseline[name])
            ]
            if node_marks:
                marked[node["node_run_id"]] = node_marks
        run = {"run_id": viewed["run_id"], "marks": marks, "nodes": marked}

    return {
        "workflow_id": workflow_id,
        "last": last,
        "runs": len(counted),
        "abandoned": abandoned,
        "versions": versions,
        "workflow": workflow,
        "nodes": node_kpis,
        "run": run,
    }
