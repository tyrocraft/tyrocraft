"""Data contracts of large plans, designed in batches (#504).

One answer of the data contract designer is limited in length, so the workflow builder has
it answer for at most :data:`MAX_BATCH` steps at a time. Every call gets the whole plan and
what the earlier ones decided; the answers are joined in code, which also fills in each
subtask's place in the workflow (``position_in_workflow`` and ``data_flow``).
"""

import copy
from typing import Any, Dict, List, Optional, Set

from .mappings import copied_path, mapping_paths

#: Steps with a contract or a form (subtasks and ``input`` steps) per call. An answer has
#: 16,000 tokens and a step needs about 600 to 1,000
MAX_BATCH = 10

Record = Dict[str, Any]


def plan_batches(plan: Record) -> List[Record]:
    """The plan's steps in batches, ``{"steps": [IDs]}``, in an order in which each step comes
    after those it depends on. A plan that fits into one call is one batch without ``steps``.
    """
    subtasks = [s["subtask_id"] for s in plan["subtasks"]]
    controls = _controls(plan)
    answered = set(subtasks) | {c["control_id"] for c in controls if c["type"] == "input"}
    if len(answered) <= MAX_BATCH:
        return [{}]
    count = -(-len(answered) // MAX_BATCH)
    size = -(-len(answered) // count)
    batches: List[List[str]] = [[]]
    filled = 0
    for step in _ordered(plan["subtasks"], controls):
        # Steps that only read stay with the step before them, whose field they read
        if step in answered:
            if filled == size:
                batches.append([])
                filled = 0
            filled += 1
        batches[-1].append(step)
    return [{"steps": steps} for steps in batches]


def _controls(plan: Record) -> List[Record]:
    return [c for c in plan.get("control_flow") or [] if c["type"] != "unsupported"]


def _ordered(subtasks: List[Record], controls: List[Record]) -> List[str]:
    """All steps, each after what it waits for, following one way as far as possible."""
    members = {
        c["control_id"]: [
            *(c.get("steps") or []),
            *(step for branch in c.get("branches") or [] for step in branch["steps"]),
        ]
        for c in controls
    }

    def inside(step: str, found: Set[str]) -> Set[str]:
        for member in members.get(step, []):
            if member not in found:
                found.add(member)
                inside(member, found)
        return found

    waits: Dict[str, Set[str]] = {}
    for entry in [*subtasks, *controls]:
        step_id = entry.get("subtask_id") or entry["control_id"]
        needed = set(entry.get("dependencies") or [])
        for dependency in list(needed):
            within = inside(dependency, set())
            if step_id not in within:  # it reads what the branches or the loop did
                needed |= within
        waits[step_id] = needed
    for control_id, steps in members.items():
        for step_id in steps:
            waits.get(step_id, set()).add(control_id)
    number = {step: i for i, step in enumerate(waits)}
    # Controls first: they belong to the step just placed
    first = {c["control_id"] for c in controls if c["type"] != "input"}
    ordered: List[str] = []
    done: Set[str] = set()
    while len(ordered) < len(waits):
        left = [step for step in waits if step not in done]
        ready = [step for step in left if not (waits[step] & waits.keys()) - done]
        last = ordered[-1] if ordered else None
        step = min(  # a plan with a cycle, which the assembler reports, has none ready
            ready or left,
            key=lambda s: (s not in first, last not in waits[s], number[s]),
        )
        ordered.append(step)
        done.add(step)
    return ordered


def join_contracts(
    so_far: Optional[Record], latest: Record, batch: Optional[List[str]], plan: Record
) -> Record:
    """The designer's answers so far with its answer for ``batch`` (None: the whole plan),
    each subtask with its ``position_in_workflow`` and ``data_flow``.

    ``known`` has what the next batch must keep to: each step's output, the forms and the
    fields of the workflow input. A field that the batch reads from an earlier step which
    doesn't declare it is added to that step's output (or form): its prompt isn't written yet.

    Raises:
        ValueError: The answer lacks a subtask of the batch, or all of the whole plan's
    """
    if batch is None:
        if not plan["subtasks"]:  # people and control flow only
            return {**latest, "enriched_subtasks": []}
        if not latest["enriched_subtasks"]:
            raise ValueError("No data contracts were designed")
        return {**latest, "enriched_subtasks": _placed(latest["enriched_subtasks"], plan)}
    subtasks = [s for s in latest["enriched_subtasks"] if s["subtask_id"] in batch]
    controls = [c for c in latest.get("control_flow") or [] if c["control_id"] in batch]
    expected = {s["subtask_id"] for s in plan["subtasks"]} & set(batch)
    missing = sorted(expected - {s["subtask_id"] for s in subtasks})
    if missing:
        raise ValueError(f"No data contracts were designed for {', '.join(missing)}")
    joined = dict(latest)
    joined["enriched_subtasks"] = subtasks
    joined["control_flow"] = controls
    if so_far:
        so_far = copy.deepcopy(so_far)
        _add_missing_fields(so_far, subtasks)
        joined["workflow_id"] = so_far["workflow_id"]
        joined["enriched_subtasks"] = so_far["enriched_subtasks"] + subtasks
        joined["control_flow"] = so_far["control_flow"] + controls
        joined["validation_report"] = _joined_report(
            so_far["validation_report"], latest["validation_report"]
        )
    steps = joined["enriched_subtasks"] = _placed(joined["enriched_subtasks"], plan)
    joined["known"] = {
        "outputs": {s["subtask_id"]: s["output_contract"]["schema"] for s in steps},
        "forms": {c["control_id"]: c["form"] for c in joined["control_flow"] if c.get("form")},
        "workflow_input": _input_fields(steps),
    }
    return joined


def _placed(subtasks: List[Record], plan: Record) -> List[Record]:
    """The subtasks with their place in the workflow, as the plan and their contracts have it."""
    planned = {s["subtask_id"]: s for s in plan["subtasks"]}
    order = [step for step in _ordered(plan["subtasks"], _controls(plan)) if step in planned]
    order += [s["subtask_id"] for s in subtasks if s["subtask_id"] not in planned]
    placed = []
    for subtask in subtasks:
        step = planned.get(subtask["subtask_id"], subtask)
        reads, writes = subtask["input_contract"], subtask["output_contract"]
        paths = [p for s in (reads.get("sources") or {}).values() for p in mapping_paths(s)]
        roots = [path.partition(".")[0] for path in paths]
        sources = ["user" if root == "workflow_input" else root for root in roots]
        consumers = [*writes["consumed_by"], *(["final"] if writes["is_final_output"] else [])]
        position = {
            "step_number": order.index(subtask["subtask_id"]) + 1,
            "total_steps": len(order),
            "is_final_step": writes["is_final_output"],
        }
        data_flow = {
            "input_from": _listed(sources),
            "expected_input_format": step.get("inputs_description") or _format(reads),
            "output_to": _listed(consumers),
            "required_output_format": step.get("outputs_description") or _format(writes),
        }
        placed.append({**subtask, "position_in_workflow": position, "data_flow": data_flow})
    return placed


def _listed(steps: List[str]) -> str:
    return ", ".join(dict.fromkeys(steps)) or "none"


def _format(contract: Record) -> str:
    """The fields of a contract's schema in words: ``JSON object with score (number)``."""
    fields = []
    for name, schema in ((contract.get("schema") or {}).get("properties") or {}).items():
        kind = schema.get("type") if isinstance(schema, dict) else None
        kinds = " or ".join(kind) if isinstance(kind, list) else kind
        fields.append(f"{name} ({kinds})" if kinds else name)
    return f"JSON object with {', '.join(fields)}" if fields else "JSON object"


def _add_missing_fields(so_far: Record, subtasks: List[Record]) -> None:
    """Declare the fields that ``subtasks`` read from the steps designed so far."""
    outputs = {
        # The output of a tool or a workflow is as it is
        s["subtask_id"]: s["output_contract"]["schema"]
        for s in so_far["enriched_subtasks"]
        if not (s.get("tool") or s.get("workflow"))
    }
    forms = {c["control_id"]: c["form"] for c in so_far["control_flow"] if c.get("form")}
    for subtask in subtasks:
        contract = subtask["input_contract"]
        properties = (contract.get("schema") or {}).get("properties") or {}
        read = [
            (name, source, path)
            for name, source in (contract.get("sources") or {}).items()
            for path in mapping_paths(source)
        ]
        for name, source, source_path in read:
            step, *path = source_path.split(".")
            if path[:2] == ["output", "response"] and step in forms:
                schema, path = forms[step], path[2:]
            else:
                schema, path = outputs.get(step, {}), path[1:]
            declared = schema.get("properties")
            if len(path) != 1 or not declared or path[0] in declared:
                continue
            copied = source_path == copied_path(source)
            declared[path[0]] = copy.deepcopy(properties.get(name) or {}) if copied else {}
            if not source.get("optional"):
                schema["required"] = [*(schema.get("required") or []), path[0]]


def _joined_report(first: Record, second: Record) -> Record:
    joined = {**first, **second}
    for key in first.keys() & second.keys():
        if isinstance(first[key], bool):
            joined[key] = first[key] and second[key]
        elif isinstance(first[key], list):
            joined[key] = first[key] + second[key]
    return joined


def _input_fields(subtasks: List[Record]) -> Record:
    """The workflow input's fields that the subtasks read, with their schemas."""
    fields: Record = {}
    for subtask in subtasks:
        contract = subtask["input_contract"]
        properties = (contract.get("schema") or {}).get("properties") or {}
        for name, source in (contract.get("sources") or {}).items():
            for source_path in mapping_paths(source):
                root, _, path = source_path.partition(".")
                if root == "workflow_input" and path:
                    field = path.partition(".")[0]
                    copied = field == path and source_path == copied_path(source)
                    fields[field] = fields.get(field) or (
                        properties.get(name, {}) if copied else {}
                    )
    return fields
