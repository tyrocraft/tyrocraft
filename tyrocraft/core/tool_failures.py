"""Unreliable tools: tool nodes whose calls often fail with the same kind of error.

:func:`tool_findings` counts, for each tool node, the executions that got an error, also
when a retry then succeeded, by its kind (:data:`KINDS`):

- ``timeout``: the call reached its server's time limit;
- ``connection``: the server couldn't be reached, or the connection was lost;
- ``tool_error``: the tool answered with an error;
- ``step_timeout``: the call succeeded, but took longer than the node may;
- ``invalid_output``: the result didn't match the node's ``output_schema``.

What it recommends depends on what the workflow does about a failure now. If executions often
fail in the end, a person chooses: ask someone when that happens, go on without the result
(only if nothing else needs it), or retry, if nothing does yet. A node's own time limit can be
raised; the server's belongs to the project, so there is only a hint.

Calls with side effects are never retried by a recommendation: after most errors nobody knows
whether the call went through. So the recommendation is to stop retries that nobody approves. A
retry is only recommended if the calls' records say that the tool has no side effects.

A recommendation only adds to the node's ``error_handling``: a ``fallback_node`` that it no longer
named would run in every run.
"""

import logging
import math
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from .analytics import _percentile
from .decision_limits import percent
from .dependency_graph import DependencyGraph, get_child_node_ids
from .node_executor import DEFAULT_MAX_RETRIES, timeout_to_seconds
from .status_logger import SUCCEEDED

logger = logging.getLogger(__name__)

Record = Dict[str, Any]
_EPSILON = 1e-9
#: Each kind of error, as the title of a finding and as what an execution "got"
KINDS = {
    "timeout": ("often times out", "reached the time limit of the call"),
    "connection": ("often can't be reached", "couldn't reach the tool or lost the connection"),
    "tool_error": ("often returns an error", "got an error from the tool"),
    "step_timeout": (
        "often takes longer than the step may",
        "got the result after the time limit of the step",
    ),
    "invalid_output": (
        "often returns something else than expected",
        "got a result that doesn't match the output schema",
    ),
}
#: A call's ``error_type`` in the status records, as a kind
_CALL_ERRORS = {
    "timeout": "timeout",
    "tool_error": "tool_error",
    "ToolConnectionError": "connection",
}
#: A new time limit of a node, as a multiple of the longest call that succeeded
_HEADROOM = 1.5


class _Handling(NamedTuple):
    """What the workflow does when the node fails."""

    #: The node's own error handling over the workflow's default
    config: Dict[str, Any]
    #: Whether the node itself deals with it, e.g. by a fallback, so that no node around it does
    by_itself: bool
    #: Whether anything else than failing the run follows
    handled: bool
    #: Whether the node may run again without anybody deciding it, also by a node around it
    repeats: bool


def tool_findings(
    definition: Dict[str, Any],
    executions: Dict[str, List[Record]],
    calls: List[Record],
    min_executions: int,
    error_share: float,
) -> List[Dict[str, Any]]:
    """The findings on each tool node of ``definition``, from its finished ``executions``
    (by node ID) and the tool ``calls`` of their runs: one for each kind of error that at
    least ``min_executions`` of them got, and ``error_share`` of all."""
    by_execution: Dict[Any, List[Record]] = {}
    for call in sorted(calls, key=lambda c: str(c.get("called_at"))):
        by_execution.setdefault(call.get("node_run_id"), []).append(call)
    found: List[Dict[str, Any]] = []
    graph = DependencyGraph(definition)
    for node_id, node in graph.nodes.items():
        records = executions.get(node_id)
        if graph.get_node_type(node_id) != "tool" or not records:
            continue
        try:
            found += _node_findings(
                definition, graph, node, records, by_execution, min_executions, error_share
            )
        except Exception:  # noqa: BLE001 - one node must not hide the others' findings
            logger.warning("Can't look for tool errors at %s", node_id, exc_info=True)
    return found


def _node_findings(
    definition: Dict[str, Any],
    graph: DependencyGraph,
    node: Dict[str, Any],
    records: List[Record],
    by_execution: Dict[Any, List[Record]],
    min_executions: int,
    error_share: float,
) -> List[Dict[str, Any]]:
    config = node.get("tool_config") or {}
    server, tool = config.get("server"), config.get("tool")
    own_limit = timeout_to_seconds(node.get("timeout"))
    most = (definition.get("inherited_constraints") or {}).get("max_node_execution_time_seconds")
    limit = min((float(t) for t in (own_limit, most) if t), default=None)
    got: Dict[str, List[Tuple[Record, List[Record]]]] = {}
    of_tool: List[Record] = []
    total = 0
    succeeded = {_place(r): n for n, r in enumerate(records) if r["status"] == SUCCEEDED}
    in_the_end = set()  # the executions that failed, and no node around them ran them again
    handling = _handling(definition, graph, node)
    for number, record in enumerate(records):
        made = by_execution.get(record.get("node_run_id"), [])
        calls = [c for c in made if (c.get("server"), c.get("tool")) == (server, tool)]
        if made and not calls:
            continue  # an earlier version called another tool
        if handling.config.get("strategy") == "fallback":
            record = {**record, "attempts": None}  # maybe those of the fallback node
        total += 1
        of_tool += calls
        if record["status"] != SUCCEEDED and succeeded.get(_place(record), -1) < number:
            in_the_end.add(record.get("node_run_id"))
        for kind, failed_calls in _errors(
            record, calls, server, limit, "output_schema" in config
        ).items():
            got.setdefault(kind, []).append((record, failed_calls))

    def often(count: int) -> bool:
        return count >= min_executions and count / total >= error_share - _EPSILON

    side_effects = _side_effects(of_tool)
    durations = [
        s for c in of_tool if c.get("status") == SUCCEEDED and (s := _seconds(c)) is not None
    ]
    found = []
    for kind in (k for k in KINDS if often(len(got.get(k, [])))):
        failed = sum(r.get("node_run_id") in in_the_end for r, _ in got[kind])
        failed_calls = [c for _, calls in got[kind] for c in calls]
        # The tool answered, or was never called: else nobody knows whether the call went through
        uncertain = kind != "tool_error" and bool(failed_calls)
        approved = all(c.get("escalation_id") for c in failed_calls)  # each by a person
        options: List[Dict[str, Any]] = []
        notes: List[str] = []
        if kind == "timeout":
            notes.append(_server_limit(server, failed_calls, durations))
        elif kind == "step_timeout":
            raised = _raised(own_limit, most, durations)
            if raised:
                value = {"value": raised, "unit": "seconds"}
                options.append(
                    _option(node, f"Allow {raised:g} seconds for the step", "timeout", value)
                )
            elif most and limit == float(most):
                notes.append(
                    f"The workflow allows each step {limit:g} seconds "
                    "(max_node_execution_time_seconds)."
                )
            else:
                notes.append(f"The step's own limit is {limit:g} seconds.")
        if side_effects and uncertain and not approved and handling.repeats:
            notes.append(
                "The tool changes something, and the call may have gone through all the same: "
                "a retry can then do it twice."
            )
            options.append(_stop(node, handling))
        else:
            if side_effects is None and uncertain and handling.repeats:
                notes.append(
                    "It isn't known whether the tool changes something. If it does, the call may "
                    "have gone through all the same, and a retry can do it twice."
                )
            if not handling.handled and often(failed):
                if side_effects is False and not handling.repeats:
                    options.append(_retry(node, handling))
                options.append(_ask(node, handling, side_effects is not False))
                if not (side_effects and uncertain):
                    needed, note = _without_result(definition, graph, node["node_id"])
                    if not needed:
                        options.append(_skip(node, handling))
                    if note:
                        notes.append(note)
        if not options and kind not in ("timeout", "step_timeout"):
            continue
        evidence = {
            "server": server,
            "tool": tool,
            "error": kind,
            "executions": len(got[kind]),
            "share": len(got[kind]) / total,
            "failed": failed,
            "limit_seconds": limit if kind == "step_timeout" else _last_limit(failed_calls),
            "p95_seconds": round(_percentile(durations, 0.95), 3) if durations else None,
            "side_effects": side_effects,
        }
        found.append(_finding(node, evidence, total, options, notes))
    return found


def _place(record: Record) -> Tuple[Any, ...]:
    """Where in its run an execution was: a node around it that retries runs it there again.
    A record only has the iteration of the innermost loop, so those of loops in loops mix."""
    return tuple(record.get(k) for k in ("run_id", "parent_node_id", "loop_iteration"))


def _side_effects(calls: List[Record]) -> Optional[bool]:
    """Whether the tool has side effects (None: the records don't say)."""
    if any(c.get("side_effects") or c.get("unattended") or c.get("escalation_id") for c in calls):
        return True
    return False if calls and calls[-1].get("side_effects") is False else None


def _errors(
    record: Record, calls: List[Record], server: Any, limit: Optional[float], has_schema: bool
) -> Dict[str, List[Record]]:
    """The kinds of error that an execution's attempts ended with, each with its calls."""
    found: Dict[str, List[Record]] = {}
    failed = record["status"] != SUCCEEDED
    cause = record.get("error_cause")  # none if a person skipped the node
    for position, call in enumerate(calls):
        last = position == len(calls) - 1
        kind: Optional[str] = None
        if call.get("status") != SUCCEEDED:
            kind = _CALL_ERRORS.get(str(call.get("error_type")))
        elif last and failed and cause not in ("TimeoutError", "ValueError", None):
            continue  # another failure, after the call
        else:
            seconds = _seconds(call)
            late = limit is not None and (
                seconds > limit if seconds is not None else last and cause == "TimeoutError"
            )
            if last and not failed:
                # Its result is the node's output, unless a person had to provide that
                late = late and bool(record.get("escalation_id"))
            if late:
                kind = "step_timeout"
            elif has_schema and (
                failed and cause == "ValueError"
                if last
                else seconds is not None and cause != "TimeoutError"
            ):
                kind = "invalid_output"
        if kind:
            found.setdefault(kind, []).append(call)
    if calls or not failed:
        # Attempts without a call: the server couldn't be reached
        unmade = record["status"] == SUCCEEDED and (record.get("attempts") or 0) > len(calls) > 0
    else:
        unmade = cause == "ToolConnectionError" and f"'{server}'" in str(record.get("error"))
    if unmade:
        found.setdefault("connection", [])
    return found


def _seconds(call: Record) -> Optional[float]:
    """How long a call took (None: a person may have been asked first, which counts too)."""
    if call.get("escalation_id") or call.get("duration_ms") is None:
        return None
    return float(call["duration_ms"]) / 1000


def _parents(graph: DependencyGraph, node_id: str) -> List[Tuple[Dict[str, Any], bool]]:
    """The nodes that run a node; each with whether only as its fallback, so never again."""
    return [
        (other, node_id not in get_child_node_ids({**other, "error_handling": {}}))
        for other in graph.nodes.values()
        if node_id in get_child_node_ids(other)
    ]


def _handling(
    definition: Dict[str, Any], graph: DependencyGraph, node: Dict[str, Any]
) -> _Handling:
    default = (definition.get("global_config") or {}).get("default_error_handling") or {}

    def of(some: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, bool]:
        """Its error handling, whether that deals with a failure, and whether it runs again."""
        config = {**default, **(some.get("error_handling") or {})}
        strategy = config.get("strategy")
        asks = strategy == "escalate" and bool(config.get("wait_for_human"))
        until_success = (some.get("loop_config") or {}).get("condition_type") == "until_success"
        retries = config.get("max_retries", 0 if until_success else DEFAULT_MAX_RETRIES)
        repeats = until_success or (strategy != "fail" and int(retries) > 0)
        by_timeout = asks and (config.get("escalation") or {}).get("on_timeout") == "retry"
        return config, asks or strategy in ("skip", "fallback"), repeats or by_timeout

    def tolerated(some: Dict[str, Any]) -> bool:
        """Whether its failure is let pass: at the top level, in a group or in a loop."""
        hints = some.get("orchestration_hints") or {}
        return bool(hints.get("can_fail_gracefully")) and all(
            other.get("node_type") in ("group", "loop") and not as_fallback
            for other, as_fallback in _parents(graph, some["node_id"])
        )

    def after(some: Dict[str, Any]) -> Tuple[bool, bool]:
        """Once it failed: whether that is dealt with, wherever it runs, and whether a node
        around it may run it again."""
        if tolerated(some):
            return True, False
        handled, repeats = [], []
        for other, as_fallback in _parents(graph, some["node_id"]):
            _, deals, again = of(other)
            if as_fallback:
                deals = again = False  # that was for its own failure
            further = (True, False) if deals else after(other)
            handled.append(further[0])
            repeats.append(again or further[1])
        return bool(handled) and all(handled), any(repeats)

    config, deals, again = of(node)
    handled, repeats = (True, False) if deals else after(node)
    return _Handling(config, deals or tolerated(node), handled, again or repeats)


def _option(node: Dict[str, Any], label: str, path: str, value: Any) -> Dict[str, Any]:
    return {
        "label": label,
        "changes": [{"node_id": node["node_id"], "path": path, "value": value}],
    }


def _handle(
    node: Dict[str, Any], handling: _Handling, label: str, once: bool = False, **values: Any
) -> Dict[str, Any]:
    """The option to set these ``values`` of the node's own error handling. ``once``: also
    never call the tool again because nobody answered in time."""
    if handling.config.get("strategy") == "fail":
        values = {"max_retries": 0, **values}  # it doesn't retry now, whatever it says
    escalation = handling.config.get("escalation") or {}
    asks = {**handling.config, **values}.get("strategy") == "escalate"  # else it has no effect
    if once and asks and escalation.get("on_timeout") == "retry":
        if "fail" in escalation.get("actions", ["fail"]):
            escalation = {**escalation, "on_timeout": "fail"}
        else:
            limits = ("on_timeout", "timeout_seconds")
            escalation = {k: v for k, v in escalation.items() if k not in limits}
        values["escalation"] = escalation
    value = {**(node.get("error_handling") or {}), **values}
    return _option(node, label, "error_handling", value)


def _ask(node: Dict[str, Any], handling: _Handling, once: bool) -> Dict[str, Any]:
    label = "Ask a person when it fails"
    return _handle(node, handling, label, once, strategy="escalate", wait_for_human=True)


def _stop(node: Dict[str, Any], handling: _Handling) -> Dict[str, Any]:
    """No retries. What the node itself does about a failure stays; else a person is asked."""
    if handling.by_itself and handling.config.get("strategy") != "escalate":
        return _handle(node, handling, "Don't retry", once=True, max_retries=0)
    asking = {"strategy": "escalate", "wait_for_human": True, "max_retries": 0}
    return _handle(node, handling, "Don't retry, ask a person instead", once=True, **asking)


def _skip(node: Dict[str, Any], handling: _Handling) -> Dict[str, Any]:
    return _handle(node, handling, "Go on without the result", strategy="skip")


def _retry(node: Dict[str, Any], handling: _Handling) -> Dict[str, Any]:
    strategy = handling.config.get("strategy")
    return _handle(
        node,
        handling,
        f"Retry up to {DEFAULT_MAX_RETRIES} times",
        strategy="retry" if strategy in ("fail", None) else strategy,
        max_retries=DEFAULT_MAX_RETRIES,
    )


def _without_result(
    definition: Dict[str, Any], graph: DependencyGraph, node_id: str
) -> Tuple[bool, Optional[str]]:
    """Whether the workflow needs the node's result, and what to say about it. The output of a
    node around it has the result too."""

    def needed(node: Dict[str, Any]) -> Dict[str, Any]:
        mapping = node.get("input_mapping")
        if not isinstance(mapping, dict):
            return node
        kept = {
            k: v
            for k, v in mapping.items()
            if not (isinstance(v, dict) and (v.get("optional") or v.get("default") is not None))
        }
        return {**node, "input_mapping": kept}

    results, pending = {node_id}, [node_id]
    while pending:
        around = {other["node_id"] for other, _ in _parents(graph, pending.pop())} - results
        results |= around
        pending += around
    strict = DependencyGraph({**definition, "nodes": [needed(n) for n in definition["nodes"]]})
    readers = [n for n in strict.nodes if strict.named_nodes(n) & (results - {n})]
    if readers:
        reads = "reads" if len(readers) == 1 else "read"
        return True, f"The workflow can't go on without the result: {_names(readers)} {reads} it."
    inside = {child for n in graph.nodes.values() for child in get_child_node_ids(n)}
    if not results & set(graph.get_workflow_output_nodes(exclude=inside)):
        return False, None
    if any((n.get("output_mapping") or {}).get("is_workflow_output") for n in graph.nodes.values()):
        return True, "The workflow can't go on without the result: it is the workflow's output."
    return False, "Without the result, the workflow's output lacks it."


def _raised(
    own_limit: Optional[float], most: Optional[float], durations: List[float]
) -> Optional[float]:
    """A time limit of the node with room for the calls that succeeded (None: not to raise)."""
    if own_limit is None or not durations:
        return None
    seconds = max(durations) * _HEADROOM
    step = 1 if seconds <= 10 else 5 if seconds <= 60 else 30
    raised = float(math.ceil(seconds / step) * step)
    if most:  # the smaller of both applies
        raised = min(raised, float(most))
    return raised if raised > own_limit else None


def _last_limit(calls: List[Record]) -> Optional[float]:
    """The server's time limit when the last of the calls reached it."""
    limits = [c["timeout_seconds"] for c in calls if c.get("timeout_seconds")]
    return limits[-1] if limits else None


def _server_limit(server: Any, calls: List[Record], durations: List[float]) -> str:
    limit = _last_limit(calls)
    text = f"The limit{f' of {limit:g} seconds' if limit else ''} is set for all calls to {server}."
    if not durations:
        return f"{text} No call succeeded, so a longer one may not help."
    usual = _percentile(durations, 0.95)
    text += f" Of the calls that succeeded, 95% took at most {round(usual, 1 if usual >= 1 else 3):g} seconds"
    if limit and usual < limit / 2:
        return f"{text}, so a longer one would hardly help."
    return f"{text}: a longer one may help."


def _names(nodes: List[str]) -> str:
    return ", ".join(nodes[:3]) + (f" and {len(nodes) - 3} more" if len(nodes) > 3 else "")


def _finding(
    node: Dict[str, Any],
    evidence: Dict[str, Any],
    total: int,
    options: List[Dict[str, Any]],
    notes: List[str],
) -> Dict[str, Any]:
    title, got = KINDS[evidence["error"]]
    tool = f"{evidence['server']}/{evidence['tool']}"
    executions, failed, share = (evidence[k] for k in ("executions", "failed", "share"))
    if failed == executions:
        ended = "All of them failed in the end."
    else:
        went_on = "went on, for example after a retry or with a fallback."
        ended = (
            f"{failed} of them failed in the end, {executions - failed} {went_on}"
            if failed
            else f"All of them {went_on}"
        )
    action: Optional[Dict[str, Any]] = None
    if len(options) == 1:
        action = options[0]
    elif options:
        action = {"label": "Change the step", "options": options}
    return {
        "kind": "tool",
        "node_id": node["node_id"],
        "key": f"{tool}:{evidence['error']}",
        "title": f"{tool} {title}",
        "detail": " ".join(
            [f"{executions} of {total} executions ({percent(share)}) {got}. {ended}", *notes]
        ),
        "value": share,
        "evidence": evidence,
        "action": action,
    }
