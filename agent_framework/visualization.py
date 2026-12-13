"""Render workflow definitions as BPMN-style Mermaid flowcharts.

:func:`to_mermaid` turns a workflow definition into Mermaid flowchart text,
which renders on GitHub, in many editors and in the browser, with no extra
dependency. It follows BPMN where Mermaid allows:

- a start event (``START``, thin circle) before every top-level node without
  dependencies, and an end event (``END_<node>``, thick circle) after each
  workflow output node
- tasks as rounded rectangles (an aggregator marked ``Σ``)
- conditional and switch nodes as exclusive gateways: diamonds marked ``×``,
  their outgoing edges labelled with the branch (``true``/``false``, the case
  or ``default``)
- a parallel group as parallel gateways: a split diamond ``+`` (the group's
  node ID) before its members and a join diamond ``+`` (``JOIN_<group>``)
  after them; edges into the group reach the split, edges out leave the join
- a sequential group as a light dashed box with its members chained in
  order; a loop as such a box marked ``↻`` around its body
- solid edges for ``dependencies``, dotted ``fallback`` edges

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
    "event": "fill:#ffffff,stroke:#495057",
    "end_event": "fill:#ffffff,stroke:#495057,stroke-width:4px",
    "box": "fill:#fcfcfd,stroke:#adb5bd",
    "gateway": "font-size:11px",
}
#: Boxes (sequential groups, loops) show their status in the border only
_BOX_STATUS = {
    "succeeded": "fill:#fcfcfd,stroke:#2b8a3e",
    "failed": "fill:#fcfcfd,stroke:#c92a2a",
    "skipped": "fill:#fcfcfd,stroke:#e67700",
    "running": "fill:#fcfcfd,stroke:#1864ab",
    NOT_RUN: "fill:#fcfcfd,stroke:#adb5bd,color:#868e96",
}

# IDs of the drawn elements that are not nodes; node IDs are lowercase, so no clash
START = "START"
END = "END_"
JOIN = "JOIN_"

# Words Mermaid's flowchart parser treats as keywords, not as node IDs
_RESERVED_IDS = {"end", "graph", "flowchart", "subgraph", "class", "classdef", "style", "click"}

# Container node types drawn as subgraphs, and where their members are listed
_SUBGRAPH_MEMBERS = {
    "group": lambda node: node.get("group_nodes", []),
    "loop": lambda node: node.get("loop_config", {}).get("loop_body", []),
}

# Rounded tasks; exclusive gateways (conditional, switch) as diamonds marked ×
_SHAPES = {
    "conditional": ('{"×<br/>', '"}'),
    "switch": ('{"×<br/>', '"}'),
}
_MARKERS = {"aggregator": "Σ ", "loop": "↻ "}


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
    """Render a workflow definition as a BPMN-style Mermaid flowchart.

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
    child_ids = collect_child_node_ids(workflow_definition)
    members: Dict[str, List[str]] = {}
    contained: Set[str] = set()
    for node_id, node in nodes.items():
        get_members = _SUBGRAPH_MEMBERS.get(node.get("node_type", ""))
        if get_members:
            children = [c for c in get_members(node) if c in nodes and c not in contained]
            members[node_id] = [c for c in children if c != node_id]
            contained.update(members[node_id])

    def parallel(node_id: str) -> bool:
        node = nodes[node_id]
        return node.get("node_type") == "group" and node.get("group_execution") == "parallel"

    def entry(node_id: str) -> str:
        """Where edges into a node arrive (a parallel group: its split gateway)."""
        return _mid(node_id)

    def exit_(node_id: str) -> str:
        """Where edges out of a node leave (a parallel group: its join gateway)."""
        return f"{JOIN}{node_id}" if members.get(node_id) and parallel(node_id) else _mid(node_id)

    lines = ["flowchart TD", f'    {START}((" "))']
    edges: Dict[str, None] = {}  # ordered set
    emitted: Set[str] = set()

    def emit(node_id: str, indent: str) -> None:
        if node_id in emitted:
            return
        emitted.add(node_id)
        node = nodes[node_id]
        children = members.get(node_id)
        if children and parallel(node_id):
            # BPMN parallel gateways: split before the members, join after them
            lines.append(f'{indent}{_mid(node_id)}{{"+<br/>{node_id}"}}')
            gateways.extend([_mid(node_id), f"{JOIN}{node_id}"])
            for child in children:
                emit(child, indent)
                edges[f"{_mid(node_id)} --> {entry(child)}"] = None
                edges[f"{exit_(child)} --> {JOIN}{node_id}"] = None
            lines.append(f'{indent}{JOIN}{node_id}{{"+"}}')
        elif children:
            # Sequential group or loop: a light dashed box, members in order
            marker = "↻ " if node.get("node_type") == "loop" else ""
            lines.append(f'{indent}subgraph {_mid(node_id)}["{marker}{node_id}"]')
            for child in children:
                emit(child, indent + "    ")
            lines.append(f"{indent}end")
            for first, second in zip(children, children[1:], strict=False):
                edges[f"{exit_(first)} --> {entry(second)}"] = None
            boxes.append(node_id)
        else:
            # A task, gateway, or container without members (e.g. a loop that runs
            # its own agent_component per item: a task with a loop marker)
            opening, closing = _SHAPES.get(node.get("node_type", ""), ('("', '")'))
            if node.get("node_type") in _SHAPES:
                gateways.append(_mid(node_id))
            marker = _MARKERS.get(node.get("node_type", ""), "")
            lines.append(f"{indent}{_mid(node_id)}{opening}{marker}{node_id}{closing}")

    boxes: List[str] = []
    gateways: List[str] = []
    for node_id in nodes:
        if node_id not in contained:
            emit(node_id, "    ")
    for node_id in nodes:  # members of a containment cycle (invalid definitions)
        emit(node_id, "    ")

    for node_id, node in nodes.items():
        dependencies = [d for d in node.get("dependencies", []) if d in nodes]
        if not dependencies and node_id not in child_ids and node_id not in contained:
            edges[f"{START} --> {entry(node_id)}"] = None
        for dependency in dependencies:
            edges[f"{exit_(dependency)} --> {entry(node_id)}"] = None
        for label, target in _branches(node):
            if target in nodes:
                edges[f'{_mid(node_id)} -->|"{_text(label)}"| {entry(target)}'] = None
        fallback = node.get("error_handling", {}).get("fallback_node")
        if fallback in nodes:
            edges[f'{exit_(node_id)} -.->|"fallback"| {entry(fallback)}'] = None
    outputs = DependencyGraph(workflow_definition).get_workflow_output_nodes(exclude=child_ids)
    for output in outputs:
        lines.append(f'    {END}{output}((("&nbsp;")))')
        edges[f"{exit_(output)} --> {END}{output}"] = None
    lines.extend(f"    {edge}" for edge in edges)

    lines.extend(f"    classDef {name} {style}" for name, style in _CLASS_DEFS.items())
    lines.extend(f"    classDef box_{name} {style}" for name, style in _BOX_STATUS.items())
    lines.append(f"    class {START} event")
    if outputs:
        lines.append(f"    class {','.join(END + o for o in outputs)} end_event")
    if boxes:
        lines.append(f"    class {','.join(_mid(b) for b in boxes)} box")
    if gateways:
        lines.append(f"    class {','.join(gateways)} gateway")
    if node_status is not None:
        by_status: Dict[str, List[str]] = {}
        for node_id in nodes:
            status = node_status.get(node_id)
            status = status if status in _CLASS_DEFS else NOT_RUN
            if node_id in boxes:
                by_status.setdefault(f"box_{status}", []).append(_mid(node_id))
                continue
            drawn = [_mid(node_id)]
            if members.get(node_id) and parallel(node_id):
                drawn.append(f"{JOIN}{node_id}")
            if node_id in outputs:
                drawn.append(f"{END}{node_id}")
            by_status.setdefault(status, []).extend(drawn)
        for status, node_ids in by_status.items():
            lines.append(f"    class {','.join(node_ids)} {status}")
    lines.extend(f"    style {_mid(b)} stroke-dasharray:5 4" for b in boxes)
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
