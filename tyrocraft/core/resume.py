"""What a run that resumes another one reuses, also with a changed workflow (#355).

:class:`Resumption` compares what the original run ran with the definition to go
on with, and decides per checkpoint (see :mod:`~tyrocraft.core.checkpoints`)
whether the new run restores it:

- A finished node is reused unless it, a node it runs or anything upstream of it
  changed. Only changes that affect results count: the prompt, schemas (also the
  schema and prompt files a node uses, by the content hashes recorded with the
  run), model, tools, input mapping, conditions, ... Not names, descriptions,
  timeouts, retries, token limits or orchestration hints.
- A loop that hadn't finished keeps its finished iterations, whatever changed in its
  body, and goes on with the others (iterations that ran side by side may leave gaps);
  a different body or list of items starts it over. An ``until_success`` loop that used
  up its iterations has none left to keep.
- A workflow node that hadn't finished resumes its child run by the same rules. A
  finished one runs again if its child workflow changed.
- A node chosen to resume from (#358) runs again as if it had changed. In a loop
  that is one iteration's: those before it are kept, those after it run again.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .assets import AssetCatalog, used_assets
from .checkpoints import CheckpointStore, belongs_to, is_restorable
from .dependency_graph import DependencyGraph, collect_child_node_ids, get_child_node_ids
from .status_logger import WorkflowStatusLogger
from .subworkflows import child_run_id
from .workflow_exceptions import WorkflowError

__all__ = ["REUSE", "CONTINUE", "RUN", "Plan", "Resumption"]

#: What happens to a node: restored, a container or child run that goes on, or run (again)
REUSE, CONTINUE, RUN = "reuse", "continue", "run"

Definition = Dict[str, Any]
Doc = Dict[str, Any]

# Node fields that don't affect its result (dotted: inside another field)
_IGNORED = (
    "name",
    "description",
    "subtask",
    "orchestration_hints",
    "output_mapping",
    "error_handling",
    "timeout",
    "agent_component.max_retries",
    "agent_component.max_tool_calls",
    "agent_component.memory",
    "agent_component.execution_config.max_tokens",
    "human_config.severity",
    "human_config.presentation",
    "human_config.timeout_seconds",
    "human_config.on_timeout",
    "human_config.suggest_changes",
    "human_config.auto_reject",
    "conditional_config.control",
    "switch_config.control",
    "loop_config.max_parallel_iterations",
)
# When a loop ends and its output: worked out again after its finished iterations
_LOOP_END = tuple(
    f"loop_config.{name}"
    for name in ("max_iterations", "count", "success_condition", "accumulate_results")
)
_CHILD_WORKFLOW = tuple(
    f"workflow_config.{name}"
    for name in ("workflow", "version", "input_schema_hash", "output_schema_hash")
)
# Text that may mention a node's ID without reading its output
_TEXT = (
    "agent_component.system_prompt",
    "agent_component.correction_prompt",
    "agent_component.input_schema",
    "agent_component.output_schema",
)


@dataclass
class Plan:
    """What a new run reuses of the run it resumes."""

    #: Per node, in run order: ``node_id``, ``action``, ``reason``, ``parent`` (the
    #: container it is in), ``iterations`` (those a loop keeps), ``nodes`` (a child run's)
    nodes: List[Dict[str, Any]] = field(default_factory=list)
    docs: List[Doc] = field(default_factory=list)  # the checkpoints to copy
    fresh: List[str] = field(default_factory=list)  # paths whose child runs start over
    #: Nodes that run again although they or their child run may have finished, by run
    #: ID (the run's and its resumed child runs')
    repeated: Dict[str, Set[str]] = field(default_factory=dict)
    #: The paths of the nodes the run can be resumed from, in run order
    from_nodes: List[str] = field(default_factory=list)


@dataclass
class _Change:
    reason: str
    #: Only matters once the node finished: when a loop ends, a child workflow
    finished_only: bool = False


class Resumption:
    """Plans what runs reuse of runs in ``checkpoints``.

    Args:
        checkpoints: The checkpoints of the runs to resume
        status: The runs' records (their asset hashes and child runs), if kept
        load_workflow: Loads the workflow of a ``workflow_config``
        schemas: The schemas the new run uses
        prompts: The prompts the new run uses
    """

    def __init__(
        self,
        checkpoints: CheckpointStore,
        status: Optional[WorkflowStatusLogger],
        load_workflow: Callable[[Doc], Definition],
        schemas: AssetCatalog,
        prompts: AssetCatalog,
    ):
        self.checkpoints, self.status = checkpoints, status
        self.load_workflow = load_workflow
        self.schemas, self.prompts = schemas, prompts

    def plan(self, run_id: str, definition: Definition, from_node: Optional[str] = None) -> Plan:
        """What a run of ``definition`` that resumes ``run_id`` reuses; ``from_node``: the
        path of an earlier node that runs again, with everything after it.

        Raises:
            WorkflowError: The run can't be resumed from that node (see ``Plan.from_nodes``)
        """
        start = self.checkpoints.start(run_id) or {}
        changes = self._changes(run_id, start.get("definition") or {}, definition)
        walk = _Walk(self, run_id, definition, changes)
        children = collect_child_node_ids(definition)
        order = DependencyGraph(definition).get_execution_order()
        top_level = [node_id for node_id in order if node_id not in children]
        for node_id in top_level:
            walk.result.from_nodes += walk.started(node_id, node_id)
        if from_node is not None:
            if from_node not in walk.result.from_nodes:
                raise WorkflowError(
                    f"Run '{run_id}' can't be resumed from '{from_node}': choose one of "
                    f"{', '.join(walk.result.from_nodes) or '(no node had finished)'}"
                )
            walk.start_from(from_node)
        for node_id in top_level:
            walk.visit(node_id, node_id, None)
        return walk.finish()

    def child_to_resume(
        self, run_id: str, path: str, definition: Definition, workflow_input: Any = None
    ) -> Optional[str]:
        """The child run that the workflow node at ``path`` of a run that resumes another
        one goes on from: the one that got furthest there, of the same workflow (and with
        the same input, if given). ``run_id``: the run that resumes."""
        resumes = self.checkpoints.resumes(run_id)
        while resumes is not None:
            if any(path == p or path.startswith(f"{p}/") for p in resumes.get("fresh") or []):
                return None
            found = self._furthest_child(resumes["resumed_from"], path, definition, workflow_input)
            if found is not None:
                return found
            resumes = self.checkpoints.resumes(resumes["resumed_from"])
        return None

    def ran_same(self, run_id: str, definition: Definition, workflow_input: Any = None) -> bool:
        """Whether an ended run's checkpoints are of the same workflow, and with the same
        input, if given."""
        start = self.checkpoints.start(run_id) or {}
        return (start.get("definition") or {}).get("workflow_id") == definition.get(
            "workflow_id"
        ) and (workflow_input is None or _same(start.get("workflow_input"), workflow_input))

    def _furthest_child(
        self, run_id: str, path: str, definition: Definition, workflow_input: Any = None
    ) -> Optional[str]:
        children, attempt = [], 1
        recorded = self.checkpoints.children(run_id).get(path, [])
        while True:
            child = child_run_id(run_id, path, attempt)
            if self.ran_same(child, definition, workflow_input):
                children.append(child)
            if not (child in recorded or self.checkpoints.started(child)) and (
                self.status is None or self.status.get_run(child, include_nodes=False) is None
            ):
                break
            attempt += 1
        return max(children, key=self.checkpoints.restorable) if children else None

    def planned_child(self, run_id: str, path: str, definition: Definition) -> Optional[str]:
        """As :meth:`child_to_resume` for a run that will resume ``run_id``."""
        return self._furthest_child(run_id, path, definition) or self.child_to_resume(
            run_id, path, definition
        )

    # ------------------------------------------------------------------ changes

    def _changes(self, run_id: str, old: Definition, new: Definition) -> Dict[str, _Change]:
        """The nodes of ``new`` that changed since ``run_id`` ran ``old``, and why."""
        before = {n.get("node_id"): n for n in old.get("nodes") or []}
        settings_changed = not _same(_shared_settings(old), _shared_settings(new))
        files = self._recorded_files(run_id)
        changes: Dict[str, _Change] = {}
        for node in new["nodes"]:
            node_id = node["node_id"]
            change = self._change(run_id, before.get(node_id), node, files)
            if change is None and settings_changed and node.get("node_type") == "task":
                change = _Change("workflow settings changed")
            if change is not None:
                changes[node_id] = change
        return changes

    def _change(
        self,
        run_id: str,
        old: Optional[Doc],
        new: Doc,
        files: Dict[Tuple[str, str], str],
    ) -> Optional[_Change]:
        if old is None:
            return _Change("new")
        soft = (*_IGNORED, *_LOOP_END, *_CHILD_WORKFLOW)
        if not _same(_without(old, soft), _without(new, soft)):
            return _Change("changed")
        for asset in used_assets({"nodes": [new]}, self.schemas, self.prompts)[1:]:
            if files and files.get((asset.kind, asset.path)) != asset.hash:
                return _Change(f"{asset.kind} {asset.path} changed")
        if new.get("node_type") == "workflow":
            return self._child_change(run_id, old, new)
        if not _same(_without(old, _IGNORED), _without(new, _IGNORED)):
            return _Change("changed", finished_only=True)
        return None

    def _child_change(self, run_id: str, old: Doc, new: Doc) -> Optional[_Change]:
        """Whether a workflow node's child workflow gives another result than its last
        child run's did."""
        config = new.get("workflow_config") or {}
        changed = _Change("its workflow changed", finished_only=True)
        try:
            definition = self.load_workflow(config)
        except WorkflowError:
            return changed
        child = self._last_child(run_id, new["node_id"])
        if child is None:
            return None if _same(old.get("workflow_config"), config) else changed
        child_id, ran = child
        if ran.get("workflow_id") != definition.get("workflow_id"):
            return _Change("runs another workflow")
        same = _same(_outputs(ran), _outputs(definition)) and not self._changes(
            child_id, ran, definition
        )
        return None if same else changed

    def _last_child(self, run_id: Optional[str], node_id: str) -> Optional[Tuple[str, Definition]]:
        """The last child run of a workflow node and what it ran, also of the runs that
        ``run_id`` resumes."""
        while self.status is not None and run_id is not None:
            runs = [r for r in self.status.child_runs(run_id) if r.parent_node_id == node_id]
            for run in reversed(runs):
                for asset in run.assets or []:
                    content = (
                        self.status.snapshot(asset.hash or "") if asset.kind == "workflow" else None
                    )
                    if content is not None:
                        return run.run_id, json.loads(content)
            run_id = (self.checkpoints.resumes(run_id) or {}).get("resumed_from")
        return None

    def _recorded_files(self, run_id: str) -> Dict[Tuple[str, str], str]:
        """The hashes of the schemas and prompts the run used (empty if not recorded)."""
        record = self.status.get_run(run_id, include_nodes=False) if self.status else None
        return {
            (str(a.kind), str(a.path)): str(a.hash)
            for a in (record.assets if record else None) or []
            if a.kind != "workflow"
        }


class _Walk:
    """Visits the nodes of the new definition in run order and keeps the checkpoints
    each may reuse. A changed node taints those that read from it and run after it."""

    def __init__(
        self,
        resumption: Resumption,
        run_id: str,
        definition: Definition,
        changes: Dict[str, _Change],
    ):
        self.resumption, self.run_id, self.changes = resumption, run_id, changes
        self.edits = changes  # without the node chosen to run again
        self.nodes = {n["node_id"]: n for n in definition["nodes"]}
        settings = definition.get("global_config") or {}
        self.default_handling = settings.get("default_error_handling") or {}
        docs = resumption.checkpoints.documents(run_id)
        self.docs = [
            d
            for d in docs
            if "choice_path" in d
            or "available" in d
            or (is_restorable(d) and d["node_id"] in self.nodes)
        ]
        self.finished = {d["path"]: d for d in self.docs if "node_id" in d}
        self.choices = {d["choice_path"]: d["choice"] for d in self.docs if "choice_path" in d}
        self.dropped: Set[int] = set()  # id() of the documents not reused
        self.tainted: Dict[str, str] = {}  # node -> the changed node it depends on
        self.from_node: Optional[str] = None  # the path chosen to resume from
        self.result = Plan(repeated={run_id: set()})

    def finish(self) -> Plan:
        self.result.docs = [d for d in self.docs if id(d) not in self.dropped]
        return self.result

    def started(self, node_id: str, path: str) -> List[str]:
        """The paths of the node and those in it that finished, or have something to go on from."""
        node = self.nodes[node_id]
        below = [d for d in self.docs if belongs_to(d, path)]
        if path not in self.finished and not below:
            return [path] if self._has_child_run(node, path) else []
        prefixes = [path]
        if node.get("node_type") == "loop":
            prefixes = [f"{path}/{i}" for i in range(self._last_iteration(path) + 1)]
        members = self._members(node) if below else []
        return [path] + [
            found
            for prefix in prefixes
            for member in members
            for found in self.started(member, f"{prefix}/{member}")
        ]

    def start_from(self, path: str) -> None:
        """Let the node at ``path`` run again: the containers around it go on there."""
        self.from_node = path
        parts, repeated = path.split("/"), self.result.repeated[self.run_id]
        at, dropped = 0, []
        while at < len(parts) - 1:
            container = "/".join(parts[: at + 1])
            repeated.add(parts[at])
            dropped += [d for d in self.docs if d.get("path") == container]
            if self.nodes[parts[at]].get("node_type") == "loop":
                config = self.nodes[parts[at]].get("loop_config") or {}
                at += 1
                # Also those without a checkpoint: their child runs may have started
                end = max(self._last_iteration(container) + 1, config.get("max_iterations", 10))
                for later in range(int(parts[at]) + 1, end):
                    self.result.fresh.append(f"{container}/{later}")
                    dropped += [d for d in self.docs if belongs_to(d, f"{container}/{later}")]
            at += 1
        for doc in dropped:
            if "node_id" in doc and not path.startswith(f"{doc['path']}/"):
                repeated.update(self._inside(doc["node_id"]) + self._fallbacks(doc["path"]))
        gone = {id(d) for d in dropped}
        self.docs = [d for d in self.docs if id(d) not in gone]
        self.finished = {p: d for p, d in self.finished.items() if id(d) not in gone}
        self.changes = {**self.edits, parts[-1]: _Change("chosen to run again")}

    def visit(self, node_id: str, path: str, parent: Optional[str]) -> None:
        inside = self._inside(node_id)
        inside += [n for n in self._fallbacks(path) if n not in inside]
        changed = next((n for n in inside if n in self.changes), None)
        source = next((n for n in self._reads(inside) if n in self.tainted), None)
        change = self.changes.get(node_id)
        entry: Dict[str, Any] = {"node_id": node_id, "parent": parent}
        self.result.nodes.append(entry)
        rerun: Optional[str] = None
        if source is not None:
            origin = self.tainted[source]
            chosen = self.from_node is not None and origin == self.from_node.split("/")[-1]
            rerun = f"after {origin}, which {'runs again' if chosen else 'changed'}"
        elif path in self.finished and changed is not None:
            rerun = self.changes[changed].reason
            if changed != node_id:
                rerun = f"{changed} in it: {rerun}"
        elif change is not None and not change.finished_only:
            rerun = change.reason
        if rerun is not None:
            entry.update(action=RUN, reason=rerun)
            self._drop(path)
            # Also what finished in the fallback of a node that hadn't
            finished = [d["node_id"] for p, d in self.finished.items() if p.startswith(f"{path}/")]
            self.result.repeated[self.run_id].update(inside, finished)
        elif path in self.finished:
            entry.update(action=REUSE, reason="finished")
        else:
            self._go_on(node_id, path, entry)
            fallback = self._fallback(node_id)
            if fallback and self.started(fallback, f"{path}/{fallback}"):
                self.visit(fallback, f"{path}/{fallback}", node_id)
        if rerun is not None or changed is not None:
            origin = self.tainted[source] if source is not None else changed or node_id
            for n in inside:
                self.tainted.setdefault(n, origin)

    def _go_on(self, node_id: str, path: str, entry: Dict[str, Any]) -> None:
        """A node that hadn't finished: a container keeps what had finished in it."""
        node = self.nodes[node_id]
        if node.get("node_type") == "workflow":
            self._child_run(node, path, entry)
            return
        if not any(belongs_to(d, path) for d in self.docs):
            entry.update(action=RUN, reason="not finished")
            return
        entry.update(action=CONTINUE, reason="not finished")
        if self._chosen_in(path):
            entry["reason"] = f"{str(self.from_node).split('/')[-1]} in it runs again"
        if node.get("node_type") == "loop":
            self._loop(node, path, entry)
        elif path in self.choices:
            branch = self.choices[path].get("branch")
            if branch in self.nodes:
                self.visit(branch, f"{path}/{branch}", node_id)
        else:
            for member in self._members(node):
                self.visit(member, f"{path}/{member}", node_id)

    def _loop(self, node: Doc, path: str, entry: Dict[str, Any]) -> None:
        """Keep the finished iterations; the nodes of those that hadn't finished are
        reused as elsewhere (in body order: a node reads later ones from before)."""
        members, changes = self._members(node), self.changes
        last, chosen = self._last_iteration(path), None
        if self._chosen_in(path):
            last = chosen = int(str(self.from_node)[len(path) + 1 :].split("/", 1)[0])
        unfinished = [
            i for i in range(last + 1) if i == chosen or not self._finished_iteration(path, i, node)
        ]
        entry["iterations"] = last + 1 - len(unfinished)
        for iteration in unfinished or [last + 1]:
            # The chosen node runs again in its iteration, not in earlier ones
            self.changes = self.edits if chosen not in (None, iteration) else changes
            before = len(self.result.nodes)
            for member in members:
                self.visit(member, f"{path}/{iteration}/{member}", node["node_id"])
            if len(unfinished) > 1:
                for added in self.result.nodes[before:]:
                    added["reason"] += f" (iteration {iteration})"
        self.changes = changes

    def _finished_iteration(self, path: str, iteration: int, node: Doc) -> bool:
        """Whether all nodes of the loop's iteration finished."""
        return all(
            f"{path}/{iteration}/{member}" in self.finished for member in self._members(node)
        )

    def _last_iteration(self, path: str) -> int:
        """The last iteration of the loop at ``path`` that a checkpoint is from, -1 without."""
        keys = [d.get("path") or d.get("choice_path") or "" for d in self.docs]
        below = [k[len(path) + 1 :].split("/", 1)[0] for k in keys if k.startswith(f"{path}/")]
        return max((int(at) for at in below if at.isdigit()), default=-1)  # else its fallback

    def _chosen_in(self, path: str) -> bool:
        """Whether the run resumes from a node in the container at ``path``."""
        return self.from_node is not None and self.from_node.startswith(f"{path}/")

    def _planned_child(self, node: Doc, path: str) -> Optional[Tuple[str, Definition]]:
        """The child run a workflow node that hadn't finished goes on from, and what it
        runs; raises :class:`WorkflowError` if that can't be loaded."""
        config = node.get("workflow_config") or {}
        definition = self.resumption.load_workflow(config)
        child = self.resumption.planned_child(self.run_id, path, definition)
        return None if child is None else (child, definition)

    def _has_child_run(self, node: Doc, path: str) -> bool:
        try:
            return node.get("node_type") == "workflow" and bool(self._planned_child(node, path))
        except WorkflowError:
            return False

    def _child_run(self, node: Doc, path: str, entry: Dict[str, Any]) -> None:
        entry.update(action=RUN, reason="not finished")
        try:
            planned = self._planned_child(node, path)
        except WorkflowError:
            return
        if planned is None:
            self.result.repeated[self.run_id].add(node["node_id"])
            return
        plan = self.resumption.plan(*planned)
        self.result.repeated.update(plan.repeated)
        entry["nodes"] = plan.nodes
        if any(n["action"] != RUN for n in plan.nodes):
            entry["action"] = CONTINUE

    def _drop(self, path: str) -> None:
        self.result.fresh.append(path)
        self.dropped.update(
            id(d) for d in self.docs if belongs_to(d, path) or d.get("path") == path
        )

    def _inside(self, node_id: str) -> List[str]:
        """The node and every node it runs (not its fallback, see :meth:`_fallbacks`)."""
        found, pending = [], [node_id]
        while pending:
            current = pending.pop(0)
            if current in self.nodes and current not in found:
                found.append(current)
                pending += self._children(self.nodes[current])
        return found

    def _fallback(self, node_id: str) -> Optional[str]:
        """The node that runs in place of this one if it fails."""
        handling = {**self.default_handling, **(self.nodes[node_id].get("error_handling") or {})}
        fallback = handling.get("fallback_node") if handling.get("strategy") == "fallback" else None
        return fallback if fallback in self.nodes else None

    def _fallbacks(self, path: str) -> List[str]:
        """The fallback node whose output the finished node at ``path`` has, if any."""
        doc = self.finished.get(path) or {"result": {}}
        metadata = doc["result"].get("metadata") or {}
        return self._inside(metadata["fallback_node"]) if metadata.get("fallback_used") else []

    @staticmethod
    def _children(node: Doc) -> List[str]:
        return get_child_node_ids({**node, "error_handling": {}})

    def _members(self, node: Doc) -> List[str]:
        """The children a group or loop runs itself (not those another one of them runs)."""
        children = [c for c in self._children(node) if c in self.nodes]
        nested = {n for child in children for n in self._inside(child)[1:]}
        return [child for child in children if child not in nested]

    def _reads(self, inside: List[str]) -> List[str]:
        """The nodes outside ``inside`` that its nodes depend on or read from."""
        found: List[str] = []
        for node_id in inside:
            text = json.dumps(_without(self.nodes[node_id], (*_IGNORED, *_TEXT)), default=str)
            words = set(re.findall(r"[\w-]+", text))
            found += [n for n in self.nodes if n in words and n not in inside]
        return found


def _same(one: Any, other: Any) -> bool:
    return _canonical(one) == _canonical(other)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _without(node: Any, names: Tuple[str, ...]) -> Any:
    """A copy of the node without the fields ``names``."""
    if not isinstance(node, dict):
        return node
    copy = {k: v for k, v in node.items() if k not in names}
    for key, value in copy.items():
        inner = tuple(n[len(key) + 1 :] for n in names if n.startswith(f"{key}."))
        if inner:
            copy[key] = _without(value, inner)
    return copy


def _shared_settings(definition: Definition) -> Any:
    """The workflow's settings that every task node's result depends on."""
    config = definition.get("global_config") or {}
    constraints = definition.get("inherited_constraints") or {}
    return [
        config.get("default_model_requirements") or None,
        _without(config.get("default_execution_config"), ("max_tokens",)) or None,
        config.get("default_inject_recommendation", True),
        [constraints.get(name) or None for name in ("domain", "tone", "audience")],
    ]


def _outputs(definition: Definition) -> Any:
    """What a workflow's output is built from, besides its nodes' results."""
    nodes = sorted(
        (str(n.get("node_id")), _canonical(n.get("output_mapping")))
        for n in definition.get("nodes") or []
    )
    return [definition.get("workflow_output"), nodes]
