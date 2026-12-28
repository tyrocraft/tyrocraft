"""Describe workflow definitions as BPMN-style graphs and Mermaid flowcharts.

:func:`to_graph` describes a workflow definition as a graph of plain data
(elements and edges, no layout or colours; JSON Schema
``schemas/workflow_graph_schema.json``), for tools that draw it themselves
such as the Workflow Studio. :func:`to_mermaid` serializes that graph as
Mermaid flowchart text, which renders on GitHub, in many editors and in the
browser, with no extra dependency. Both follow BPMN where Mermaid allows:

- a start event (``START``, thin circle) before every top-level node without
  dependencies, and an end event (``END_<node>``, thick circle) after each
  workflow output node
- tasks as rounded rectangles (an LLM task marked ``💬``, an aggregator ``Σ``)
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
it from the node runs a :class:`~tyrocraft.core.WorkflowStatusLogger`
recorded, which cover nested nodes and loop iterations too:

    >>> from tyrocraft.visualization import node_status, to_mermaid
    >>> result = engine.execute(workflow, workflow_input)
    >>> runs = status_logger.get_node_runs(result.metadata["run_id"])
    >>> print(to_mermaid(workflow, node_status(runs)))
"""

from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Union

from .core.dependency_graph import DependencyGraph, collect_child_node_ids
from .core.records import WORKER_STOPPED, RunNode, dump

#: A node execution record, as a model or as a document
NodeRunRecord = Union[RunNode, Mapping[str, Any]]

#: Node status classes, in the order a node run by several executions (loop
#: iterations) takes them: any failed execution makes the node failed, etc.
STATUS_PRIORITY = ("failed", "waiting", "running", "skipped", "succeeded")
NOT_RUN = "not_run"
#: Errors with which a node rejects its input (a node run's ``error_cause``)
INPUT_ERRORS = ("InputValidationError", "DataRoutingError")
#: Edge colours in Mermaid: data passed (both ends succeeded), input rejected
_EDGE_STYLES = {
    "succeeded": "stroke:#2b8a3e,stroke-width:2.5px",
    "rejected": "stroke:#c92a2a,stroke-width:2.5px",
}

_CLASS_DEFS = {
    "succeeded": "fill:#d3f9d8,stroke:#2b8a3e",
    "failed": "fill:#ffe3e3,stroke:#c92a2a",
    "skipped": "fill:#fff3bf,stroke:#e67700",
    "running": "fill:#d0ebff,stroke:#1864ab",
    "waiting": "fill:#ffe8cc,stroke:#d9480f",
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
    "waiting": "fill:#fcfcfd,stroke:#d9480f",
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

# Conditional and switch nodes are exclusive gateways (diamonds marked ×)
_EXCLUSIVE_GATEWAYS = {"conditional", "switch"}
# Markers before a task's label, by node type (a human node is a BPMN user task)
_MARKERS = {
    "task": "💬",
    "aggregator": "Σ",
    "loop": "↻",
    "human": "👤",
    "function": "ƒ",
    "tool": "⚒",
    "workflow": "⧉",
}


def _documents(node_runs: Iterable[NodeRunRecord]) -> List[Mapping[str, Any]]:
    return [dump(run) if isinstance(run, RunNode) else run for run in node_runs]


def node_status(node_runs: Iterable[NodeRunRecord]) -> Dict[str, str]:
    """One status per node from the node runs of a workflow run.

    Args:
        node_runs: Node execution records, e.g. ``WorkflowStatusLogger.get_node_runs``
            (each with ``node_id`` and ``status``), in start order

    Returns:
        Node ID -> status; a node with several executions (loop iterations)
        takes the first of ``failed``, ``waiting`` (for a person),
        ``running``, ``skipped``, ``succeeded``
        that any of them has. An execution lost with its worker doesn't count
        once the node ran again
    """
    statuses: Dict[str, str] = {}
    ran_later: Set[Any] = set()
    for run in reversed(_documents(node_runs)):
        node_id, status = run.get("node_id"), run.get("status")
        if run.get("error_cause") == WORKER_STOPPED and node_id in ran_later:
            continue
        ran_later.add(node_id)
        if not isinstance(node_id, str) or status not in STATUS_PRIORITY:
            continue
        current = statuses.get(node_id)
        if current is None or STATUS_PRIORITY.index(status) < STATUS_PRIORITY.index(current):
            statuses[node_id] = status
    return statuses


def input_rejected(node_runs: Iterable[NodeRunRecord]) -> Set[str]:
    """The nodes that rejected their input in a workflow run.

    Args:
        node_runs: Node execution records, as for :func:`node_status`

    Returns:
        IDs of the nodes with an execution that failed or was skipped because
        its input failed validation or could not be routed (``error_cause``
        in :data:`INPUT_ERRORS`)
    """
    return {
        run["node_id"]
        for run in _documents(node_runs)
        if isinstance(run.get("node_id"), str)
        and run.get("status") in ("failed", "skipped")
        and run.get("error_cause") in INPUT_ERRORS
    }


def to_graph(  # noqa: C901
    workflow_definition: Dict[str, Any],
    node_status: Optional[Mapping[str, str]] = None,
    input_rejected: Iterable[str] = (),
) -> Dict[str, Any]:
    """Describe a workflow definition as a BPMN-style graph of plain data.

    The graph holds what is drawn, not how: :func:`to_mermaid` serializes it,
    and the Workflow Studio draws it itself. Its format is the JSON Schema
    ``schemas/workflow_graph_schema.json``.

    Args:
        workflow_definition: The workflow definition
        node_status: Optional node ID -> status, as for :func:`to_mermaid`
        input_rejected: With ``node_status``: the nodes that rejected their
            input, e.g. from :func:`input_rejected`

    Returns:
        ``{"nodes": [...], "edges": [...]}``. Each drawn element in ``nodes``
        has an ``id`` (``START``, ``END_<node>`` for the end event after an
        output node, ``JOIN_<group>`` for a parallel group's join, else the
        node ID); a ``kind`` (``start``, ``end``, ``task``,
        ``exclusive_gateway``, ``parallel_split``, ``parallel_join``, ``box``
        for a sequential group or loop with members); a ``label`` and a
        ``marker`` (``💬``, ``Σ``, ``↻``, ``👤``, ``ƒ``, ``⚒``, ``⧉``, ``×``, ``+`` or None); the workflow
        ``node_id`` it belongs to (None for the start event); the ``parent``
        box it is drawn in (or None); and a ``status``: None without
        ``node_status``, otherwise the node's status or ``not_run``. Nodes are
        listed in drawing order, each box before its contents. Each edge has a
        ``source`` and ``target`` (element IDs), a ``kind`` (``sequence``,
        ``branch`` for a gateway's case, ``fallback``), a ``label`` (the
        case, ``fallback``, or None; the nodes that depend on a conditional
        without ``if_false`` are its ``false`` branch) and a ``status``: ``succeeded`` when both
        ends succeeded (the start event counts as succeeded), ``rejected``
        when the source succeeded and the target failed or was skipped
        because it rejected its input, otherwise (and without
        ``node_status``) None.
    """
    nodes = _nodes(workflow_definition)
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

    def exit_(node_id: str) -> str:
        """Where edges out of a node leave (a parallel group: its join gateway)."""
        return f"{JOIN}{node_id}" if members.get(node_id) and parallel(node_id) else node_id

    drawn: List[Dict[str, Any]] = []
    edges: Dict[tuple[str, str, str, Optional[str]], None] = {}  # ordered set

    def add(
        element_id: str,
        kind: str,
        label: str,
        marker: Optional[str],
        node_id: Optional[str],
        parent: Optional[str],
    ) -> None:
        status = None
        if node_status is not None and node_id is not None:
            status = node_status.get(node_id)
            status = status if status in STATUS_PRIORITY else NOT_RUN
        drawn.append(
            {
                "id": element_id,
                "kind": kind,
                "label": label,
                "marker": marker,
                "node_id": node_id,
                "parent": parent,
                "status": status,
            }
        )

    def edge(source: str, target: str, kind: str = "sequence", label: Optional[str] = None) -> None:
        edges[(source, target, kind, label)] = None

    emitted: Set[str] = set()

    def emit(node_id: str, parent: Optional[str]) -> None:
        if node_id in emitted:
            return
        emitted.add(node_id)
        node_type = nodes[node_id].get("node_type", "")
        children = members.get(node_id)
        if children and parallel(node_id):
            # BPMN parallel gateways: split before the members, join after them
            add(node_id, "parallel_split", node_id, "+", node_id, parent)
            for child in children:
                emit(child, parent)
                edge(node_id, child)
                edge(exit_(child), f"{JOIN}{node_id}")
            add(f"{JOIN}{node_id}", "parallel_join", "", "+", node_id, parent)
        elif children:
            # Sequential group or loop: a box, members in order
            marker = _MARKERS["loop"] if node_type == "loop" else None
            add(node_id, "box", node_id, marker, node_id, parent)
            for child in children:
                emit(child, node_id)
            for first, second in zip(children, children[1:], strict=False):
                edge(exit_(first), second)
        elif node_type in _EXCLUSIVE_GATEWAYS:
            add(node_id, "exclusive_gateway", node_id, "×", node_id, parent)
        else:
            # A task, or a container without members (e.g. a loop that runs its
            # own agent_component per item: a task with a loop marker)
            add(node_id, "task", node_id, _MARKERS.get(node_type), node_id, parent)

    add(START, "start", "", None, None, None)
    for node_id in nodes:
        if node_id not in contained:
            emit(node_id, None)
    for node_id in nodes:  # members of a containment cycle (invalid definitions)
        emit(node_id, None)

    for node_id, node in nodes.items():
        dependencies = [d for d in node.get("dependencies", []) if d in nodes]
        if not dependencies and node_id not in child_ids and node_id not in contained:
            edge(START, node_id)
        for dependency in dependencies:
            if _continues_when_false(nodes[dependency]):
                # The engine goes on after a false condition: draw that as its false branch
                edge(dependency, node_id, "branch", "false")
            else:
                edge(exit_(dependency), node_id)
        for label, target in _branches(node):
            if target in nodes:
                edge(node_id, target, "branch", label)
        fallback = node.get("error_handling", {}).get("fallback_node")
        if fallback in nodes:
            edge(exit_(node_id), fallback, "fallback", "fallback")
    outputs = DependencyGraph(workflow_definition).get_workflow_output_nodes(exclude=child_ids)
    for output in outputs:
        add(f"{END}{output}", "end", "", None, output, None)
        edge(exit_(output), f"{END}{output}")

    by_id = {element["id"]: element for element in drawn}
    rejected = set(input_rejected)

    def edge_status(source: str, target: str) -> Optional[str]:
        if node_status is None:
            return None
        if source != START and by_id[source]["status"] != "succeeded":
            return None
        if by_id[target]["status"] == "succeeded":
            return "succeeded"
        if (
            by_id[target]["status"] in ("failed", "skipped")
            and by_id[target]["node_id"] in rejected
        ):
            return "rejected"
        return None

    return {
        "nodes": drawn,
        "edges": [
            {
                "source": source,
                "target": target,
                "kind": kind,
                "label": label,
                "status": edge_status(source, target),
            }
            for source, target, kind, label in edges
        ],
    }


def to_mermaid(  # noqa: C901
    workflow_definition: Dict[str, Any],
    node_status: Optional[Mapping[str, str]] = None,
    input_rejected: Iterable[str] = (),
) -> str:
    """Render a workflow definition as a BPMN-style Mermaid flowchart.

    Serializes :func:`to_graph`'s graph.

    Args:
        workflow_definition: The workflow definition
        node_status: Optional node ID -> status (``succeeded``, ``failed``,
            ``skipped``, ``running``), e.g. from :func:`node_status`. When
            given, nodes are coloured by status and nodes without one are
            shown as not run, and edges are coloured: green where both ends
            succeeded, red where the target rejected its input.
        input_rejected: With ``node_status``: the nodes that rejected their
            input, e.g. from :func:`input_rejected`

    Returns:
        Mermaid flowchart text (starting with ``flowchart TD``)
    """
    graph = to_graph(workflow_definition, node_status, input_rejected)
    lines = ["flowchart TD"]
    boxes: List[str] = []  # in the order they close
    gateways: List[str] = []
    open_boxes: List[str] = []
    ends: List[str] = []

    def close(parent: Optional[str]) -> None:
        """End the open boxes until ``parent`` is the innermost one."""
        while open_boxes and open_boxes[-1] != parent:
            boxes.append(open_boxes.pop())
            lines.append("    " * (len(open_boxes) + 1) + "end")

    for element in graph["nodes"]:
        close(element["parent"])
        indent = "    " * (len(open_boxes) + 1)
        mid, kind, label = _mid(element["id"]), element["kind"], element["label"]
        marker = f"{element['marker']} " if element["marker"] else ""
        if kind == "start":
            lines.append(f'{indent}{mid}((" "))')
        elif kind == "end":
            lines.append(f'{indent}{mid}((("&nbsp;")))')
            ends.append(mid)
        elif kind == "box":
            lines.append(f'{indent}subgraph {mid}["{marker}{label}"]')
            open_boxes.append(element["id"])
        elif kind == "exclusive_gateway":
            lines.append(f'{indent}{mid}{{"×<br/>{label}"}}')
            gateways.append(mid)
        elif kind == "parallel_split":
            lines.append(f'{indent}{mid}{{"+<br/>{label}"}}')
            gateways.extend([mid, _mid(f"{JOIN}{element['node_id']}")])
        elif kind == "parallel_join":
            lines.append(f'{indent}{mid}{{"+"}}')
        else:
            lines.append(f'{indent}{mid}("{marker}{label}")')
    close(None)

    edges: Dict[str, Optional[str]] = {}  # ordered set: Mermaid link -> its status
    for edge in graph["edges"]:
        source, target = _mid(edge["source"]), _mid(edge["target"])
        if edge["kind"] == "sequence":
            link = f"{source} --> {target}"
        else:
            arrow = "-.->" if edge["kind"] == "fallback" else "-->"
            link = f'{source} {arrow}|"{_text(edge["label"])}"| {target}'
        edges.setdefault(link, edge["status"])
    lines.extend(f"    {edge}" for edge in edges)

    lines.extend(f"    classDef {name} {style}" for name, style in _CLASS_DEFS.items())
    lines.extend(f"    classDef box_{name} {style}" for name, style in _BOX_STATUS.items())
    lines.append(f"    class {START} event")
    if ends:
        lines.append(f"    class {','.join(ends)} end_event")
    if boxes:
        lines.append(f"    class {','.join(_mid(b) for b in boxes)} box")
    if gateways:
        lines.append(f"    class {','.join(gateways)} gateway")
    if node_status is not None:
        # In definition order: a node's drawn elements take its status
        drawn: Dict[str, List[Dict[str, Any]]] = {}
        for element in graph["nodes"]:
            if element["node_id"] is not None:
                drawn.setdefault(element["node_id"], []).append(element)
        by_status: Dict[str, List[str]] = {}
        for node_id in _nodes(workflow_definition):
            elements = drawn[node_id]
            status = elements[0]["status"]
            if elements[0]["kind"] == "box":  # a box shows its status in its border only
                by_status.setdefault(f"box_{status}", []).append(_mid(node_id))
            else:
                by_status.setdefault(status, []).extend(_mid(e["id"]) for e in elements)
        for status, node_ids in by_status.items():
            lines.append(f"    class {','.join(node_ids)} {status}")
    # Mermaid styles links by their position in the text
    for status, style in _EDGE_STYLES.items():
        links = [str(i) for i, link_status in enumerate(edges.values()) if link_status == status]
        if links:
            lines.append(f"    linkStyle {','.join(links)} {style}")
    lines.extend(f"    style {_mid(b)} stroke-dasharray:5 4" for b in boxes)
    return "\n".join(lines) + "\n"


def _nodes(workflow_definition: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Node ID -> node, for the nodes with a string ID, in definition order."""
    return {
        node["node_id"]: node
        for node in workflow_definition.get("nodes", [])
        if isinstance(node.get("node_id"), str)
    }


def _branches(node: Dict[str, Any]) -> List[tuple[str, Any]]:
    """The (label, target) branches of a conditional or switch node."""
    if node.get("node_type") == "conditional":
        config = node.get("conditional_config", {})
        return [("true", config.get("if_true")), ("false", config.get("if_false"))]
    if node.get("node_type") == "switch":
        config = node.get("switch_config", {})
        branches = [(str(case), target) for case, target in config.get("cases", {}).items()]
        branches.append(("default", config.get("default")))
        # A person who is only asked at random, to check a change
        checked = (config.get("control") or {}).get("cases", {})
        others = {target for _, target in branches}
        return branches + [
            (f"{case} (random check)", target)
            for case, target in checked.items()
            if target not in others
        ]
    return []


def _continues_when_false(node: Dict[str, Any]) -> bool:
    """Whether a node is a conditional without ``if_false`` (its dependents follow a false condition)."""
    return node.get("node_type") == "conditional" and not node.get("conditional_config", {}).get(
        "if_false"
    )


def _mid(node_id: str) -> str:
    """The Mermaid ID of a node (node IDs that are Mermaid keywords get a suffix)."""
    return f"{node_id}_" if node_id in _RESERVED_IDS else node_id


def _text(label: str) -> str:
    """A label made safe for Mermaid's quoted text."""
    return label.replace('"', "#quot;").replace("\n", " ")
