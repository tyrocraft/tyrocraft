"""Render workflow definitions as Mermaid flowcharts.

:func:`to_mermaid` turns a workflow definition into Mermaid flowchart text,
which renders on GitHub, in many editors and in the browser, with no extra
dependency:

- one shape per node type: task ``[ ]``, conditional ``{ }``, switch ``{{ }}``,
  aggregator ``[/ \\]``; group and loop nodes are subgraphs holding the nodes
  they run (``group_nodes``, ``loop_config.loop_body``)
- solid edges for ``dependencies``, labelled edges for conditional branches
  (``true``/``false``) and switch cases, dotted ``fallback`` edges
- workflow output nodes get a thick border (class ``output``)

Pass ``node_status`` to colour the nodes of a run. :func:`node_status` builds
it from the node runs a :class:`~agent_framework.core.WorkflowStatusLogger`
recorded, which cover nested nodes and loop iterations too:

    >>> from agent_framework.visualization import node_status, to_mermaid
    >>> result = engine.execute(workflow, workflow_input)
    >>> runs = status_logger.get_node_runs(result.metadata["run_id"])
    >>> print(to_mermaid(workflow, node_status(runs)))
"""

from typing import Any, Dict, Iterable, List, Mapping, Optional, Set

from .core.dependency_graph import DependencyGraph, collect_child_node_ids

#: Node status classes, in the order a node run by several executions (loop
#: iterations) takes them: any failed execution makes the node failed, etc.
STATUS_PRIORITY = ("failed", "running", "skipped", "succeeded")
NOT_RUN = "not_run"

_CLASS_DEFS = {
    "succeeded": "fill:#d3f9d8,stroke:#2b8a3e",
    "failed": "fill:#ffe3e3,stroke:#c92a2a",
    "skipped": "fill:#fff3bf,stroke:#e67700",
    "running": "fill:#d0ebff,stroke:#1864ab",
    NOT_RUN: "fill:#f1f3f5,stroke:#adb5bd,color:#868e96",
    "output": "stroke-width:3px",
}

# Words Mermaid's flowchart parser treats as keywords, not as node IDs
_RESERVED_IDS = {"end", "graph", "flowchart", "subgraph", "class", "classdef", "style", "click"}

# Container node types drawn as subgraphs, and where their members are listed
_SUBGRAPH_MEMBERS = {
    "group": lambda node: node.get("group_nodes", []),
    "loop": lambda node: node.get("loop_config", {}).get("loop_body", []),
}

_SHAPES = {
    "conditional": ('{"', '"}'),
    "switch": ('{{"', '"}}'),
    "aggregator": ('[/"', '"\\]'),
}


def node_status(node_runs: Iterable[Mapping[str, Any]]) -> Dict[str, str]:
    """One status per node from the node runs of a workflow run.

    Args:
        node_runs: Node execution records, e.g. ``WorkflowStatusLogger.get_node_runs``
            (each with ``node_id`` and ``status``)

    Returns:
        Node ID -> status; a node with several executions (loop iterations)
        takes the first of ``failed``, ``running``, ``skipped``, ``succeeded``
        that any of them has
    """
    statuses: Dict[str, str] = {}
    for run in node_runs:
        node_id, status = run.get("node_id"), run.get("status")
        if not isinstance(node_id, str) or status not in STATUS_PRIORITY:
            continue
        current = statuses.get(node_id)
        if current is None or STATUS_PRIORITY.index(status) < STATUS_PRIORITY.index(current):
            statuses[node_id] = status
    return statuses


def to_mermaid(
    workflow_definition: Dict[str, Any], node_status: Optional[Mapping[str, str]] = None
) -> str:
    """Render a workflow definition as a Mermaid flowchart.

    Args:
        workflow_definition: The workflow definition
        node_status: Optional node ID -> status (``succeeded``, ``failed``,
            ``skipped``, ``running``), e.g. from :func:`node_status`. When
            given, nodes are coloured by status and nodes without one are
            shown as not run.

    Returns:
        Mermaid flowchart text (starting with ``flowchart TD``)
    """
    nodes: Dict[str, Dict[str, Any]] = {
        node["node_id"]: node
        for node in workflow_definition.get("nodes", [])
        if isinstance(node.get("node_id"), str)
    }
    members: Dict[str, List[str]] = {}
    contained: Set[str] = set()
    for node_id, node in nodes.items():
        get_members = _SUBGRAPH_MEMBERS.get(node.get("node_type", ""))
        if get_members:
            children = [c for c in get_members(node) if c in nodes and c not in contained]
            members[node_id] = [c for c in children if c != node_id]
            contained.update(members[node_id])

    lines = ["flowchart TD"]
    emitted: Set[str] = set()

    def emit(node_id: str, indent: str) -> None:
        if node_id in emitted:
            return
        emitted.add(node_id)
        node = nodes[node_id]
        if node_id in members:
            lines.append(f'{indent}subgraph {_mid(node_id)}["{node_id} ({node["node_type"]})"]')
            for child in members[node_id]:
                emit(child, indent + "    ")
            lines.append(f"{indent}end")
        else:
            opening, closing = _SHAPES.get(node.get("node_type", ""), ('["', '"]'))
            lines.append(f"{indent}{_mid(node_id)}{opening}{node_id}{closing}")

    for node_id in nodes:
        if node_id not in contained:
            emit(node_id, "    ")
    for node_id in nodes:  # members of a containment cycle (invalid definitions)
        emit(node_id, "    ")

    for node_id, node in nodes.items():
        for dependency in node.get("dependencies", []):
            if dependency in nodes:
                lines.append(f"    {_mid(dependency)} --> {_mid(node_id)}")
        for label, target in _branches(node):
            if target in nodes:
                lines.append(f'    {_mid(node_id)} -->|"{_text(label)}"| {_mid(target)}')
        fallback = node.get("error_handling", {}).get("fallback_node")
        if fallback in nodes:
            lines.append(f'    {_mid(node_id)} -.->|"fallback"| {_mid(fallback)}')

    lines.extend(f"    classDef {name} {style}" for name, style in _CLASS_DEFS.items())
    outputs = DependencyGraph(workflow_definition).get_workflow_output_nodes(
        exclude=collect_child_node_ids(workflow_definition)
    )
    if outputs:
        lines.append(f"    class {','.join(_mid(n) for n in outputs)} output")
    if node_status is not None:
        by_status: Dict[str, List[str]] = {}
        for node_id in nodes:
            status = node_status.get(node_id)
            by_status.setdefault(status if status in _CLASS_DEFS else NOT_RUN, []).append(node_id)
        for status, node_ids in by_status.items():
            lines.append(f"    class {','.join(_mid(n) for n in node_ids)} {status}")
    return "\n".join(lines) + "\n"


def _branches(node: Dict[str, Any]) -> List[tuple[str, Any]]:
    """The (label, target) branches of a conditional or switch node."""
    if node.get("node_type") == "conditional":
        config = node.get("conditional_config", {})
        return [("true", config.get("if_true")), ("false", config.get("if_false"))]
    if node.get("node_type") == "switch":
        config = node.get("switch_config", {})
        branches = [(str(case), target) for case, target in config.get("cases", {}).items()]
        return branches + [("default", config.get("default"))]
    return []


def _mid(node_id: str) -> str:
    """The Mermaid ID of a node (node IDs that are Mermaid keywords get a suffix)."""
    return f"{node_id}_" if node_id in _RESERVED_IDS else node_id


def _text(label: str) -> str:
    """A label made safe for Mermaid's quoted text."""
    return label.replace('"', "#quot;").replace("\n", " ")
