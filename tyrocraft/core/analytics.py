"""Workflow analytics: KPIs per workflow and node, their trends, and how a run compares.

:func:`workflow_analytics` reads the records of a
:class:`~tyrocraft.core.status_logger.WorkflowStatusLogger` and computes,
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

Over a longer history (:func:`workflow_history`), the same KPIs as points over a
rolling window of runs; for one node (:func:`node_analysis`), its executions
compared by model, system prompt, capped ``max_tokens`` and lessons used, with
the other recorded settings held equal, and its most frequent errors; and an
overview of all workflows (:func:`analytics_overview`). History and node analysis
also say whether lessons help (:mod:`~tyrocraft.core.lessons_effect`).

Counted are succeeded and failed runs; dry runs (``dry_run``),
cancelled, suspended and running ones are not, and abandoned runs are counted
apart. Below ``min_sample`` executions a rate or percentile is ``None``.

Example:
    >>> from tyrocraft.core.analytics import workflow_analytics
    >>> kpis = workflow_analytics(status, "feedback_pipeline", last=50)
    >>> kpis["nodes"]["classify"]["first_pass_rate"]
"""

import json
import math
import re
from collections import defaultdict
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .agent_component import CUT_OFF_ERROR
from .agent_memory import CONTROL_GROUP, LESSONS_GROUP
from .dependency_graph import top_level_containers
from .lessons_effect import HARM, HELP, Stratum, lessons_effect, no_answer
from .status_logger import (
    ABANDONED,
    FAILED,
    SKIPPED,
    SUCCEEDED,
    WorkflowStatusLogger,
    was_rejected,
)

DEFAULT_LAST_RUNS = 50
DEFAULT_MIN_SAMPLE = 5
DEFAULT_RECENT_RUNS = 10
DEFAULT_DELTA = 0.10
DEFAULT_MIN_EXECUTIONS = 10
#: How sure it must be that a difference between two groups isn't chance
DEFAULT_CERTAINTY = 0.95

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


def _success_rate(runs: List[Record], min_sample: int) -> Optional[float]:
    """The share of succeeded runs, of those no person rejected: a rejection is a decision
    about a run that worked."""
    judged = [r for r in runs if not r.get("rejected")]
    return _rate(_count(judged, lambda r: r["status"] == SUCCEEDED), len(judged), min_sample)


def _count(records: Iterable[Record], test: Callable[[Record], bool]) -> int:
    return sum(1 for r in records if test(r))


def _first_pass(node: Record) -> bool:
    return (
        node.get("status") == SUCCEEDED
        and node.get("attempts", 1) == 1
        and node.get("llm_attempts") == 1
    )


def run_first_pass(nodes: List[Record]) -> Optional[bool]:
    """Whether every task node of a run passed first time (None: it ran none)."""
    tasks = [n for n in nodes if n.get("llm_attempts") is not None]
    return all(_first_pass(n) for n in tasks) if tasks else None


def _first_passes(runs: List[Record], by_run: Dict[str, List[Record]]) -> List[bool]:
    """Of the runs with task nodes, whether each passed first time."""
    passes = (run_first_pass(by_run.get(r["run_id"], [])) for r in runs)
    return [p for p in passes if p is not None]


def execution_kpis(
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
            _count(executions, lambda n: n["status"] == FAILED and not was_rejected(n)),
            total,
            min_sample,
        ),
        "rejection_rate": _rate(_count(executions, was_rejected), total, min_sample),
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
    rate: Optional[float] = execution_kpis(executions, [], 1)[metric]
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


def real_runs(workflow_id: str) -> Dict[str, Any]:
    """The store query for a workflow's runs that are no dry runs."""
    return {"workflow_id": workflow_id, "dry_run": {"$exists": False}}


def _counted_runs(workflow_id: str) -> Dict[str, Any]:
    """The store query for a workflow's counted runs: real ones that succeeded or failed."""
    return {**real_runs(workflow_id), "status": {"$in": [SUCCEEDED, FAILED]}}


def last_runs(
    status: WorkflowStatusLogger,
    workflow_id: str,
    last: Optional[int],
    exclude: Optional[str] = None,
) -> List[Record]:
    """A workflow's last ``last`` counted runs (None: all) without ``exclude``, newest
    first; the store loads only those."""
    query = _counted_runs(workflow_id)
    if exclude is not None:
        query["run_id"] = {"$ne": exclude}
    if last is not None:
        found = status.store.find_latest(status.runs_collection, query, "started_at", last)
        return status.with_rejections(found)
    found = [r for r in status.store.find(status.runs_collection, query) if r.get("run_id")]
    found = status.with_rejections(found)
    return sorted(found, key=lambda r: str(r.get("started_at") or ""), reverse=True)


def _node_records(status: WorkflowStatusLogger, runs: List[Record]) -> List[Record]:
    """All node execution records of some runs, whatever their status."""
    run_ids = [r["run_id"] for r in runs if r.get("run_id")]
    return list(status.store.find(status.nodes_collection, {"run_id": {"$in": run_ids}}))


def _finished(records: List[Record]) -> List[Record]:
    """The node executions that ended (succeeded, failed or skipped)."""
    return [n for n in records if n.get("status") in (SUCCEEDED, FAILED, SKIPPED)]


def node_executions(status: WorkflowStatusLogger, runs: List[Record]) -> List[Record]:
    """The finished node executions of some runs."""
    return _finished(_node_records(status, runs))


def _waited(status: WorkflowStatusLogger, records: List[Record]) -> List[Record]:
    """The node executions that waited for a person, themselves or in the run they started."""
    waited = [n for n in records if n.get("escalation_id")]
    started = {n["child_run_id"]: n for n in records if n.get("child_run_id")}
    if started:
        inside = status.store.find(status.nodes_collection, {"run_id": {"$in": list(started)}})
        waited += [started[n["run_id"]] for n in _waited(status, inside)]
    return waited


def node_durations(
    status: WorkflowStatusLogger,
    workflow_definition: Dict[str, Any],
    runs: List[Record],
    records: List[Record],
    min_executions: int = DEFAULT_MIN_EXECUTIONS,
) -> Dict[str, float]:
    """The median duration in ms of each top-level node over its executions in ``records``
    (all node execution records of the workflow's ``runs``, whatever their status).

    Left out are executions that waited for a person, or ran a node that did, and those
    that may have restored a part from checkpoints: of runs that resume another one, and
    of nodes that a run started twice. A node with fewer than ``min_executions`` others
    has no duration, or 0 if some waited: the time of people is not the workflow's.
    """
    durations: Dict[str, float] = {}
    for node_id, (times, waited) in _whole_executions(
        status, workflow_definition, runs, records
    ).items():
        if len(times) >= min_executions:
            durations[node_id] = _percentile(list(times.values()), 0.5)
        elif waited:
            durations[node_id] = 0.0
    return durations


def _whole_executions(
    status: WorkflowStatusLogger,
    workflow_definition: Dict[str, Any],
    runs: List[Record],
    records: List[Record],
) -> Dict[str, Tuple[Dict[str, float], bool]]:
    """For each top-level node with records, how long it took in each run that counts for
    :func:`node_durations`, and whether it waited for a person in any."""
    resumed = {r["run_id"] for r in runs if r.get("resumed_from")}
    owner = top_level_containers(workflow_definition)
    waited = {
        (n["run_id"], owner.get(n["node_id"], n["node_id"])) for n in _waited(status, records)
    }
    by_node: Dict[str, Dict[str, List[Record]]] = defaultdict(lambda: defaultdict(list))
    for record in records:
        if record["run_id"] not in resumed:
            by_node[record["node_id"]][record["run_id"]].append(record)
    found: Dict[str, Tuple[Dict[str, float], bool]] = {}
    for node in workflow_definition.get("nodes", []):
        node_id = node.get("node_id")
        if node_id in owner or node_id not in by_node:
            continue
        times = {
            run_id: executions[0]["duration_ms"]
            for run_id, executions in by_node[node_id].items()
            if len(executions) == 1
            and (run_id, node_id) not in waited
            and executions[0].get("duration_ms") is not None
        }
        found[node_id] = times, any((run_id, node_id) in waited for run_id in by_node[node_id])
    return found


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
    counted = last_runs(status, workflow_id, last, exclude=run_id)
    gone = {**real_runs(workflow_id), "status": ABANDONED}
    if counted:
        gone["started_at"] = {"$gte": counted[-1]["started_at"]}
    abandoned = store.count(status.runs_collection, gone)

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
        return _success_rate(runs, sample)

    recent_ids = {r["run_id"] for r in counted[:recent]}
    workflow: Dict[str, Any] = {
        "success_rate": success_rate(counted, min_sample),
        "rejection_rate": _rate(
            _count(counted, lambda r: bool(r.get("rejected"))), len(counted), min_sample
        ),
        "duration_ms": _spread(
            [r["duration_ms"] for r in counted if r.get("duration_ms") is not None], min_sample
        ),
        "tokens": _spread([run_tokens(r["run_id"]) for r in counted], min_sample),
    }

    def first_pass_rate(runs: List[Record]) -> Optional[float]:
        passes = _first_passes(runs, by_run)
        return _rate(sum(passes), len(passes), min_executions)

    newest = [r for r in counted if r["run_id"] in recent_ids]
    before = [r for r in counted if r["run_id"] not in recent_ids]
    moved = [
        _trend(metric, newest, before, value, delta, min_executions)
        for metric, value in (
            ("success_rate", success_rate),
            ("first_pass_rate", first_pass_rate),
        )
    ]
    workflow["trend"] = [t for t in moved if t]

    baseline_ids = {r["run_id"] for r in counted}
    executions: Dict[str, List[Record]] = defaultdict(list)
    for node in nodes:
        if node["run_id"] in baseline_ids:
            executions[node["node_id"]].append(node)
    node_kpis: Dict[str, Dict[str, Any]] = {}
    for node_id, records in executions.items():
        node_calls = [c for n in records for c in calls_by_node.get(n["node_run_id"], [])]
        kpis = execution_kpis(records, node_calls, min_sample)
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

    viewed = (
        store.find_one(status.runs_collection, {"run_id": run_id, "workflow_id": workflow_id})
        if run_id
        else None
    )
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
        "workflow_name": counted[0].get("workflow_name") if counted else None,
        "last_run_at": counted[0]["started_at"] if counted else None,
        "last": last,
        "runs": len(counted),
        "abandoned": abandoned,
        "versions": versions,
        "workflow": workflow,
        "nodes": node_kpis,
        "run": run,
    }


# ------------------------------------------------------------------ overview


def analytics_overview(
    status: WorkflowStatusLogger, last: int = DEFAULT_LAST_RUNS, **options: Any
) -> List[Dict[str, Any]]:
    """One row per workflow with counted runs: its KPIs over its last runs and the
    nodes whose rates got worse (``degrading_nodes``).

    Degrading workflows (a node or the success rate got worse) come first, then
    by the latest run. ``options`` go to :func:`workflow_analytics`.
    """
    rows = []
    for workflow_id in status.store.distinct(status.runs_collection, "workflow_id"):
        kpis = workflow_analytics(status, workflow_id, last=last, **options)
        if not kpis["runs"]:
            continue
        workflow = kpis["workflow"]
        rows.append(
            {
                "workflow_id": workflow_id,
                "workflow_name": kpis["workflow_name"],
                "runs": kpis["runs"],
                "last": last,
                "last_run_at": kpis["last_run_at"],
                "success_rate": workflow["success_rate"],
                "trend": workflow["trend"],
                "duration_ms": workflow["duration_ms"],
                "tokens": workflow["tokens"],
                "degrading_nodes": sorted(
                    node_id
                    for node_id, node in kpis["nodes"].items()
                    if any(t["direction"] == "worse" for t in node["trend"])
                ),
            }
        )
    rows.sort(key=lambda r: r["last_run_at"], reverse=True)
    rows.sort(
        key=lambda r: (
            not (r["degrading_nodes"] or any(t["direction"] == "worse" for t in r["trend"]))
        )
    )
    return rows


# ------------------------------------------------------------------- history


def workflow_history(
    status: WorkflowStatusLogger,
    workflow_id: str,
    last: Optional[int] = 200,
    window: int = DEFAULT_RECENT_RUNS,
    min_sample: int = DEFAULT_MIN_SAMPLE,
    delta: float = DEFAULT_DELTA,
    min_executions: int = DEFAULT_MIN_EXECUTIONS,
    certainty: float = DEFAULT_CERTAINTY,
) -> Dict[str, Any]:
    """KPIs over a rolling window of ``window`` consecutive runs, oldest first.

    Of the last ``last`` counted runs (None: all), one point per run from the
    ``window``-th on, over it and the runs before it: for the workflow
    ``success_rate``, ``first_pass_rate`` (runs whose task nodes all passed first
    time, of those with task nodes), ``duration_p95`` and ``tokens`` (mean per
    run); for each
    node ``failure_rate``, ``first_pass_rate``, ``mean_llm_attempts`` and
    ``mean_lessons_used``. A value needs ``min_sample`` executions, else it is
    None. ``versions`` marks where each version starts (``index`` into the runs).
    ``lessons`` says whether lessons help, from all nodes' executions in these runs (see
    :func:`node_analysis`).
    """
    counted = last_runs(status, workflow_id, last)
    runs = counted[::-1]
    versions: List[Dict[str, Any]] = []
    for index, run in enumerate(runs):
        version = str(run.get("version"))
        if not versions or versions[-1]["version"] != version:
            versions.append({"version": version, "index": index, "since": run["started_at"]})

    by_run: Dict[str, List[Record]] = defaultdict(list)
    node_types: Dict[str, str] = {}  # in the order the nodes first ran
    for node in sorted(node_executions(status, runs), key=lambda n: n.get("started_at") or ""):
        by_run[node["run_id"]].append(node)
        node_types.setdefault(node["node_id"], node.get("node_type", "task"))

    def tokens(run: Record) -> float:
        return sum(n.get("total_tokens") or 0 for n in by_run.get(run["run_id"], []))

    points: List[Dict[str, Any]] = []
    node_points: Dict[str, List[Dict[str, Any]]] = {node_id: [] for node_id in node_types}
    for end in range(window - 1, len(runs)):
        part = runs[end - window + 1 : end + 1]
        point = {"index": end, "run_id": runs[end]["run_id"], "started_at": runs[end]["started_at"]}
        durations = [r["duration_ms"] for r in part if r.get("duration_ms") is not None]
        passes = _first_passes(part, by_run)
        points.append(
            {
                **point,
                "success_rate": _success_rate(part, min_sample),
                "first_pass_rate": _rate(sum(passes), len(passes), min_sample),
                "duration_p95": _spread(durations, min_sample)["p95"],
                "tokens": _mean([tokens(r) for r in part], min_sample),
            }
        )
        executions: Dict[str, List[Record]] = defaultdict(list)
        for run in part:
            for node in by_run.get(run["run_id"], []):
                executions[node["node_id"]].append(node)
        for node_id in node_types:
            records = executions.get(node_id, [])
            kpis = execution_kpis(records, [], min_sample)
            used = [n["memory"]["used"] for n in records if isinstance(n.get("memory"), dict)]
            node_points[node_id].append(
                {
                    **point,
                    "executions": len(records),
                    "failure_rate": kpis["failure_rate"],
                    "first_pass_rate": kpis["first_pass_rate"],
                    "mean_llm_attempts": kpis["mean_llm_attempts"],
                    "mean_lessons_used": _mean(used, min_sample),
                }
            )
    return {
        "workflow_id": workflow_id,
        "workflow_name": counted[0].get("workflow_name") if counted else None,
        "last": last,
        "runs": len(runs),
        "window": window,
        "versions": versions,
        "workflow": points,
        "nodes": [
            {"node_id": n, "node_type": kind, "points": node_points[n]}
            for n, kind in node_types.items()
        ],
        "lessons": lessons_answer(
            [n for nodes in by_run.values() for n in nodes],
            delta,
            min_executions,
            certainty,
            limited=len(runs) == last,
        ),
    }


# ----------------------------------------------------------- node analysis

LESSON_GROUPS = {CONTROL_GROUP: "without (control group)", LESSONS_GROUP: "with lessons"}
_SEGMENT_KPIS = (
    "executions",
    "failure_rate",
    "first_pass_rate",
    "mean_llm_attempts",
    "duration_ms",
    "tokens",
)
_REQUIRED = re.compile(r"'([^']*)' is a required property")
_SCHEMA_ERROR = re.compile(r"^At '([^']*)': (.*?)(?: \(schema path: ([^)]*)\))?$", re.DOTALL)
_DERIVED = re.compile(r"^Derived field '([^']*)' has empty value$")
_VALUES = re.compile(r"'[^']*'|\"[^\"]*\"|\b\d+(?:\.\d+)?\b")


def error_group(message: str) -> Tuple[str, str]:
    """The ``(field, rule)`` a validation error is about, without the values it quotes.

    Array indices become ``*`` (``items.*.id``); a missing property is named in
    the field (``required``). An error of another form keeps its text with quoted
    values and numbers replaced by ``…`` as the rule.
    """
    match = _SCHEMA_ERROR.match(message)
    if match:
        path, text, schema_path = match.groups()
        field = re.sub(r"(?<![^.])\d+(?![^.])", "*", path)
        rule = schema_path.split(".")[-1] if schema_path else "invalid"
        missing = _REQUIRED.match(text) if rule == "required" else None
        if missing:
            field = missing[1] if field == "root" else f"{field}.{missing[1]}"
        return ("" if field == "root" else field), rule
    derived = _DERIVED.match(message)
    if derived:
        return derived[1], "empty"
    if message.startswith("Failed to parse LLM response as JSON"):
        return "", "json"
    if message.startswith(CUT_OFF_ERROR):
        return "", "cut off"
    return "", " ".join(_VALUES.sub("…", message).split())[:120]


def _settings(node: Record) -> Dict[str, Any]:
    """The recorded settings of a task node execution's last LLM request."""
    parameters = node["llm_parameters"]
    memory = node.get("memory")
    return {
        "model": parameters.get("model") or node.get("model"),
        "system_prompt": node.get("system_prompt_hash"),
        "parameters": {k: v for k, v in parameters.items() if k not in ("model", "max_tokens")},
        "tools": sorted(
            f"{t['server']}.{t['tool']}#{t['hash'][:8]}" for t in node.get("tools") or []
        ),
        # Of the control group. It changes over time, as other things may
        "control_share": memory.get("share") if isinstance(memory, dict) else None,
    }


def lessons_group(node: Record) -> Optional[str]:
    """Whether the execution got its lessons or, at random, not (None: it had none to get)."""
    memory = node.get("memory")
    return memory.get("group") if isinstance(memory, dict) else None


def lessons_answer(
    executions: List[Record],
    delta: float,
    min_executions: int,
    certainty: float,
    limited: bool,
    name_steps: bool = True,
) -> Dict[str, Any]:
    """Whether lessons help in these executions, compared within the same node and settings.
    Of several nodes, those with a clear effect of their own are named: they may differ from
    the whole (``name_steps``: False leaves the names out)."""
    tasks = [
        n
        for n in executions
        if isinstance(n.get("llm_parameters"), dict) and n.get("llm_attempts") is not None
    ]
    if not tasks:
        asked = any(n.get("llm_attempts") is not None for n in executions)
        return no_answer("not_recorded" if asked else "no_model")
    grouped = [n for n in tasks if lessons_group(n) in LESSON_GROUPS]
    if not grouped:
        remembered = any(isinstance(n.get("memory"), dict) for n in tasks)
        return no_answer("no_lessons" if remembered else "memory_off")
    counts: Dict[str, List[int]] = defaultdict(lambda: [0, 0, 0, 0])  # as a Stratum
    for node in grouped:
        count = counts[json.dumps([node["node_id"], _settings(node)], sort_keys=True, default=str)]
        first = 0 if lessons_group(node) == LESSONS_GROUP else 2
        count[first] += _first_pass(node)
        count[first + 1] += 1
    if not any(taught for _, taught, _, _ in counts.values()):
        return no_answer("only_control_group")
    if not any(control for _, _, _, control in counts.values()):
        return no_answer("no_control_group")
    strata: List[Stratum] = [(a, n, b, m) for a, n, b, m in counts.values() if n and m]
    if not strata:
        return no_answer("no_equal_settings")
    left_out = len(grouped) - sum(n + m for _, n, _, m in strata)
    thresholds = (delta, min_executions, certainty, limited)
    by_node: Dict[str, List[Record]] = defaultdict(list)
    for node in grouped:
        by_node[node["node_id"]].append(node)
    steps: Optional[Dict[str, List[str]]] = None
    if name_steps and len(by_node) > 1:
        alone = {n: lessons_answer(own, *thresholds)["answer"] for n, own in by_node.items()}
        steps = {kind: [n for n, a in alone.items() if a == kind] for kind in (HELP, HARM)}
    return lessons_effect(strata, *thresholds, left_out, steps)


def _segments(
    tasks: List[Record],
    dimension: str,
    value: Callable[[Record], Any],
    held: Sequence[str],
    labels: Dict[Any, str],
    order: Callable[[Any], Any],
    min_sample: int,
) -> Dict[str, Any]:
    """Executions compared by one dimension among those whose ``held`` settings are equal."""
    groups: Dict[str, List[Record]] = defaultdict(list)
    for node in tasks:
        settings = _settings(node)
        key = json.dumps([settings[name] for name in held], sort_keys=True, default=str)
        groups[key].append(node)
    comparisons: List[Dict[str, Any]] = []
    not_comparable = 0
    for records in groups.values():
        by_value: Dict[Any, List[Record]] = defaultdict(list)
        for node in records:
            by_value[value(node)].append(node)
        if len(by_value) < 2:
            not_comparable += len(records)
            continue
        segments = []
        for segment_value in sorted(by_value, key=order):
            kpis = execution_kpis(by_value[segment_value], [], min_sample)
            segments.append(
                {
                    "value": segment_value,
                    "label": labels.get(segment_value, str(segment_value)),
                    **{name: kpis[name] for name in _SEGMENT_KPIS},
                }
            )
        settings = _settings(records[0])
        comparisons.append(
            {
                "held": {name: _short(name, settings[name]) for name in held},
                "executions": len(records),
                "segments": segments,
                "latest": value(records[-1]),  # the value of the newest execution
            }
        )
    comparisons.sort(key=lambda c: c["executions"], reverse=True)
    return {"dimension": dimension, "comparisons": comparisons, "not_comparable": not_comparable}


def _short(name: str, value: Any) -> Any:
    return value[:8] if name == "system_prompt" and isinstance(value, str) else value


def node_analysis(
    status: WorkflowStatusLogger,
    workflow_id: str,
    node_id: str,
    last: Optional[int] = 200,
    min_sample: int = DEFAULT_MIN_SAMPLE,
    top: int = 10,
    delta: float = DEFAULT_DELTA,
    min_executions: int = DEFAULT_MIN_EXECUTIONS,
    certainty: float = DEFAULT_CERTAINTY,
) -> Dict[str, Any]:
    """A node's executions over the last ``last`` counted runs (None: all), compared
    by segment, and its most frequent errors.

    ``segments`` compares by ``model`` and ``system_prompt`` among executions whose
    other settings (model, system prompt, LLM parameters but ``max_tokens``, tool
    definitions) are equal, and by ``capped`` (``max_tokens`` lowered by the
    token budget) and ``lessons`` (``lessons`` in the prompt, or left out at
    random: ``control``) among those whose settings are all equal, for ``lessons`` also the
    share of the control group (``control_share``). Each comparison lists the settings
    it ``held`` and its segments' KPIs; ``not_comparable`` counts the executions
    that had no other value to be compared with. Only executions with the last
    LLM request fields count.

    ``errors`` groups the errors by ``source`` (``response``: of the last
    response, ``correction``: of the one before, quoted on a retry, ``failure``: the
    error type a failed execution ended with), ``field`` and ``rule`` (see
    :func:`error_group`), most executions first: ``executions``, ``count``,
    ``share`` of the node's executions, ``with_lessons`` (executions that got it
    with lessons in their prompt), ``last_seen`` and the latest ``example``.

    ``lessons`` says whether lessons help (:func:`~tyrocraft.core.lessons_effect.lessons_effect`):
    the ``answer``, or None with the ``reason``, and a ``text``. ``delta`` is the smallest
    difference of the first-pass rates that matters, ``min_executions`` what each group needs,
    ``certainty`` (from 0 to below 1) that of the confidence interval.
    """
    counted = last_runs(status, workflow_id, last)
    versions = {r["run_id"]: str(r.get("version")) for r in counted}
    executions = [n for n in node_executions(status, counted) if n["node_id"] == node_id]
    return {
        "workflow_id": workflow_id,
        "node_id": node_id,
        "last": last,
        "runs": len(counted),
        **analyze_node(executions, versions, min_sample, top),
        "lessons": lessons_answer(
            executions, delta, min_executions, certainty, limited=len(counted) == last
        ),
    }


def analyze_node(
    executions: List[Record], versions: Dict[str, str], min_sample: int, top: int
) -> Dict[str, Any]:
    """``executions``, ``segments`` and ``errors`` of a node's executions (see node_analysis);
    ``versions``: the workflow version of each run (run_id -> version)."""
    executions = sorted(executions, key=lambda n: n.get("started_at") or "")
    tasks = [n for n in executions if isinstance(n.get("llm_parameters"), dict)]

    first_seen: Dict[str, Record] = {}
    for node in tasks:
        first_seen.setdefault(node.get("system_prompt_hash") or "", node)
    prompt_labels = {
        h: f"{h[:8]} · since {(n.get('started_at') or '')[:10]} · {versions.get(n['run_id'])}"
        for h, n in first_seen.items()
    }
    prompt_order = {h: i for i, h in enumerate(first_seen)}
    settings = ("model", "system_prompt", "parameters", "tools")
    segments = {
        "model": _segments(
            tasks,
            "model",
            lambda n: _settings(n)["model"],
            [s for s in settings if s != "model"],
            {},
            str,
            min_sample,
        ),
        "system_prompt": _segments(
            tasks,
            "system_prompt",
            lambda n: n.get("system_prompt_hash") or "",
            [s for s in settings if s != "system_prompt"],
            prompt_labels,
            lambda h: prompt_order.get(h, 0),
            min_sample,
        ),
        "capped": _segments(
            tasks,
            "capped",
            lambda n: "capped" if "max_tokens_configured" in n else "not capped",
            settings,
            {},
            str,
            min_sample,
        ),
        "lessons": _segments(
            [n for n in tasks if lessons_group(n) in LESSON_GROUPS],
            "lessons",
            lessons_group,
            (*settings, "control_share"),
            LESSON_GROUPS,
            list(LESSON_GROUPS).index,
            min_sample,
        ),
    }

    errors: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    def add(source: str, field: str, rule: str, node: Record, example: str) -> None:
        entry = errors.setdefault(
            (source, field, rule),
            {"source": source, "field": field, "rule": rule, "count": 0, "runs": set()},
        )
        entry["count"] += 1
        entry["runs"].add(node["node_run_id"])
        entry["last_seen"] = node.get("started_at")
        entry["example"] = example

    for node in executions:
        for source, key in (("response", "validation_errors"), ("correction", "correction_errors")):
            for message in node.get(key) or []:
                add(source, *error_group(message), node, message)
        if node.get("status") == FAILED and not was_rejected(node):
            kind = node.get("error_cause") or node.get("error_type") or "unknown"
            add("failure", "", kind, node, node.get("error") or kind)
    ranked = sorted(errors.values(), key=lambda e: len(e["runs"]), reverse=True)[:top]
    taught = {n["node_run_id"] for n in tasks if lessons_group(n) == LESSONS_GROUP}
    for entry in ranked:
        runs = entry.pop("runs")
        entry["executions"] = len(runs)
        entry["with_lessons"] = len(runs & taught)
        entry["share"] = entry["executions"] / len(executions)
    return {"executions": len(executions), "segments": segments, "errors": ranked}
