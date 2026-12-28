"""Unreliable tools: tool nodes whose calls often fail with the same kind of error.

:func:`tool_findings` counts, for each tool node, the executions that got an error, also
when a retry then succeeded, by its kind (:data:`KINDS`):

- ``timeout``: the call reached its server's time limit;
- ``connection``: the server couldn't be reached, or the connection was lost;
- ``tool_error``: the tool answered with an error;
- ``step_timeout``: the call succeeded, but took longer than the node's own ``timeout``;
- ``invalid_output``: the result didn't match the node's ``output_schema``.

What it suggests depends on what the workflow does about a failure now. If executions often
fail in the end, a person chooses: ask someone when that happens, go on without the result
(only if no other node needs it), or retry, if nothing does yet. A node's own time limit can be
raised; the server's belongs to the project, so there is only a hint. Calls with side effects
are never retried by a suggestion: after most errors nobody knows whether the call went
through, so the suggestion is to stop retries that nobody approves, and to ask a person.
"""

import logging
import math
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from .analytics import _percentile
from .decision_limits import percent
from .dependency_graph import DependencyGraph
from .mcp_tools import TOOL_DENIED
from .node_executor import DEFAULT_MAX_RETRIES, timeout_to_seconds
from .status_logger import FAILED, SKIPPED, SUCCEEDED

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
        "got the result after the step's own time limit",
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

    config: Dict[str, Any]
    retries: int
    #: Whether something else than failing the run follows, e.g. a fallback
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
    limit = timeout_to_seconds(node.get("timeout"))
    got: Dict[str, List[Tuple[Record, List[Record]]]] = {}
    of_tool: List[Record] = []
    for record in records:
        calls = [
            c
            for c in by_execution.get(record.get("node_run_id"), [])
            if (c.get("server"), c.get("tool")) == (server, tool)
        ]
        of_tool += calls
        for kind, failed_calls in _errors(record, calls, limit, "output_schema" in config).items():
            got.setdefault(kind, []).append((record, failed_calls))

    def often(count: int) -> bool:
        return count >= min_executions and count / len(records) >= error_share - _EPSILON

    changes_something = any(
        c.get("side_effects") or c.get("unattended") or c.get("escalation_id") for c in of_tool
    )
    durations = [
        s for c in of_tool if c.get("status") == SUCCEEDED and (s := _seconds(c)) is not None
    ]
    handling = _handling(definition, graph, node)
    found = []
    for kind in (k for k in KINDS if often(len(got.get(k, [])))):
        failed = sum(r["status"] in (FAILED, SKIPPED) for r, _ in got[kind])
        failed_calls = [c for _, calls in got[kind] for c in calls]
        # Nobody knows whether they went through, or they did; and nobody approved each of them
        blind = kind != "tool_error" and any(not c.get("escalation_id") for c in failed_calls)
        options: List[Dict[str, Any]] = []
        notes: List[str] = []
        if kind == "step_timeout":
            raised = _raised(definition, limit, durations)
            if raised:
                options.append(
                    _option(
                        node,
                        f"Allow {raised:g} seconds for the step",
                        "timeout",
                        {"value": raised, "unit": "seconds"},
                    )
                )
        if kind == "timeout":
            notes.append(_server_limit(server, failed_calls, durations))
        if changes_something and blind and handling.repeats:
            notes.append(
                "The tool changes something, and the call may have gone through all the same: "
                "a retry can then do it twice."
            )
            options.append(_ask(node, handling, "Don't retry, ask a person instead", 0))
        elif not handling.handled and often(failed):
            if not handling.repeats and not changes_something:
                options.append(_retry(node, handling))
            options.append(_ask(node, handling, "Ask a person when it fails"))
            if not (changes_something and kind != "tool_error"):
                readers = _readers(definition, node["node_id"])
                if readers:
                    notes.append(
                        f"The workflow can't go on without the result: {_names(readers)} "
                        f"{'reads' if len(readers) == 1 else 'read'} it."
                    )
                else:
                    options.append(_skip(node, handling))
        if not options and kind != "timeout":
            continue
        evidence = {
            "server": server,
            "tool": tool,
            "error": kind,
            "executions": len(got[kind]),
            "share": len(got[kind]) / len(records),
            "failed": failed,
            "limit_seconds": limit if kind == "step_timeout" else _last_limit(failed_calls),
            "p95_seconds": round(_percentile(durations, 0.95), 3) if durations else None,
            "side_effects": changes_something,
        }
        found.append(_finding(node, evidence, len(records), options, notes))
    return found


def _errors(
    record: Record, calls: List[Record], limit: Optional[float], has_schema: bool
) -> Dict[str, List[Record]]:
    """The kinds of error that an execution's attempts ended with, each with its calls."""
    found: Dict[str, List[Record]] = {}
    calls = [c for c in calls if c.get("status") != TOOL_DENIED]
    failed = record.get("status") in (FAILED, SKIPPED) and not record.get("rejected")
    cause = record.get("error_cause")
    for position, call in enumerate(calls):
        last = position == len(calls) - 1
        kind: Optional[str] = None
        if call.get("status") != SUCCEEDED:
            kind = _CALL_ERRORS.get(str(call.get("error_type")))
        elif last and not failed:
            continue  # its result is the node's output
        elif last and cause not in ("TimeoutError", "ValueError"):
            continue  # another failure, after the call
        else:
            seconds = _seconds(call)
            late = limit is not None and (
                seconds > limit if seconds is not None else last and cause == "TimeoutError"
            )
            if late:
                kind = "step_timeout"
            elif has_schema and (cause == "ValueError" if last else seconds is not None):
                kind = "invalid_output"
        if kind:
            found.setdefault(kind, []).append(call)
    if not calls and failed and cause == "ToolConnectionError":
        found["connection"] = []  # not even connected, so nothing was called
    return found


def _seconds(call: Record) -> Optional[float]:
    """How long a call took (None: a person may have been asked first, which counts too)."""
    if call.get("escalation_id") or call.get("duration_ms") is None:
        return None
    return float(call["duration_ms"]) / 1000


def _handling(
    definition: Dict[str, Any], graph: DependencyGraph, node: Dict[str, Any]
) -> _Handling:
    default = (definition.get("global_config") or {}).get("default_error_handling") or {}

    def merged(some: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        config = {**default, **(some.get("error_handling") or {})}
        repeats = (some.get("loop_config") or {}).get("condition_type") == "until_success"
        retries = int(config.get("max_retries", 0 if repeats else DEFAULT_MAX_RETRIES))
        return config, 0 if config.get("strategy") == "fail" else retries

    config, retries = merged(node)
    around = [
        other
        for node_id, other in graph.nodes.items()
        if node["node_id"] in graph.get_contained_node_ids(node_id)
    ]
    strategy = config.get("strategy")
    asks = strategy == "escalate" and bool(config.get("wait_for_human"))
    handled = asks or strategy in ("skip", "fallback")
    repeated = any(
        merged(other)[1]
        or (other.get("loop_config") or {}).get("condition_type") == "until_success"
        for other in around
    )
    # If the node itself deals with its failure, those around it don't see one to retry
    return _Handling(config, retries, handled, retries > 0 or (repeated and not handled))


def _option(node: Dict[str, Any], label: str, path: str, value: Any) -> Dict[str, Any]:
    return {
        "label": label,
        "changes": [{"node_id": node["node_id"], "path": path, "value": value}],
    }


def _with(handling: _Handling, **values: Any) -> Dict[str, Any]:
    """The node's error handling with other values, without what only its strategy now uses."""
    kept = {k: v for k, v in handling.config.items() if k in ("max_retries", "escalation")}
    if values.get("strategy") != "escalate":
        kept.pop("escalation", None)
    return {**kept, **values}


def _ask(
    node: Dict[str, Any], handling: _Handling, label: str, retries: Optional[int] = None
) -> Dict[str, Any]:
    value = _with(handling, strategy="escalate", wait_for_human=True)
    if retries is not None:
        value["max_retries"] = retries
    elif handling.config.get("strategy") == "fail":
        value["max_retries"] = 0  # it doesn't retry now, whatever it says
    if handling.config.get("escalation_handler"):
        value["escalation_handler"] = handling.config["escalation_handler"]
    return _option(node, label, "error_handling", value)


def _skip(node: Dict[str, Any], handling: _Handling) -> Dict[str, Any]:
    value = _with(handling, strategy="skip")
    if handling.config.get("strategy") == "fail":
        value["max_retries"] = 0
    return _option(node, "Go on without the result", "error_handling", value)


def _retry(node: Dict[str, Any], handling: _Handling) -> Dict[str, Any]:
    kept = {} if handling.config.get("strategy") == "fail" else handling.config
    value = {"strategy": "retry", **kept, "max_retries": DEFAULT_MAX_RETRIES}
    return _option(node, f"Retry up to {DEFAULT_MAX_RETRIES} times", "error_handling", value)


def _readers(definition: Dict[str, Any], node_id: str) -> List[str]:
    """The nodes that may read the node's output and can't do without it (``default``,
    ``optional``)."""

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

    graph = DependencyGraph({**definition, "nodes": [needed(n) for n in definition["nodes"]]})
    return [n for n in graph.nodes if n != node_id and node_id in graph.named_nodes(n)]


def _raised(
    definition: Dict[str, Any], limit: Optional[float], durations: List[float]
) -> Optional[float]:
    """A time limit of the node with room for the calls that succeeded (None: not to raise)."""
    if limit is None or not durations:
        return None
    seconds = max(durations) * _HEADROOM
    step = 1 if seconds <= 10 else 5 if seconds <= 60 else 30
    raised = float(math.ceil(seconds / step) * step)
    most = (definition.get("inherited_constraints") or {}).get("max_node_execution_time_seconds")
    if most:  # the smaller of both applies
        raised = min(raised, float(most))
    return raised if raised > limit else None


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
    text += f" Of the calls that succeeded, 95% took at most {round(usual, 1):g} seconds"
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
        went_on = "went on, for example after a retry."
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
