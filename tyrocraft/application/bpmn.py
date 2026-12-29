"""BPMN files: read one, and build a workflow from it with the workflow builder."""

from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from ..bpmn_export import ChangedDiagram, from_bpmn
from ..core import bpmn
from . import runs
from .errors import Invalid
from .models import BpmnCall, BpmnContent, BpmnWorkflow

if TYPE_CHECKING:
    from .context import AppContext

_CLARIFY_AND_BUILD = "prebuilt:clarify_and_build.json"
_MAX_NAME = 100
_MAX_DESCRIPTION = 5000
#: Questions of the conversation's first message
_FIRST_QUESTIONS = 2

#: The workflow file that a call activity runs, by the element's ID (None: leave it out)
Calls = Mapping[str, Optional[str]]


def _read(
    ctx: "AppContext", xml: str, chosen: Optional[Calls]
) -> Tuple[bpmn.BpmnProcess, List[BpmnCall], List[BpmnWorkflow]]:
    """The process, its calls with the workflows found or chosen for them, and the workflows
    to choose from (none without calls)."""
    chosen = chosen or {}
    try:
        process = bpmn.read_bpmn(xml)
        if unknown := sorted(set(chosen) - {call.id for call in process.calls}):
            raise Invalid(f"The file has no call activity with the ID {', '.join(unknown)}")
        if not process.calls:
            return process, [], []
        listed = {
            file: entry["definition"]
            for file, entry in ctx.workflow_files().items()
            if entry["definition"]
        }
        offered = [file for file in ctx.settings.builder_workflows if file in listed]
        calls = [_resolved(call, chosen, listed, offered) for call in process.calls]
        process = bpmn.read_bpmn(xml, {call.id: call.workflow for call in calls if call.workflow})
    except bpmn.BpmnError as e:
        raise Invalid(str(e)) from e
    names = [
        BpmnWorkflow(file=file, workflow_name=str(listed[file].get("workflow_name") or file))
        for file in offered
    ]
    return process, calls, names


def _resolved(
    call: bpmn.BpmnCall, chosen: Calls, listed: Dict[str, Dict[str, Any]], offered: List[str]
) -> BpmnCall:
    """A call with the workflow chosen for it, else the only offered one with the called ID.

    Raises:
        Invalid: The chosen workflow isn't offered
    """
    found = BpmnCall(id=call.id, name=call.name, called=call.called, workflow=None, problem=None)
    if call.id in chosen:
        found.workflow = chosen[call.id] or None
        if found.workflow and found.workflow not in offered:
            raise Invalid(
                f"The call '{call.name or call.id}' can't run '{found.workflow}': it is not one of "
                "the workflows offered as steps (Settings → Workflow builder, builder_workflows)"
            )
        return found
    same = [f for f, d in listed.items() if call.called and d.get("workflow_id") == call.called]
    matches = [file for file in same if file in offered]
    if len(matches) == 1:
        found.workflow = matches[0]
    elif matches:
        found.problem = f"Several workflows have the ID '{call.called}': {', '.join(matches)}"
    elif same:
        found.problem = (
            f"The workflow '{same[0]}' has this ID, but it is not offered as a step: switch it on "
            "under Settings → Workflow builder (builder_workflows)"
        )
    elif call.called:
        found.problem = f"No workflow has the ID '{call.called}'"
    else:
        found.problem = "The file doesn't say which process it calls"
    return found


def read_bpmn(ctx: "AppContext", xml: str, calls: Optional[Calls] = None) -> BpmnContent:
    """What a workflow built from a BPMN file will have and what it will lack.

    A file exported from a workflow (``export_workflow``, mode ``bpmn``) has its definition
    as ``workflow``, unless the diagram was changed since: then it can only be built anew.
    ``calls``: the workflows of call activities, where not the one with the called ID.

    Raises:
        Invalid: The file can't be read as one process, or ``calls`` names an unknown call or
            a workflow that isn't offered
    """
    try:
        workflow = from_bpmn(xml)
    except ChangedDiagram:
        content = _content(*_read(ctx, xml, calls))
        content.warnings.insert(
            0,
            "The diagram was changed since it was exported, so its prompts, schemas and models "
            "can't be used: the workflow is built anew.",
        )
        return content
    except bpmn.BpmnError as e:
        raise Invalid(str(e)) from e
    if workflow is None:
        return _content(*_read(ctx, xml, calls))
    return BpmnContent.model_validate(
        {
            "name": workflow.get("workflow_name") or workflow.get("workflow_id") or "",
            "steps": [
                {
                    "id": node["node_id"],
                    "type": node.get("node_type") or "task",
                    "description": node.get("description") or node.get("name") or "",
                }
                for node in workflow["nodes"]
            ],
            "execution_plan": {},
            "workflow": workflow,
            "unsupported": [],
            "warnings": [],
            "questions": [],
        }
    )


def _content(
    process: bpmn.BpmnProcess, calls: List[BpmnCall], workflows: List[BpmnWorkflow]
) -> BpmnContent:
    plan = process.execution_plan
    steps = [
        (s["subtask_id"], "workflow" if s.get("workflow") else "task", s["description"])
        for s in plan["subtasks"]
    ]
    steps += [
        (c["control_id"], c["type"], c["description"])
        for c in plan.get("control_flow", [])
        if c["type"] != "unsupported"
    ]
    return BpmnContent.model_validate(
        {
            "name": process.name,
            "steps": [{"id": i, "type": t, "description": d} for i, t, d in steps],
            "execution_plan": plan,
            "unsupported": process.unsupported,
            "warnings": process.warnings,
            "questions": [gap["question"] for gap in process.gaps],
            "calls": calls,
            "workflows": workflows,
        }
    )


def build_bpmn(
    ctx: "AppContext",
    xml: str,
    leave_out: bool = False,
    clarify: bool = False,
    dry_run: bool = False,
    without_model: bool = False,
    calls: Optional[Calls] = None,
) -> str:
    """Queue a build of a workflow with the steps, order and branches of a BPMN file; its
    run ID (see :func:`~tyrocraft.application.runs.start_build`).

    With ``clarify``, a conversation asks for what the file leaves open first (the prebuilt
    Clarify and build a workflow). Questions left open are warnings of the build.
    ``without_model``: the workflow must run without a model, else the build fails.
    ``calls``: as for :func:`read_bpmn`.

    Raises:
        Invalid: As for :func:`read_bpmn`, or the file has elements that can't be converted
            (``errors``) and ``leave_out`` isn't set
        Unavailable: No model, or no models to build with
    """
    process, found, workflows = _read(ctx, xml, calls)
    if process.unsupported and not leave_out:
        raise Invalid(
            "The process has elements that a workflow can't have: change it, or build without them",
            process.unsupported
            + [f"The call '{c.name or c.id}' ({c.id}): {c.problem}" for c in found if c.problem],
        )
    content = _content(process, found, workflows)
    if not any(step.type in ("task", "workflow", "input") for step in content.steps):
        raise Invalid("The process has no task that can be converted")
    name = process.name if len(process.name) >= 3 else "Imported process"
    plan = process.execution_plan
    steps = [f"{s['subtask_id']}: {s['description']}" for s in plan["subtasks"]]
    if not steps:  # people do them all
        steps = [f"{s.id}: {s.description}" for s in content.steps]
    description = " ".join([f"The process '{name}'.", process.description, "Its steps:", *steps])
    task = runs.given_task(name[:_MAX_NAME], description[:_MAX_DESCRIPTION], [])
    given = {"execution_plan": plan, "gaps": process.gaps}
    if not clarify:
        with runs.claiming(ctx, None):
            return runs.start_build(ctx, task, dry_run, given, without_model)
    if process.gaps:
        task["readiness_assessment"].update(
            is_complete=False, completeness_score=50, confidence="medium"
        )
    opening = f"I read '{name}': {len(content.steps)} steps, which I'll build as they are. "
    questions = " ".join(gap["question"] for gap in process.gaps[:_FIRST_QUESTIONS])
    opening += questions or "Nothing is missing. Shall I build it?"
    task["task_specification"]["clarification_history"] = [{"question": opening, "answer": ""}]
    outline = _outline(name, process, content)
    workflow_input: Dict[str, Any] = {"process": {"task": task, "outline": outline, **given}}
    if without_model:
        workflow_input["without_model"] = True
    with runs.claiming(ctx, None):
        return runs.start_run(ctx, _CLARIFY_AND_BUILD, workflow_input, dry_run)


def _outline(name: str, process: bpmn.BpmnProcess, content: BpmnContent) -> str:
    """The process for the task clarifier: its steps by ID, and what is open."""
    parts = [
        ("Steps:", [f"{s.id} ({s.type}): {s.description}" for s in content.steps]),
        ("Left out, as the user agreed:", process.unsupported),
        ("Open questions:", [f"{g['step_id']}: {g['question']}" for g in process.gaps]),
    ]
    lines = [f"{name}. {process.description}".strip()]
    for title, items in parts:
        if items:
            lines += [title, *(f"- {item}" for item in items)]
    return "\n".join(lines)
