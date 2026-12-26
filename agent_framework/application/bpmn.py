"""BPMN files: read one, and build a workflow from it with the workflow builder."""

from typing import TYPE_CHECKING, Any, Dict

from ..bpmn_export import ChangedDiagram, from_bpmn
from ..core import bpmn
from . import runs
from .errors import Invalid
from .models import BpmnContent

if TYPE_CHECKING:
    from .context import AppContext

_CLARIFY_AND_BUILD = "prebuilt:clarify_and_build.json"
_MAX_NAME = 100
_MAX_DESCRIPTION = 5000
#: Questions of the conversation's first message
_FIRST_QUESTIONS = 2


def _read(xml: str) -> bpmn.BpmnProcess:
    try:
        return bpmn.read_bpmn(xml)
    except bpmn.BpmnError as e:
        raise Invalid(str(e)) from e


def read_bpmn(xml: str) -> BpmnContent:
    """What a workflow built from a BPMN file will have and what it will lack.

    A file exported from a workflow (``export_workflow``, mode ``bpmn``) has its definition
    as ``workflow``, unless the diagram was changed since: then it can only be built anew.

    Raises:
        Invalid: The file can't be read as one process
    """
    try:
        workflow = from_bpmn(xml)
    except ChangedDiagram:
        content = _content(_read(xml))
        content.warnings.insert(
            0,
            "The diagram was changed since it was exported, so its prompts, schemas and models "
            "can't be used: the workflow is built anew.",
        )
        return content
    except bpmn.BpmnError as e:
        raise Invalid(str(e)) from e
    if workflow is None:
        return _content(_read(xml))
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


def _content(process: bpmn.BpmnProcess) -> BpmnContent:
    plan = process.execution_plan
    steps = [(s["subtask_id"], "task", s["description"]) for s in plan["subtasks"]]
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
        }
    )


def build_bpmn(
    ctx: "AppContext",
    xml: str,
    leave_out: bool = False,
    clarify: bool = False,
    dry_run: bool = False,
    without_model: bool = False,
) -> str:
    """Queue a build of a workflow with the steps, order and branches of a BPMN file; its
    run ID (see :func:`~agent_framework.application.runs.start_build`).

    With ``clarify``, a conversation asks for what the file leaves open first (the prebuilt
    Clarify and build a workflow). Questions left open are warnings of the build.
    ``without_model``: the workflow must run without a model, else the build fails.

    Raises:
        Invalid: The file can't be read, or has elements that can't be converted
            (``errors``) and ``leave_out`` isn't set
        Unavailable: No model, or no models to build with
    """
    process = _read(xml)
    if process.unsupported and not leave_out:
        raise Invalid(
            "The process has elements that a workflow can't have: change it, or build without them",
            process.unsupported,
        )
    content = _content(process)
    name = process.name if len(process.name) >= 3 else "Imported process"
    plan = process.execution_plan
    steps = [f"{s['subtask_id']}: {s['description']}" for s in plan["subtasks"]]
    if not steps:  # people do them all
        steps = [f"{s.id}: {s.description}" for s in content.steps]
    description = " ".join([f"The process '{name}'.", process.description, "Its steps:", *steps])
    task = runs.given_task(name[:_MAX_NAME], description[:_MAX_DESCRIPTION], [])
    given = {"execution_plan": plan, "gaps": process.gaps}
    if not clarify:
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
