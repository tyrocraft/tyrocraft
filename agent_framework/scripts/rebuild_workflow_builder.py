#!/usr/bin/env python3
"""Generate the bundled workflow builder, ``workflows/workflow_builder.json``.

Change the workflow builder here, never in the JSON file: a test runs ``--check``.
Schemas and prompts are referenced by file, not copied into the definition, which
is validated before it is written or compared.

The workflow structure implements:
- workflow_input: task_clarifier_output (the clarified task). The models the
  model recommender and the tools the planning steps and the tool selector choose from are the run's
  available ones (``available.models`` / ``available.tools``; ``available.workflows`` for the
  workflow recommender), and their output
  schemas allow only those IDs (``x-available``; see agent_framework.core.availability)
- offered_workflows → recommend_workflows (only if the run has workflows to offer) →
  relevant_workflows
- decompose_task → plan → batches; a given plan skips decompose_task, and for a workflow without
  a model assign_tools finds the tools of its steps
- design_batches (loop for_each; one iteration unless the plan is large): design_contracts →
  misfits → correct_contracts (only if contracts don't fit the workflow a step runs) →
  contracts (joins the answers)
- for_models → subtask_processing (loop for_each over the subtasks that aren't one tool call)
  - loop_body: method_recommender → tool_selector (only with tools) → switch (runs only the selected
    prompt builder) → model_recommender
- assemble: a function node (the built-in ``assemble_workflow``) that assembles the
  workflow definition deterministically (agent_framework.core.workflow_assembly)
  and validates it; an invalid workflow fails the run

The meta-workflow outputs ``{"workflow_definition", "validation"}``.

Usage:
    python -m agent_framework.scripts.rebuild_workflow_builder            # rewrite the file if stale
    python -m agent_framework.scripts.rebuild_workflow_builder --check    # exit 1 if it is stale

The timestamp ``metadata.generated_at`` doesn't count: the file is neither stale
nor rewritten when only that would change.

Options:
    --check       Write nothing; exit 1 if the file is out of date
    --dry-run     Print the definition without writing it
    --output      Another file to write or check
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.workflow_validator import WorkflowValidator

# Resolve paths relative to the agent_framework package
SCRIPT_DIR = Path(__file__).parent.resolve()
PACKAGE_DIR = SCRIPT_DIR.parent
SCHEMAS_DIR = PACKAGE_DIR / "schemas"
OUTPUT_PATH = PACKAGE_DIR / "workflows" / "workflow_builder.json"

#: A valid input, so the studio's Run form starts from something runnable
EXAMPLE_INPUT: Dict[str, Any] = {
    "task_clarifier_output": {
        "task_specification": {
            "task_name": "Summarize Support Tickets",
            "task_description": (
                "Read a customer support ticket and write a three-sentence summary "
                "with the customer's problem, what was tried and what they ask for."
            ),
            "clarification_history": [
                {"question": "Who reads the summary?", "answer": "The support team lead"}
            ],
        },
        "readiness_assessment": {
            "is_complete": True,
            "completeness_score": 85,
            "confidence": "high",
        },
        "metadata": {
            "conversation_turns": 1,
            "clarification_timestamp": "2026-01-01T00:00:00Z",
            "clarifier_version": "1.0",
            "total_clarification_time": {"value": 30, "unit": "seconds"},
        },
    },
}

#: The prompt builder nodes the switch routes to (one per method)
PROMPT_BUILDER_NODE_IDS = [
    "rice_prompt_builder",
    "create_prompt_builder",
    "chain_of_thought_prompt_builder",
    "few_shot_prompt_builder",
    "react_prompt_builder",
    "rtf_prompt_builder",
    "zero_shot_prompt_builder",
]


class WorkflowBuilder:
    """Builds the definition of the workflow builder."""

    def __init__(self) -> None:
        """Set up the validator with the bundled schemas."""
        self.validator = WorkflowValidator(SchemaLoader(str(SCHEMAS_DIR)))

    def build_schema_reference(self, schema_name: str) -> Dict[str, str]:
        """Create a file-based schema reference.

        Args:
            schema_name: Name of the schema file (with or without .json)

        Returns:
            Schema source reference dictionary
        """
        if not schema_name.endswith(".json"):
            schema_name += ".json"
        return {"source_type": "file", "file_path": schema_name}

    def build_prompt_reference(self, component_name: str) -> Dict[str, str]:
        """Create a file-based prompt reference.

        Args:
            component_name: Name of the component

        Returns:
            Prompt source reference dictionary
        """
        return {"source_type": "file", "file_path": f"{component_name}/system.md"}

    def build_prebuilt_component_node(
        self,
        node_id: str,
        component_name: str,
        name: str,
        description: str,
        dependencies: List[str],
        input_mapping: Dict[str, Any],
        consumed_by: List[str],
        is_workflow_output: bool = False,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Build a task node that uses a prebuilt component.

        Args:
            node_id: Unique node identifier
            component_name: Name of the prebuilt component (e.g., 'task_decomposer')
            name: Human-readable node name
            description: Node description
            dependencies: List of dependency node IDs
            input_mapping: Input mapping configuration
            consumed_by: List of consuming node IDs
            is_workflow_output: Whether this is a workflow output node
            **kwargs: Additional node properties (timeout, orchestration_hints, etc.)

        Returns:
            Complete node definition
        """
        node: Dict[str, Any] = {
            "node_id": node_id,
            "node_type": "task",
            "name": name,
            "description": description,
            "dependencies": dependencies,
            "input_mapping": input_mapping,
            "output_mapping": {
                "consumed_by": consumed_by,
                "is_workflow_output": is_workflow_output,
            },
            "agent_component": {
                "input_schema": self.build_schema_reference(f"{component_name}_input_schema.json"),
                "output_schema": self.build_schema_reference(
                    f"{component_name}_output_schema.json"
                ),
                "system_prompt": self.build_prompt_reference(component_name),
                "model_requirements": kwargs.get(
                    "model_requirements",
                    {
                        "required_capabilities": ["reasoning", "json_output"],
                        "reasoning_depth": "intermediate",
                    },
                ),
                "execution_config": kwargs.get(
                    "execution_config", {"temperature": 0.3, "max_tokens": 8000}
                ),
                "max_retries": kwargs.get("max_retries", 3),
            },
        }

        # Add optional properties
        if "orchestration_hints" in kwargs:
            node["orchestration_hints"] = kwargs["orchestration_hints"]
        if "timeout" in kwargs:
            node["timeout"] = kwargs["timeout"]
        if is_workflow_output and "workflow_output_field" in kwargs:
            node["output_mapping"]["workflow_output_field"] = kwargs["workflow_output_field"]

        return node

    def build_workflow_recommendation(self) -> List[Dict[str, Any]]:
        """Build the nodes that choose the existing workflows the plan may run as steps."""
        given = {"from": "workflow_input.execution_plan", "optional": True}
        return [
            {
                "node_id": "offered_workflows",
                "node_type": "function",
                "name": "Offered Workflows",
                "description": "The existing workflows to choose from: none for a given plan, which names its own.",
                "dependencies": [],
                "input_mapping": {
                    "given": given,
                    "without_model": {"from": "workflow_input.without_model", "optional": True},
                },
                "function_config": {"function": "offered_workflows"},
                "error_handling": {"strategy": "fail"},
                "output_mapping": {
                    "consumed_by": ["recommend_workflows"],
                    "is_workflow_output": False,
                },
            },
            {
                "node_id": "has_workflows",
                "node_type": "conditional",
                "name": "Has Workflows",
                "description": "Recommend workflows only if there are some to choose from.",
                "dependencies": ["offered_workflows"],
                "conditional_config": {
                    "condition": "offered_workflows.output.workflows",
                    "if_true": "recommend_workflows",
                },
                "output_mapping": {"consumed_by": [], "is_workflow_output": False},
            },
            self.build_prebuilt_component_node(
                node_id="recommend_workflows",
                component_name="workflow_recommender",
                name="Workflow Recommendation",
                description="Choose the existing workflows that do a part of the task (possibly none).",
                dependencies=["offered_workflows"],
                input_mapping={
                    "task_description": {"from": "workflow_input.task_clarifier_output"},
                    "available_workflows": {"from": "offered_workflows.output.workflows"},
                },
                consumed_by=["relevant_workflows"],
                model_requirements={
                    "required_capabilities": ["reasoning", "json_output"],
                    "reasoning_depth": "intermediate",
                    "structured_output": "json_schema",
                },
                execution_config={"temperature": 0.2, "max_tokens": 4000},
                orchestration_hints={
                    "can_fail_gracefully": False,
                    "critical_for_success": True,
                    "parallel_candidate": False,
                },
                timeout={"value": 180, "unit": "seconds"},
            ),
            {
                "node_id": "relevant_workflows",
                "node_type": "function",
                "name": "Relevant Workflows",
                "description": "The recommended workflows, or those a given plan names, with their schemas.",
                "dependencies": ["has_workflows"],
                "input_mapping": {
                    "given": given,
                    "recommended": {
                        "from": "recommend_workflows.output.recommendations",
                        "optional": True,
                    },
                },
                "function_config": {"function": "relevant_workflows"},
                "error_handling": {"strategy": "fail"},
                "output_mapping": {
                    "consumed_by": ["decompose_task", "design_contracts"],
                    "is_workflow_output": False,
                },
            },
        ]

    def build_decompose_task_node(self) -> Dict[str, Any]:
        """Build the decompose_task node."""
        return self.build_prebuilt_component_node(
            node_id="decompose_task",
            component_name="task_decomposer",
            name="Task Decomposition",
            description="Analyze the clarified task specification to identify optimal subtask boundaries, dependencies, and execution strategy.",
            dependencies=[],
            input_mapping={
                "task_description": {"from": "workflow_input.task_clarifier_output"},
                "available_tools": {"from": "available.tools"},
                "available_workflows": {
                    "from": "relevant_workflows.output.workflows",
                    "optional": True,
                },
                "without_model": {"from": "workflow_input.without_model", "optional": True},
            },
            consumed_by=["plan"],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output"],
                "optional_capabilities": ["long_context"],
                "reasoning_depth": "advanced",
                "min_context_window": 32000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "instruction"],
            },
            execution_config={"temperature": 0.3, "max_tokens": 16000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 420, "unit": "seconds"},
        )

    def build_needs_plan_node(self) -> Dict[str, Any]:
        """Build the conditional node that decomposes the task only without a given plan."""
        return {
            "node_id": "needs_plan",
            "node_type": "conditional",
            "name": "Needs a Plan",
            "description": "Decompose the task unless the input has an execution plan already.",
            "dependencies": ["relevant_workflows"],
            "conditional_config": {
                "condition": "workflow_input.execution_plan == null",
                "if_true": "decompose_task",
                "if_false": "without_tool",
            },
            "output_mapping": {"consumed_by": [], "is_workflow_output": False},
        }

    def build_tool_assignment(self) -> List[Dict[str, Any]]:
        """Build the nodes that find tools for a given plan's steps, if no model may do them."""
        return [
            {
                "node_id": "without_tool",
                "node_type": "function",
                "name": "Steps Without a Tool",
                "description": "The steps of the given plan that need a tool: none, unless the workflow must run without a model.",
                "dependencies": [],
                "input_mapping": {
                    "given": {"from": "workflow_input.execution_plan"},
                    "step_details": {
                        "from": "workflow_input.task_clarifier_output.step_details",
                        "optional": True,
                    },
                    "without_model": {"from": "workflow_input.without_model", "optional": True},
                    "available_tools": {"from": "available.tools"},
                },
                "function_config": {"function": "steps_without_tool"},
                "error_handling": {"strategy": "fail"},
                "output_mapping": {"consumed_by": ["assign_tools"], "is_workflow_output": False},
            },
            {
                "node_id": "needs_tools",
                "node_type": "conditional",
                "name": "Needs Tools",
                "description": "Assign tools only if steps of the given plan need one.",
                "dependencies": ["needs_plan"],
                "conditional_config": {
                    "condition": "without_tool.output.steps",
                    "if_true": "assign_tools",
                },
                "output_mapping": {"consumed_by": [], "is_workflow_output": False},
            },
            self.build_prebuilt_component_node(
                node_id="assign_tools",
                component_name="tool_assigner",
                name="Tool Assignment",
                description="Find the tool that does each step of the given plan in one call.",
                dependencies=["without_tool"],
                input_mapping={
                    "steps": {"from": "without_tool.output.steps"},
                    "execution_plan": {"from": "without_tool.output.execution_plan"},
                    "task_context": {
                        "from": "workflow_input.task_clarifier_output.task_specification"
                    },
                    "available_tools": {"from": "available.tools"},
                },
                consumed_by=["plan"],
                model_requirements={
                    "required_capabilities": ["reasoning", "json_output"],
                    "reasoning_depth": "advanced",
                    "structured_output": "json_schema",
                },
                execution_config={"temperature": 0.2, "max_tokens": 16000},
                orchestration_hints={
                    "can_fail_gracefully": False,
                    "critical_for_success": True,
                    "parallel_candidate": False,
                },
                timeout={"value": 420, "unit": "seconds"},
            ),
        ]

    def build_plan_node(self) -> Dict[str, Any]:
        """Build the function node with the plan to build: the given or the decomposer's."""
        return {
            "node_id": "plan",
            "node_type": "function",
            "name": "Plan",
            "description": "The given execution plan, else the task decomposer's.",
            "dependencies": ["needs_plan", "needs_tools"],
            "input_mapping": {
                "given": {"from": "workflow_input.execution_plan", "optional": True},
                "decomposed": {"from": "decompose_task.output.execution_plan", "optional": True},
                "step_details": {
                    "from": "workflow_input.task_clarifier_output.step_details",
                    "optional": True,
                },
                "gaps": {"from": "workflow_input.gaps", "optional": True},
                "assigned_tools": {"from": "assign_tools.output.assignments", "optional": True},
                "without_model": {"from": "workflow_input.without_model", "optional": True},
            },
            "function_config": {"function": "choose_plan"},
            "error_handling": {"strategy": "fail"},
            "output_mapping": {
                "consumed_by": [
                    "batches",
                    "design_contracts",
                    "contracts",
                    "for_models",
                    "assemble",
                ],
                "is_workflow_output": False,
            },
        }

    def build_design_loop(self) -> List[Dict[str, Any]]:
        """Build the nodes around design_contracts: a call per batch of a large plan's steps."""
        return [
            {
                "node_id": "batches",
                "node_type": "function",
                "name": "Batches",
                "description": "The steps to design at a time: all, unless the plan is large.",
                "dependencies": ["plan"],
                "input_mapping": {"execution_plan": {"from": "plan.output.execution_plan"}},
                "function_config": {"function": "plan_batches"},
                "error_handling": {"strategy": "fail"},
                "output_mapping": {"consumed_by": ["design_batches"], "is_workflow_output": False},
            },
            {
                "node_id": "design_batches",
                "node_type": "loop",
                "name": "Data Contract Design Loop",
                "description": "Design the data contracts batch by batch; each batch keeps to the earlier ones.",
                "dependencies": ["batches"],
                "loop_config": {
                    "condition_type": "for_each",
                    "iterate_over": "batches.output.batches",
                    "loop_body": [
                        "design_contracts",
                        "misfits",
                        "has_misfits",
                        "correct_contracts",
                        "contracts",
                    ],
                    "max_iterations": 100,
                    "accumulate_results": False,
                },
                "output_mapping": {"consumed_by": [], "is_workflow_output": False},
            },
            {
                "node_id": "misfits",
                "node_type": "function",
                "name": "Misfits",
                "description": "What in the data contracts doesn't fit the workflows that steps run.",
                "dependencies": ["plan", "design_contracts"],
                "input_mapping": {
                    "latest": {"from": "design_contracts.output"},
                    "execution_plan": {"from": "plan.output.execution_plan"},
                },
                "function_config": {"function": "contract_problems"},
                "error_handling": {"strategy": "fail"},
                "output_mapping": {
                    "consumed_by": ["correct_contracts", "contracts"],
                    "is_workflow_output": False,
                },
            },
            {
                "node_id": "has_misfits",
                "node_type": "conditional",
                "name": "Has Misfits",
                "description": "Have the data contracts corrected, once, only if some don't fit.",
                "dependencies": ["misfits"],
                "conditional_config": {
                    "condition": "misfits.output.problems",
                    "if_true": "correct_contracts",
                },
                "output_mapping": {"consumed_by": [], "is_workflow_output": False},
            },
            {
                "node_id": "contracts",
                "node_type": "function",
                "name": "Contracts",
                "description": "The data contracts of all batches so far.",
                "dependencies": ["plan", "has_misfits"],
                "input_mapping": {
                    "so_far": {"from": "contracts.output", "optional": True},
                    "latest": {"from": "design_contracts.output"},
                    "problems": {"from": "misfits.output.problems"},
                    "corrected": {"from": "correct_contracts.output", "optional": True},
                    "batch": {"from": "design_batches_current_item.output.steps", "optional": True},
                    "execution_plan": {"from": "plan.output.execution_plan"},
                },
                "function_config": {"function": "join_contracts"},
                "error_handling": {"strategy": "fail"},
                "output_mapping": {
                    "consumed_by": ["for_models", "assemble"],
                    "is_workflow_output": False,
                },
            },
        ]

    def build_design_contracts_node(self, correction: bool = False) -> Dict[str, Any]:
        """Build the design_contracts node, or with ``correction`` correct_contracts: the same
        request with the answer and what doesn't fit in it."""
        description = (
            "Correct the data contracts that don't fit the workflows that steps run."
            if correction
            else "Design formal data contracts with JSON Schema specifications for each subtask."
        )
        answer = {
            "previous_answer": {"from": "design_contracts.output"},
            "problems": {"from": "misfits.output.problems"},
        }
        return self.build_prebuilt_component_node(
            node_id="correct_contracts" if correction else "design_contracts",
            component_name="data_contract_designer",
            name="Data Contract Correction" if correction else "Data Contract Design",
            description=description,
            dependencies=["plan", "misfits"] if correction else ["plan"],
            input_mapping={
                "execution_plan": {"from": "plan.output.execution_plan"},
                "batch": {"from": "design_batches_current_item.output.steps", "optional": True},
                "earlier_contracts": {"from": "contracts.output.known", "optional": True},
                "task_context": {"from": "workflow_input.task_clarifier_output.task_specification"},
                "available_tools": {"from": "available.tools"},
                "available_workflows": {
                    "from": "relevant_workflows.output.workflows",
                    "optional": True,
                },
                **(answer if correction else {}),
            },
            consumed_by=["contracts"] if correction else ["misfits", "contracts"],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "advanced",
                "min_context_window": 64000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "code"],
            },
            execution_config={"temperature": 0.2, "max_tokens": 16000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 420, "unit": "seconds"},
        )

    def build_method_recommender_node(self) -> Dict[str, Any]:
        """Build the method_recommender node (inside loop)."""
        return self.build_prebuilt_component_node(
            node_id="method_recommender",
            component_name="method_recommender",
            name="Method Recommendation",
            description="Recommend optimal prompt engineering method for the current subtask.",
            dependencies=[],
            input_mapping={
                "subtask_specification": {"from": "subtask_processing_current_item.output"},
            },
            consumed_by=["tool_selector", "route_to_prompt_builder"],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "intermediate",
                "structured_output": "json_schema",
                "domain_tags": ["reasoning"],
            },
            execution_config={"temperature": 0.4, "max_tokens": 4000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 60, "unit": "seconds"},
        )

    def build_prompt_builder_node(
        self, method: str, node_id: str, component_name: str
    ) -> Dict[str, Any]:
        """Build a prompt builder node for a specific method.

        Args:
            method: The prompt method name (e.g., "RICE", "CREATE")
            node_id: Node identifier
            component_name: Component name for the builder

        Returns:
            Complete node definition
        """
        return self.build_prebuilt_component_node(
            node_id=node_id,
            component_name=component_name,
            name=f"{method} Prompt Builder",
            description=f"Build system prompt using {method} method.",
            dependencies=[],
            input_mapping={
                "subtask": {"from": "subtask_processing_current_item.output"},
                "method_recommendation": {"from": "method_recommender.output"},
                "selected_tools": {"from": "tool_selector.output.selected_tools", "default": []},
            },
            consumed_by=["model_recommender"],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output", "creative_writing"],
                "reasoning_depth": "advanced",
                "structured_output": "json_schema",
                "domain_tags": ["instruction", "creative"],
            },
            execution_config={"temperature": 0.5, "max_tokens": 8000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 90, "unit": "seconds"},
        )

    def build_model_recommender_node(self) -> Dict[str, Any]:
        """Build the model_recommender node (inside loop)."""
        return self.build_prebuilt_component_node(
            node_id="model_recommender",
            component_name="model_recommender",
            name="Model Recommendation",
            description="Select optimal model for the current subtask.",
            dependencies=[],
            input_mapping={
                "subtask_id": {"from": "subtask_processing_current_item.output.subtask_id"},
                "orchestration_requirements": {
                    "from": "route_to_prompt_builder.output.branch_output.orchestration"
                },
                "available_models": {"from": "available.models"},
                "selected_tools": {"from": "tool_selector.output.selected_tools", "default": []},
            },
            consumed_by=[],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "intermediate",
                "structured_output": "json_schema",
            },
            execution_config={"temperature": 0.3, "max_tokens": 4000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 60, "unit": "seconds"},
        )

    def build_tool_selector_node(self) -> Dict[str, Any]:
        """Build the tool_selector node (inside loop, run by select_tools_if_available)."""
        return self.build_prebuilt_component_node(
            node_id="tool_selector",
            component_name="tool_selector",
            name="Tool Selection",
            description="Choose the MCP tools the current subtask's agent may call (possibly none).",
            dependencies=[],
            input_mapping={
                "subtask": {"from": "subtask_processing_current_item.output"},
                "method_recommendation": {"from": "method_recommender.output"},
                "available_tools": {"from": "available.tools"},
            },
            consumed_by=PROMPT_BUILDER_NODE_IDS + ["model_recommender"],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "intermediate",
                "structured_output": "json_schema",
            },
            execution_config={"temperature": 0.2, "max_tokens": 3000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 60, "unit": "seconds"},
        )

    def build_select_tools_if_available_node(self) -> Dict[str, Any]:
        """Build the conditional node that runs tool_selector only when an agent can have tools:
        the run has some, and a model that can call them.

        Without, the nodes after it map ``selected_tools`` to their default ``[]`` (#275).
        """
        return {
            "node_id": "select_tools_if_available",
            "node_type": "conditional",
            "name": "Select Tools If Available",
            "description": "Run the tool selector only when the run has MCP tools and a model that can call them.",
            "dependencies": ["method_recommender"],
            "conditional_config": {
                "condition": "plan.output.agent_tools",
                "if_true": "tool_selector",
            },
            "output_mapping": {"consumed_by": [], "is_workflow_output": False},
        }

    def build_route_to_prompt_builder_node(self) -> Dict[str, Any]:
        """Build the switch node that routes to appropriate prompt builder."""
        return {
            "node_id": "route_to_prompt_builder",
            "node_type": "switch",
            "name": "Route to Prompt Builder",
            "description": "Route to the appropriate prompt builder based on recommended method.",
            # After the tool selection gate: the false path when there are no tools
            "dependencies": ["select_tools_if_available"],
            "switch_config": {
                "switch_field": "method_recommender.output.recommendation.primary_method",
                "cases": {
                    "RICE": "rice_prompt_builder",
                    "CREATE": "create_prompt_builder",
                    "Chain-of-Thought": "chain_of_thought_prompt_builder",
                    "Few-Shot": "few_shot_prompt_builder",
                    "ReAct": "react_prompt_builder",
                    "RTF": "rtf_prompt_builder",
                    "Zero-Shot": "zero_shot_prompt_builder",
                    "Zero-Shot Direct": "zero_shot_prompt_builder",
                },
                "default": "zero_shot_prompt_builder",
            },
            "output_mapping": {"consumed_by": ["model_recommender"], "is_workflow_output": False},
        }

    def build_for_models_node(self) -> Dict[str, Any]:
        """Build the function node with the subtasks that get a prompt and a model."""
        return {
            "node_id": "for_models",
            "node_type": "function",
            "name": "Subtasks for Models",
            "description": "The subtasks that a model does: those that are one tool call or run of a workflow need no prompt and no model.",
            "dependencies": ["plan", "design_batches", "contracts"],
            "input_mapping": {
                "decomposition": {"from": "plan.output"},
                "contracts": {"from": "contracts.output"},
                "without_model": {"from": "workflow_input.without_model", "optional": True},
            },
            "function_config": {"function": "subtasks_for_models"},
            "error_handling": {"strategy": "fail"},
            "output_mapping": {"consumed_by": ["subtask_processing"], "is_workflow_output": False},
        }

    def build_subtask_processing_loop(self) -> Dict[str, Any]:
        """Build the loop node that iterates over subtasks.

        Note: All nodes are directly in loop_body (not via intermediate group)
        because WorkflowValidator only validates direct loop_body members,
        not nested groups. The sequential execution order is maintained by
        dependencies and data flow between nodes.
        """
        return {
            "node_id": "subtask_processing",
            "node_type": "loop",
            "name": "Subtask Processing Loop",
            "description": "Process each subtask that a model does: recommend method, build prompt, select model. Executes nodes sequentially via data flow dependencies.",
            "dependencies": ["for_models"],
            "loop_config": {
                "condition_type": "for_each",
                "iterate_over": "for_models.output.subtasks",
                "loop_body": [
                    "method_recommender",
                    "select_tools_if_available",
                    "tool_selector",
                    "route_to_prompt_builder",
                    "rice_prompt_builder",
                    "create_prompt_builder",
                    "chain_of_thought_prompt_builder",
                    "few_shot_prompt_builder",
                    "react_prompt_builder",
                    "rtf_prompt_builder",
                    "zero_shot_prompt_builder",
                    "model_recommender",
                ],
                "max_iterations": 100,
                "max_parallel_iterations": 3,
                "accumulate_results": True,
            },
            "output_mapping": {"consumed_by": ["assemble"], "is_workflow_output": False},
        }

    def build_assemble_node(self) -> Dict[str, Any]:
        """Build the function node that assembles and validates the workflow definition."""
        return {
            "node_id": "assemble",
            "node_type": "function",
            "name": "Assemble the Workflow",
            "description": "Assemble the workflow definition from the decomposition, the data "
            "contracts and the per-subtask results, and validate it (built-in assemble_workflow).",
            "dependencies": ["plan", "design_batches", "contracts", "subtask_processing"],
            "input_mapping": {
                "task_clarifier_output": {"from": "workflow_input.task_clarifier_output"},
                "decomposition": {"from": "plan.output"},
                "contracts": {"from": "contracts.output"},
                "subtask_results": {"from": "subtask_processing.output"},
                "without_model": {"from": "workflow_input.without_model", "optional": True},
            },
            "function_config": {"function": "assemble_workflow"},
            "error_handling": {"strategy": "fail"},
            "output_mapping": {"consumed_by": [], "is_workflow_output": True},
        }

    def build_workflow_definition(self) -> Dict[str, Any]:
        """Build the complete workflow builder definition.

        Returns:
            Complete workflow definition dictionary
        """
        # Build all nodes
        # Note: Nodes inside loop are directly in loop_body, not in a separate group node,
        # because WorkflowValidator only validates direct loop_body members.
        # Sequential execution is maintained via data flow (input_mapping dependencies).
        nodes = [
            # Main workflow nodes
            *self.build_workflow_recommendation(),
            self.build_needs_plan_node(),
            self.build_decompose_task_node(),
            *self.build_tool_assignment(),
            self.build_plan_node(),
            *self.build_design_loop(),
            self.build_design_contracts_node(),
            self.build_design_contracts_node(correction=True),
            self.build_for_models_node(),
            # Loop structure (contains nodes directly in loop_body)
            self.build_subtask_processing_loop(),
            # Nodes inside the loop body
            self.build_method_recommender_node(),
            self.build_select_tools_if_available_node(),
            self.build_tool_selector_node(),
            self.build_route_to_prompt_builder_node(),
            # Prompt builder nodes (all 7 methods)
            self.build_prompt_builder_node("RICE", "rice_prompt_builder", "rice_prompt_builder"),
            self.build_prompt_builder_node(
                "CREATE", "create_prompt_builder", "create_prompt_builder"
            ),
            self.build_prompt_builder_node(
                "Chain-of-Thought",
                "chain_of_thought_prompt_builder",
                "chain_of_thought_prompt_builder",
            ),
            self.build_prompt_builder_node(
                "Few-Shot", "few_shot_prompt_builder", "few_shot_prompt_builder"
            ),
            self.build_prompt_builder_node("ReAct", "react_prompt_builder", "react_prompt_builder"),
            self.build_prompt_builder_node("RTF", "rtf_prompt_builder", "rtf_prompt_builder"),
            self.build_prompt_builder_node(
                "Zero-Shot", "zero_shot_prompt_builder", "zero_shot_prompt_builder"
            ),
            self.build_model_recommender_node(),
            # The deterministic last step
            self.build_assemble_node(),
        ]

        # Build complete workflow definition
        definition = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "workflow_id": "workflow_builder",
            "workflow_name": "Workflow Builder",
            "description": "Meta-workflow that turns task_clarifier output into the building blocks of an executable agent workflow: decomposes the task (unless the input has a plan already), designs data contracts, then loops over the enriched subtasks that a model does; each iteration recommends a method, runs only the matching prompt builder via a switch, and recommends a model; then assembles the workflow definition from these outputs and validates it (function node assemble_workflow). The models, tools and existing workflows it chooses from are the run's available ones.",
            "version": "4.10.0",
            "execution_strategy": "dag",
            "workflow_input": {
                "schema": self.build_schema_reference("workflow_builder_input_schema.json"),
                "examples": [EXAMPLE_INPUT],
            },
            "workflow_output": {
                "schema": {
                    "source_type": "inline",
                    "inline": {
                        "type": "object",
                        "required": ["workflow_definition", "validation"],
                        "properties": {
                            "workflow_definition": {"type": "object"},
                            "validation": {
                                "type": "object",
                                "required": ["is_valid", "errors", "warnings"],
                                "properties": {
                                    "is_valid": {"type": "boolean"},
                                    "errors": {"type": "array", "items": {"type": "string"}},
                                    "warnings": {"type": "array", "items": {"type": "string"}},
                                },
                            },
                        },
                    },
                },
                "source_nodes": ["assemble"],
                "description": "The built workflow definition and its validation",
            },
            "nodes": nodes,
            "global_config": {
                "default_model_requirements": {
                    "required_capabilities": ["reasoning", "json_output"],
                    "reasoning_depth": "intermediate",
                    "structured_output": "json_schema",
                },
                "default_execution_config": {"temperature": 0.3, "max_tokens": 8000},
                "default_error_handling": {"strategy": "retry", "max_retries": 3},
                "max_parallel_nodes": 10,
                "workflow_timeout": {"value": 120, "unit": "minutes"},
                "preserve_intermediate_outputs": True,
            },
            "inherited_constraints": {
                "domain": "workflow-engineering",
                "tone": "technical",
                "audience": "system",
                "token_budget": "generous",
                "other_constraints": [
                    "All generated workflows must be valid against workflow_definition_schema.json",
                    "Prefer deterministic outputs where possible",
                    "Include comprehensive error handling in generated workflows",
                    "Use file-based schema references when available for maintainability",
                ],
            },
            "validation": {
                "validate_data_flow": True,
                "validate_dependencies": True,
                "validate_schemas": True,
            },
            "metadata": {
                "workflow_id": "workflow_builder",
                "workflow_name": "Workflow Builder",
                "version": "4.10.0",
                "environment": "production",
                "generated_at": datetime.now(UTC).isoformat(),
                "generated_by": "rebuild_workflow_builder.py v2",
                "tags": [
                    "meta-workflow",
                    "workflow-generation",
                    "orchestration",
                    "production-ready",
                ],
            },
            "tags": [
                "meta-workflow",
                "workflow-builder",
                "dag",
                "loop",
                "switch",
                "switch-routing",
            ],
        }

        return definition


def to_json(definition: Dict[str, Any]) -> str:
    """The text of the generated file."""
    return json.dumps(definition, indent=2)


def is_current(path: Path, definition: Dict[str, Any]) -> bool:
    """Whether ``path`` holds ``definition``, apart from the time it was generated."""
    try:
        text = path.read_text(encoding="utf-8")
        generated_at = json.loads(text)["metadata"]["generated_at"]
    except (OSError, ValueError, KeyError, TypeError):  # missing, not JSON or no definition
        return False
    metadata = {**definition["metadata"], "generated_at": generated_at}
    return text == to_json({**definition, "metadata": metadata})


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Exit 1 if the file is out of date")
    mode.add_argument("--dry-run", action="store_true", help="Print the definition, write nothing")
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH, help="File to write or check")
    args = parser.parse_args(argv)

    builder = WorkflowBuilder()
    definition = builder.build_workflow_definition()
    is_valid, errors = builder.validator.validate(definition)
    if not is_valid:
        print("The generated definition is invalid:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(to_json(definition))
    elif is_current(args.output, definition):
        print(f"current: {args.output}")
    elif args.check:
        print(f"stale: {args.output}")
        print(
            "Change the workflow builder in agent_framework/scripts/rebuild_workflow_builder.py, "
            "then run python -m agent_framework.scripts.rebuild_workflow_builder",
            file=sys.stderr,
        )
        return 1
    else:
        args.output.write_text(to_json(definition), encoding="utf-8")
        print(f"updated: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
