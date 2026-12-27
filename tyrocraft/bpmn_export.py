"""Write workflow definitions as BPMN 2.0 files, and read them back (#506).

:func:`to_bpmn` draws a definition as a BPMN process with a layout, which BPMN tools such
as bpmn.io open: LLM tasks, functions, tools and aggregators are service tasks, human nodes
user tasks, conditionals and switches exclusive gateways (their branches meet again in a
second one), parallel groups parallel gateways, sequential groups and loops subprocesses,
child workflows call activities and fallback nodes hang on error boundary events. Only
direct dependencies are drawn.

With the configuration, the definition itself is in the process's ``extensionElements``, so
that :func:`from_bpmn` gives back the same definition, and beside it what was drawn, to
find out what a tool changed. Reading needs nothing but the file and doesn't draw anything,
so the file can be shared and stays readable when the drawing changes.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple
from xml.etree import ElementTree

from .core.bpmn import BpmnError, parse_bpmn
from .visualization import _SUBGRAPH_MEMBERS, _branches, _nodes

__all__ = ["ChangedDiagram", "from_bpmn", "to_bpmn"]

_NAMESPACES = {
    "bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL",
    "bpmndi": "http://www.omg.org/spec/BPMN/20100524/DI",
    "dc": "http://www.omg.org/spec/DD/20100524/DC",
    "di": "http://www.omg.org/spec/DD/20100524/DI",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    "af": "urn:tyrocraft:workflow",
}
for _prefix, _uri in _NAMESPACES.items():
    ElementTree.register_namespace(_prefix, _uri)

_TASKS = {"human": "userTask", "workflow": "callActivity"}
#: Width and height of the elements, as bpmn.io draws them
_SIZES = {"task": (120, 80), "gateway": (50, 50), "event": (36, 36)}
#: Space between columns, between rows, and around a subprocess's content
_COLUMN, _ROW, _PADDING = 100, 40, 40
#: What XML 1.0 can't hold: control characters, surrogates and two non-characters
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class ChangedDiagram(ValueError):
    """The steps or their order were changed since the export."""


@dataclass
class _Element:
    """A drawn element: x and y are its top left corner."""

    id: str
    tag: str
    size: Tuple[int, int]
    node: Dict[str, Any] = field(default_factory=dict)
    #: A subprocess's content
    inner: Optional["_Scope"] = None
    #: The element a boundary event is attached to
    host: Optional[str] = None
    x: int = 0
    y: int = 0


@dataclass
class _Flow:
    source: str
    target: str
    label: str = ""
    condition: str = ""
    default: bool = False


@dataclass
class _Scope:
    """What is drawn side by side: the process's content or a subprocess's."""

    elements: Dict[str, _Element] = field(default_factory=dict)
    flows: List[_Flow] = field(default_factory=list)
    routes: List[List[Tuple[int, int]]] = field(default_factory=list)
    size: Tuple[int, int] = (0, 0)

    def add(self, element_id: str, tag: str, kind: str, **more: Any) -> str:
        self.elements[element_id] = _Element(element_id, tag, _SIZES[kind], **more)
        return element_id


def to_bpmn(
    workflow_definition: Dict[str, Any],
    configuration: bool = True,
    called: Optional[Mapping[str, str]] = None,
) -> str:
    """A workflow definition as a BPMN 2.0 file.

    Args:
        workflow_definition: The definition (a valid one)
        configuration: Include the definition, so that :func:`from_bpmn` can read it back.
            Without it, the file has only the steps, their order, names and descriptions
        called: The ``workflow_id`` of each workflow file that a workflow node runs, written as
            the ``calledElement`` of its call activity
    """
    root = _document(workflow_definition, configuration, called or {})
    ElementTree.indent(root)
    text = ElementTree.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{text}\n'


def from_bpmn(xml: str) -> Optional[Dict[str, Any]]:
    """The workflow definition in a file written by :func:`to_bpmn`; None if it has none.

    Names and descriptions changed in a BPMN tool are taken over.

    Raises:
        BpmnError: Not a BPMN file
        ChangedDiagram: Steps, their order or conditions differ from the definition
    """
    root = parse_bpmn(xml)
    held = root.find(".//af:workflow", _NAMESPACES)
    if held is None:
        return None
    try:
        definition: Dict[str, Any] = json.loads(held.text or "")
        drawn = json.loads(root.findtext(".//af:diagram", "", _NAMESPACES))
        structure, texts = drawn["structure"], drawn["texts"]
        owners = {n["node_id"]: (n, "name") for n in definition["nodes"]}
    except (ValueError, TypeError, AttributeError, KeyError) as e:
        raise BpmnError(f"The workflow in the file can't be read: {e}") from None
    process = _process(root)
    if _structure(process) != structure:
        raise ChangedDiagram("The diagram was changed since it was exported")
    owners[process.get("id", "")] = (definition, "workflow_name")
    now = _texts(process)
    for element_id, before in texts.items():
        if element_id not in owners:
            continue
        owner, name = owners[element_id]
        for key, old, new in zip(
            (name, "description"), before, now.get(element_id, before), strict=False
        ):
            if new and new.split() != old.split():
                owner[key] = new
    return definition


# ---------------------------------------------------------------- comparing


def _process(root: ElementTree.Element) -> ElementTree.Element:
    held = next(
        (
            p
            for p in root.findall("bpmn:process", _NAMESPACES)
            if p.find(".//af:workflow", _NAMESPACES) is not None
        ),
        None,
    )
    if held is None:
        raise BpmnError("The workflow's process is missing")
    return held


def _texts(process: ElementTree.Element) -> Dict[str, List[str]]:
    """The name and the documentation of each element."""
    return {
        element.get("id", ""): [
            element.get("name", ""),
            element.findtext("bpmn:documentation", "", _NAMESPACES),
        ]
        for element in process.iter()
        if element.get("id")
    }


def _structure(process: ElementTree.Element) -> str:
    """A fingerprint of the steps and their order: of all but names, texts and positions.

    Exported files hold it, so a change here makes them count as changed.
    """
    found: Set[Tuple[str, ...]] = set()

    def visit(parent: ElementTree.Element, parent_id: str) -> None:
        for element in parent:
            tag = str(element.tag).rpartition("}")[2]
            if tag in ("documentation", "extensionElements", "incoming", "outgoing"):
                continue
            element_id = element.get("id", "")
            if tag.endswith(("Characteristics", "EventDefinition")):
                # Tools give these an ID, and leave out the default of isSequential
                found.add((tag, parent_id, str(element.get("isSequential") == "true")))
            elif tag == "sequenceFlow":
                condition = element.find("bpmn:conditionExpression", _NAMESPACES)
                text = (condition.text or "") if condition is not None else ""
                ends = (element.get("sourceRef", ""), element.get("targetRef", ""))
                found.add((tag, parent_id, *ends, element.get("name", ""), " ".join(text.split())))
            else:
                # Only if there is one: files exported before had none
                called = [c for c in [element.get("calledElement")] if c]
                found.add((tag, parent_id, element_id, element.get("attachedToRef", ""), *called))
                visit(element, element_id)

    visit(process, "")
    return hashlib.sha256(json.dumps(sorted(found)).encode()).hexdigest()


# ---------------------------------------------------------------- from nodes to elements


class _Drawing:
    """The elements and flows of a definition."""

    def __init__(self, definition: Dict[str, Any]):
        self._nodes = _nodes(definition)
        self._members: Dict[str, List[str]] = {}
        contained: Set[str] = set()
        for node_id, node in self._nodes.items():
            get_members = _SUBGRAPH_MEMBERS.get(node.get("node_type", ""))
            listed = get_members(node) if get_members else []
            self._members[node_id] = [
                m for m in listed if m in self._nodes and m not in contained and m != node_id
            ]
            contained.update(self._members[node_id])
        #: Nodes that another one runs: drawn after its gateway or boundary event
        self._run_by_another = {
            target
            for node_id, node in self._nodes.items()
            for target in [*(t for _, t in _branches(node)), self._fallback(node)]
            if target in self._nodes and target != node_id
        }
        self._drawn: Set[str] = set()
        self.scope = self._draw([n for n in self._nodes if n not in contained], "")
        left = [n for n in self._nodes if n not in self._drawn]
        if left:  # only in a definition whose containers contain each other
            raise ValueError(f"Nodes that can't be drawn: {', '.join(left)}")

    @staticmethod
    def _fallback(node: Dict[str, Any]) -> Any:
        return (node.get("error_handling") or {}).get("fallback_node")

    def _draw(self, node_ids: List[str], container: str) -> _Scope:
        """The nodes of a scope with its events; a container's run in the listed order."""
        scope = _Scope()
        suffix = f"_{container}" if container else ""
        start = scope.add(f"Start{suffix}", "startEvent", "event")
        ends: Dict[str, Tuple[str, str]] = {}
        place: Dict[str, str] = {}
        first = [n for n in node_ids if n not in self._run_by_another]
        for node_id in [*first, *node_ids]:
            if node_id not in self._drawn:
                before = set(self._drawn)
                ends[node_id] = self._block(scope, node_id)
                place.update(dict.fromkeys(self._drawn - before, node_id))
        waits: Dict[str, List[str]] = {}
        units = list(ends)
        for i, unit in enumerate(units):
            if container:
                waits[unit] = units[max(i - 1, 0) : i]
            else:
                places = [place.get(d) for d in self._nodes[unit].get("dependencies") or []]
                waits[unit] = [p for p in dict.fromkeys(places) if p and p != unit]
        followed: Set[str] = set()
        for unit, needed in waits.items():
            direct = [
                n for n in needed if not any(n in _before(o, waits) for o in needed if o != n)
            ]
            followed.update(direct)
            entry = ends[unit][0]
            if len(direct) > 1:
                wait = scope.add(f"Wait_{unit}", "parallelGateway", "gateway")
                scope.flows.append(_Flow(wait, entry))
                entry = wait
            sources = [ends[n][1] for n in direct] or [start]
            scope.flows += [_Flow(source, entry) for source in sources]
        end = scope.add(f"End{suffix}", "endEvent", "event")
        scope.flows += [_Flow(ends[unit][1], end) for unit in units if unit not in followed]
        _lay_out(scope)
        return scope

    def _block(self, scope: _Scope, node_id: str) -> Tuple[str, str]:
        """Draw a node with all it runs; the elements where flows enter and leave."""
        self._drawn.add(node_id)
        node = self._nodes[node_id]
        node_type = node.get("node_type")
        members = [m for m in self._members[node_id] if m not in self._drawn]
        if node_type in ("conditional", "switch"):
            return node_id, self._branch(scope, node_id)
        if members and node_type == "group" and node.get("group_execution") == "parallel":
            scope.add(node_id, "parallelGateway", "gateway", node=node)
            join = scope.add(f"Join_{node_id}", "parallelGateway", "gateway")
            for member in members:
                if member not in self._drawn:
                    entry, exit_ = self._block(scope, member)
                    scope.flows += [_Flow(node_id, entry), _Flow(exit_, join)]
            return node_id, join
        if members:
            inner = self._draw(members, node_id)
            scope.add(node_id, "subProcess", "task", node=node, inner=inner)
            scope.elements[node_id].size = inner.size
        else:
            scope.add(node_id, _TASKS.get(str(node_type), "serviceTask"), "task", node=node)
        fallback = self._fallback(node)
        if fallback not in self._nodes or fallback in self._drawn:
            return node_id, node_id
        error = scope.add(f"Error_{node_id}", "boundaryEvent", "event", host=node_id)
        merge = scope.add(f"Join_{node_id}", "exclusiveGateway", "gateway")
        entry, exit_ = self._block(scope, fallback)
        scope.flows += [_Flow(node_id, merge), _Flow(error, entry), _Flow(exit_, merge)]
        return node_id, merge

    def _branch(self, scope: _Scope, node_id: str) -> str:
        """Draw a gateway and its branches; the gateway where they meet."""
        node = self._nodes[node_id]
        scope.add(node_id, "exclusiveGateway", "gateway", node=node)
        join = scope.add(f"Join_{node_id}", "exclusiveGateway", "gateway")
        conditional = node.get("node_type") == "conditional"
        value = (node.get("conditional_config") or {}).get("condition", "")
        if not conditional:
            value = (node.get("switch_config") or {}).get("switch_on", "")
        labels: Dict[Any, List[str]] = {}
        for label, target in _branches(node):
            labels.setdefault(target if target in self._nodes else None, []).append(label)
        for target, cases in labels.items():
            default = "default" in cases or (conditional and "false" in cases)
            condition = value if conditional else f"{value} in {json.dumps(cases)}"
            flow = _Flow(node_id, join, " / ".join(cases), "" if default else condition, default)
            if target is not None and target not in self._drawn:
                flow.target, exit_ = self._block(scope, target)
                scope.flows.append(_Flow(exit_, join))
            elif target in scope.elements:
                flow.target = target
            scope.flows.append(flow)
        return join


def _before(node: str, waits: Dict[str, List[str]]) -> Set[str]:
    """All that comes before a node."""
    found: Set[str] = set()
    pending = list(waits.get(node, []))
    while pending:
        step = pending.pop()
        if step not in found:
            found.add(step)
            pending += waits.get(step, [])
    return found


# ---------------------------------------------------------------- layout


def _lay_out(scope: _Scope) -> None:
    """Place a scope's elements in columns from left to right, and route its flows.

    A flow over several columns keeps a free row in those it crosses.
    """
    elements = {i: e for i, e in scope.elements.items() if e.host is None}
    host = {i: e.host or i for i, e in scope.elements.items()}
    links = [(host[f.source], f.target) for f in scope.flows]
    column = _columns(list(elements), links)
    #: Each column's items: elements, and places of flows that pass (flow number, column)
    grid: List[List[Any]] = [[] for _ in range(max(column.values()) + 1)]
    for element_id in elements:
        grid[column[element_id]].append(element_id)
    paths: List[List[Any]] = []
    for number, (source, target) in enumerate(links):
        passed = [(number, c) for c in range(column[source] + 1, column[target])]
        for item in passed:
            grid[item[1]].append(item)
        paths.append([source, *passed, target])
    _order(grid, paths)

    height = {i: e.size[1] for i, e in elements.items()}
    total = max(sum(height.get(i, 0) + _ROW for i in items) for items in grid)
    middle: Dict[Any, int] = {}
    x = _PADDING
    borders = []
    for items in grid:
        width = max((elements[i].size[0] for i in items if i in elements), default=0)
        y = _PADDING + (total - sum(height.get(i, 0) + _ROW for i in items)) // 2
        for item in items:
            if item in elements:
                element = elements[item]
                element.x, element.y = x + (width - element.size[0]) // 2, y
            middle[item] = y + height.get(item, 0) // 2
            y += height.get(item, 0) + _ROW
        borders.append((x, x + width))
        x += width + _COLUMN
    for element in scope.elements.values():
        if element.host:
            on = scope.elements[element.host]
            element.x = on.x + on.size[0] - 2 * element.size[0]
            element.y = on.y + on.size[1] - element.size[1] // 2
    scope.size = (x - _COLUMN + _PADDING, total - _ROW + 2 * _PADDING + _SIZES["event"][1])
    for flow, path in zip(scope.flows, paths, strict=True):
        scope.routes.append(_route(scope, flow, path, column, grid, borders, middle))


def _columns(elements: List[str], links: List[Tuple[str, str]]) -> Dict[str, int]:
    """Each element's column: one after the last of those before it."""
    before: Dict[str, List[str]] = {i: [] for i in elements}
    for source, target in links:
        before[target].append(source)
    column: Dict[str, int] = {}

    def place(element: str, above: Tuple[str, ...]) -> int:
        if element in above:
            raise ValueError(f"The nodes around '{element}' wait for each other")
        if element not in column:
            column[element] = max(
                (place(b, (*above, element)) + 1 for b in before[element]), default=0
            )
        return column[element]

    for element in elements:
        place(element, ())
    return column


def _order(grid: List[List[Any]], paths: List[List[Any]]) -> None:
    """Sort each column by where its flows come from and go to, so that few of them cross."""
    links = [pair for path in paths for pair in zip(path, path[1:], strict=False)]
    for backwards in (False, True, False, True, False):
        near: Dict[Any, List[Any]] = {}
        for source, target in links:
            item, other = (source, target) if backwards else (target, source)
            near.setdefault(item, []).append(other)
        rank: Dict[Any, float] = {}
        for items in reversed(grid) if backwards else grid:
            keys: Dict[Any, float] = {}
            for i, item in enumerate(items):
                ranks = [rank[o] for o in near.get(item, []) if o in rank]
                keys[item] = sum(ranks) / len(ranks) if ranks else i / len(items)
            items.sort(key=keys.__getitem__)
            rank.update({item: (i + 0.5) / len(items) for i, item in enumerate(items)})


def _route(
    scope: _Scope,
    flow: _Flow,
    path: List[Any],
    column: Dict[str, int],
    grid: List[List[Any]],
    borders: List[Tuple[int, int]],
    middle: Dict[Any, int],
) -> List[Tuple[int, int]]:
    """A flow's points: it turns only in the space between two columns."""
    source, target = scope.elements[flow.source], scope.elements[flow.target]
    if source.host:
        points = [(source.x + source.size[0] // 2, source.y + source.size[1])]
        points.append((points[0][0], points[0][1] + _ROW // 4))
    else:
        points = [(source.x + source.size[0], source.y + source.size[1] // 2)]
    first = column[path[0]]
    for i, item in enumerate(path[1:], first):
        # Flows out of different elements turn at different places
        rows = grid[i]
        offset = (rows.index(path[i - first]) + 1) * _COLUMN // (2 * (len(rows) + 1))
        turn, y = borders[i][1] + _COLUMN // 4 + offset, middle[item]
        points += [(turn, points[-1][1]), (turn, y)]
        if item != path[-1]:
            points.append((borders[i + 1][1], y))
    points.append((target.x, middle[path[-1]]))
    route = [points[0]]
    for i, point in enumerate(points[1:], 1):
        following = points[i + 1] if i + 1 < len(points) else None
        straight = following and (
            route[-1][0] == point[0] == following[0] or route[-1][1] == point[1] == following[1]
        )
        if point != route[-1] and not straight:
            route.append(point)
    return route


# ---------------------------------------------------------------- XML


def _document(
    definition: Dict[str, Any], configuration: bool, called: Mapping[str, str]
) -> ElementTree.Element:
    scope = _Drawing(definition).scope
    root = ElementTree.Element(
        _q("bpmn:definitions"),
        {"id": "Definitions", "targetNamespace": _NAMESPACES["af"], "exporter": "tyrocraft"},
    )
    process_id = f"Process_{definition.get('workflow_id', 'workflow')}"
    process = _child(root, "bpmn:process", id=process_id, isExecutable="false")
    _describe(process, definition, definition.get("workflow_name"))
    if configuration:
        held = _child(process, "bpmn:extensionElements")
        _child(held, "af:workflow").text = json.dumps(definition)
    diagram = _child(root, "bpmndi:BPMNDiagram", id="Diagram")
    plane = _child(diagram, "bpmndi:BPMNPlane", id="Plane", bpmnElement=process_id)
    _write(process, plane, scope, configuration, (0, 0))
    for node_id, node in _nodes(definition).items():
        workflow_id = called.get((node.get("workflow_config") or {}).get("workflow", ""))
        for call in process.iter(_q("bpmn:callActivity")):
            if workflow_id and call.get("id") == node_id:
                call.set("calledElement", workflow_id)
    if configuration:
        drawn = {"structure": _structure(process), "texts": _texts(process)}
        _child(held, "af:diagram").text = json.dumps(drawn)
    return root


def _write(
    parent: ElementTree.Element,
    plane: ElementTree.Element,
    scope: _Scope,
    configuration: bool,
    origin: Tuple[int, int],
) -> None:
    ids = {id(f): f"Flow_{f.source}_{i}" for i, f in enumerate(scope.flows, 1)}
    for element in scope.elements.values():
        written = _child(parent, f"bpmn:{element.tag}", id=element.id)
        _describe(written, element.node, element.node.get("name") or element.node.get("node_id"))
        if element.host:
            written.set("attachedToRef", element.host)
        for flow in scope.flows:
            if flow.target == element.id:
                _child(written, "bpmn:incoming").text = ids[id(flow)]
        for flow in scope.flows:
            if flow.source == element.id:
                _child(written, "bpmn:outgoing").text = ids[id(flow)]
                if flow.default:
                    written.set("default", ids[id(flow)])
        if element.host:
            _child(written, "bpmn:errorEventDefinition", id=f"{element.id}_definition")
        if element.node.get("node_type") == "loop":
            _write_loop(written, element.node.get("loop_config") or {}, configuration)
        x, y = origin[0] + element.x, origin[1] + element.y
        shape = _child(plane, "bpmndi:BPMNShape", id=f"{element.id}_di", bpmnElement=element.id)
        if element.inner:
            shape.set("isExpanded", "true")
        elif element.tag == "exclusiveGateway":
            shape.set("isMarkerVisible", "true")
        width, height = element.size
        _child(shape, "dc:Bounds", x=str(x), y=str(y), width=str(width), height=str(height))
        if element.inner:
            _write(written, plane, element.inner, configuration, (x, y))
    for flow, route in zip(scope.flows, scope.routes, strict=True):
        flow_id = ids[id(flow)]
        written = _child(
            parent, "bpmn:sequenceFlow", id=flow_id, sourceRef=flow.source, targetRef=flow.target
        )
        if flow.label:
            written.set("name", _clean(flow.label))
        if flow.condition and configuration:
            expression = _child(written, "bpmn:conditionExpression")
            expression.set(_q("xsi:type"), "bpmn:tFormalExpression")
            expression.text = _clean(flow.condition)
        edge = _child(plane, "bpmndi:BPMNEdge", id=f"{flow_id}_di", bpmnElement=flow_id)
        for x, y in route:
            _child(edge, "di:waypoint", x=str(origin[0] + x), y=str(origin[1] + y))
        if flow.label:  # on its own branch: after the first turn
            x, y = route[2] if len(route) > 2 else route[0]
            label = _child(edge, "bpmndi:BPMNLabel")
            left, top = str(origin[0] + x + 4), str(origin[1] + y - 18)
            _child(label, "dc:Bounds", x=left, y=top, width="60", height="14")


def _write_loop(parent: ElementTree.Element, config: Dict[str, Any], configuration: bool) -> None:
    if config.get("condition_type") == "for_each":
        one_by_one = config.get("max_parallel_iterations", 1) == 1
        _child(
            parent,
            "bpmn:multiInstanceLoopCharacteristics",
            isSequential="true" if one_by_one else "false",
        )
        return
    loop = _child(parent, "bpmn:standardLoopCharacteristics")
    if configuration and config.get("success_condition"):
        condition = _child(loop, "bpmn:loopCondition")
        condition.set(_q("xsi:type"), "bpmn:tFormalExpression")
        condition.text = _clean(f"not ({config['success_condition']})")


def _describe(element: ElementTree.Element, data: Dict[str, Any], name: Optional[str]) -> None:
    if name:
        element.set("name", _clean(name))
    if data.get("description"):
        _child(element, "bpmn:documentation").text = _clean(data["description"])


def _child(parent: ElementTree.Element, tag: str, **attributes: str) -> ElementTree.Element:
    return ElementTree.SubElement(parent, _q(tag), attributes)


def _q(name: str) -> str:
    prefix, _, local = name.partition(":")
    return f"{{{_NAMESPACES[prefix]}}}{local}"


def _clean(text: str) -> str:
    return _INVALID_XML.sub("", str(text))
