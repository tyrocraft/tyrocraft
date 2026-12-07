#!/usr/bin/env python3
"""Rebuild the workflow builder workflow definition from source files.

This script dynamically generates the workflow_builder_definition.json by reading
the latest prompts and schemas from their source files. This ensures that the
workflow builder always uses the most up-to-date component definitions.

Single Source of Truth:
- Schemas: agent_framework/schemas/*.json
- Prompts: agent_framework/prompts/**/system.md

Usage:
    python -m agent_framework.scripts.rebuild_workflow_builder
    # or
    python agent_framework/scripts/rebuild_workflow_builder.py

Options:
    --validate    Validate the generated definition against the schema
    --dry-run     Print the definition without writing to file
    --output      Specify custom output path
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

# Resolve paths relative to the agent_framework package
SCRIPT_DIR = Path(__file__).parent.resolve()
PACKAGE_DIR = SCRIPT_DIR.parent
CORE_DIR = PACKAGE_DIR / "core"
SCHEMAS_DIR = PACKAGE_DIR / "schemas"
PROMPTS_DIR = PACKAGE_DIR / "prompts"

# Output path for the workflow builder definition
OUTPUT_PATH = CORE_DIR / "workflow_builder_definition.json"


def load_json_schema(schema_name: str) -> dict:
    """Load a JSON schema from the schemas directory.

    Args:
        schema_name: Name of the schema file (with or without .json extension)

    Returns:
        The loaded schema as a dictionary
    """
    if not schema_name.endswith('.json'):
        schema_name += '.json'

    schema_path = SCHEMAS_DIR / schema_name
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema not found: {schema_path}")

    with open(schema_path, encoding='utf-8') as f:
        return cast(dict, json.load(f))


def load_prompt(component_name: str) -> str:
    """Load a system prompt from the prompts directory.

    Args:
        component_name: Name of the component (e.g., 'task_decomposer')

    Returns:
        The prompt content as a string
    """
    prompt_path = PROMPTS_DIR / component_name / "system.md"
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt not found: {prompt_path}")

    with open(prompt_path, encoding='utf-8') as f:
        return f.read()


def get_schema_reference(schema_name: str) -> dict:
    """Create a file-based schema reference.

    Args:
        schema_name: Name of the schema file

    Returns:
        Schema source reference dictionary
    """
    return {
        "source_type": "file",
        "file_path": f"schemas/{schema_name}"
    }


def get_prompt_reference(component_name: str) -> dict:
    """Create a file-based prompt reference.

    Args:
        component_name: Name of the component

    Returns:
        Prompt source reference dictionary
    """
    return {
        "source_type": "file",
        "file_path": f"prompts/{component_name}/system.md"
    }


def create_inline_prompt(content: str) -> dict:
    """Create an inline prompt source.

    Args:
        content: The prompt content

    Returns:
        Prompt source reference dictionary with inline content
    """
    return {
        "source_type": "inline",
        "inline": content
    }


def create_inline_schema(schema: dict) -> dict:
    """Create an inline schema source.

    Args:
        schema: The schema dictionary

    Returns:
        Schema source reference dictionary with inline content
    """
    return {
        "source_type": "inline",
        "inline": schema
    }


def build_decompose_task_node() -> dict:
    """Build the decompose_task node configuration."""
    return {
        "node_id": "decompose_task",
        "node_type": "task",
        "name": "Task Decomposition",
        "description": "Analyze the clarified task specification to identify optimal subtask boundaries, dependencies, and execution strategy. Determines whether the task requires decomposition and how to structure the workflow.",
        "dependencies": [],
        "input_mapping": {
            "task_description": {
                "from": "workflow_input"
            }
        },
        "output_mapping": {
            "consumed_by": ["design_contracts", "parallel_method_recommendations", "prepare_subtask_contexts"],
            "is_workflow_output": False
        },
        "agent_component": {
            "input_schema": get_schema_reference("task_decomposer_input_schema.json"),
            "output_schema": get_schema_reference("task_decomposer_output_schema.json"),
            "system_prompt": get_prompt_reference("task_decomposer"),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output"],
                "optional_capabilities": ["long_context"],
                "reasoning_depth": "advanced",
                "min_context_window": 32000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "instruction"]
            },
            "execution_config": {
                "temperature": 0.3,
                "max_tokens": 8000
            },
            "max_retries": 3
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        },
        "timeout": {
            "value": 120,
            "unit": "seconds"
        }
    }


def build_design_contracts_node() -> dict:
    """Build the design_contracts node configuration."""
    return {
        "node_id": "design_contracts",
        "node_type": "task",
        "name": "Data Contract Design",
        "description": "Design formal data contracts with JSON Schema specifications for each subtask, defining input sources, output schemas, and data flow dependencies between subtasks.",
        "dependencies": ["decompose_task"],
        "input_mapping": {
            "execution_plan": {
                "from": "decompose_task.output.execution_plan"
            },
            "task_context": {
                "from": "workflow_input.task_specification"
            }
        },
        "output_mapping": {
            "consumed_by": ["parallel_model_recommendations", "assemble_workflow"],
            "is_workflow_output": False
        },
        "agent_component": {
            "input_schema": get_schema_reference("data_contract_designer_input_schema.json"),
            "output_schema": get_schema_reference("data_contract_designer_output_schema.json"),
            "system_prompt": get_prompt_reference("data_contract_designer"),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "advanced",
                "min_context_window": 64000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "code"]
            },
            "execution_config": {
                "temperature": 0.2,
                "max_tokens": 16000
            },
            "max_retries": 3
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        },
        "timeout": {
            "value": 180,
            "unit": "seconds"
        }
    }


def build_prepare_subtask_contexts_node() -> dict:
    """Build the prepare_subtask_contexts aggregator node."""
    return {
        "node_id": "prepare_subtask_contexts",
        "node_type": "aggregator",
        "name": "Prepare Subtask Contexts",
        "description": "Prepare enriched context for each subtask by merging decomposition output with original task context. Uses non-LLM aggregation to structure data for parallel method recommendations.",
        "dependencies": ["decompose_task"],
        "aggregation_config": {
            "strategy": "merge",
            "source_nodes": ["decompose_task"]
        },
        "input_mapping": {
            "decomposition": {
                "from": "decompose_task.output"
            },
            "original_task": {
                "from": "workflow_input.task_specification"
            }
        },
        "output_mapping": {
            "consumed_by": ["parallel_method_recommendations"],
            "is_workflow_output": False
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        }
    }


def build_parallel_method_recommendations_node() -> dict:
    """Build the parallel_method_recommendations loop node."""
    return {
        "node_id": "parallel_method_recommendations",
        "node_type": "loop",
        "name": "Parallel Method Recommendations",
        "description": "Recommend optimal prompt engineering methods for each subtask in parallel, considering task characteristics, operation types, and complexity levels.",
        "dependencies": ["prepare_subtask_contexts"],
        "loop_config": {
            "condition_type": "for_each",
            "iterate_over": "decompose_task.output.execution_plan.subtasks",
            "max_iterations": 20,
            "accumulate_results": True
        },
        "input_mapping": {
            "subtask_specification": {
                "from": "decompose_task.output.execution_plan.subtasks"
            },
            "metadata": {
                "from": "workflow_input.metadata",
                "optional": True
            }
        },
        "output_mapping": {
            "consumed_by": ["aggregate_method_recommendations"],
            "is_workflow_output": False
        },
        "agent_component": {
            "input_schema": get_schema_reference("method_recommender_input_schema.json"),
            "output_schema": get_schema_reference("method_recommender_output_schema.json"),
            "system_prompt": get_prompt_reference("method_recommender"),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "intermediate",
                "structured_output": "json_schema",
                "domain_tags": ["reasoning"]
            },
            "execution_config": {
                "temperature": 0.4,
                "max_tokens": 4000
            },
            "max_retries": 2
        },
        "orchestration_hints": {
            "can_fail_gracefully": True,
            "critical_for_success": True,
            "parallel_candidate": True
        },
        "timeout": {
            "value": 60,
            "unit": "seconds"
        }
    }


def build_aggregate_method_recommendations_node() -> dict:
    """Build the aggregate_method_recommendations aggregator node."""
    return {
        "node_id": "aggregate_method_recommendations",
        "node_type": "aggregator",
        "name": "Aggregate Method Recommendations",
        "description": "Combine all method recommendations from parallel execution into a unified collection. Uses non-LLM concat strategy for efficient data aggregation.",
        "dependencies": ["parallel_method_recommendations"],
        "aggregation_config": {
            "strategy": "concat",
            "source_nodes": ["parallel_method_recommendations"]
        },
        "input_mapping": {
            "method_recommendations": {
                "from": "parallel_method_recommendations.output"
            }
        },
        "output_mapping": {
            "consumed_by": ["parallel_prompt_building", "assemble_workflow"],
            "is_workflow_output": False
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        }
    }


def build_parallel_model_recommendations_node() -> dict:
    """Build the parallel_model_recommendations loop node."""
    return {
        "node_id": "parallel_model_recommendations",
        "node_type": "loop",
        "name": "Parallel Model Recommendations",
        "description": "Select optimal models for each subtask in parallel based on capability requirements, context needs, and performance characteristics from the data contracts.",
        "dependencies": ["design_contracts", "aggregate_method_recommendations"],
        "loop_config": {
            "condition_type": "for_each",
            "iterate_over": "design_contracts.output.enriched_subtasks",
            "max_iterations": 20,
            "accumulate_results": True
        },
        "input_mapping": {
            "subtask_id": {
                "from": "design_contracts.output.enriched_subtasks"
            },
            "orchestration_requirements": {
                "from": "aggregate_method_recommendations.output"
            },
            "available_models": {
                "from": "workflow_input",
                "optional": True,
                "default": []
            }
        },
        "output_mapping": {
            "consumed_by": ["aggregate_model_recommendations"],
            "is_workflow_output": False
        },
        "agent_component": {
            "input_schema": get_schema_reference("model_recommender_input_schema.json"),
            "output_schema": get_schema_reference("model_recommender_output_schema.json"),
            "system_prompt": get_prompt_reference("model_recommender"),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "intermediate",
                "structured_output": "json_schema"
            },
            "execution_config": {
                "temperature": 0.3,
                "max_tokens": 4000
            },
            "max_retries": 2
        },
        "orchestration_hints": {
            "can_fail_gracefully": True,
            "critical_for_success": True,
            "parallel_candidate": True
        },
        "timeout": {
            "value": 60,
            "unit": "seconds"
        }
    }


def build_aggregate_model_recommendations_node() -> dict:
    """Build the aggregate_model_recommendations aggregator node."""
    return {
        "node_id": "aggregate_model_recommendations",
        "node_type": "aggregator",
        "name": "Aggregate Model Recommendations",
        "description": "Combine all model recommendations from parallel execution into a unified collection. Uses non-LLM concat strategy for efficient data aggregation.",
        "dependencies": ["parallel_model_recommendations"],
        "aggregation_config": {
            "strategy": "concat",
            "source_nodes": ["parallel_model_recommendations"]
        },
        "input_mapping": {
            "model_recommendations": {
                "from": "parallel_model_recommendations.output"
            }
        },
        "output_mapping": {
            "consumed_by": ["assemble_workflow"],
            "is_workflow_output": False
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        }
    }


def get_prompt_builder_system_prompt() -> str:
    """Get the system prompt for the prompt builder node."""
    return """You are a prompt engineering expert. Build a complete, high-quality system prompt for the given subtask using the recommended prompt engineering method.

## Your Task

Create a system prompt that:
1. Follows the recommended method's structure (RICE, CREATE, CoT, Few-Shot, RTF, Zero-Shot, or ReAct)
2. Incorporates the data contract's input/output schema requirements
3. Addresses the task context including domain, audience, and constraints
4. Is self-contained and executable without external references

## Method-Specific Guidelines

- RICE: Include Role, Instructions, Context, Examples sections
- CREATE: Include Character, Request, Examples, Adjustments, Type, Extras
- Chain-of-Thought: Include step-by-step reasoning instructions
- Few-Shot: Include 2-3 representative examples
- RTF: Include concise Role, Task, Format sections
- Zero-Shot: Provide clear, direct instructions
- ReAct: Include Thought-Action-Observation cycle instructions

## Output

Return JSON with the complete system prompt and metadata about the method used.

## Critical Rules

1. Output ONLY valid JSON
2. Prompt must be comprehensive and production-ready
3. Include schema guidance for structured outputs
4. Address edge cases and error handling in the prompt"""


def build_parallel_prompt_building_node() -> dict:
    """Build the parallel_prompt_building loop node."""
    prompt_builder_input_schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["method_recommendation", "data_contract"],
        "properties": {
            "method_recommendation": {
                "type": "object",
                "description": "Recommended prompt method with implementation guidance"
            },
            "data_contract": {
                "type": "object",
                "description": "Data contract with input/output schemas"
            },
            "task_context": {
                "type": "object",
                "description": "Original task context including domain, audience, and constraints"
            }
        }
    }

    prompt_builder_output_schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["subtask_id", "system_prompt", "prompt_metadata"],
        "properties": {
            "subtask_id": {
                "type": "string",
                "description": "Identifier for the subtask"
            },
            "system_prompt": {
                "type": "string",
                "description": "Complete system prompt built using the recommended method",
                "minLength": 100
            },
            "prompt_metadata": {
                "type": "object",
                "properties": {
                    "method_used": {
                        "type": "string",
                        "description": "Prompt engineering method applied"
                    },
                    "token_estimate": {
                        "type": "integer",
                        "description": "Estimated token count for the prompt"
                    },
                    "components_included": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Method components included in prompt"
                    }
                }
            }
        }
    }

    return {
        "node_id": "parallel_prompt_building",
        "node_type": "loop",
        "name": "Parallel Prompt Building",
        "description": "Build optimized system prompts for each subtask using the recommended prompt engineering methods. Executes in parallel for efficiency.",
        "dependencies": ["aggregate_method_recommendations", "design_contracts"],
        "loop_config": {
            "condition_type": "for_each",
            "iterate_over": "aggregate_method_recommendations.output",
            "max_iterations": 20,
            "accumulate_results": True
        },
        "input_mapping": {
            "method_recommendation": {
                "from": "aggregate_method_recommendations.output"
            },
            "data_contract": {
                "from": "design_contracts.output.data_contracts"
            },
            "task_context": {
                "from": "workflow_input.task_specification.context",
                "optional": True
            }
        },
        "output_mapping": {
            "consumed_by": ["aggregate_prompts"],
            "is_workflow_output": False
        },
        "agent_component": {
            "input_schema": create_inline_schema(prompt_builder_input_schema),
            "output_schema": create_inline_schema(prompt_builder_output_schema),
            "system_prompt": create_inline_prompt(get_prompt_builder_system_prompt()),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output", "creative_writing"],
                "reasoning_depth": "advanced",
                "structured_output": "json_schema",
                "domain_tags": ["instruction", "creative"]
            },
            "execution_config": {
                "temperature": 0.5,
                "max_tokens": 8000
            },
            "max_retries": 2
        },
        "orchestration_hints": {
            "can_fail_gracefully": True,
            "critical_for_success": True,
            "parallel_candidate": True
        },
        "timeout": {
            "value": 90,
            "unit": "seconds"
        }
    }


def build_aggregate_prompts_node() -> dict:
    """Build the aggregate_prompts aggregator node."""
    return {
        "node_id": "aggregate_prompts",
        "node_type": "aggregator",
        "name": "Aggregate Built Prompts",
        "description": "Combine all built prompts from parallel execution into a unified collection. Uses non-LLM concat strategy for efficient data aggregation.",
        "dependencies": ["parallel_prompt_building"],
        "aggregation_config": {
            "strategy": "concat",
            "source_nodes": ["parallel_prompt_building"]
        },
        "input_mapping": {
            "built_prompts": {
                "from": "parallel_prompt_building.output"
            }
        },
        "output_mapping": {
            "consumed_by": ["assemble_workflow"],
            "is_workflow_output": False
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        }
    }


def get_workflow_assembler_system_prompt() -> str:
    """Get the system prompt for the workflow assembler node."""
    return """You are a workflow assembly specialist. Combine all provided components into a complete, production-ready workflow definition following the workflow_definition_schema.json structure.

## Your Task

Assemble a workflow definition that:
1. Uses the execution strategy from decomposition (sequential, parallel, or dag)
2. Creates workflow nodes for each subtask with proper AgentComponent configurations
3. Wires up input/output mappings based on data contracts
4. Applies built prompts as system_prompt with source_type 'inline'
5. Configures model requirements from model recommendations
6. Sets appropriate orchestration hints and error handling
7. Generates a unique workflow_id from the original task name

## Assembly Rules

1. Each subtask becomes a workflow node with node_type 'task'
2. Dependencies from decomposition map to node dependencies
3. Data contract sources map to input_mapping with proper 'from' paths
4. Data contract consumers map to output_mapping consumed_by arrays
5. The final subtask(s) should have is_workflow_output: true
6. Use model recommendations for model_requirements and execution_config
7. Include aggregator nodes for parallel result collection

## Workflow Structure Requirements

- workflow_id: snake_case, derived from task_name
- workflow_name: Human-readable from original task
- version: Start at 1.0.0
- execution_strategy: Use type from decomposition
- workflow_input: Schema from data contracts user_input_format
- workflow_output: Schema from final subtask output contract
- nodes: One per subtask plus any needed aggregators
- global_config: Reasonable defaults for error handling and timeouts

## Output Format

Return a complete workflow definition JSON following the schema.

## Critical Rules

1. Output ONLY valid JSON - no explanations or markdown
2. Ensure all node dependencies reference valid node IDs
3. Verify data flow has no orphaned outputs or missing inputs
4. Include proper orchestration_hints for each node
5. Set timeout values appropriate to task complexity
6. Use inline source_type for all prompts (prompts are pre-built)
7. Reference file schemas when available, inline otherwise"""


def build_assemble_workflow_node() -> dict:
    """Build the assemble_workflow node configuration."""
    assembler_input_schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["decomposition", "data_contracts", "method_recommendations", "model_recommendations", "built_prompts", "original_task"],
        "properties": {
            "decomposition": {
                "type": "object",
                "description": "Task decomposition with subtasks and dependencies"
            },
            "data_contracts": {
                "type": "object",
                "description": "Data contracts with schemas for each subtask"
            },
            "method_recommendations": {
                "type": "array",
                "description": "Prompt method recommendations for each subtask"
            },
            "model_recommendations": {
                "type": "array",
                "description": "Model selections for each subtask"
            },
            "built_prompts": {
                "type": "array",
                "description": "Built system prompts for each subtask"
            },
            "original_task": {
                "type": "object",
                "description": "Original clarified task specification"
            },
            "clarification_metadata": {
                "type": "object",
                "description": "Metadata from task clarification"
            }
        }
    }

    return {
        "node_id": "assemble_workflow",
        "node_type": "task",
        "name": "Workflow Assembly",
        "description": "Assemble all components into a complete workflow definition: decomposition structure, data contracts, method recommendations, model selections, and built prompts into a validated workflow specification.",
        "dependencies": ["decompose_task", "design_contracts", "aggregate_method_recommendations", "aggregate_model_recommendations", "aggregate_prompts"],
        "input_mapping": {
            "decomposition": {
                "from": "decompose_task.output"
            },
            "data_contracts": {
                "from": "design_contracts.output"
            },
            "method_recommendations": {
                "from": "aggregate_method_recommendations.output"
            },
            "model_recommendations": {
                "from": "aggregate_model_recommendations.output"
            },
            "built_prompts": {
                "from": "aggregate_prompts.output"
            },
            "original_task": {
                "from": "workflow_input.task_specification"
            },
            "clarification_metadata": {
                "from": "workflow_input.metadata"
            }
        },
        "output_mapping": {
            "consumed_by": ["validate_workflow"],
            "is_workflow_output": False
        },
        "agent_component": {
            "input_schema": create_inline_schema(assembler_input_schema),
            "output_schema": get_schema_reference("workflow_definition_schema.json"),
            "system_prompt": create_inline_prompt(get_workflow_assembler_system_prompt()),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output", "long_context"],
                "reasoning_depth": "advanced",
                "min_context_window": 128000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "code", "instruction"]
            },
            "execution_config": {
                "temperature": 0.2,
                "max_tokens": 32000
            },
            "max_retries": 3
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        },
        "timeout": {
            "value": 300,
            "unit": "seconds"
        }
    }


def get_workflow_validator_system_prompt() -> str:
    """Get the system prompt for the workflow validator node."""
    return """You are a workflow validation specialist. Thoroughly validate the assembled workflow definition for correctness, completeness, and adherence to best practices.

## Validation Checks

Perform the following validation checks:

### Structure Validation
1. Required fields present (workflow_id, workflow_name, version, execution_strategy, nodes, etc.)
2. Valid execution_strategy value (sequential, parallel, dag, single_task)
3. At least one node defined
4. All node_ids are unique and follow naming conventions

### Dependency Validation
1. No circular dependencies between nodes
2. All dependency references point to existing nodes
3. Dependencies are consistent with execution_strategy
4. No orphaned nodes (except entry points)

### Data Flow Validation
1. All input_mapping 'from' paths reference valid sources
2. All workflow_input references are consistent with workflow_input schema
3. All node output references use correct 'node_id.output.field' format
4. At least one node has is_workflow_output: true
5. No orphaned outputs (outputs not consumed and not marked as workflow_output)

### Schema Validation
1. All schema references are valid (file paths or inline schemas)
2. Input schemas match upstream output schemas
3. Workflow input/output schemas are complete

### Agent Component Validation
1. All task nodes have agent_component configuration
2. Required agent_component fields present (input_schema, output_schema, system_prompt, model_requirements)
3. System prompts are non-empty
4. model_requirements specify required_capabilities

### Best Practices
1. Appropriate timeouts set for complex nodes
2. Error handling configured appropriately
3. orchestration_hints set for critical nodes
4. No overly large max_tokens settings
5. Temperature appropriate for task types

## Output

Return the workflow definition (correcting minor issues if needed) along with a validation report.

If you make corrections, document them in the warnings array.

## Critical Rules

1. Output ONLY valid JSON
2. If major errors found, set is_valid to false
3. Always return the workflow_definition (original or corrected)
4. Quality score should reflect overall workflow quality
5. List all checks performed for transparency"""


def build_validate_workflow_node() -> dict:
    """Build the validate_workflow node configuration."""
    validator_input_schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["workflow"],
        "properties": {
            "workflow": {
                "type": "object",
                "description": "Assembled workflow definition to validate"
            }
        }
    }

    validator_output_schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["workflow_definition", "validation_result"],
        "properties": {
            "workflow_definition": {
                "type": "object",
                "description": "The validated (and potentially corrected) workflow definition"
            },
            "validation_result": {
                "type": "object",
                "required": ["is_valid", "errors", "warnings", "quality_score"],
                "properties": {
                    "is_valid": {
                        "type": "boolean",
                        "description": "Whether the workflow passes all validation checks"
                    },
                    "errors": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string"},
                                "message": {"type": "string"},
                                "location": {"type": "string"},
                                "suggestion": {"type": "string"}
                            }
                        },
                        "description": "Critical errors that must be fixed"
                    },
                    "warnings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string"},
                                "message": {"type": "string"},
                                "location": {"type": "string"}
                            }
                        },
                        "description": "Non-critical issues or improvement suggestions"
                    },
                    "quality_score": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                        "description": "Overall quality score (100 = excellent)"
                    },
                    "checks_performed": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of validation checks performed"
                    }
                }
            }
        }
    }

    return {
        "node_id": "validate_workflow",
        "node_type": "task",
        "name": "Workflow Validation",
        "description": "Validate the assembled workflow definition for correctness, completeness, and best practices. Ensures the workflow is ready for execution.",
        "dependencies": ["assemble_workflow"],
        "input_mapping": {
            "workflow": {
                "from": "assemble_workflow.output"
            }
        },
        "output_mapping": {
            "consumed_by": [],
            "is_workflow_output": True,
            "workflow_output_field": "validated_workflow"
        },
        "agent_component": {
            "input_schema": create_inline_schema(validator_input_schema),
            "output_schema": create_inline_schema(validator_output_schema),
            "system_prompt": create_inline_prompt(get_workflow_validator_system_prompt()),
            "model_requirements": {
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "advanced",
                "min_context_window": 128000,
                "structured_output": "json_schema",
                "domain_tags": ["reasoning", "code"]
            },
            "execution_config": {
                "temperature": 0.1,
                "max_tokens": 40000
            },
            "max_retries": 2
        },
        "orchestration_hints": {
            "can_fail_gracefully": False,
            "critical_for_success": True,
            "parallel_candidate": False
        },
        "timeout": {
            "value": 180,
            "unit": "seconds"
        }
    }


def build_workflow_builder_definition() -> dict:
    """Build the complete workflow builder definition.

    This function dynamically constructs the workflow definition by:
    1. Building each node configuration with proper schema/prompt references
    2. Assembling the complete workflow structure
    3. Including all necessary metadata and configuration

    Returns:
        Complete workflow builder definition dictionary
    """
    nodes = [
        build_decompose_task_node(),
        build_design_contracts_node(),
        build_prepare_subtask_contexts_node(),
        build_parallel_method_recommendations_node(),
        build_aggregate_method_recommendations_node(),
        build_parallel_model_recommendations_node(),
        build_aggregate_model_recommendations_node(),
        build_parallel_prompt_building_node(),
        build_aggregate_prompts_node(),
        build_assemble_workflow_node(),
        build_validate_workflow_node()
    ]

    definition = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "workflow_id": "workflow_builder",
        "workflow_name": "Workflow Builder",
        "description": "A comprehensive meta-workflow that transforms task_clarifier output into complete, executable agent workflows. Leverages parallel processing with non-LLM aggregation nodes for efficient workflow assembly, using file-based schemas and prompts for maintainability.",
        "version": "1.0.0",
        "execution_strategy": "dag",
        "workflow_input": get_schema_reference("task_clarifier_output_schema.json"),
        "workflow_output": {
            "schema": get_schema_reference("workflow_definition_schema.json"),
            "source_nodes": ["validate_workflow"],
            "description": "Complete, validated workflow definition ready for execution"
        },
        "nodes": nodes,
        "global_config": {
            "default_model_requirements": {
                "required_capabilities": ["reasoning", "json_output"],
                "reasoning_depth": "intermediate",
                "structured_output": "json_schema"
            },
            "default_execution_config": {
                "temperature": 0.3,
                "max_tokens": 8000
            },
            "default_error_handling": {
                "strategy": "retry",
                "max_retries": 3
            },
            "max_parallel_nodes": 10,
            "workflow_timeout": {
                "value": 30,
                "unit": "minutes"
            },
            "preserve_intermediate_outputs": True
        },
        "inherited_constraints": {
            "domain": "workflow-engineering",
            "tone": "technical",
            "audience": "system",
            "token_budget": "generous",
            "error_tolerance": "low",
            "other_constraints": [
                "All generated workflows must be valid against workflow_definition_schema.json",
                "Prefer deterministic outputs where possible",
                "Include comprehensive error handling in generated workflows",
                "Use file-based schema references when available for maintainability"
            ]
        },
        "validation": {
            "validate_data_flow": True,
            "validate_dependencies": True,
            "validate_schemas": True
        },
        "metadata": {
            "workflow_id": "workflow_builder",
            "workflow_name": "Workflow Builder",
            "version": "1.0.0",
            "environment": "production",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "generated_by": "rebuild_workflow_builder.py",
            "tags": ["meta-workflow", "workflow-generation", "orchestration", "production-ready"]
        },
        "tags": ["meta-workflow", "workflow-builder", "dag", "aggregation", "parallel"]
    }

    return definition


def validate_definition(definition: dict) -> tuple[bool, list[str]]:
    """Validate the generated workflow definition.

    Args:
        definition: The workflow definition to validate

    Returns:
        Tuple of (is_valid, list of error messages)
    """
    errors = []

    # Check required fields
    required_fields = ["workflow_id", "workflow_name", "version", "execution_strategy", "nodes"]
    for field in required_fields:
        if field not in definition:
            errors.append(f"Missing required field: {field}")

    # Check nodes
    if "nodes" in definition:
        node_ids = set()
        for node in definition["nodes"]:
            if "node_id" not in node:
                errors.append("Node missing node_id")
            else:
                if node["node_id"] in node_ids:
                    errors.append(f"Duplicate node_id: {node['node_id']}")
                node_ids.add(node["node_id"])

            if "node_type" not in node:
                errors.append(f"Node {node.get('node_id', 'unknown')} missing node_type")

        # Check dependencies reference valid nodes
        for node in definition["nodes"]:
            for dep in node.get("dependencies", []):
                if dep not in node_ids:
                    errors.append(f"Node {node['node_id']} has invalid dependency: {dep}")

    # Check workflow input/output
    if "workflow_input" not in definition:
        errors.append("Missing workflow_input")
    if "workflow_output" not in definition:
        errors.append("Missing workflow_output")

    # Check at least one node has workflow output
    has_output = False
    for node in definition.get("nodes", []):
        if node.get("output_mapping", {}).get("is_workflow_output", False):
            has_output = True
            break

    if not has_output:
        errors.append("No node marked as workflow output")

    return len(errors) == 0, errors


def verify_source_files() -> tuple[bool, list[str]]:
    """Verify that all required source files exist.

    Returns:
        Tuple of (all_exist, list of missing files)
    """
    missing = []

    # Required schemas
    required_schemas = [
        "task_clarifier_output_schema.json",
        "task_decomposer_input_schema.json",
        "task_decomposer_output_schema.json",
        "data_contract_designer_input_schema.json",
        "data_contract_designer_output_schema.json",
        "method_recommender_input_schema.json",
        "method_recommender_output_schema.json",
        "model_recommender_input_schema.json",
        "model_recommender_output_schema.json",
        "workflow_definition_schema.json"
    ]

    for schema in required_schemas:
        if not (SCHEMAS_DIR / schema).exists():
            missing.append(f"Schema: {schema}")

    # Required prompts
    required_prompts = [
        "task_decomposer",
        "data_contract_designer",
        "method_recommender",
        "model_recommender"
    ]

    for prompt in required_prompts:
        if not (PROMPTS_DIR / prompt / "system.md").exists():
            missing.append(f"Prompt: {prompt}/system.md")

    return len(missing) == 0, missing


def main() -> None:
    """Main entry point for the script."""
    parser = argparse.ArgumentParser(
        description="Rebuild the workflow builder workflow definition from source files."
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate the generated definition against the schema"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the definition without writing to file"
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Specify custom output path"
    )
    parser.add_argument(
        "--check-sources",
        action="store_true",
        help="Only check if all source files exist"
    )

    args = parser.parse_args()

    # Check source files
    sources_exist, missing_files = verify_source_files()
    if not sources_exist:
        print("Error: Missing source files:", file=sys.stderr)
        for f in missing_files:
            print(f"  - {f}", file=sys.stderr)
        sys.exit(1)

    if args.check_sources:
        print("All source files exist.")
        sys.exit(0)

    # Build the definition
    print("Building workflow builder definition...")
    definition = build_workflow_builder_definition()

    # Validate if requested
    if args.validate:
        print("Validating definition...")
        is_valid, errors = validate_definition(definition)
        if not is_valid:
            print("Validation errors:", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            sys.exit(1)
        print("Validation passed.")

    # Output
    output_path = Path(args.output) if args.output else OUTPUT_PATH

    if args.dry_run:
        print("\n--- Generated Definition ---")
        print(json.dumps(definition, indent=2))
    else:
        with open(output_path, 'w', encoding='utf-8') as output_file:
            json.dump(definition, output_file, indent=2)
        print(f"Workflow builder definition written to: {output_path}")

    # Print summary
    node_count = len(definition["nodes"])
    aggregator_count = sum(1 for n in definition["nodes"] if n["node_type"] == "aggregator")
    loop_count = sum(1 for n in definition["nodes"] if n["node_type"] == "loop")
    task_count = sum(1 for n in definition["nodes"] if n["node_type"] == "task")

    print("\nSummary:")
    print(f"  Total nodes: {node_count}")
    print(f"  - Task nodes: {task_count}")
    print(f"  - Loop nodes: {loop_count}")
    print(f"  - Aggregator nodes: {aggregator_count}")
    print(f"  Version: {definition['version']}")
    print(f"  Execution strategy: {definition['execution_strategy']}")


if __name__ == "__main__":
    main()
