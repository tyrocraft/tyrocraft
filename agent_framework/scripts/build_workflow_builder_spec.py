#!/usr/bin/env python3
"""Build script for generating workflow_builder.json specification.

This script builds the workflow specification programmatically using the
existing core components (SchemaManager and PromptLoader) instead of
using templates with embed markers.

The workflow structure is defined as code, following convention over
configuration principles. This maintains a single source of truth where
schemas and prompts define the components.

Usage:
    python build_workflow_builder_spec.py [--output OUTPUT] [--validate]

Options:
    --output, -o     Output file path (default: dist/workflow_builder.json)
    --validate, -v   Validate the generated workflow after building
    --dry-run        Show what would be generated without writing output
    --verbose        Print detailed information during build
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List

# Add core directory to path for direct module imports
CORE_DIR = Path(__file__).parent.parent / "core"
sys.path.insert(0, str(CORE_DIR))

# Import directly from module files to avoid triggering __init__.py
import schema_manager
import prompt_loader

SchemaManager = schema_manager.SchemaManager
load_prompt = prompt_loader.load_prompt
set_prompt_directory = prompt_loader.set_prompt_directory


# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Base paths
SCRIPT_DIR = Path(__file__).parent
AGENT_FRAMEWORK_DIR = SCRIPT_DIR.parent
SCHEMAS_DIR = AGENT_FRAMEWORK_DIR / "schemas"
PROMPTS_DIR = AGENT_FRAMEWORK_DIR / "prompts"
DIST_DIR = AGENT_FRAMEWORK_DIR / "dist"


class BuildError(Exception):
    """Error during build process."""
    pass


def create_workflow_structure() -> Dict[str, Any]:
    """Create the workflow structure definition programmatically.

    This defines the workflow structure as code instead of using a template file.
    The structure follows the workflow schema and defines all subtasks.

    Returns:
        Workflow structure definition (schemas and prompts will be embedded later)
    """
    return {
        "workflow_id": "workflow-builder",
        "name": "Workflow Builder Meta-Workflow",
        "description": "Meta-workflow that generates agent workflow specifications from clarified task descriptions. This workflow is executed by the Universal Executor to produce new workflow definitions for agent tasks.",
        "version": "1.0.0",
        "execution_mode": "sequential",

        # Input schema for the meta-workflow
        "input_schema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["task_description", "user_context"],
            "properties": {
                "task_description": {
                    "type": "string",
                    "minLength": 20,
                    "maxLength": 5000,
                    "description": "Clarified and detailed task description from user"
                },
                "user_context": {
                    "type": "object",
                    "description": "Additional context about the user's requirements",
                    "properties": {
                        "domain": {"type": "string"},
                        "constraints": {"type": "array", "items": {"type": "string"}},
                        "preferences": {"type": "object"},
                        "examples": {"type": "array"}
                    }
                },
                "available_models": {
                    "type": "array",
                    "description": "Available models for the generated workflow"
                }
            }
        },

        # Output schema for the meta-workflow
        "output_schema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["generated_workflow", "execution_plan", "metadata"],
            "properties": {
                "generated_workflow": {"type": "object"},
                "execution_plan": {"type": "object"},
                "metadata": {"type": "object"}
            }
        },

        # Subtasks definition (will be filled with schemas and prompts)
        "subtasks": [
            {
                "subtask_id": "decompose_task",
                "name": "Task Decomposition",
                "description": "Analyze the task and decompose it into subtasks with dependencies",
                "component": {
                    "component_name": "task_decomposer",
                    "component_type": "custom",
                    "config": {
                        "max_retries": 3,
                        "temperature": 0.3
                    }
                },
                "input_mapping": {
                    "task_description": "$.workflow_input.task_description",
                    "user_context": "$.workflow_input.user_context"
                },
                "retry_config": {
                    "max_attempts": 3,
                    "backoff_multiplier": 2.0,
                    "initial_delay_ms": 1000
                }
            },
            {
                "subtask_id": "design_contracts",
                "name": "Data Contract Design",
                "description": "Design input/output data contracts for each subtask",
                "component": {
                    "component_name": "data_contract_designer",
                    "component_type": "custom",
                    "config": {
                        "max_retries": 3,
                        "temperature": 0.2
                    }
                },
                "input_mapping": {
                    "decomposition": "$.results.decompose_task",
                    "user_context": "$.workflow_input.user_context"
                },
                "depends_on": ["decompose_task"]
            },
            {
                "subtask_id": "recommend_methods",
                "name": "Method Recommendation",
                "description": "Recommend optimal prompting methods for each subtask",
                "component": {
                    "component_name": "method_recommender",
                    "component_type": "custom",
                    "config": {
                        "max_retries": 3,
                        "temperature": 0.3
                    }
                },
                "input_mapping": {
                    "subtask": "$.results.decompose_task.decomposition_analysis",
                    "contracts": "$.results.design_contracts"
                },
                "depends_on": ["decompose_task", "design_contracts"]
            },
            {
                "subtask_id": "recommend_models",
                "name": "Model Recommendation",
                "description": "Select optimal models for each subtask based on requirements",
                "component": {
                    "component_name": "model_recommender",
                    "component_type": "custom",
                    "config": {
                        "max_retries": 3,
                        "temperature": 0.2
                    }
                },
                "input_mapping": {
                    "subtask": "$.results.decompose_task.decomposition_analysis",
                    "method": "$.results.recommend_methods",
                    "available_models": "$.workflow_input.available_models"
                },
                "depends_on": ["recommend_methods"]
            },
            {
                "subtask_id": "build_prompts",
                "name": "Prompt Construction",
                "description": "Build prompts for each subtask using recommended methods",
                "component": {
                    "component_name": "dynamic_prompt_builder",
                    "component_type": "custom",
                    "config": {
                        "max_retries": 3,
                        "temperature": 0.4
                    }
                },
                "input_mapping": {
                    "subtask": "$.results.decompose_task.decomposition_analysis",
                    "method": "$.results.recommend_methods",
                    "contract": "$.results.design_contracts",
                    "model_info": "$.results.recommend_models"
                },
                "depends_on": ["design_contracts", "recommend_methods", "recommend_models"]
            },
            {
                "subtask_id": "assemble_workflow",
                "name": "Workflow Assembly",
                "description": "Assemble all components into a complete workflow definition",
                "component": {
                    "component_name": "workflow_assembler",
                    "component_type": "custom",
                    "config": {
                        "max_retries": 3,
                        "temperature": 0.2
                    }
                },
                "input_mapping": {
                    "decomposition": "$.results.decompose_task",
                    "contracts": "$.results.design_contracts",
                    "methods": "$.results.recommend_methods",
                    "models": "$.results.recommend_models",
                    "prompts": "$.results.build_prompts",
                    "original_task": "$.workflow_input.task_description",
                    "user_context": "$.workflow_input.user_context"
                },
                "depends_on": ["build_prompts"],
                "is_final": True
            }
        ],

        "result_aggregation": {
            "strategy": "custom",
            "custom_expression": "{ generated_workflow: $.results.assemble_workflow, execution_plan: { decomposition: $.results.decompose_task, methods: $.results.recommend_methods, models: $.results.recommend_models }, metadata: { generated_at: now(), subtask_count: len($.results.decompose_task.subtasks) } }"
        },

        "global_config": {
            "default_retry_config": {
                "max_attempts": 3,
                "backoff_multiplier": 2.0,
                "initial_delay_ms": 1000
            },
            "default_timeout_config": {
                "execution_timeout_ms": 180000,
                "llm_timeout_ms": 60000
            },
            "default_error_handling": {
                "strategy": "retry",
                "continue_on_failure": False,
                "escalate_after_retries": True
            },
            "max_parallel_subtasks": 3,
            "total_timeout_ms": 600000,
            "token_budget": 20000,
            "inherited_constraints": {
                "domain": None,
                "tone": "technical",
                "audience": "developers",
                "token_budget": "moderate",
                "error_tolerance": "low",
                "other_constraints": [
                    "Generated workflows must be executable by Universal Executor",
                    "All schemas must be valid JSON Schema Draft-07",
                    "Prompts must be token-efficient"
                ]
            }
        },

        "metadata": {
            "workflow_name": "Workflow Builder",
            "workflow_id": "workflow-builder-v1",
            "version": "1.0.0",
            "environment": "production",
            "tags": ["meta-workflow", "builder", "generator"]
        }
    }


def embed_component_schemas_and_prompts(
    workflow: Dict[str, Any],
    schema_manager: SchemaManager
) -> Dict[str, Any]:
    """Embed schemas and prompts into component definitions.

    For each subtask component, this function:
    1. Loads the input/output schemas using SchemaManager
    2. Loads the system prompt using PromptLoader
    3. Embeds them into the component definition

    Args:
        workflow: Workflow structure to process
        schema_manager: SchemaManager instance for loading schemas

    Returns:
        Workflow with embedded schemas and prompts

    Raises:
        BuildError: If schemas or prompts cannot be loaded
    """
    # Define schema mapping for standard components
    # Format: component_name -> (input_schema_name, output_schema_name)
    schema_mapping = {
        "task_decomposer": ("task_decomposer_input_schema", "task_decomposer_output_schema"),
        "data_contract_designer": ("data_contract_designer_input_schema", "data_contract_designer_output_schema"),
        "method_recommender": ("prompt_method_recommender_input_schema", "prompt_method_recommender_output_schema"),
        "model_recommender": ("model_recommender_input_schema", "model_recommender_output_schema"),
    }

    # Inline schemas for dynamic components (not following standard naming)
    inline_schemas = {
        "dynamic_prompt_builder": {
            "input_schema": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["subtask", "method", "contract"],
                "properties": {
                    "subtask": {"type": "object"},
                    "method": {"type": "object"},
                    "contract": {"type": "object"},
                    "model_info": {"type": "object"}
                }
            },
            "output_schema": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["system_prompt", "input_schema", "output_schema"],
                "properties": {
                    "system_prompt": {"type": "string", "minLength": 100},
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                    "prompt_metadata": {"type": "object"}
                }
            },
            "system_prompt": "You are an expert prompt engineer. Given a subtask specification, recommended prompting method, and data contract, construct an optimal system prompt.\n\nYour prompt should:\n1. Follow the recommended method's structure (RICE, CREATE, Chain-of-Thought, etc.)\n2. Be clear and unambiguous\n3. Include input/output format specifications\n4. Include relevant examples if the method requires them\n5. Be optimized for the target model's capabilities\n\nEnsure the prompt will produce outputs matching the output schema.\n\nReturn the system_prompt as a string, and validated input_schema and output_schema objects."
        },
        "workflow_assembler": {
            "input_schema": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["decomposition", "contracts", "methods", "models", "prompts", "original_task"],
                "properties": {
                    "decomposition": {"type": "object"},
                    "contracts": {"type": "object"},
                    "methods": {"type": "object"},
                    "models": {"type": "object"},
                    "prompts": {"type": "object"},
                    "original_task": {"type": "string"},
                    "user_context": {"type": "object"}
                }
            },
            "output_schema": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["workflow_id", "name", "version", "subtasks"],
                "properties": {
                    "workflow_id": {"type": "string"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "version": {"type": "string"},
                    "execution_mode": {"type": "string"},
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                    "subtasks": {"type": "array"},
                    "result_aggregation": {"type": "object"},
                    "global_config": {"type": "object"},
                    "metadata": {"type": "object"}
                }
            },
            "system_prompt": "You are a workflow assembly expert. Given all the analyzed components, assemble a complete workflow definition.\n\nThe workflow definition must:\n1. Follow the workflow_definition_schema.json structure\n2. Include all subtasks with proper dependencies (depends_on)\n3. Set correct input_mapping using JSONPath expressions\n4. Configure appropriate execution_mode based on dependency graph\n5. Set up result_aggregation for final output\n6. Include proper error handling and retry configuration\n7. Stay within the token budget (20000 tokens max)\n\nEnsure the workflow is:\n- Executable by the Universal Workflow Executor\n- Well-documented with clear descriptions\n- Properly versioned\n\nReturn a complete, valid workflow definition JSON object."
        }
    }

    # Process each subtask
    for subtask in workflow.get("subtasks", []):
        component = subtask.get("component", {})
        component_name = component.get("component_name")

        if not component_name:
            continue

        logger.debug(f"Processing component: {component_name}")

        try:
            # Check if this is an inline schema component
            if component_name in inline_schemas:
                component["input_schema"] = inline_schemas[component_name]["input_schema"]
                component["output_schema"] = inline_schemas[component_name]["output_schema"]
                component["system_prompt"] = inline_schemas[component_name]["system_prompt"]
                logger.info(f"  ✓ Embedded inline schemas for {component_name}")

            # Check if this is a standard component with file-based schemas
            elif component_name in schema_mapping:
                input_schema_name, output_schema_name = schema_mapping[component_name]

                # Load schemas using SchemaManager
                input_schema = schema_manager.get_resolved_schema(input_schema_name)
                output_schema = schema_manager.get_resolved_schema(output_schema_name)

                # Load prompt using PromptLoader
                system_prompt = load_prompt(component_name, "system")

                # Embed into component
                component["input_schema"] = input_schema
                component["output_schema"] = output_schema
                component["system_prompt"] = system_prompt

                logger.info(f"  ✓ Embedded schemas and prompt for {component_name}")

            else:
                raise BuildError(f"Unknown component: {component_name}")

        except FileNotFoundError as e:
            raise BuildError(f"Failed to load resources for {component_name}: {e}")
        except Exception as e:
            raise BuildError(f"Error processing {component_name}: {e}")

    return workflow


def validate_workflow_structure(
    workflow: Dict[str, Any],
    schema_manager: SchemaManager
) -> None:
    """Validate the generated workflow structure.

    Uses SchemaManager to validate against workflow_definition_schema.

    Args:
        workflow: Workflow to validate
        schema_manager: SchemaManager instance for validation

    Raises:
        BuildError: If validation fails
    """
    logger.info("Validating workflow structure...")

    # Check for workflow_definition_schema
    try:
        # Try to load and validate against workflow schema if it exists
        # Use get_resolved_schema to handle $ref resolution
        workflow_schema = schema_manager.get_resolved_schema("workflow_definition_schema")
        is_valid, errors = schema_manager.validate_with_schema(workflow, workflow_schema)

        if not is_valid:
            error_msg = "Workflow validation failed:\n" + "\n".join(f"  - {e}" for e in errors)
            raise BuildError(error_msg)

        logger.info("  ✓ Workflow structure is valid")

    except FileNotFoundError:
        logger.warning("  ⚠ workflow_definition_schema.json not found, skipping schema validation")

        # Perform basic structural validation
        required_fields = ["workflow_id", "name", "version", "subtasks"]
        missing = [f for f in required_fields if f not in workflow]

        if missing:
            raise BuildError(f"Missing required fields: {', '.join(missing)}")

        if not workflow.get("subtasks"):
            raise BuildError("No subtasks defined")

        logger.info("  ✓ Basic structural validation passed")


def build_workflow_spec(
    output_path: Path,
    validate: bool = False,
    dry_run: bool = False,
    verbose: bool = False
) -> Dict[str, Any]:
    """Build the workflow specification using core components.

    This function:
    1. Creates the workflow structure programmatically
    2. Uses SchemaManager to load and embed schemas
    3. Uses PromptLoader to load and embed prompts
    4. Optionally validates using SchemaManager
    5. Writes the final workflow specification

    Args:
        output_path: Path for output file
        validate: Whether to validate the result
        dry_run: If True, don't write output
        verbose: Print detailed information

    Returns:
        The built workflow specification

    Raises:
        BuildError: If build fails
    """
    if verbose:
        logger.setLevel(logging.DEBUG)

    logger.info("Building workflow specification...")

    # Initialize core components
    logger.info("Initializing SchemaManager and PromptLoader...")
    schema_manager = SchemaManager(str(SCHEMAS_DIR))
    set_prompt_directory(str(PROMPTS_DIR))

    # Create workflow structure
    logger.info("Creating workflow structure...")
    workflow = create_workflow_structure()

    # Embed schemas and prompts
    logger.info("Embedding schemas and prompts...")
    workflow = embed_component_schemas_and_prompts(workflow, schema_manager)

    # Validate if requested
    if validate:
        validate_workflow_structure(workflow, schema_manager)

    # Write output
    if not dry_run:
        output_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info(f"Writing output to {output_path}")
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(workflow, f, indent=2, ensure_ascii=False)

        logger.info("✓ Build complete!")
    else:
        logger.info("Dry run - no output written")

    return workflow


def main():
    """Main entry point for the build script."""
    parser = argparse.ArgumentParser(
        description="Build workflow_builder.json using SchemaManager and PromptLoader"
    )
    parser.add_argument(
        "--output", "-o",
        type=Path,
        default=DIST_DIR / "workflow_builder.json",
        help="Output file path"
    )
    parser.add_argument(
        "--validate", "-v",
        action="store_true",
        help="Validate the generated workflow"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be generated without writing"
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print detailed information"
    )

    args = parser.parse_args()

    try:
        build_workflow_spec(
            output_path=args.output,
            validate=args.validate,
            dry_run=args.dry_run,
            verbose=args.verbose
        )
        return 0
    except BuildError as e:
        logger.error(f"✗ {e}")
        return 1
    except Exception as e:
        logger.exception(f"✗ Unexpected error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
