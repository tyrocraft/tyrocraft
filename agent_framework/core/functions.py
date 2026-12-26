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
  one it adds the ``step_details`` of a conversation and reports its open ``gaps``. And
  whether the plan's agents can have tools (``agent_tools``): the run has tools, and a
  model with the ``function_calling`` capability
- ``plan_batches``: the steps of an ``execution_plan`` that the data contract designer
  designs at a time, ``{"batches": [{"steps": [...]}]}``, one batch without ``steps`` for
  a plan of normal size (:mod:`~agent_framework.core.contract_batches`)
- ``join_contracts``: its answers ``so_far`` with the ``latest`` one for a ``batch``,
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
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

from .availability import Available
from .bpmn import WHOLE_PROCESS
from .contract_batches import join_contracts, plan_batches
from .schema_loader import SchemaLoader
from .workflow_assembly import WorkflowAssemblyError, assemble_workflow
from .workflow_validator import WorkflowValidator

__all__ = [
    "BUILTIN_FUNCTIONS",
    "FunctionContext",
    "FunctionError",
    "NodeFunction",
    "assemble_workflow_function",
    "check_items_function",
    "first_given_function",
    "join_contracts_function",
    "plan_batches_function",
    "choose_plan_function",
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
    #: The run's available models and tools (empty unless the workflow uses them)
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
) -> List[str]:
    """Problems with the tools of a built workflow that would make its nodes fail."""
    capabilities = {m["model_id"]: set(m.get("capabilities") or []) for m in available_models}
    side_effects = {t["tool_id"] for t in available_tools if t.get("side_effects")}
    errors = []
    for node in definition.get("nodes", []):
        component = node.get("agent_component") or {}
        tools = component.get("tools") or ([node["tool_config"]] if "tool_config" in node else [])
        if not tools:
            continue
        node_id = node.get("node_id")
        model = (component.get("model_requirements") or {}).get("selected_model")
        if model in capabilities and "function_calling" not in capabilities[model]:
            errors.append(
                f"Node '{node_id}' has tools, but its model '{model}' lacks the "
                "function_calling capability"
            )
        risky = sorted(
            f"{t['server']}/{t['tool']}"
            for t in tools
            if f"{t['server']}/{t['tool']}" in side_effects
        )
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
    try:
        definition = assemble_workflow(
            task,
            builder_output,
            context.schema_loader,
            warnings,
            context.available.get("tools") or [],
        )
    except WorkflowAssemblyError as e:
        raise FunctionError(f"Workflow assembly failed: {e}") from e
    _, errors = WorkflowValidator(context.schema_loader).validate(definition)
    errors = list(errors) + tool_errors(
        definition,
        context.available.get("models") or [],
        context.available.get("tools") or [],
        context.tool_approval,
    )
    output = {
        "workflow_definition": definition,
        "validation": {"is_valid": not errors, "errors": errors, "warnings": warnings},
    }
    if errors:
        raise FunctionError(
            "Assembled workflow definition is invalid: " + "; ".join(errors), output
        )
    return output


def choose_plan_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``choose_plan``: the ``given`` execution plan, else the ``decomposed`` one.

    ``step_details`` (``{"step_id", "details"}``) are added to the descriptions of a given
    plan's steps, which stay as they are otherwise. ``gaps`` without details, and details of
    unknown steps, become ``unsupported`` control flow, so that the build reports them.
    ``agent_tools``: whether the run has tools and a model that can call them.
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
    if not given:
        return {"execution_plan": input_data.get("decomposed"), "agent_tools": agent_tools}
    plan = copy.deepcopy(given)
    controls = plan.get("control_flow", [])
    steps = {s["subtask_id"]: s for s in plan["subtasks"]}
    steps.update({c["control_id"]: c for c in controls})
    reports = []
    for entry in input_data.get("step_details") or []:
        step_id, details = entry["step_id"], entry["details"]
        if step_id in steps:
            step = steps[step_id]
            step["description"] = f"{step['description']} {details}"
        elif step_id != WHOLE_PROCESS:
            reports.append(f"No step '{step_id}' for: {details}")
    answered = {entry["step_id"] for entry in input_data.get("step_details") or []}
    reports += [
        f"Left open: {gap['question']}"
        for gap in input_data.get("gaps") or []
        if gap["step_id"] not in answered
    ]
    if reports:
        plan["control_flow"] = controls + [
            {"control_id": f"left_open_{i}", "type": "unsupported", "description": report}
            for i, report in enumerate(reports, 1)
        ]
    return {"execution_plan": plan, "agent_tools": agent_tools}


def plan_batches_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``plan_batches`` (:func:`~agent_framework.core.contract_batches.plan_batches`)."""
    return {"batches": plan_batches(input_data["execution_plan"])}


def join_contracts_function(input_data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    """The built-in ``join_contracts``.

    Raises:
        FunctionError: The latest answer lacks subtasks of its batch
    """
    try:
        return join_contracts(
            input_data.get("so_far"),
            input_data["latest"],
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
    "first_given": first_given_function,
    "join_contracts": join_contracts_function,
    "plan_batches": plan_batches_function,
}
