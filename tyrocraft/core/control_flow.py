"""Control flow of a generated workflow: branches, people, loops and combined results.

The task decomposer plans control flow next to the subtasks
(``execution_plan.control_flow``) and the data contract designer gives each branch and
loop the expression it reads, and each form its fields (``control_flow``). :class:`ControlFlow` turns both into
``conditional``, ``switch``, ``human``, ``loop``, ``aggregator`` and ``group`` nodes around
the subtasks' nodes. Control flow that can't be built is left out with a warning: its
steps then run as if it weren't there, and what would read combined results reads each of
them. What a person does (``approval``, ``input``) is never left out.

:data:`CONTROL_FLOW_TYPES` says what can be built. The prompts of the task clarifier and the
task decomposer and the guide's table are generated from it (``scripts/generate_docs.py``).
"""

import copy
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from .mappings import copied_path, mapping_paths, redirect
from .rejection_reasons import DEFAULT_REASONS, reasons_schema


@dataclass(frozen=True)
class ControlFlowType:
    """A kind of control flow that the workflow builder can build."""

    #: The type of the node it becomes
    node_type: str
    #: How a task asks for it, as examples
    says: str
    #: What the task clarifier must find out about it ("": nothing)
    clarify: str
    #: How the task decomposer plans it
    plan: str
    #: What the guide says about its node
    notes: str


#: What can be built, by the ``type`` in the plan (``common/subtask.json``, which also has
#: ``unsupported``: control flow that is only reported)
CONTROL_FLOW_TYPES: Dict[str, ControlFlowType] = {
    "condition": ControlFlowType(
        node_type="conditional",
        says='"if the amount is over 1,000, ..."',
        clarify="the exact limit or criterion, and what happens otherwise",
        plan='`branches` with `when` `"true"` and, only if something happens otherwise, '
        '`"false"`. Describe the condition so that there is a `"true"` branch.',
        notes="one comparison, or a boolean field",
    ),
    "switch": ControlFlowType(
        node_type="switch",
        says='"depending on the category, ..."',
        clarify="all values, what happens for each, and for any other value",
        plan='one branch per value, and optionally `"default"` for all other values.',
        notes="one branch per value, optionally a default",
    ),
    "approval": ControlFlowType(
        node_type="human",
        says='"ask a manager", "after sign-off"',
        clarify="who decides, about what, and what happens after a rejection (else the workflow "
        "stops)",
        plan="a person approves or rejects. List in `dependencies` the steps whose output the "
        "person must see. Never make asking a person a subtask. A rejection stops the "
        "workflow, unless a condition or switch reads the decision. Always list in `reasons` "
        "the two to six most likely reasons for a rejection, a few words each and in the "
        'task\'s language, such as "Receipt is missing"; the person can type another one.',
        notes="*Approve* or *Reject* with a reason from a list; shows the outputs of the steps it depends on, else the "
        "workflow input. Running it needs an [escalation store](human-in-the-loop.md)",
    ),
    "input": ControlFlowType(
        node_type="human",
        says='"the clerk enters the address", "someone calls the customer"',
        clarify="who does it, and which information they enter",
        plan="a person fills in a form, or does something outside the workflow and confirms it. "
        "Name the information to enter in the description, and list in `dependencies` the steps "
        "whose output the person must see. Never make it a subtask: a model can't do it. For a "
        "yes/no decision use `approval`.",
        notes="a form with the fields that later steps need, else only *Done*; shows the same as "
        "an approval, and needs the same store",
    ),
    "for_each": ControlFlowType(
        node_type="loop",
        says='"for every invoice, ..."',
        clarify="which list, and what is done with each item and with all results",
        plan="`steps` run once per item of a list.",
        notes="`for_each`; at most 100 items, three at a time",
    ),
    "merge": ControlFlowType(
        node_type="aggregator",
        says='"put the results together"',
        clarify="",
        plan="one object with the fields of all steps in `dependencies` (two or more), lists of "
        "the same name joined. Only to put results side by side: summarizing, comparing or "
        "rewriting them is a subtask. A single step that needs several results reads them "
        "directly, without a `merge`.",
        notes="strategy `merge`; the steps' outputs must not share a field, except lists or in "
        "branches that exclude each other",
    ),
    "pick_best": ControlFlowType(
        node_type="aggregator",
        says='"take the best of the drafts"',
        clarify="what makes one better than the others",
        plan="the output with the highest score of the steps in `dependencies` (two or more). "
        "Each of them must output the same number as its score; if judging takes a comparison, "
        "make it a subtask.",
        notes="strategy `best_score`",
    ),
}

_BRANCHES = ("condition", "switch")
_COMBINERS = ("merge", "pick_best")
_PEOPLE = ("approval", "input")
_PATH = re.compile(r"[A-Za-z_]\w*(\.\w+)*")
# A JSONPath of names and positions only, which a dot path can say too
_KEY = r"""\[(?:\d+|'\w+'|"\w+")\]"""
_JSONPATH = re.compile(rf"(?:\$(?=[.\[])\.?)?(?:[A-Za-z_]\w*|{_KEY})(?:\.\w+|{_KEY})*")
_CONDITION = re.compile(r"(?P<path>\S+?)(?:\s*(?P<op>>=|<=|==|!=|>|<)\s*(?P<value>.+))?")
_LITERAL = re.compile(r"""(?i:-?\d+(\.\d+)?|true|false|null|none)|"[^"]*"|'[^']*'""")
_ITEM = "_current_item"
# The loop node's limits: max_iterations is the schema's maximum. Side by side, an
# iteration can't read what an earlier one left behind in a branch it doesn't take.
_MAX_ITERATIONS = 100
_PARALLEL_ITERATIONS = 3

APPROVAL_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["action", "responder"],
    "properties": {
        "action": {"type": "string", "enum": ["approve", "reject"]},
        "response": {},
        "responder": {"type": "string"},
    },
}


class _Unbuildable(Exception):
    """Why a control can't be built."""


class ControlFlow:
    """The planned controls that can be built around the given subtasks.

    Attributes:
        controls: The buildable controls by ID
        warnings: One message per control that was left out
        unguarded: The message and the steps, at any depth, of each condition and switch
            that was left out
    """

    def __init__(
        self,
        plan: List[Dict[str, Any]],
        expressions: Dict[str, str],
        subtasks: List[Dict[str, Any]],
        forms: Optional[Dict[str, Any]] = None,
    ):
        """Check the plan; ``subtasks`` (the enriched ones) are adapted in place:
        sources that a branch or loop makes unavailable are mapped to what there is.
        ``forms``: the schema of what the person enters, by the ID of the ``input``."""
        self.warnings: List[str] = []
        self.unguarded: List[Tuple[str, Set[str]]] = []
        self.controls: Dict[str, Dict[str, Any]] = {}
        self._subtasks = {subtask["subtask_id"]: subtask for subtask in subtasks}
        for item in plan:
            if item["type"] not in CONTROL_FLOW_TYPES:
                self._warn(item, "the workflow builder has no node for it")
                continue
            control = copy.deepcopy(item)
            control_id = item["control_id"]
            control["expression"] = _dotted(str(expressions.get(control_id) or "").strip())
            if item["type"] == "input":
                control["form"] = self._form(control_id, (forms or {}).get(control_id))
            self.controls[control_id] = control
        self._drop_unbuildable()
        for subtask in subtasks:
            self._adapt_sources(subtask)

    def _warn(self, control: Dict[str, Any], reason: str) -> None:
        self.warnings.append(
            f"Control flow '{control['control_id']}' ({control['type']}: "
            f"{control['description']}) was not built: {reason}"
        )

    def _form(self, control_id: str, declared: Any) -> Dict[str, Any]:
        """The form of an ``input``: the declared fields, and those that subtasks read
        from it anyway (the person is asked rather than the subtask failing)."""
        form = copy.deepcopy(declared) if isinstance(declared, dict) else {}
        form["type"] = "object"
        fields = form["properties"] = dict(form.get("properties") or {})
        required = form["required"] = [n for n in form.get("required") or [] if n in fields]
        for subtask in self._subtasks.values():
            for name, source, read in _reads(subtask):
                step, _, path = read.partition(".output.response.")
                field = path.split(".")[0]
                if step == control_id and field and field not in fields:
                    copied = field == path and read == copied_path(source)
                    schema = _input_properties(subtask).get(name) if copied else None
                    fields[field] = copy.deepcopy(schema) or {"type": "string"}
                    if not source.get("optional"):
                        required.append(field)
        return form

    # ------------------------------------------------------------ structure

    def steps(self, control_id: str) -> List[str]:
        """The steps a container runs, in the plan's order."""
        control = self.controls.get(control_id, {})
        if control.get("type") == "for_each":
            return list(control.get("steps") or [])
        if control.get("type") in _BRANCHES:
            return [s for branch in control.get("branches") or [] for s in branch["steps"]]
        return []

    def _within(self, step: str) -> Iterator[str]:
        """The step and all steps it runs, at any depth."""
        yield step
        for child in self.steps(step):
            yield from self._within(child)

    def _places(self, step: str) -> List[Tuple[str, Optional[str]]]:
        """The containers around a step, outermost first, each with the branch it is in."""
        for control_id, control in self.controls.items():
            if step in self.steps(control_id):
                branch = next(
                    (b["when"] for b in control.get("branches") or [] if step in b["steps"]), None
                )
                return [*self._places(control_id), (control_id, branch)]
        return []

    def containers(self, step: str) -> Set[str]:
        """The controls that run the step, directly or not."""
        return {place[0] for place in self._places(step)}

    def is_conditional(self, step: str, reader: Optional[str] = None) -> bool:
        """Whether the step may not have run when ``reader`` (default: a step outside all
        containers) runs."""
        shared = self._places(reader) if reader else []
        return any(
            self.controls[place[0]]["type"] in _BRANCHES and place not in shared
            for place in self._places(step)
        )

    def runs_if_approved(self, step: str, control_id: str) -> bool:
        """Whether an approval at ``control_id`` leads to the step: not in a branch that the
        decision ``approve`` doesn't take."""
        for container, branch in self._places(step):
            control = self.controls[container]
            match = _CONDITION.fullmatch(control["expression"])
            if not match or match["path"] != f"{control_id}.output.action":
                continue
            if control["type"] == "switch":
                cases = [b["when"] for b in control["branches"]]
                taken = "approve" if "approve" in cases else "default"
            elif control["type"] == "condition":
                same = (match["value"] or "").strip("\"'") == "approve"
                taken = "true" if same == (match["op"] == "==") else "false"
            else:
                continue
            if branch != taken:
                return False
        return True

    def outer_loop(self, step: str, reader: Optional[str] = None) -> Optional[str]:
        """The outermost loop around the step that doesn't contain ``reader`` too."""
        shared = self._places(reader) if reader else []
        return next(
            (
                place[0]
                for place in self._places(step)
                if self.controls[place[0]]["type"] == "for_each" and place not in shared
            ),
            None,
        )

    def combined(self, control_id: str) -> List[str]:
        """The steps whose outputs a merge or pick_best combines, in the plan's order."""
        reads = self._reads(control_id) - {control_id} - self.containers(control_id)
        dependencies = self.controls[control_id].get("dependencies") or []
        return [s for s in dict.fromkeys(dependencies) if s in reads]

    def _exclude_each_other(self, step: str, other: str) -> bool:
        """Whether the steps are in different branches of a condition or switch."""
        places = dict(self._places(other))
        return any(
            branch and places.get(control_id, branch) != branch
            for control_id, branch in self._places(step)
        )

    def _reads(self, step: str) -> Set[str]:
        """The steps that a step (without those it runs) waits for or reads from."""
        control = self.controls.get(step)
        if control is None:
            subtask = self._subtasks[step]
            reads = set(subtask.get("dependencies") or []) | {
                path.split(".", 1)[0] for _, _, path in _reads(subtask)
            }
        else:
            reads = set(control.get("dependencies") or [])
            if control["type"] not in _COMBINERS:  # whose expression is only a field name
                reads |= {path.split(".", 1)[0] for path in _paths(control["expression"])}
        return reads & (set(self._subtasks) | set(self.controls))

    def dependencies(self, step: str) -> List[str]:
        """What a step waits for: a container also for what its steps read from outside,
        a step never for the containers around it."""
        inside = set(self._within(step))
        reads = set().union(*(self._reads(member) for member in inside))
        return [
            s
            for s in [*self._subtasks, *self.controls]
            if s in reads - inside - self.containers(step)
        ]

    def _ordered(self, steps: List[str]) -> Tuple[List[str], List[str]]:
        """Steps that run side by side in the order of their dependencies, and those left
        because they wait for each other."""
        members = {step: set(self._within(step)) for step in steps}
        waits = {step: set(self.dependencies(step)) for step in steps}
        ordered: List[str] = []
        left = list(steps)
        while True:
            ready = next(
                (s for s in left if not any(waits[s] & members[o] for o in left if o != s)), None
            )
            if ready is None:
                return ordered, left
            left.remove(ready)
            ordered.append(ready)

    # ------------------------------------------------------------ checks

    def _drop_unbuildable(self) -> None:
        """Leave out controls until all others can be built: one can depend on another."""
        dropped = True
        while dropped:
            dropped = False
            for check in (self._check_structure, self._check_order, self._check_expression):
                for control in list(self.controls.values()):
                    if control["type"] in _PEOPLE:
                        continue
                    try:
                        check(control)
                    except _Unbuildable as e:
                        self._warn(control, str(e))
                        if control["type"] in _BRANCHES:
                            inside = self._inside(control["control_id"])
                            self.unguarded.append((self.warnings[-1], inside))
                        self._drop(control)
                        dropped = True
                        break
                if dropped:
                    break

    def _drop(self, control: Dict[str, Any]) -> None:
        """Remove a control: its steps take its place."""
        control_id = control["control_id"]
        known = set(self._subtasks) | set(self.controls)
        steps = [s for s in self.steps(control_id) if s in known and s != control_id]
        combiner = control["type"] in _COMBINERS
        if combiner:
            steps = self.combined(control_id)
        del self.controls[control_id]
        for other in self.controls.values():
            for owner in [other, *(other.get("branches") or [])]:
                if control_id in (owner.get("steps") or []):
                    inside = [] if combiner else steps
                    owner["steps"] = _replaced(owner["steps"], control_id, inside)
        for own_id, item in [*self.controls.items(), *self._subtasks.items()]:
            if control_id in (item.get("dependencies") or []):
                waits = [s for s in steps if not self._leads_to(s, own_id)]
                item["dependencies"] = _replaced(item["dependencies"], control_id, waits)
        # What was read from the control now comes whole from where it came from
        item_source = self._whole_source(control["expression"])
        for own_id, subtask in self._subtasks.items():
            replaced = {
                control_id: f"{steps[-1]}.output" if steps else "workflow_input",
                f"{control_id}{_ITEM}": item_source,
            }
            for field, source in list(_sources(subtask).items()):
                roots = {path.split(".", 1)[0] for path in mapping_paths(source)}
                if combiner and control_id in roots:
                    each = [s for s in steps if not self._leads_to(s, own_id)]
                    _read_each(subtask, field, control_id, each)
                    continue
                if not roots & replaced.keys():
                    continue
                new_paths = {}
                for path in mapping_paths(source):
                    new = replaced.get(path.split(".", 1)[0], path)
                    if new != path and self._leads_to(new.split(".", 1)[0], own_id):
                        new = "workflow_input"
                    new_paths[path] = new
                redirect(source, new_paths)
                source.pop("transform", None)
                _set_field_schema(subtask, field, {})

    def _leads_to(self, step: str, target: str) -> bool:
        """Whether ``step`` is ``target`` or reads or waits for it, directly or not."""
        pending, seen = [step], {step}
        while pending:
            current = pending.pop()
            if current == target:
                return True
            if current in self._subtasks or current in self.controls:
                new = self._reads(current) - seen
                seen |= new
                pending.extend(new)
        return False

    def _whole_source(self, expression: str) -> str:
        root = expression.split(".", 1)[0]
        if root == "workflow_input" and _PATH.fullmatch(expression):
            return expression
        known = root in self._subtasks or root in self.controls or root.endswith(_ITEM)
        return f"{root}.output" if known else "workflow_input"

    def _check_structure(self, control: Dict[str, Any]) -> None:
        if control["type"] in _COMBINERS:  # it runs no steps
            return
        control_id = control["control_id"]
        steps = self.steps(control_id)
        if not steps:
            raise _Unbuildable("it has no steps")
        unknown = [s for s in steps if s not in self._subtasks and s not in self.controls]
        if unknown:
            raise _Unbuildable(f"unknown steps {unknown}")
        if len(set(steps)) != len(steps):
            raise _Unbuildable("a step is in more than one of its branches")
        if control_id in self._inside(control_id):
            raise _Unbuildable("it contains itself")
        for other in self.controls:
            shared = set(steps) & set(self.steps(other))
            if other != control_id and shared:
                raise _Unbuildable(f"steps {sorted(shared)} also belong to '{other}'")
        if control["type"] in _BRANCHES:
            cases = [branch["when"] for branch in control["branches"]]
            if len(set(cases)) != len(cases) or not all(b["steps"] for b in control["branches"]):
                raise _Unbuildable("its branches need different values and at least one step")
            if control["type"] == "condition" and not {"true"} <= set(cases) <= {"true", "false"}:
                raise _Unbuildable("a condition needs a 'true' and at most a 'false' branch")
            if cases == ["default"]:
                raise _Unbuildable("it has only a default branch")

    def _combines_itself(self, control_id: str) -> bool:
        """Whether a merge or pick_best gets its own output, through others or a loop."""
        pending: List[str] = [control_id]
        seen: Set[str] = set()
        while pending:
            step = pending.pop()
            control = self.controls.get(step, {})
            combines = control.get("type") in _COMBINERS
            parts = (control.get("dependencies") or []) if combines else self.steps(step)
            if control_id in parts and step != control_id:
                return True
            pending.extend(part for part in parts if part not in seen)
            seen.update(parts)
        return False

    def _inside(self, control_id: str) -> Set[str]:
        """All steps a container runs, at any depth; itself too if it contains itself."""
        pending, seen = self.steps(control_id), set()
        while pending:
            step = pending.pop()
            if step not in seen:
                seen.add(step)
                pending.extend(self.steps(step))
        return seen

    def _check_order(self, control: Dict[str, Any]) -> None:
        """A container runs as one step, so nothing outside may both wait for one of its
        steps and be waited for by another."""
        if control["type"] in _COMBINERS and self._combines_itself(control["control_id"]):
            raise _Unbuildable("it combines its own result")
        places = self._places(control["control_id"])
        siblings = [
            step for step in [*self._subtasks, *self.controls] if self._places(step) == places
        ]
        waiting = self._ordered(siblings)[1]
        # Only if this container is what makes the cycle: it waits for a step waiting for it
        members = set(self._within(control["control_id"]))
        for other in waiting:
            if other == control["control_id"]:
                continue
            if self._waits_for(other, members, waiting) and self._waits_for(
                control["control_id"], set(self._within(other)), waiting
            ):
                raise _Unbuildable(f"'{other}' would have to run between its steps")

    def _waits_for(self, step: str, targets: Set[str], among: List[str]) -> bool:
        """Whether a step waits for one of ``targets``, directly or through ``among``."""
        pending, seen = [step], {step}
        while pending:
            waits = set(self.dependencies(pending.pop()))
            if waits & targets:
                return True
            for other in among:
                if other not in seen and waits & set(self._within(other)):
                    seen.add(other)
                    pending.append(other)
        return False

    def _check_combined(self, control: Dict[str, Any]) -> None:
        control_id = control["control_id"]
        steps = self.combined(control_id)
        if len(steps) < 2:
            raise _Unbuildable("it needs at least two steps to combine")
        for step in steps:
            if self.controls.get(step, {}).get("type") in _BRANCHES:
                raise _Unbuildable(f"'{step}' has no output of its own, only its branches' steps")
            if self.outer_loop(step, control_id):
                raise _Unbuildable(f"'{step}' runs in a loop")
        if control["type"] == "pick_best":
            score = control["expression"]
            if not _PATH.fullmatch(score):
                raise _Unbuildable("the data contracts name no field with the score")
            for step in steps:
                schema = self._field_schema(control, f"{step}.output.{score}")
                if not (_may_be(schema, "number") or _may_be(schema, "integer")):
                    raise _Unbuildable(f"'{step}.output.{score}' is not a number")
            return
        fields = {step: self.output_schema(step).get("properties") or {} for step in steps}
        for number, step in enumerate(steps):
            if not fields[step]:
                raise _Unbuildable(f"the fields of '{step}' are not known")
            for other in steps[:number]:
                for name in fields[step].keys() & fields[other].keys():
                    lists = all(
                        _may_be(fields[s][name], "array", known=True) for s in (step, other)
                    )
                    if not lists and not self._exclude_each_other(step, other):
                        raise _Unbuildable(
                            f"'{other}' and '{step}' both have the field '{name}', and only one "
                            "would be kept"
                        )

    def _check_expression(self, control: Dict[str, Any]) -> None:
        if control["type"] in _COMBINERS:
            return self._check_combined(control)
        expression, kind = control["expression"], control["type"]
        if not expression:
            raise _Unbuildable("the data contracts name nothing for it to read")
        match = _CONDITION.fullmatch(expression)
        operator, value = (match["op"], match["value"]) if match else (None, None)
        if not match or not _PATH.fullmatch(match["path"]) or (operator and kind != "condition"):
            raise _Unbuildable(f"'{expression}' is not an expression it can evaluate")
        schema = self._field_schema(control, match["path"])
        if kind == "for_each":
            if not _may_be(schema, "array"):
                raise _Unbuildable(f"'{expression}' is not a list")
        elif kind == "switch":
            for branch in control["branches"]:
                if branch["when"] != "default":
                    _check_value(schema, expression, branch["when"])
        elif value is not None:
            if not _LITERAL.fullmatch(value):
                if not _PATH.fullmatch(value) or "." not in value:
                    raise _Unbuildable(f"'{value}' in '{expression}' is not a value")
                self._field_schema(control, value)
            elif value[0] in "\"'":
                _check_value(schema, match["path"], value[1:-1])
            if operator not in ("==", "!=") and not (
                _may_be(schema, "number") or _may_be(schema, "integer")
            ):
                raise _Unbuildable(f"'{match['path']}' is not a number")

    def _field_schema(self, control: Dict[str, Any], path: str) -> Dict[str, Any]:
        """The schema of what a control's expression reads, which must be there."""
        reader = control["control_id"]
        root, *fields = path.split(".")
        if root == "workflow_input":
            if not fields:
                raise _Unbuildable("it must read a field of 'workflow_input'")
            schema = self._input_field_schema(fields[0])
            return _walk(schema, fields[1:], path)
        if fields[:1] != ["output"]:
            raise _Unbuildable(f"'{path}' is neither a workflow input nor a step's output")
        if root.endswith(_ITEM):
            loop = root[: -len(_ITEM)]
            if loop not in self.containers(reader):
                raise _Unbuildable(f"'{path}' is only there in the steps of its loop")
            items = self._field_schema(self.controls[loop], self.controls[loop]["expression"])
            return _walk(items.get("items") or {}, fields[1:], path)
        if root not in self._subtasks and root not in self.controls:
            raise _Unbuildable(f"'{path}' reads an unknown step")
        if root in self._within(reader) or root in self.containers(reader):
            raise _Unbuildable(f"'{path}' is only there after it ran")
        if self.is_conditional(root, reader) or self.outer_loop(root, reader):
            raise _Unbuildable(f"'{root}' runs in a branch or loop, so '{path}' may not be there")
        combiner = self.controls.get(root, {}).get("type")
        if combiner in _COMBINERS and fields[1:]:
            # The combined steps' outputs must have the field
            for step in self.combined(root):
                known = self.output_schema(step).get("properties") or {}
                if combiner == "pick_best" or fields[1] in known:
                    self._field_schema(self.controls[root], ".".join([step, *fields]))
        return _walk(self.output_schema(root), fields[1:], path, require=True)

    def _input_field_schema(self, name: str) -> Dict[str, Any]:
        """The schema a subtask gives the workflow input field it reads ({}: unknown)."""
        for subtask in self._subtasks.values():
            properties = _input_properties(subtask)
            for field, source in _sources(subtask).items():
                path = copied_path(source)
                if path == f"workflow_input.{name}":
                    return properties.get(field) or {}
                if path == "workflow_input":
                    declared = (properties.get(field) or {}).get("properties") or {}
                    if name in declared:
                        return declared[name] or {}
        return {}

    # ------------------------------------------------------------ data

    def output_schema(self, step: str) -> Dict[str, Any]:
        """The schema of a step's output."""
        control = self.controls.get(step)
        if control is None:
            contract = self._subtasks[step].get("output_contract") or {}
            schema = contract.get("schema")
            return schema if isinstance(schema, dict) and schema else {"type": "object"}
        if control["type"] == "approval":
            return copy.deepcopy(APPROVAL_SCHEMA)
        if control["type"] == "input":
            # Not a copy of the form: what a condition reads becomes required in it
            form = control["form"]
            return {
                "type": "object",
                "required": ["action", "responder"] + (["response"] if form["properties"] else []),
                "properties": {
                    "action": {"type": "string"},
                    "response": form if form["properties"] else {},
                    "responder": {"type": "string"},
                },
            }
        if control["type"] in _COMBINERS:
            return self._combined_schema(control)
        if control["type"] != "for_each":
            return {"type": "object"}
        return {
            "type": "object",
            "required": ["iterations", "results"],
            "properties": {
                "iterations": {"type": "integer"},
                "results": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {s: self.output_schema(s) for s in self.steps(step)},
                    },
                },
            },
        }

    def _combined_schema(self, control: Dict[str, Any]) -> Dict[str, Any]:
        """All fields of the combined steps; required are those that are there in any case."""
        properties: Dict[str, Any] = {}
        required: List[Set[str]] = []
        for step in self.combined(control["control_id"]):
            schema = self.output_schema(step)
            for name, field in (schema.get("properties") or {}).items():
                if properties.setdefault(name, field) != field:
                    lists = field.get("type") == properties[name].get("type") == "array"
                    properties[name] = {"type": "array"} if lists else {}
            conditional = self.is_conditional(step, control["control_id"])
            required.append(set() if conditional else set(schema.get("required") or []))
        combine = set.union if control["type"] == "merge" else set.intersection
        always = combine(*required) if required else set()
        return {
            "type": "object",
            "required": [name for name in properties if name in always],
            "properties": copy.deepcopy(properties),
        }

    def _adapt_sources(self, subtask: Dict[str, Any]) -> None:
        """Map a subtask's sources in loops to all their results, and make those in
        branches optional: the field is missing if the branch didn't run."""
        reader = subtask["subtask_id"]
        for field, source, path in list(_reads(subtask)):
            root = path.split(".", 1)[0]
            if root not in self._subtasks and root not in self.controls:
                continue
            loop = self.outer_loop(root, reader)
            if loop:
                results = f"{loop}.output.results"
                redirect(source, {path: results})
                source.pop("transform", None)
                if copied_path(source):
                    schema = self.output_schema(loop)["properties"]["results"]
                    _set_field_schema(subtask, field, schema)
                path, root = results, loop
            kind = self.controls.get(root, {}).get("type")
            missing = kind in _BRANCHES or self.is_conditional(root, reader)
            if kind in _COMBINERS:  # a combined step in a branch may not have run
                names, output = path.split(".")[2:3], self.output_schema(root)
                missing |= any(
                    n in output["properties"] and n not in output["required"] for n in names
                )
            if missing:
                source["optional"] = True
                schema = (subtask.get("input_contract") or {}).get("schema") or {}
                if field in (schema.get("required") or []):
                    schema["required"] = [name for name in schema["required"] if name != field]

    def input_fields(self) -> Dict[str, Dict[str, Any]]:
        """The workflow input fields the controls read, with their schemas."""
        paths = [path for c in self.controls.values() for path in _paths(c["expression"])]
        names = [p.split(".")[1] for p in paths if p.startswith("workflow_input.")]
        fields = {name: self._input_field_schema(name) for name in names}
        for control in self.controls.values():
            name = control["expression"].removeprefix("workflow_input.")
            if control["type"] == "for_each" and name in fields and not fields[name]:
                fields[name] = {"type": "array"}
        return fields

    # ------------------------------------------------------------ nodes

    def nodes(self) -> List[Dict[str, Any]]:
        """The nodes of all controls (and the groups their branches need)."""
        taken = set(self._subtasks) | set(self.controls)
        nodes: List[Dict[str, Any]] = []
        for control_id, control in self.controls.items():
            node: Dict[str, Any] = {
                "node_id": control_id,
                "node_type": CONTROL_FLOW_TYPES[control["type"]].node_type,
                "name": control_id.replace("_", " ").title()[:100],
                "description": control["description"],
                "dependencies": self.dependencies(control_id),
                "output_mapping": {"consumed_by": [], "is_workflow_output": False},
            }
            nodes.append(node)
            if control["type"] in _PEOPLE:
                node["input_mapping"] = self._person_input(control_id, node["dependencies"])
                shown = [s for s in node["input_mapping"] if s in taken]
                node["dependencies"] = list(dict.fromkeys(node["dependencies"] + shown))
                node["human_config"] = self._human_config(control_id)
            elif control["type"] in _COMBINERS:
                node["aggregation_config"] = {
                    "strategy": "merge",
                    "source_nodes": self.combined(control_id),
                }
                if control["type"] == "pick_best":
                    node["aggregation_config"]["strategy"] = "best_score"
                    node["aggregation_config"]["score_field"] = control["expression"]
            elif control["type"] == "for_each":
                node["loop_config"] = {
                    "condition_type": "for_each",
                    "iterate_over": control["expression"],
                    "loop_body": sum(self._ordered(self.steps(control_id)), []),
                    "max_iterations": _MAX_ITERATIONS,
                    "max_parallel_iterations": _PARALLEL_ITERATIONS,
                }
            else:
                targets = {}
                for branch in control["branches"]:
                    steps = sum(self._ordered(branch["steps"]), [])
                    targets[branch["when"]] = steps[0]
                    if len(steps) > 1:
                        group = _group_node(control_id, branch["when"], steps, taken)
                        targets[branch["when"]] = group["node_id"]
                        nodes.append(group)
                node.update(self._branch_config(control, targets))
        return nodes

    def _branch_config(self, control: Dict[str, Any], targets: Dict[str, str]) -> Dict[str, Any]:
        if control["type"] == "condition":
            config = {"condition": control["expression"], "if_true": targets["true"]}
            if "false" in targets:
                config["if_false"] = targets["false"]
            return {"conditional_config": config}
        default = targets.pop("default", None)
        if _may_be(self._field_schema(control, control["expression"]), "boolean", known=True):
            # The engine compares str(value): "True", not JSON's "true"
            targets = {when.capitalize(): target for when, target in targets.items()}
        switch: Dict[str, Any] = {"switch_field": control["expression"], "cases": targets}
        if default:
            switch["default"] = default
        return {"switch_config": switch}

    def _person_input(self, control_id: str, dependencies: List[str]) -> Dict[str, Any]:
        """What the person sees: the item of the loop around the step and the outputs
        it depends on, else the workflow input."""
        mapping: Dict[str, Any] = {}
        for container, _ in self._places(control_id):
            if self.controls[container]["type"] == "for_each":
                mapping["item"] = {"from": f"{container}{_ITEM}.output"}
        for dependency in dependencies:
            step = self.outer_loop(dependency, control_id) or dependency
            mapping[step] = {"from": f"{step}.output"}
            if self.is_conditional(step, control_id):
                mapping[step]["optional"] = True
        return mapping or {"request": {"from": "workflow_input"}}

    def _human_config(self, control_id: str) -> Dict[str, Any]:
        """Approve or reject for a reason from a list, or a form. A rejection fails the run
        unless something reads the decision."""
        description = self.controls[control_id]["description"]
        title = description if len(description) <= 200 else description[:199].rstrip() + "…"
        config: Dict[str, Any] = {"title": title, "message": description}
        if self.controls[control_id]["type"] == "input":
            form = self.controls[control_id]["form"]
            action: Dict[str, Any] = {"id": "done", "label": "Done", "outcome": "continue"}
            if form["properties"]:
                action = {
                    "id": "send",
                    "label": "Send",
                    "outcome": "continue",
                    "response_schema": {"source_type": "inline", "inline": form},
                }
            return {**config, "actions": [action]}
        read = [path for s in self._subtasks.values() for _, _, path in _reads(s)]
        read += [path for c in self.controls.values() for path in _paths(c["expression"])]
        handled = any(re.match(rf"{control_id}\.output(\.action)?$", path) for path in read)
        return {
            **config,
            "actions": [
                {"id": "approve", "label": "Approve", "outcome": "continue"},
                {
                    "id": "reject",
                    "label": "Reject",
                    "outcome": "continue" if handled else "fail",
                    "response_schema": {
                        "source_type": "inline",
                        "inline": reasons_schema(
                            self.controls[control_id].get("reasons") or DEFAULT_REASONS
                        ),
                    },
                },
            ],
        }


def _group_node(control_id: str, when: str, steps: List[str], taken: Set[str]) -> Dict[str, Any]:
    """The group that runs a branch of several steps."""
    slug = re.sub(r"[^a-z0-9]+", "_", when.lower()).strip("_") or "branch"
    base = node_id = f"{control_id[:60]}_{slug[:30]}"
    number = 2
    while node_id in taken:
        node_id = f"{base}_{number}"
        number += 1
    taken.add(node_id)
    return {
        "node_id": node_id,
        "node_type": "group",
        "name": node_id.replace("_", " ").title()[:100],
        "description": f"The steps of '{control_id}' for '{when}'",
        "dependencies": [],
        "group_nodes": steps,
        "group_execution": "sequential",
        "output_mapping": {"consumed_by": [], "is_workflow_output": False},
    }


def _sources(subtask: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return (subtask.get("input_contract") or {}).get("sources") or {}


def _reads(subtask: Dict[str, Any]) -> Iterator[Tuple[str, Dict[str, Any], str]]:
    """Each path a subtask's sources read, with the field and its source."""
    for field, source in _sources(subtask).items():
        for path in mapping_paths(source):
            yield field, source, path


def _input_properties(subtask: Dict[str, Any]) -> Dict[str, Any]:
    schema = (subtask.get("input_contract") or {}).get("schema") or {}
    return schema.get("properties") or {}


def _set_field_schema(subtask: Dict[str, Any], field: str, schema: Dict[str, Any]) -> None:
    properties = _input_properties(subtask)
    if field in properties:
        properties[field] = schema


def _read_each(subtask: Dict[str, Any], field: str, control_id: str, steps: List[str]) -> None:
    """Replace a field that reads a control with the whole output of several steps, one field
    each, and one for anything else it reads."""
    sources, properties = _sources(subtask), _input_properties(subtask)
    source = sources[field]
    others = [p for p in mapping_paths(source) if p.split(".", 1)[0] != control_id]
    paths = [f"{step}.output" for step in steps] + others
    source = {k: v for k, v in source.items() if k not in ("value", "transform")}
    if not paths:
        sources[field] = {**source, "from": "workflow_input"}
        return _set_field_schema(subtask, field, {})
    del sources[field]
    properties.pop(field, None)
    names = []
    for path in paths:
        name = path.removesuffix(".output").replace(".", "_")
        while name in sources and sources[name].get("from") != path:
            name += "_output"
        sources[name] = {**source, "from": path}
        properties[name] = {}
        names.append(name)
    schema = (subtask.get("input_contract") or {}).get("schema") or {}
    if "required" in schema:
        schema["required"] = _replaced(schema["required"], field, names)


def _replaced(steps: List[str], old: str, new: List[str]) -> List[str]:
    replaced = [s for step in steps for s in (new if step == old else [step])]
    return list(dict.fromkeys(replaced))


def _dotted(expression: str) -> str:
    """The expression with each simple JSONPath as a dot path (``$.a.output.b[0]``:
    ``a.output.b.0``); anything else, e.g. a wildcard or a text, stays as it is."""
    match = _CONDITION.fullmatch(expression)
    if not match:
        return expression
    path, value = (
        ".".join(re.findall(r"\w+", part)) if part and _JSONPATH.fullmatch(part) else part
        for part in match.group("path", "value")
    )
    return f"{path} {match['op']} {value}" if value else str(path)


def _paths(expression: str) -> List[str]:
    """The paths an expression reads."""
    match = _CONDITION.fullmatch(expression)
    if not match:
        return []
    value = match["value"]
    return [p for p in (match["path"], value) if p and "." in p and _PATH.fullmatch(p)]


def _walk(
    schema: Dict[str, Any], fields: List[str], path: str, require: bool = False
) -> Dict[str, Any]:
    """The schema at a path; ``{}`` declares nothing, so it allows any field. With
    ``require``, the fields on the path become required, and lists long enough for the
    positions on it."""
    for name in fields:
        if not schema:
            return {}
        properties = schema.get("properties") or {}
        if name not in properties and name.isdecimal() and _may_be(schema, "array", known=True):
            length = int(name) + 1
            if length > schema.get("maxItems", length):
                raise _Unbuildable(f"the list in '{path}' never has {length} items")
            if require:
                schema["minItems"] = max(length, schema.get("minItems", 0))
            items = schema.get("items")
            schema = items if isinstance(items, dict) else {}
            continue
        if name not in properties:
            raise _Unbuildable(f"no data contract has the field '{path}'")
        if require and name not in (schema.get("required") or []):
            schema["required"] = [*(schema.get("required") or []), name]
        schema = properties[name] or {}
    return schema


def _may_be(schema: Dict[str, Any], json_type: str, known: bool = False) -> bool:
    """Whether a schema allows a type; without a declared type: ``not known``."""
    types = schema.get("type")
    if types is None:
        return not known
    return json_type in (types if isinstance(types, list) else [types])


def _check_value(schema: Dict[str, Any], path: str, value: str) -> None:
    """Refuse a value the field can't have."""
    enum = schema.get("enum")
    if enum and value not in [str(option) for option in enum]:
        raise _Unbuildable(f"'{path}' is never '{value}' (one of {enum})")
