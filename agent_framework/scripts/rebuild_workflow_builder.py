#!/usr/bin/env python3
"""Rebuild the workflow builder workflow definition from source files.

This script dynamically generates workflows/workflow_builder.json by using
existing core components (SchemaLoader, PromptLoader, WorkflowValidator) to ensure
that schemas and prompts are the single source of truth.

The workflow structure implements:
- workflow_input: task_clarifier_output (the clarified task). The models the
  model recommender and the tools the tool selector choose from are the run's
  available ones (``available.models`` / ``available.tools``), and their output
  schemas allow only those IDs (``x-available``; see agent_framework.core.availability)
- decompose_task → design_contracts
- subtask_processing (loop for_each)
  - loop_body: method_recommender → tool_selector (only with tools) → switch (runs only the selected
    prompt builder) → model_recommender
- assemble: a function node (the built-in ``assemble_workflow``) that assembles the
  workflow definition deterministically (agent_framework.core.workflow_assembly)
  and validates it; an invalid workflow fails the run

The meta-workflow outputs ``{"workflow_definition", "validation"}``.

Key Principles:
- Use SchemaLoader and PromptLoader for all schema/prompt access
- Use file references instead of inline content where possible
- Use PrebuiltAgentComponents where available
- Use WorkflowValidator for validation
- Never hard-code JSON structures or prompts

Usage:
    python -m agent_framework.scripts.rebuild_workflow_builder

Options:
    --validate    Validate the generated definition
    --dry-run     Print the definition without writing to file
    --output      Specify custom output path
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, List

from agent_framework.core.prompt_loader import PromptLoader

# Import core components
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.workflow_validator import WorkflowValidator

# Resolve paths relative to the agent_framework package
SCRIPT_DIR = Path(__file__).parent.resolve()
PACKAGE_DIR = SCRIPT_DIR.parent
SCHEMAS_DIR = PACKAGE_DIR / "schemas"
PROMPTS_DIR = PACKAGE_DIR / "prompts"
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
    """Builder for the workflow_builder workflow definition using core components."""

    def __init__(self) -> None:
        """Initialize the builder with schema and prompt loaders."""
        self.schema_loader = SchemaLoader(str(SCHEMAS_DIR))
        self.prompt_loader = PromptLoader(str(PROMPTS_DIR))
        self.validator = WorkflowValidator(self.schema_loader)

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

    def build_decompose_task_node(self) -> Dict[str, Any]:
        """Build the decompose_task node."""
        return self.build_prebuilt_component_node(
            node_id="decompose_task",
            component_name="task_decomposer",
            name="Task Decomposition",
            description="Analyze the clarified task specification to identify optimal subtask boundaries, dependencies, and execution strategy.",
            dependencies=[],
            input_mapping={"task_description": {"from": "workflow_input.task_clarifier_output"}},
            consumed_by=["design_contracts", "assemble"],
            model_requirements={
                "required_capabilities": ["reasoning", "json_output"],
                "optional_capabilities": ["long_context"],
                "reasoning_depth": "advanced",
                "min_context_window": 32000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "instruction"],
            },
            execution_config={"temperature": 0.3, "max_tokens": 8000},
            orchestration_hints={
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            timeout={"value": 120, "unit": "seconds"},
        )

    def build_design_contracts_node(self) -> Dict[str, Any]:
        """Build the design_contracts node."""
        return self.build_prebuilt_component_node(
            node_id="design_contracts",
            component_name="data_contract_designer",
            name="Data Contract Design",
            description="Design formal data contracts with JSON Schema specifications for each subtask.",
            dependencies=["decompose_task"],
            input_mapping={
                "execution_plan": {"from": "decompose_task.output.execution_plan"},
                "task_context": {"from": "workflow_input.task_clarifier_output.task_specification"},
            },
            consumed_by=["subtask_processing", "assemble"],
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
            timeout={"value": 180, "unit": "seconds"},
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
        """Build the conditional node that runs tool_selector only when there are tools.

        Without tools, the nodes after it map ``selected_tools`` to their default ``[]`` (#275).
        """
        return {
            "node_id": "select_tools_if_available",
            "node_type": "conditional",
            "name": "Select Tools If Available",
            "description": "Run the tool selector only when the run has MCP tools.",
            "dependencies": ["method_recommender"],
            "conditional_config": {
                "condition": "available.tools",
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
            "description": "Process each subtask: recommend method, build prompt, select model. Executes nodes sequentially via data flow dependencies.",
            "dependencies": ["decompose_task", "design_contracts"],
            "loop_config": {
                "condition_type": "for_each",
                "iterate_over": "design_contracts.output.enriched_subtasks",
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
                "max_iterations": 20,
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
            "dependencies": ["decompose_task", "design_contracts", "subtask_processing"],
            "input_mapping": {
                "task_clarifier_output": {"from": "workflow_input.task_clarifier_output"},
                "decomposition": {"from": "decompose_task.output"},
                "contracts": {"from": "design_contracts.output"},
                "subtask_results": {"from": "subtask_processing.output"},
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
            self.build_decompose_task_node(),
            self.build_design_contracts_node(),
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
            "description": "Meta-workflow that turns task_clarifier output into the building blocks of an executable agent workflow: decomposes the task, designs data contracts, then loops over the enriched subtasks; each iteration recommends a method, runs only the matching prompt builder via a switch, and recommends a model; then assembles the workflow definition from these outputs and validates it (function node assemble_workflow). The models and tools it chooses from are the run's available ones.",
            "version": "4.0.0",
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
                                "required": ["is_valid", "errors"],
                                "properties": {
                                    "is_valid": {"type": "boolean"},
                                    "errors": {"type": "array", "items": {"type": "string"}},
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
                "workflow_timeout": {"value": 30, "unit": "minutes"},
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
                "version": "4.0.0",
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


def main() -> None:
    """Main entry point for the script."""
    parser = argparse.ArgumentParser(
        description="Rebuild the workflow builder workflow definition from source files using core components."
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate the generated definition using WorkflowValidator",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the definition without writing to file"
    )
    parser.add_argument("--output", type=str, default=None, help="Specify custom output path")

    args = parser.parse_args()

    # Build the workflow definition
    print("Building workflow builder definition using core components...")
    builder = WorkflowBuilder()
    definition = builder.build_workflow_definition()

    # Validate if requested
    if args.validate:
        print("Validating definition using WorkflowValidator...")
        is_valid, errors = builder.validator.validate(definition)
        if not is_valid:
            print("❌ Validation errors:", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            sys.exit(1)
        print("✅ Validation passed.")

    # Output
    output_path = Path(args.output) if args.output else OUTPUT_PATH

    if args.dry_run:
        print("\n--- Generated Definition ---")
        print(json.dumps(definition, indent=2))
    else:
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(definition, f, indent=2)
        print(f"✅ Workflow builder definition written to: {output_path}")

    # Print summary
    node_count = len(definition["nodes"])
    aggregator_count = sum(1 for n in definition["nodes"] if n["node_type"] == "aggregator")
    loop_count = sum(1 for n in definition["nodes"] if n["node_type"] == "loop")
    group_count = sum(1 for n in definition["nodes"] if n["node_type"] == "group")
    switch_count = sum(1 for n in definition["nodes"] if n["node_type"] == "switch")
    task_count = sum(1 for n in definition["nodes"] if n["node_type"] == "task")

    print("\n📊 Summary:")
    print(f"  Total nodes: {node_count}")
    print(f"  - Task nodes: {task_count}")
    print(f"  - Loop nodes: {loop_count}")
    print(f"  - Group nodes: {group_count}")
    print(f"  - Switch nodes: {switch_count}")
    print(f"  - Aggregator nodes: {aggregator_count}")
    print(f"  Version: {definition['version']}")
    print(f"  Execution strategy: {definition['execution_strategy']}")
    print("\n✨ Key improvements:")
    print("  - Uses SchemaLoader and PromptLoader for all schemas/prompts")
    print("  - File references instead of inline content")
    print("  - Loop over subtasks with loop_body; switch runs only the selected prompt builder")
    print("  - Switch node for conditional routing to prompt builders")
    print("  - WorkflowValidator integration for validation")


if __name__ == "__main__":
    main()
