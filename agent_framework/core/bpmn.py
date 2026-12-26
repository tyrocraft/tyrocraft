"""BPMN 2.0 processes as plans of the workflow builder.

:func:`read_bpmn` converts a BPMN file into an execution plan, the one the task decomposer
writes (``subtasks`` and ``control_flow``, see :mod:`~agent_framework.core.control_flow`).
It is plain code, so the steps, their order and the branches are those of the file:

- tasks become subtasks; user and manual tasks become ``input`` steps, which a person does
- exclusive gateways become a ``condition`` (two ways) or a ``switch``, around the steps up to
  where their ways meet again. A step that several branches lead to is built once per branch
- sequence flows and parallel gateways become ``dependencies``
- call activities become subtasks that run a workflow, if the caller names it (``workflows``)
- multi-instance tasks and subprocesses become ``for_each``; other subprocesses are inlined
- documentation, annotations, lanes and data objects go into the steps' descriptions

What a workflow can't do (timers, arrows back, ...) is left out and listed in
:attr:`BpmnProcess.unsupported`, also in the plan, so that the build reports it too.
Diagram positions are not read.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple
from xml.etree import ElementTree

_MODEL_NAMESPACE = "http://www.omg.org/spec/BPMN/20100524/MODEL"
#: More flow nodes (with those built once per branch) are refused
MAX_NODES = 300
#: More tasks are refused: the builder's loop over them ends there
MAX_TASKS = 100
#: The ``step_id`` of a gap that is about no single step
WHOLE_PROCESS = "whole_process"
_MAX_DEPTH = 20
_PEOPLE = {"userTask", "manualTask"}
_SUBPROCESSES = {"subProcess", "transaction", "adHocSubProcess"}
_TASKS = {"task", "serviceTask", "scriptTask", "sendTask", "businessRuleTask"}
_CALL = "callActivity"
#: What becomes a step; a call only if it has a workflow
_STEPS = _PEOPLE | _TASKS | {_CALL}
_YES = {"yes", "y", "true", "ok", "approved", "ja", "oui", "si", "sí"}


class BpmnError(ValueError):
    """The file can't be read as a process that a workflow can follow."""


@dataclass(frozen=True)
class BpmnCall:
    """A call activity: a step that runs another process."""

    #: The element's ID in the file
    id: str
    name: str
    #: The ID of the called process (``calledElement`` without a namespace; "" without one)
    called: str


@dataclass
class BpmnProcess:
    """A process read from a BPMN file."""

    #: The process's name ("" without one)
    name: str
    #: What the file says about the whole process
    description: str
    #: The plan, as the task decomposer's ``execution_plan``
    execution_plan: Dict[str, Any]
    #: What the workflow will lack, one message per element
    unsupported: List[str] = field(default_factory=list)
    #: What was converted differently from what the diagram may suggest
    warnings: List[str] = field(default_factory=list)
    #: Questions the file leaves open: ``{"step_id", "question"}`` (:data:`WHOLE_PROCESS`
    #: for one about no single step)
    gaps: List[Dict[str, str]] = field(default_factory=list)
    #: Every call of another process, also those that ``workflows`` has a workflow for
    calls: List[BpmnCall] = field(default_factory=list)


@dataclass
class _Node:
    kind: str  # a BPMN tag, "pass" (nothing to do) or "each" (a multi-instance element)
    name: str = ""
    notes: List[str] = field(default_factory=list)
    reads: List[str] = field(default_factory=list)
    writes: List[str] = field(default_factory=list)
    inner: Optional["_Graph"] = None  # of "each"
    workflow: Optional[str] = None  # that a call runs


@dataclass
class _Flow:
    source: str
    target: str
    label: str = ""
    default: bool = False


@dataclass
class _Graph:
    nodes: Dict[str, _Node] = field(default_factory=dict)
    flows: List[_Flow] = field(default_factory=list)

    def outgoing(self, node: str) -> List[_Flow]:
        return [flow for flow in self.flows if flow.source == node]

    def incoming(self, node: str) -> List[_Flow]:
        return [flow for flow in self.flows if flow.target == node]

    def reachable(self, starts: Iterable[str], stop: Optional[str] = None) -> Set[str]:
        """The nodes on all ways from ``starts`` (included), up to ``stop``."""
        found: Set[str] = set()
        pending = [node for node in starts if node != stop]
        while pending:
            node = pending.pop()
            if node not in found:
                found.add(node)
                pending += [f.target for f in self.outgoing(node) if f.target != stop]
        return found

    def remove(self, nodes: Set[str]) -> None:
        self.nodes = {i: node for i, node in self.nodes.items() if i not in nodes}
        self.flows = [f for f in self.flows if f.source not in nodes and f.target not in nodes]

    def order(self) -> List[str]:
        """The nodes, each after those before it (the graph has no cycles)."""
        waits = {node: len(self.incoming(node)) for node in self.nodes}
        ready = [node for node, count in waits.items() if not count]
        for node in ready:
            for flow in self.outgoing(node):
                waits[flow.target] -= 1
                if not waits[flow.target]:
                    ready.append(flow.target)
        return ready

    def meeting_points(self) -> Dict[str, Optional[str]]:
        """Where all ways from each node first meet again (None: only at the end)."""
        after: Dict[str, Set[str]] = {}
        for node in reversed(self.order()):
            ways = [after[flow.target] | {flow.target} for flow in self.outgoing(node)]
            after[node] = set.intersection(*ways) if ways else set()
        return {
            node: max(meeting, key=lambda n: len(after[n]), default=None)
            for node, meeting in after.items()
        }


def read_bpmn(xml: str, workflows: Optional[Mapping[str, str]] = None) -> BpmnProcess:
    """Read a BPMN 2.0 file.

    Args:
        xml: The file's text
        workflows: The workflow (file) that each call activity runs, by the element's ID (see
            :attr:`BpmnProcess.calls`). It must be one of the building engine's
            ``builder_workflows``. A call without one is left out

    Returns:
        The process with its plan

    Raises:
        BpmnError: Not BPMN, a document type declaration, not exactly one process with
            steps, more than :data:`MAX_NODES` elements, no step for a model, or branches
            that can't be told apart
    """
    root = parse_bpmn(xml)
    processes = [p for p in _children(root, "process") if _flow_nodes(p)]
    if len(processes) != 1:
        names = ", ".join(repr(_name(p) or p.get("id", "")) for p in processes)
        raise BpmnError(
            f"The file has {len(processes)} processes ({names}): export each one on its own"
            if processes
            else "The file has no process with steps"
        )
    return _Reader(root, processes[0], workflows or {}).read()


def parse_bpmn(xml: str) -> ElementTree.Element:
    """The root element of a BPMN 2.0 file.

    Raises:
        BpmnError: Not BPMN, or a document type declaration
    """
    if "<!DOCTYPE" in xml:
        raise BpmnError("The file has a document type declaration, which is not allowed")
    try:
        root = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, ValueError) as e:
        raise BpmnError(f"The file is not valid XML: {e}") from None
    if root.tag != f"{{{_MODEL_NAMESPACE}}}definitions":
        raise BpmnError("The file is not a BPMN 2.0 process")
    return root


class _Reader:
    """Reads one process of a file."""

    def __init__(
        self,
        root: ElementTree.Element,
        process: ElementTree.Element,
        workflows: Mapping[str, str],
    ):
        self._process = process
        self._workflows = workflows
        self._calls: List[BpmnCall] = []
        self._pools = {
            p.get("processRef"): _name(p) for p in root.iter(_tag("participant")) if _name(p)
        }
        self._message_flows = next(root.iter(_tag("messageFlow")), None) is not None
        self.unsupported: List[str] = []
        self.warnings: List[str] = []
        self._subtasks: List[Dict[str, Any]] = []
        self._controls: List[Dict[str, Any]] = []
        self._gaps: List[Dict[str, str]] = []
        self._ids: Set[str] = {"workflow_input", WHOLE_PROCESS}
        self._unnamed = 0

        elements = {e.get("id"): e for e in process.iter() if e.get("id")}
        self._data = {i: _data_name(e, elements) for i, e in elements.items()}
        self._notes: Dict[str, List[str]] = {}
        for association in process.iter(_tag("association")):
            ends = [association.get("sourceRef"), association.get("targetRef")]
            for note, target in (ends, ends[::-1]):
                element = elements.get(note)
                if element is not None and element.tag == _tag("textAnnotation") and target:
                    self._notes.setdefault(target, []).append(_text(element, "text"))
        for lane in process.iter(_tag("lane")):
            nested = _children(lane, "childLaneSet")
            for member in _children(lane, "flowNodeRef"):
                if _name(lane) and member.text and not nested:
                    self._notes.setdefault(member.text.strip(), []).append(
                        f"Done by: {_name(lane)}."
                    )

    def read(self) -> BpmnProcess:
        graph = _Graph()
        self._load(self._process, graph, 0)
        if self._message_flows:
            self.warnings.append("Messages between pools are not part of the workflow.")
        self._plan(graph)
        if len(self._subtasks) > MAX_TASKS:
            raise BpmnError(f"The process has more than {MAX_TASKS} tasks")
        # One of calls only can still get workflows for them
        steps = self._subtasks or any(c["type"] == "input" for c in self._controls)
        if not steps and not self._calls:
            raise BpmnError("The process has no task that can be converted")
        for message in self.unsupported:
            self._controls.append(
                {
                    "control_id": self._new_id("not_converted"),
                    "type": "unsupported",
                    "description": _clip(message),
                }
            )
        description = " ".join(self._notes_of(self._process))
        if not description:
            question = "What goes into the process, and what should come out of it?"
            self._gaps.insert(0, {"step_id": WHOLE_PROCESS, "question": question})
        plan: Dict[str, Any] = {"type": "dag", "subtasks": self._subtasks}
        if self._controls:
            plan["control_flow"] = self._controls
        elif len(self._subtasks) == 1:
            plan["type"] = "single_task"
        return BpmnProcess(
            name=self._pools.get(self._process.get("id")) or _name(self._process),
            description=description,
            execution_plan=plan,
            unsupported=self.unsupported,
            warnings=self.warnings,
            gaps=self._gaps,
            calls=self._calls,
        )

    def _check_clear(self, node: _Node, step_id: str, question: str) -> None:
        """A name of one word (or none) without a note says too little to follow."""
        if len(node.name.split()) < 2 and not node.notes:
            self._gaps.append({"step_id": step_id, "question": question})

    # ------------------------------------------------------------ from XML to a graph

    def _notes_of(self, element: ElementTree.Element) -> List[str]:
        documentation = [_text(d) for d in _children(element, "documentation")]
        return [t for t in documentation + self._notes.get(element.get("id") or "", []) if t]

    def _load(self, scope: ElementTree.Element, graph: _Graph, depth: int) -> List[str]:
        """Add the flow nodes of a process or subprocess to a graph, without what can't be
        converted; returns the added IDs."""
        if depth > _MAX_DEPTH:
            raise BpmnError("The file has too many subprocesses inside each other")
        elements = {e.get("id") or "": e for e in _flow_nodes(scope)}
        ways = [flow.get("sourceRef") for flow in _children(scope, "sequenceFlow")]
        own = _Graph()
        ends: Dict[str, Tuple[str, str]] = {}  # an inlined subprocess: its first and last node
        errors: List[str] = []
        for node_id, element in elements.items():
            kind = _local(element)
            label = _name(element) or f"without a name ({node_id})"
            notes = self._notes_of(element)
            if kind == "boundaryEvent":
                errors.append(node_id)
            elif kind == "subProcess" and element.get("triggeredByEvent") == "true":
                self.unsupported.append(f"Event subprocess '{label}': its steps are left out.")
                continue
            elif kind in _SUBPROCESSES and _multi_instance(element) is None:
                if kind == "adHocSubProcess":
                    self.unsupported.append(
                        f"Ad-hoc subprocess '{label}': all its steps run, once each."
                    )
                first, last = f"{node_id}<", f"{node_id}>"
                own.nodes[first] = _Node("pass")
                inner = self._load(element, own, depth + 1)
                own.nodes[last] = _Node("pass")
                linked = [n for n in inner if not own.incoming(n)]
                own.flows += [_Flow(first, node) for node in linked or [last]]
                own.flows += [_Flow(n, last) for n in inner if not own.outgoing(n)]
                ends[node_id] = (first, last)
                self._check_loop(element, label)
                continue
            node = _Node(kind, _name(element), notes)
            if kind == _CALL:
                called = (element.get("calledElement") or "").rpartition(":")[2]
                self._calls.append(BpmnCall(node_id, node.name, called))
                node.workflow = self._workflows.get(node_id)
            node.reads = self._data_of(element, "dataInputAssociation", "sourceRef")
            node.writes = self._data_of(element, "dataOutputAssociation", "targetRef")
            loop = _multi_instance(element)
            repeatable = _PEOPLE | _TASKS | _SUBPROCESSES | ({_CALL} if node.workflow else set())
            if loop is not None and kind in repeatable:
                each = _Graph()
                if kind in _SUBPROCESSES:
                    self._load(element, each, depth + 1)
                else:
                    each.nodes[node_id] = node
                items = _text(loop, "loopDataInputRef") or loop.get("collection") or ""
                items = self._data.get(items) or items
                node = _Node("each", node.name, notes, [items] if items else node.reads, [], each)
            splits = ways.count(node_id) > 1
            own.nodes[node_id] = self._checked(node, element, label, splits)
            self._check_loop(element, label)
        for flow in _children(scope, "sequenceFlow"):
            source, target = flow.get("sourceRef") or "", flow.get("targetRef") or ""
            default = source in elements and elements[source].get("default") == flow.get("id")
            condition = _text(flow, "conditionExpression")
            if condition and not (source in elements and _local(elements[source]) in _GATEWAYS):
                self.unsupported.append(
                    f"The condition on the arrow after '{_name(elements[source]) or source}': "
                    "the arrow is always followed. Use a gateway."
                )
            source = ends.get(source, (source, source))[1]
            target = ends.get(target, (target, target))[0]
            if source in own.nodes and target in own.nodes:
                own.flows.append(_Flow(source, target, _name(flow) or condition, default))
        self._without_error_paths(own, errors, elements)
        self._without_ways_back(own)
        graph.nodes.update(own.nodes)
        graph.flows += own.flows
        if len(graph.nodes) > MAX_NODES:
            raise BpmnError(f"The process has more than {MAX_NODES} elements")
        return list(own.nodes)

    def _data_of(self, element: ElementTree.Element, association: str, end: str) -> List[str]:
        references = [_text(a, end) for a in _children(element, association)]
        return list(dict.fromkeys(self._data[r] for r in references if self._data.get(r)))

    def _check_loop(self, element: ElementTree.Element, label: str) -> None:
        if _children(element, "standardLoopCharacteristics"):
            self.unsupported.append(f"The repetition of '{label}': it runs once.")

    def _checked(
        self, node: _Node, element: ElementTree.Element, label: str, splits: bool
    ) -> _Node:
        """The node, or one that does nothing if a workflow can't do it."""
        kind = node.kind
        triggers = [_local(c) for c in element if _local(c).endswith("EventDefinition")]
        trigger = triggers[0].removesuffix("EventDefinition") if triggers else ""
        if (
            kind in _PEOPLE | _TASKS | {"each", "exclusiveGateway", "boundaryEvent"}
            or node.workflow
        ):
            return node
        if kind == "startEvent":
            if trigger:
                self.warnings.append(
                    f"The start event '{label}' ({trigger}): start the workflow yourself, or "
                    "with a schedule."
                )
        elif kind == "endEvent":
            if trigger:
                self.warnings.append(f"The end event '{label}' ({trigger}) only ends the way.")
        elif kind in ("intermediateCatchEvent", "intermediateThrowEvent"):
            if trigger or kind == "intermediateCatchEvent":
                verb = "waits for it" if kind == "intermediateCatchEvent" else "sends it"
                self.unsupported.append(
                    f"The event '{label}' ({trigger or 'no type'}): nothing {verb}."
                )
        elif kind == "receiveTask":
            self.unsupported.append(f"The receive task '{label}': nothing waits for the message.")
        elif kind == _CALL:
            self.unsupported.append(f"The call of another process '{label}': it is left out.")
        elif kind in ("inclusiveGateway", "complexGateway"):
            if splits:
                self.unsupported.append(f"The gateway '{label}': all its ways are followed.")
        elif kind == "eventBasedGateway":
            self.unsupported.append(
                f"The event-based gateway '{label}': a condition decides, not what comes first."
            )
            return _Node("exclusiveGateway", node.name, node.notes)
        elif kind != "parallelGateway":
            self.unsupported.append(f"'{label}' ({kind}): it is left out.")
        return _Node("pass", node.name)

    def _without_error_paths(
        self, graph: _Graph, events: List[str], elements: Dict[str, ElementTree.Element]
    ) -> None:
        """Remove boundary events and what only they lead to."""
        starts = [n for n in graph.nodes if n not in events and not graph.incoming(n)]
        usual = graph.reachable(starts)
        for event in events:
            left_out = graph.reachable([event]) - usual
            names = [repr(n.name) for i, n in graph.nodes.items() if i in left_out - {event}]
            names = [name for name in names if name != "''"]
            attached = elements.get(elements[event].get("attachedToRef") or "")
            where = f" at '{_name(attached)}'" if attached is not None else ""
            steps = f", with {', '.join(names)}" if names else ""
            label = graph.nodes[event].name or "without a name"
            self.unsupported.append(f"The event '{label}'{where}: it is left out{steps}.")
            graph.remove(left_out)

    def _without_ways_back(self, graph: _Graph) -> None:
        """Remove the arrows that lead back to an earlier step."""
        done: Set[str] = set()
        starts = [node for node in graph.nodes if not graph.incoming(node)]
        for start in starts + list(graph.nodes):
            if start in done:
                continue
            path = [start]
            left = {start: graph.outgoing(start)}
            while path:
                if not left[path[-1]]:
                    done.add(path.pop())
                    continue
                flow = left[path[-1]].pop(0)
                if flow.target in path:
                    graph.flows.remove(flow)
                    names = [self._named(graph, flow.source, -1), self._named(graph, flow.target)]
                    self.unsupported.append(
                        f"The arrow from '{names[0]}' back to '{names[1]}': nothing is repeated."
                    )
                elif flow.target not in done:
                    path.append(flow.target)
                    left[flow.target] = graph.outgoing(flow.target)

    def _named(self, graph: _Graph, node: str, direction: int = 1) -> str:
        """The name of a node, or of the nearest one after (-1: before) it that has one."""
        seen: Set[str] = set()
        pending = [node]
        while pending:
            current = pending.pop(0)
            if graph.nodes[current].name:
                return graph.nodes[current].name
            seen.add(current)
            around = (
                [f.target for f in graph.outgoing(current)]
                if direction > 0
                else [f.source for f in graph.incoming(current)]
            )
            pending += [n for n in around if n not in seen]
        return "a step without a name"

    # ------------------------------------------------------------ from the graph to a plan

    def _plan(self, graph: _Graph) -> List[str]:
        """Add a graph's steps to the plan; returns the IDs of the outermost ones."""
        self._separate_branches(graph)
        meeting = graph.meeting_points()
        order = graph.order()
        steps = {n for n in order if graph.nodes[n].kind in _STEPS | {"each"}}
        # The nodes in each way of each gateway that has steps
        ways: Dict[str, List[Set[str]]] = {}
        for node in order:
            flows = graph.outgoing(node)
            if graph.nodes[node].kind == "exclusiveGateway" and len(flows) > 1:
                found = [graph.reachable([f.target], meeting[node]) for f in flows]
                if any(way & steps for way in found):
                    ways[node] = found
                else:
                    self.warnings.append(
                        f"The gateway '{graph.nodes[node].name or node}' decides about no step."
                    )
        around = {
            node: sorted(
                ((g, i) for g, found in ways.items() for i, way in enumerate(found) if node in way),
                key=lambda place: -len(ways[place[0]][place[1]]),
            )
            for node in order
        }
        ids = {node: self._id_of(graph.nodes[node]) for node in order if node in steps | set(ways)}

        def dependencies(node: str) -> List[str]:
            """The steps right before a node: before its branch for the first one in it, and
            the gateway for one in a branch that ended."""
            before: Dict[str, None] = {}
            pending, seen = [f.source for f in graph.incoming(node)], set()
            while pending:
                other = pending.pop(0)
                if other in seen:
                    continue
                seen.add(other)
                containers = {gateway for gateway, _ in around[node]}
                if other not in ids or other in containers:
                    pending += [f.source for f in graph.incoming(other)]
                    continue
                left = [g for g, _ in around[other] if g not in containers]
                before[ids[left[0] if left else other]] = None
            return list(before)

        for node in order:
            if node in ways:
                members = [
                    [ids[n] for n in order if n in ids and around[n][-1:] == [(node, i)]]
                    for i in range(len(ways[node]))
                ]
                self._add_gateway(graph, node, ids[node], dependencies(node), members)
            elif node in steps:
                self._add_step(graph.nodes[node], ids[node], dependencies(node))
        return [ids[node] for node in order if node in ids and not around[node]]

    def _separate_branches(self, graph: _Graph) -> None:
        """Copy what several branches of a gateway lead to before they meet, so that each
        step is in one branch."""
        done: Set[str] = set()
        copies: Dict[str, None] = {}
        while True:
            gateway = next(
                (
                    n
                    for n in graph.order()
                    if n not in done
                    and graph.nodes[n].kind == "exclusiveGateway"
                    and len(graph.outgoing(n)) > 1
                ),
                None,
            )
            if gateway is None:
                break
            done.add(gateway)
            meeting = graph.meeting_points()[gateway]
            taken: Set[str] = set()
            for first in graph.outgoing(gateway):
                way = graph.reachable([first.target], meeting)
                entries = {f.source for f in graph.flows if f.target in way and f is not first}
                shared = way & taken
                if outside := entries - way - taken - {gateway}:
                    names = [self._named(graph, n, -1) for n in sorted(outside)]
                    raise BpmnError(
                        f"The ways after the gateway '{graph.nodes[gateway].name or gateway}' "
                        f"are entered from outside, after '{names[0]}': let them meet in a "
                        "gateway before"
                    )
                new = {n: f"{n}+{len(graph.nodes)}" for n in shared}
                for node in shared:
                    graph.nodes[new[node]] = _Node(**vars(graph.nodes[node]))
                    if graph.nodes[node].name and graph.nodes[node].kind != "pass":
                        copies[graph.nodes[node].name] = None
                for flow in list(graph.flows):
                    if flow.source in shared:
                        target = new.get(flow.target, flow.target)
                        graph.flows.append(
                            _Flow(new[flow.source], target, flow.label, flow.default)
                        )
                    elif flow.target in shared and (flow is first or flow.source in way):
                        flow.target = new[flow.target]
                taken |= way
                if len(graph.nodes) > MAX_NODES:
                    raise BpmnError(
                        f"With the steps that several branches lead to, the process has more "
                        f"than {MAX_NODES} elements: let the branches meet in a gateway"
                    )
        for name in copies:
            self.warnings.append(f"Several branches lead to '{name}': it is built once for each.")

    def _add_step(self, node: _Node, step_id: str, dependencies: List[str]) -> None:
        name = node.name or step_id.replace("_", " ")
        text = _clip(" ".join([_sentence(name), *node.notes]))
        if node.kind == "each":
            assert node.inner is not None
            inside = self._plan(node.inner)
            if inside:
                items = f" of '{node.reads[0]}'" if node.reads else ""
                self._controls.append(
                    {
                        "control_id": step_id,
                        "type": "for_each",
                        "description": _clip(f"For each item{items}: {text}"),
                        "dependencies": dependencies,
                        "steps": inside,
                    }
                )
            return
        if not node.workflow:  # which says what happens
            self._check_clear(node, step_id, f"What exactly happens in the step '{name}'?")
        if node.kind in _PEOPLE:
            data = f" Enters: {', '.join(node.writes)}." if node.writes else ""
            self._controls.append(
                {
                    "control_id": step_id,
                    "type": "input",
                    "description": _clip(f"A person does this: {text}{data}"),
                    "dependencies": dependencies,
                }
            )
            return
        subtask: Dict[str, Any] = {
            "subtask_id": step_id,
            "description": text if len(text) >= 10 else f"Do this step: {text}",
            # BPMN has neither; the method recommender takes them as hints
            "operation_type": "transformation",
            "estimated_complexity": "moderate",
            "dependencies": dependencies,
        }
        if node.workflow:
            subtask["workflow"] = node.workflow
        if node.reads:
            subtask["inputs_description"] = ", ".join(node.reads)
        if node.writes:
            subtask["outputs_description"] = ", ".join(node.writes)
        self._subtasks.append(subtask)

    def _add_gateway(
        self,
        graph: _Graph,
        node: str,
        control_id: str,
        dependencies: List[str],
        members: List[List[str]],
    ) -> None:
        """A condition for two ways, else a switch."""
        flows = graph.outgoing(node)
        question = _sentence(graph.nodes[node].name or "Which way to go")
        labels = [f.label or ("default" if f.default else "") for f in flows]
        unlabelled = [i for i, label in enumerate(labels) if not label]
        if len(unlabelled) == 1 and not any(f.default for f in flows):
            flows[unlabelled[0]].default = True
        for i in unlabelled:
            other = labels[1 - i] if len(flows) == 2 else ""
            to = self._named(graph, flows[i].target)
            labels[i] = f"not {other}" if other else f"to {to}"
            if len(unlabelled) > 1:
                self.warnings.append(
                    f"The gateway '{graph.nodes[node].name or node}' doesn't say when to go to "
                    f"'{to}'."
                )
        for i, label in enumerate(labels):
            if label in labels[:i]:
                labels[i] = f"{label} (to {self._named(graph, flows[i].target)})"
        used = [i for i, steps in enumerate(members) if steps]
        control: Dict[str, Any] = {"control_id": control_id, "dependencies": dependencies}
        others = [f'"{labels[i]}"' for i in range(len(flows)) if not flows[i].default]
        if len(flows) == 2 or (len(used) == 1 and flows[used[0]].default):
            yes = next((i for i in used if labels[i].strip().lower() in _YES), None)
            if yes is None:
                yes = next((i for i in used if not flows[i].default), used[0])
            answer = f'"{labels[yes]}"' if len(flows) == 2 else f"none of {', '.join(others)}"
            control["type"] = "condition"
            text = f"{question} True if the answer is {answer}."
            control["branches"] = [{"when": "true", "steps": members[yes]}] + [
                {"when": "false", "steps": members[i]} for i in used if i != yes
            ]
        else:
            control["type"] = "switch"
            text = f"{question} One of {', '.join(others)}."
            control["branches"] = [
                {"when": "default" if flows[i].default else labels[i], "steps": members[i]}
                for i in used
            ]
            if any(flows[i].default for i in used):
                for i in set(range(len(flows))) - set(used):
                    self.unsupported.append(
                        f"The way '{labels[i]}' of the gateway "
                        f"'{graph.nodes[node].name or node}' has no steps: the default way is "
                        "followed."
                    )
        control["description"] = _clip(" ".join([text, *graph.nodes[node].notes]))
        name = graph.nodes[node].name
        ways = ", ".join(f"'{self._named(graph, f.target)}'" for f in flows)
        ask = f"How is it decided at the gateway '{name or control_id}' where to go ({ways})?"
        if len(unlabelled) > 1:
            self._gaps.append({"step_id": control_id, "question": ask})
        else:
            self._check_clear(graph.nodes[node], control_id, ask)
        self._controls.append(control)

    def _id_of(self, node: _Node) -> str:
        if not node.name:
            self._unnamed += 1
            kind = {"exclusiveGateway": "decision", "each": "each"}.get(node.kind, "step")
            return self._new_id(f"{kind}_{self._unnamed}")
        return self._new_id(f"each_{node.name}" if node.kind == "each" else node.name)

    def _new_id(self, name: str) -> str:
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        base = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")[:60].rstrip("_")
        if len(base) < 2 or not base[0].isalpha():
            base = f"step_{base}".rstrip("_")
        step_id, number = base, 2
        while step_id in self._ids:
            step_id = f"{base}_{number}"
            number += 1
        self._ids.add(step_id)
        return step_id


_GATEWAYS = {
    "exclusiveGateway",
    "inclusiveGateway",
    "complexGateway",
    "eventBasedGateway",
    "parallelGateway",
}
_FLOW_NODES = (
    _PEOPLE
    | _TASKS
    | _SUBPROCESSES
    | _GATEWAYS
    | {
        _CALL,
        "receiveTask",
        "startEvent",
        "endEvent",
        "intermediateCatchEvent",
        "intermediateThrowEvent",
        "boundaryEvent",
    }
)


def _tag(name: str) -> str:
    return f"{{{_MODEL_NAMESPACE}}}{name}"


def _local(element: ElementTree.Element) -> str:
    """An element's tag without its namespace ("" for other than BPMN's)."""
    namespace, _, name = str(element.tag).rpartition("}")
    return name if namespace == f"{{{_MODEL_NAMESPACE}" else ""


def _children(element: ElementTree.Element, name: str) -> List[ElementTree.Element]:
    return element.findall(_tag(name))


def _flow_nodes(scope: ElementTree.Element) -> List[ElementTree.Element]:
    return [e for e in scope if _local(e) in _FLOW_NODES and e.get("id")]


def _name(element: ElementTree.Element) -> str:
    return " ".join((element.get("name") or "").split())


def _text(element: ElementTree.Element, child: Optional[str] = None) -> str:
    found = element.find(_tag(child)) if child else element
    return " ".join("".join(found.itertext()).split()) if found is not None else ""


def _data_name(element: ElementTree.Element, elements: Dict[Any, ElementTree.Element]) -> str:
    """The name of a data object or store reference ("" for other elements)."""
    if _local(element) not in ("dataObjectReference", "dataStoreReference", "dataInput"):
        return ""
    data = elements.get(element.get("dataObjectRef"))
    return _name(element) or (_name(data) if data is not None else "")


def _multi_instance(element: ElementTree.Element) -> Optional[ElementTree.Element]:
    return next(iter(_children(element, "multiInstanceLoopCharacteristics")), None)


def _sentence(text: str) -> str:
    return text if text[-1:] in ".?!:" else f"{text}."


def _clip(text: str, length: int = 2000) -> str:
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"
