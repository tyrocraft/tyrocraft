"""What could be improved: targets, the evidence for one, and when it was last reviewed.

The prebuilt ``improve_workflows.json`` and ``improve_nodes.json`` review every target on
a schedule and suggest changes, for people to decide on; any MCP client can do the same
with the tools of :mod:`agent_framework.mcp_server`.

A **target** is a workflow whose task nodes ran with agent memory, or a node that several
workflows use: the same system prompt and output schema (their ``fingerprint``) in two
or more. A shared node is reviewed once, with all its uses, and not again with each of its
workflows. A target is due
(:meth:`Improvement.targets`) once there is something to look at since its last review:
validation errors in :data:`MIN_ERRORS` or more executions of a node, a proposed lesson,
or a new lesson beside others of the node (they may say the same). Targets whose nodes
got the fewest usable first answers come first.

The **evidence** (:meth:`Improvement.evidence`) is about the process only, like lessons: rates, the
fields and rules of errors (not the rejected values), lessons and earlier decisions,
beside the node's system prompt and output schema. Nodes with the same system prompt but
another output schema are ``related``: they stay targets of their own, but what helps one
may help the other. No input or output of a run is in it.
"""

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from ..core.agent_memory import (
    ACTIVE,
    CONTROL_GROUP,
    LESSONS_GROUP,
    OPEN,
    PROPOSED,
    REJECTED,
    NodeMemory,
    lesson_text,
)
from ..core.analytics import _analyze_node, _lessons_group, _node_executions, _node_kpis, _runs
from ..core.decisions import decisions, source_of
from ..core.recommendations import recommendation_item
from ..core.status_logger import WorkflowStatusLogger
from .errors import Invalid

REVIEWS_COLLECTION = "improvement_reviews"
#: What is reviewed: workflows, or nodes that several workflows use; and the prefixes of a
#: target's ID
WORKFLOWS, NODES = SCOPES = ("workflows", "nodes")
WORKFLOW, NODE = "workflow", "node"
#: Counted runs of a workflow the evidence is from
EVIDENCE_RUNS = 200
#: Executions with validation errors that make a node worth a review
MIN_ERRORS = 3
#: The most nodes in a target's evidence (and as many related ones), the weakest first, and
#: of what each lists
MAX_NODES, MAX_ERRORS, MAX_LESSONS, MAX_DECISIONS = 10, 10, 20, 10

Record = Dict[str, Any]
#: A node: its workflow's ID and its own
Node = Tuple[str, str]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Improvement:
    """Targets and evidence from the records of a store.

    Args:
        status: The status logger whose store holds the runs and the agent memory
        definitions: The definitions that take part, by workflow ID (see :func:`takes_part`)
    """

    def __init__(self, status: WorkflowStatusLogger, definitions: Dict[str, Record]) -> None:
        self.status = status
        self.definitions = definitions
        self.memory = NodeMemory(store=status.store)
        self._executions: Dict[str, Dict[str, List[Record]]] = {}
        self._versions: Dict[str, Dict[str, str]] = {}
        self._lessons: Optional[Dict[Node, List[Record]]] = None

    def targets(self, scope: str = WORKFLOWS) -> List[Record]:
        """The targets of a scope that are due, the weakest first."""
        found = []
        prefix = f"{WORKFLOW if scope == WORKFLOWS else NODE}:"
        for target_id, states in self._groups().items():
            if not target_id.startswith(prefix):
                continue
            reviewed_at = self._reviewed_at(target_id)
            nodes = [(s["workflow_id"], s["node_id"]) for s in states]
            if not any(self._worth_a_look(node, reviewed_at) for node in nodes):
                continue
            found.append(
                {
                    "target_id": target_id,
                    "nodes": [{"workflow_id": w, "node_id": n} for w, n in nodes],
                    "first_pass_rate": min(map(self._first_pass_rate, nodes)),
                    "last_run_at": max(str(s["last_run_at"]) for s in states),
                    "reviewed_at": reviewed_at or None,
                }
            )
        found.sort(key=lambda t: (t["first_pass_rate"], t["target_id"]))
        return found

    def evidence(self, target_id: str, inlined: Callable[[Record], Record]) -> List[Record]:
        """What is known about the target's nodes, the weakest first: each system prompt and
        output schema with its ``uses``. Of a workflow only the nodes worth a look, if any
        is; of a shared node every use, as what helps one may help the others.

        ``used_in`` names every node with that system prompt, whatever its output schema,
        and the ``prompt_file`` it has it from (None: inline). ``related`` has the uses with
        another output schema that are not in the evidence already, by schema.

        ``inlined`` gives a definition with its prompts and schemas in place, or raises
        ``Invalid``; workflows other than the target's are left out then.

        Raises:
            KeyError: No such target
        """
        groups = self._groups()
        states = groups[target_id]
        since = self._reviewed_at(target_id)
        nodes = [s for s in states if self._worth_a_look((s["workflow_id"], s["node_id"]), since)]
        if target_id.startswith(f"{NODE}:") or not nodes:
            nodes = states
        everywhere = [s for group in groups.values() for s in group]
        own = {s["workflow_id"] for s in nodes}
        for workflow_id in {s["workflow_id"] for s in everywhere}:
            try:
                self.definitions[workflow_id] = inlined(self.definitions[workflow_id])
            except Invalid:
                if workflow_id in own:
                    raise
                everywhere = [s for s in everywhere if s["workflow_id"] != workflow_id]
        by_prompt: Dict[Any, List[Record]] = defaultdict(list)
        for state in everywhere:
            by_prompt[self._inline(state, "system_prompt")].append(state)

        asked = self._by_fingerprint(nodes)
        shown = set(asked)
        found = []
        for uses in asked.values():
            prompt = self._inline(uses[0], "system_prompt")
            same = by_prompt[prompt] if prompt else uses
            related = self._by_fingerprint([s for s in same if s["fingerprint"] not in shown])
            shown.update(related)
            found.append(
                {
                    "system_prompt": prompt,
                    "output_schema": self._inline(uses[0], "output_schema"),
                    "used_in": [
                        {
                            "workflow_id": s["workflow_id"],
                            "node_id": s["node_id"],
                            "prompt_file": self._prompt_file(s),
                        }
                        for s in same
                    ],
                    "uses": [self._use(s) for s in uses],
                    "related": [
                        {
                            "output_schema": self._inline(others[0], "output_schema"),
                            "uses": [self._use(s) for s in others],
                        }
                        for others in related.values()
                    ],
                }
            )
        return found

    def _by_fingerprint(self, states: List[Record]) -> Dict[str, List[Record]]:
        """The weakest :data:`MAX_NODES` of the nodes, by prompt and schema."""
        weakest = sorted(
            states, key=lambda s: self._first_pass_rate((s["workflow_id"], s["node_id"]))
        )
        found: Dict[str, List[Record]] = defaultdict(list)
        for state in weakest[:MAX_NODES]:
            found[state["fingerprint"]].append(state)
        return dict(found)

    def _inline(self, state: Record, key: str) -> Any:
        """The node's system prompt or output schema, once its definition is inlined."""
        component = self._component(state["workflow_id"], state["node_id"])
        return (component.get(key) or {}).get("inline")

    def _prompt_file(self, state: Record) -> Optional[str]:
        """The file the node's system prompt was inlined from, if any."""
        metadata = self.definitions[state["workflow_id"]].get("metadata") or {}
        where = f"{state['node_id']}.agent_component.system_prompt"
        for entry in (metadata.get("exported") or {}).get("inlined") or []:
            if entry["where"] == where:
                return str(entry["file"])
        return None

    def reviewed(self, target_id: str, summary: str) -> Record:
        """Record that a target was reviewed now: it is due again once there is something new.

        Raises:
            KeyError: No such target
        """
        if target_id not in self._groups():
            raise KeyError(target_id)
        review = {"target_id": target_id, "reviewed_at": _now(), "summary": summary}
        store = self.status.store
        with store.transaction():
            if not store.update(REVIEWS_COLLECTION, {"target_id": target_id}, review):
                store.insert(REVIEWS_COLLECTION, dict(review))
        return review

    def _reviewed_at(self, target_id: str) -> str:
        """When the target was last reviewed (empty: never)."""
        review = self.status.store.find_one(REVIEWS_COLLECTION, {"target_id": target_id})
        return str(review["reviewed_at"]) if review else ""

    def _groups(self) -> Dict[str, List[Record]]:
        """The state of the latest prompt and schema of each node, by target ID."""
        states = [s for s in self.memory.nodes() if self._component(s["workflow_id"], s["node_id"])]
        used_by: Dict[str, Set[str]] = defaultdict(set)
        for state in states:
            used_by[state["fingerprint"]].add(state["workflow_id"])
        groups: Dict[str, List[Record]] = defaultdict(list)
        for state in states:
            fingerprint, workflow_id = state["fingerprint"], state["workflow_id"]
            shared = len(used_by[fingerprint]) > 1
            groups[f"{NODE}:{fingerprint}" if shared else f"{WORKFLOW}:{workflow_id}"].append(state)
        return dict(groups)

    def _component(self, workflow_id: str, node_id: str) -> Record:
        """The task node's ``agent_component``; empty if it takes no part."""
        for node in (self.definitions.get(workflow_id) or {}).get("nodes") or []:
            if node.get("node_id") == node_id:
                component: Record = node.get("agent_component") or {}
                return component if component.get("memory", True) else {}
        return {}

    def _of(self, node: Node) -> List[Record]:
        """The node's executions with its latest system prompt in the workflow's last
        counted runs."""
        workflow_id, node_id = node
        if workflow_id not in self._executions:
            _, _, counted = _runs(self.status, workflow_id, EVIDENCE_RUNS)
            self._versions[workflow_id] = {r["run_id"]: str(r.get("version")) for r in counted}
            by_node = self._executions[workflow_id] = defaultdict(list)
            executions = _node_executions(self.status, counted)
            for execution in sorted(executions, key=lambda e: str(e.get("started_at"))):
                by_node[execution["node_id"]].append(execution)
            for name, found in by_node.items():
                prompt = found[-1].get("system_prompt_hash")
                by_node[name] = [e for e in found if e.get("system_prompt_hash") == prompt]
        return self._executions[workflow_id].get(node_id, [])

    def _lessons_of(self, node: Node) -> List[Record]:
        """The node's lessons, but those rejected or learned with another prompt."""
        if self._lessons is None:
            self._lessons = defaultdict(list)
            for m in self.memory.lessons():
                if m["status"] != REJECTED and (m["current"] or m["status"] == PROPOSED):
                    self._lessons[m["workflow_id"], m["node_id"]].append(m)
        return self._lessons.get(node, [])

    def _first_pass_rate(self, node: Node) -> float:
        rate = _node_kpis(self._of(node), [], 1)["first_pass_rate"]
        return 1.0 if rate is None else float(rate)

    def _worth_a_look(self, node: Node, since: str) -> bool:
        errors = [
            e
            for e in self._of(node)
            if (e.get("validation_errors") or e.get("correction_errors"))
            and str(e.get("started_at")) > since
        ]
        lessons = [m for m in self._lessons_of(node) if not _waits(m)]
        new = [m for m in lessons if m["first_seen"] > since]
        return (
            len(errors) >= MIN_ERRORS
            or any(m["status"] == PROPOSED for m in new)
            or bool(new and sum(m["status"] == ACTIVE for m in lessons) > 1)
        )

    def _use(self, state: Record) -> Record:
        """The evidence of one node."""
        workflow_id, node_id = node = (state["workflow_id"], state["node_id"])
        executions = self._of(node)
        analysis = _analyze_node(executions, self._versions[workflow_id], 1, MAX_ERRORS)
        groups = {
            group: [e for e in executions if _lessons_group(e) == group]
            for group in (LESSONS_GROUP, CONTROL_GROUP)
        }
        item = recommendation_item(self.status, workflow_id)
        decided = [d for d in decisions(self.status.store, workflow_id) if d.node_id == node_id]
        return {
            "workflow_id": workflow_id,
            "node_id": node_id,
            "run_id": state["last_run_id"],
            **_rates(executions),
            "errors": [
                {k: e[k] for k in ("source", "field", "rule", "executions", "with_lessons")}
                for e in analysis["errors"]
            ],
            "with_lessons": _rates(groups[LESSONS_GROUP]),
            "without_lessons": _rates(groups[CONTROL_GROUP]),
            "lessons": [_lesson(m) for m in self._lessons_of(node)[:MAX_LESSONS]],
            "recommendations": [
                {"kind": r.kind, "title": r.title, "waits": bool(r.source)}
                for r in (item.recommendations if item else [])
                if r.node_id == node_id
            ],
            "decisions": [
                {
                    "kind": d.kind,
                    "accepted": d.accepted,
                    "suggested": d.text or d.lesson,
                    "reason": d.reason,
                }
                for d in decided[:MAX_DECISIONS]
            ],
        }


def takes_part(definition: Record) -> bool:
    """Whether a workflow is reviewed: with agent memory, unless ``memory.improve`` is off."""
    memory = (definition.get("global_config") or {}).get("memory") or {}
    return bool(memory.get("enabled", True) and memory.get("improve", True))


def _waits(lesson: Record) -> bool:
    """Whether a suggestion for the lesson waits for a person: no other can be made."""
    return (lesson.get("suggestion") or {}).get("status") == OPEN


def _rates(executions: Sequence[Record]) -> Record:
    kpis = _node_kpis(list(executions), [], 1)
    return {key: kpis[key] for key in ("executions", "first_pass_rate", "failure_rate")}


def _lesson(lesson: Record) -> Record:
    proposed = lesson["status"] == PROPOSED
    return {
        "lesson_id": lesson["lesson_id"],
        "status": lesson["status"],
        "text": lesson_text(lesson),
        "pinned": lesson["pinned"],
        "suggestion_waits": _waits(lesson),
        **(
            {"proposed_by": source_of(lesson.get("proposed_by"))}
            if proposed
            else {
                "approved": bool(lesson.get("approved")),
                **{key: lesson[key] for key in ("count", "clean_runs", "injected", "recurred")},
            }
        ),
    }


__all__ = ["SCOPES", "Improvement", "takes_part"]
