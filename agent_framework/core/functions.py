"""Deterministic workflow steps: the functions ``function`` nodes call.

A ``function`` node runs Python instead of an LLM: ``function_config.function``
names a function, the node's ``input_mapping`` gives its input like a task node's,
and its result is the node's output (checked against ``function_config.output_schema``
when it has one). The name is one of the engine's built-ins (:data:`BUILTIN_FUNCTIONS`)
or a function registered with ``WorkflowEngine.register_function(name, fn)``, which
wins over a built-in of the same name.

A function takes the node's input and a :class:`FunctionContext` and returns a dict,
or an awaitable of one; blocking functions run in a thread. Raising fails the node
(its ``error_handling`` applies, e.g. ``"strategy": "fail"`` for no retries); a
:class:`FunctionError` with an ``output`` keeps that output in the failed node's
result, for the caller to inspect.

Built-in:

- ``first_given``: the first of its inputs (in their order) that isn't empty, else ``{}``;
  fails without any input
- ``choose_plan``: the workflow builder's plan: ``given``, else ``decomposed``. To a given
  one it adds the ``step_details`` of a conversation and the ``assigned_tools``, and reports
  its open ``gaps``. And whether the plan's agents can have tools (``agent_tools``): the run has tools, and a
  model with the ``function_calling`` capability
- ``offered_workflows``: name, description and fields of the run's available workflows, for the
  workflow builder to choose from; none for a ``given`` plan, and for a workflow
  ``without_model`` only those that need no model either
- ``relevant_workflows``: the records of the ``recommended`` ones, or of those that a
  ``given`` plan names
- ``contract_problems``: why data contracts (``latest``) don't fit the workflows that the
  ``execution_plan`` names, by subtask; the data contract designer then corrects them once
- ``steps_without_tool``: the subtasks of a ``given`` plan that the workflow builder must
  assign a tool to, for a workflow ``without_model``
- ``subtasks_for_models``: the subtasks that the workflow builder makes a prompt for and
  chooses a model for: not those that are one tool call or run of a workflow, none
  ``without_model``
- ``plan_batches``: the steps of an ``execution_plan`` that the data contract designer
  designs at a time, ``{"batches": [{"steps": [...]}]}``, one batch without ``steps`` for
  a plan of normal size (:mod:`~agent_framework.core.contract_batches`)
- ``join_contracts``: its answers ``so_far`` with the ``latest`` one for a ``batch`` (``corrected``, if
  it had ``problems``),
  each subtask with its place in the workflow
- ``assemble_workflow``: the workflow builder's last step. Input:
  ``task_clarifier_output``, ``decomposition``, ``contracts`` and
  ``subtask_results``. Assembles the workflow definition
  (:func:`~agent_framework.core.workflow_assembly.assemble_workflow`) and validates
  it (``WorkflowValidator``, and the tools: a node with tools needs a model with the
  ``function_calling`` capability, side-effecting tools an engine that can approve
  them). Output: ``{"workflow_definition", "validation": {"is_valid", "errors",
  "warnings"}}`` (warnings: parts of the plan that the workflow doesn't have);
  an invalid workflow fails the node with that output kept.
"""

import copy
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union

from .availability import Available, field_types
from .bpmn import WHOLE_PROCESS
from .builder_workflows import workflow_problems
from .contract_batches import join_contracts, plan_batches
from .schema_loader import SchemaLoader
from .workflow_assembly import (
    WorkflowAssemblyError,
    assemble_workflow,
    side_effecting_tools,
    subtasks_for_models,
)
from .workflow_validator import WorkflowValidator

__all__ = [
    "BUILTIN_FUNCTIONS",
    "FunctionContext",
    "FunctionError",
    "NodeFunction",
    "assemble_workflow_function",
    "check_items_function",
    "contract_problems_function",
    "first_given_function",
    "join_contracts_function",
    "offered_workflows_function",
    "plan_batches_function",
    "relevant_workflows_function",
    "choose_plan_function",
    "steps_without_tool_function",
    "subtasks_for_models_function",
    "tool_errors",
]


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FunctionContext:
    """What a function node's function may know about its run."""

    #: The node calling the function
    node_id: str
    #: The workflow and run it belongs to
    workflow_id: Optional[str] = None
    run_id: Optional[str] = None
    #: The run's available models, tools and workflows (empty unless the workflow uses them)
    available: Available = field(default_factory=dict)
    #: The engine's schema loader
    schema_loader: SchemaLoader = field(default_factory=SchemaLoader)
    #: Whether the engine can approve side-effecting tool calls (a
    #: ``tool_approval_handler`` or an escalation store)
    tool_approval: bool = False


#: A function node's function: (input, context) -> output, or an awaitable of it
NodeFunction = Callable[
    [Dict[str, Any], FunctionContext], Union[Dict[str, Any], Awaitable[Dict[str, Any]]]
]


class FunctionError(Exception):
    """A function's failure; ``output``, if given, is kept in the failed node's result."""

    def __init__(self, message: str, output: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.output = output


def tool_errors(
    definition: Dict[str, Any],
    available_models: List[Dict[str, Any]],
    available_tools: List[Dict[str, Any]],
    tool_approval: bool,
    available_workflows: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Problems with the tools of a built workflow, and of the workflows it runs, that would
    make its nodes fail."""
    capabilities = {m["model_id"]: set(m.get("capabilities") or []) for m in available_models}
    errors = []
    for node in definition.get("nodes", []):
        component = node.get("agent_component") or {}
        tools = component.get("tools") or ([node["tool_config"]] if "tool_config" in node else [])
        if not tools and "workflow_config" not in node:
            continue
        node_id = node.get("node_id")
        model = (component.get("model_requirements") or {}).get("selected_model")
        if model in capabilities and "function_calling" not in capabilities[model]:
            errors.append(
                f"Node '{node_id}' has tools, but its model '{model}' lacks the "
                "function_calling capability"
            )
        risky = side_effecting_tools(node, available_tools, available_workflows)
        if risky and not tool_approval:
            errors.append(
                f"Node '{node_id}' uses side-effecting tools {risky}, but the engine has no "
                "tool_approval_handler and no escalation store (escalations)"
            )
    return errors


def assemble_workflow_function(
    input_data: Dict[str, Any], context: FunctionContext
) -> Dict[str, Any]:
    """The built-in ``assemble_workflow`` (see the module docstring).

    Raises:
        FunctionError: The outputs could not be assembled, or the assembled
            workflow is invalid (its ``output`` has the definition and the errors)
    """
    task = input_data.get("task_clarifier_output") or {}
    builder_output = {
        key: input_data.get(key) for key in ("decomposition", "contracts", "subtask_results")
    }
    warnings: List[str] = []
    unusable: List[str] = []
    workflows = context.available.get("workflows") or []
    needs_model: Optional[List[str]] = [] if input_data.get("without_model") else None
    try:
        definition = assemble_workflow(
            task,
            builder_output,
            context.schema_loader,
            warnings,
            context.available.get("tools") or [],
            needs_model,
            unusable,
            workflows,
        )
    except WorkflowAssemblyError as e:
        raise FunctionError(f"Workflow assembly failed: {e}") from e
    _, errors = WorkflowValidator(context.schema_loader).validate(definition)
    errors = list(errors) + tool_errors(
        definition,
        context.available.get("models") or [],
        context.available.get("tools") or [],
        context.tool_approval,
        workflows,
    )
    # First: without a model, the other errors are often only about these steps
    errors = (needs_model or []) + unusable + errors
    output = {
        "workflow_definition": definition,
        "validation": {"is_valid": not errors, "errors": errors, "warnings": warnings},
    }
    if errors:
        raise FunctionError(
            "Assembled workflow definition is invalid: " + "; ".join(errors), output
        )
    return output


def subtasks_for_models_function(
    input_data: Dict[str, Any], context: FunctionContext
) -> Dict[str, Any]:
    """The built-in ``subtasks_for_models``: ``{"subtasks": [...]}``, those of the ``contracts``
    that get a prompt and a model; none for a workflow ``without_model``.

    Raises:
        FunctionError: The plan and the contracts can't be assembled
    """
    if input_data.get("without_model"):
        return {"subtasks": []}
    try:
        subtasks = subtasks_for_models(
            input_data["decomposition"],
            input_data["contracts"],
            context.available.get("tools") or [],
            context.available.get("workflows") or [],
        )
    except WorkflowAssemblyError as e:
        raise FunctionError(f"Workflow assembly failed: {e}") from e
    return {"subtasks": subtasks}


def steps_without_tool_function(
    input_data: Dict[str, Any], context: FunctionContext
) -> Dict[str, Any]:
    """The built-in ``steps_without_tool``: the IDs of the subtasks of the ``given`` plan that a
    workflow ``without_model`` still needs a tool for (``steps``), and the plan with the
    ``step_details`` in it (``execution_plan``).

    Raises:
        FunctionError: There are such steps, but the run has no tools
    """
    if not input_data.get("without_model"):
        return {"steps": []}
    plan, _ = _with_details(input_data["given"], input_data.get("step_details") or [])
    _check_tools(plan, context)
    steps = [s["subtask_id"] for s in plan["subtasks"] if not _is_call(s)]
    return {"steps": steps, "execution_plan": plan}


def _is_call(subtask: Dict[str, Any]) -> bool:
    """Whether the plan makes a subtask a tool call or the run of a workflow."""
    return bool(subtask.get("tool") or subtask.get("workflow"))


def _check_tools(plan: Dict[str, Any], context: FunctionContext) -> None:
    """Fail if a plan for a workflow without a model has subtasks that need a tool, but there
    are no tools."""
    if context.available.get("tools"):
        return
    if steps := ", ".join(f"'{s['subtask_id']}'" for s in plan["subtasks"] if not _is_call(s)):
        raise FunctionError(
            f"A workflow without a model needs a tool for each of the steps {steps}, but there "
            "are no MCP tools: configure an MCP server, or build it with a model"
        )


def _with_details(
    given: Dict[str, Any], details: List[Dict[str, str]]
) -> Tuple[Dict[str, Any], List[str]]:
    """A copy of the plan with the details added to its steps' descriptions, and a report for
    each detail of an unknown step."""
    plan = copy.deepcopy(given)
    steps = {s["subtask_id"]: s for s in plan["subtasks"]}
    steps.update({c["control_id"]: c for c in plan.get("control_flow", [])})
    reports = []
    for entry in details:
        step = steps.get(entry["step_id"])
        if step:
            step["description"] = f"{step['description']} {entry['details']}"
        elif entry["step_id"] != WHOLE_PROCESS:
            reports.append(f"No step '{entry['step_id']}' for: {entry['details']}")
    return plan, reports


def choose_plan_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``choose_plan``: the ``given`` execution plan, else the ``decomposed`` one.

    ``step_details`` (``{"step_id", "details"}``) are added to the descriptions of a given
    plan's steps, and ``assigned_tools`` (``{"subtask_id", "tool" or "reason"}``) to its
    subtasks, which stay as they are otherwise. ``gaps`` without details, and details of
    unknown steps, become ``unsupported`` control flow, so that the build reports them.
    ``agent_tools``: whether the run has tools and a model that can call them.
    ``no_tool``: why no tool was assigned, by subtask ID. ``given``: whether it is the given plan.

    Raises:
        FunctionError: The plan has no steps, or needs tools for a workflow
            ``without_model`` and the run has none
    """
    agent_tools = bool(context.available.get("tools")) and any(
        "function_calling" in (model.get("capabilities") or [])
        for model in context.available.get("models") or []
    )
    if context.available.get("tools") and not agent_tools:
        logger.info(
            "The built workflow's agents get no tools: no available model is known to have "
            "the function_calling capability"
        )
    given = input_data.get("given")
    details = input_data.get("step_details") or []
    no_tool = {}
    if given:
        plan, reports = _with_details(given, details)
        assigned = {a["subtask_id"]: a for a in input_data.get("assigned_tools") or []}
        for subtask in plan["subtasks"]:
            assignment = assigned.get(subtask["subtask_id"], {})
            if _is_call(subtask):
                continue
            if assignment.get("tool"):
                subtask["tool"] = assignment["tool"]
            elif assignment.get("reason"):
                no_tool[subtask["subtask_id"]] = assignment["reason"]
        answered = {entry["step_id"] for entry in details}
        reports += [
            f"Left open: {gap['question']}"
            for gap in input_data.get("gaps") or []
            if gap["step_id"] not in answered
        ]
        if reports:
            plan["control_flow"] = plan.get("control_flow", []) + [
                {"control_id": f"left_open_{i}", "type": "unsupported", "description": report}
                for i, report in enumerate(reports, 1)
            ]
    else:
        plan = input_data.get("decomposed") or {"subtasks": []}
    if not plan["subtasks"] and all(
        control["type"] == "unsupported" for control in plan.get("control_flow") or []
    ):
        raise FunctionError("The plan has no steps that a workflow can have")
    if input_data.get("without_model"):
        _check_tools(plan, context)
    return {
        "execution_plan": plan,
        "agent_tools": agent_tools,
        "no_tool": no_tool,
        "given": bool(given),
    }


def offered_workflows_function(
    input_data: Dict[str, Any], context: FunctionContext
) -> Dict[str, Any]:
    """The built-in ``offered_workflows``: ``{"workflows": [...]}``, each with its file
    (``workflow``), ``name``, ``description``, ``input_fields`` and ``output_fields`` (types)."""
    if input_data.get("given"):
        return {"workflows": []}
    return {
        "workflows": [
            {
                "workflow": record["workflow"],
                "name": record["name"],
                "description": record["description"],
                "input_fields": field_types(record["input_schema"]),
                "output_fields": field_types(record["output_schema"]),
            }
            for record in context.available.get("workflows") or []
            if not (input_data.get("without_model") and record["needs_model"])
        ]
    }


def relevant_workflows_function(
    input_data: Dict[str, Any], context: FunctionContext
) -> Dict[str, Any]:
    """The built-in ``relevant_workflows``: ``{"workflows": [...]}`` with the file, name,
    description and schemas of each, ``{}`` if there are none."""
    given = (input_data.get("given") or {}).get("subtasks") or []
    named = {step.get("workflow") for step in [*given, *(input_data.get("recommended") or [])]}
    keys = ("workflow", "name", "description", "input_schema", "output_schema")
    workflows = [
        {key: record[key] for key in keys}
        for record in context.available.get("workflows") or []
        if record["workflow"] in named
    ]
    return {"workflows": workflows} if workflows else {}


def plan_batches_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``plan_batches`` (:func:`~agent_framework.core.contract_batches.plan_batches`)."""
    return {"batches": plan_batches(input_data["execution_plan"])}


def contract_problems_function(
    input_data: Dict[str, Any], context: FunctionContext
) -> Dict[str, Any]:
    """The built-in ``contract_problems``: ``{"problems": [{"subtask_id", "workflow",
    "problem"}]}``, for each step whose contracts don't fit the workflow it runs."""
    records = {r["workflow"]: r for r in context.available.get("workflows") or []}
    planned = {
        s["subtask_id"]: s["workflow"]
        for s in input_data["execution_plan"]["subtasks"]
        if s.get("workflow")
    }
    problems = []
    for subtask in input_data["latest"]["enriched_subtasks"]:
        file = planned.get(subtask["subtask_id"])
        if file in records:  # nothing can be corrected about one that isn't there
            problems += [
                {"subtask_id": subtask["subtask_id"], "workflow": file, "problem": problem}
                for problem in workflow_problems(subtask, records[file])
            ]
    return {"problems": problems}


def join_contracts_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``join_contracts``.

    Raises:
        FunctionError: The latest answer lacks subtasks of its batch
    """
    try:
        return join_contracts(
            input_data.get("so_far"),
            # A correction counts for its batch only: a loop keeps it for the next ones
            input_data["corrected"] if input_data.get("problems") else input_data["latest"],
            input_data.get("batch"),
            input_data["execution_plan"],
        )
    except ValueError as e:
        raise FunctionError(str(e)) from e


def first_given_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``first_given``: the first of its inputs that isn't empty, else ``{}``.

    Raises:
        FunctionError: No input was given at all, not even an empty one
    """
    if not input_data:
        raise FunctionError("Nothing was given")
    return next((value for value in input_data.values() if value), {})


def check_items_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``check_items``: ``results`` of a loop whose body skips failed items
    (``error_handling`` ``skip``), which all succeeded.

    Raises:
        FunctionError: Some items failed: a node of theirs has no output (the error's
            ``output`` has the results)
    """
    results = input_data.get("results") or []
    failed = sum(any(not output for output in item.values()) for item in results)
    if failed:
        raise FunctionError(
            f"{failed} of {len(results)} items failed (see their nodes or runs)",
            {"results": results},
        )
    return {"results": results}


#: The functions every engine knows (a registered function of the same name wins)
BUILTIN_FUNCTIONS: Dict[str, NodeFunction] = {
    "assemble_workflow": assemble_workflow_function,
    "check_items": check_items_function,
    "choose_plan": choose_plan_function,
    "contract_problems": contract_problems_function,
    "first_given": first_given_function,
    "join_contracts": join_contracts_function,
    "offered_workflows": offered_workflows_function,
    "plan_batches": plan_batches_function,
    "relevant_workflows": relevant_workflows_function,
    "steps_without_tool": steps_without_tool_function,
    "subtasks_for_models": subtasks_for_models_function,
}
