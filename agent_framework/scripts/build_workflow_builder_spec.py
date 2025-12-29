#!/usr/bin/env python3
"""Build script for generating workflow_builder.json with embedded schemas and prompts.

This script processes the workflow builder template and replaces all __embed__
markers with the actual content from referenced files. The result is a
self-contained workflow definition ready for execution.

Usage:
    python build_workflow_builder_spec.py [--output OUTPUT] [--validate]

Options:
    --output, -o     Output file path (default: dist/workflow_builder.json)
    --validate, -v   Validate the generated workflow after building
    --dry-run        Show what would be embedded without writing output
    --verbose        Print detailed information during build
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Base paths
SCRIPT_DIR = Path(__file__).parent
AGENT_FRAMEWORK_DIR = SCRIPT_DIR.parent
TEMPLATES_DIR = AGENT_FRAMEWORK_DIR / "templates"
SCHEMAS_DIR = AGENT_FRAMEWORK_DIR / "schemas"
PROMPTS_DIR = AGENT_FRAMEWORK_DIR / "prompts"
DIST_DIR = AGENT_FRAMEWORK_DIR / "dist"

# Embed marker pattern
EMBED_PATTERN = re.compile(r'^__embed__:(.+)$')


class BuildError(Exception):
    """Error during build process."""
    pass


def load_template(template_path: Path) -> Dict[str, Any]:
    """Load the workflow builder template.

    Args:
        template_path: Path to the template JSON file

    Returns:
        Parsed template as dictionary

    Raises:
        BuildError: If template cannot be loaded
    """
    try:
        with open(template_path, 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        raise BuildError(f"Template not found: {template_path}")
    except json.JSONDecodeError as e:
        raise BuildError(f"Invalid JSON in template: {e}")


def load_schema(schema_path: str) -> Dict[str, Any]:
    """Load and resolve a JSON schema file.

    Args:
        schema_path: Relative path to schema (e.g., "schemas/task_decomposer_input_schema.json")

    Returns:
        Resolved schema as dictionary

    Raises:
        BuildError: If schema cannot be loaded
    """
    # Construct full path
    full_path = AGENT_FRAMEWORK_DIR / schema_path

    if not full_path.exists():
        raise BuildError(f"Schema not found: {full_path}")

    try:
        with open(full_path, 'r') as f:
            schema = json.load(f)

        # Optionally resolve $ref references
        # For now, we return the raw schema - the executor will handle resolution
        return schema
    except json.JSONDecodeError as e:
        raise BuildError(f"Invalid JSON in schema {schema_path}: {e}")


def load_prompt(prompt_path: str) -> str:
    """Load a prompt file.

    Args:
        prompt_path: Relative path to prompt (e.g., "prompts/task_decomposer/system.md")

    Returns:
        Prompt content as string

    Raises:
        BuildError: If prompt cannot be loaded
    """
    full_path = AGENT_FRAMEWORK_DIR / prompt_path

    if not full_path.exists():
        raise BuildError(f"Prompt not found: {full_path}")

    try:
        with open(full_path, 'r') as f:
            return f.read()
    except Exception as e:
        raise BuildError(f"Error reading prompt {prompt_path}: {e}")


def is_embed_marker(value: Any) -> Optional[str]:
    """Check if a value is an embed marker and return the path.

    Args:
        value: Value to check

    Returns:
        Path string if value is an embed marker, None otherwise
    """
    if not isinstance(value, str):
        return None

    match = EMBED_PATTERN.match(value)
    return match.group(1) if match else None


def process_embed_marker(path: str) -> Any:
    """Process an embed marker and return the embedded content.

    Args:
        path: Path from the embed marker

    Returns:
        Embedded content (schema dict or prompt string)

    Raises:
        BuildError: If content cannot be embedded
    """
    if path.endswith('.json'):
        # It's a schema
        return load_schema(path)
    elif path.endswith('.md') or '/prompts/' in path:
        # It's a prompt
        return load_prompt(path)
    else:
        raise BuildError(f"Unknown embed type for path: {path}")


def process_value(value: Any, path: str = "") -> Tuple[Any, List[str]]:
    """Recursively process a value, replacing embed markers.

    Args:
        value: Value to process
        path: Current path for logging

    Returns:
        Tuple of (processed value, list of embedded paths)
    """
    embedded_paths = []

    if isinstance(value, dict):
        result = {}
        for k, v in value.items():
            processed, paths = process_value(v, f"{path}.{k}")
            result[k] = processed
            embedded_paths.extend(paths)
        return result, embedded_paths

    elif isinstance(value, list):
        result = []
        for i, v in enumerate(value):
            processed, paths = process_value(v, f"{path}[{i}]")
            result.append(processed)
            embedded_paths.extend(paths)
        return result, embedded_paths

    elif isinstance(value, str):
        embed_path = is_embed_marker(value)
        if embed_path:
            logger.debug(f"Embedding {embed_path} at {path}")
            embedded_content = process_embed_marker(embed_path)
            embedded_paths.append(embed_path)
            return embedded_content, embedded_paths
        return value, []

    else:
        return value, []


def build_workflow_spec(
    template_path: Path,
    output_path: Path,
    validate: bool = False,
    dry_run: bool = False,
    verbose: bool = False
) -> Dict[str, Any]:
    """Build the workflow spec by processing the template.

    Args:
        template_path: Path to template file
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

    logger.info(f"Loading template from {template_path}")
    template = load_template(template_path)

    logger.info("Processing embed markers...")
    processed, embedded_paths = process_value(template)

    logger.info(f"Embedded {len(embedded_paths)} files:")
    for path in sorted(set(embedded_paths)):
        logger.info(f"  - {path}")

    if validate:
        logger.info("Validating generated workflow...")
        validate_workflow(processed)

    if not dry_run:
        # Ensure output directory exists
        output_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info(f"Writing output to {output_path}")
        with open(output_path, 'w') as f:
            json.dump(processed, f, indent=2)

        logger.info("Build complete!")
    else:
        logger.info("Dry run - no output written")

    return processed


def validate_workflow(workflow: Dict[str, Any]) -> None:
    """Validate the generated workflow.

    Args:
        workflow: Workflow to validate

    Raises:
        BuildError: If validation fails
    """
    errors = []

    # Check required fields
    required = ["workflow_id", "name", "version", "subtasks"]
    for field in required:
        if field not in workflow:
            errors.append(f"Missing required field: {field}")

    # Check subtasks
    subtasks = workflow.get("subtasks", [])
    if not subtasks:
        errors.append("No subtasks defined")

    for i, subtask in enumerate(subtasks):
        if "subtask_id" not in subtask:
            errors.append(f"Subtask {i}: missing subtask_id")
        if "component" not in subtask:
            errors.append(f"Subtask {i}: missing component")
        else:
            component = subtask["component"]
            if component.get("component_type") == "custom":
                if "input_schema" not in component:
                    errors.append(f"Subtask {subtask.get('subtask_id', i)}: missing input_schema")
                if "output_schema" not in component:
                    errors.append(f"Subtask {subtask.get('subtask_id', i)}: missing output_schema")
                if "system_prompt" not in component:
                    errors.append(f"Subtask {subtask.get('subtask_id', i)}: missing system_prompt")
                # Check that schemas are actually embedded (not still markers)
                if isinstance(component.get("input_schema"), str):
                    errors.append(f"Subtask {subtask.get('subtask_id', i)}: input_schema not embedded")
                if isinstance(component.get("output_schema"), str):
                    errors.append(f"Subtask {subtask.get('subtask_id', i)}: output_schema not embedded")
                if isinstance(component.get("system_prompt"), str) and component.get("system_prompt", "").startswith("__embed__"):
                    errors.append(f"Subtask {subtask.get('subtask_id', i)}: system_prompt not embedded")

    # Check for dependency cycles
    try:
        validate_no_cycles(subtasks)
    except ValueError as e:
        errors.append(str(e))

    if errors:
        error_msg = "Validation failed:\n" + "\n".join(f"  - {e}" for e in errors)
        raise BuildError(error_msg)

    logger.info("Validation passed")


def validate_no_cycles(subtasks: List[Dict[str, Any]]) -> None:
    """Check for circular dependencies in subtasks.

    Args:
        subtasks: List of subtask definitions

    Raises:
        ValueError: If circular dependency detected
    """
    # Build adjacency list
    graph = {s["subtask_id"]: s.get("depends_on", []) for s in subtasks}

    # Kahn's algorithm for cycle detection
    in_degree = {node: 0 for node in graph}
    for deps in graph.values():
        for dep in deps:
            if dep in in_degree:
                in_degree[dep] += 1

    queue = [node for node, degree in in_degree.items() if degree == 0]
    processed = 0

    while queue:
        node = queue.pop(0)
        processed += 1
        for dep in graph.get(node, []):
            if dep in in_degree:
                in_degree[dep] -= 1
                if in_degree[dep] == 0:
                    queue.append(dep)

    if processed != len(graph):
        raise ValueError("Circular dependency detected in subtasks")


def list_embeddable_files() -> Dict[str, List[str]]:
    """List all files that can be embedded.

    Returns:
        Dictionary with 'schemas' and 'prompts' keys containing file lists
    """
    schemas = []
    prompts = []

    # Find schemas
    for schema_file in SCHEMAS_DIR.glob("**/*.json"):
        rel_path = schema_file.relative_to(AGENT_FRAMEWORK_DIR)
        schemas.append(str(rel_path))

    # Find prompts
    for prompt_file in PROMPTS_DIR.glob("**/*.md"):
        rel_path = prompt_file.relative_to(AGENT_FRAMEWORK_DIR)
        prompts.append(str(rel_path))

    return {
        "schemas": sorted(schemas),
        "prompts": sorted(prompts)
    }


def main():
    """Main entry point for the build script."""
    parser = argparse.ArgumentParser(
        description="Build workflow_builder.json with embedded schemas and prompts"
    )
    parser.add_argument(
        "--template", "-t",
        type=Path,
        default=TEMPLATES_DIR / "workflow_builder_template.json",
        help="Path to template file"
    )
    parser.add_argument(
        "--output", "-o",
        type=Path,
        default=DIST_DIR / "workflow_builder.json",
        help="Output file path"
    )
    parser.add_argument(
        "--validate", "-V",
        action="store_true",
        help="Validate the generated workflow"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be embedded without writing"
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print detailed information"
    )
    parser.add_argument(
        "--list-files",
        action="store_true",
        help="List all embeddable files and exit"
    )

    args = parser.parse_args()

    if args.list_files:
        files = list_embeddable_files()
        print("Embeddable schemas:")
        for f in files["schemas"]:
            print(f"  __embed__:{f}")
        print("\nEmbeddable prompts:")
        for f in files["prompts"]:
            print(f"  __embed__:{f}")
        return 0

    try:
        build_workflow_spec(
            template_path=args.template,
            output_path=args.output,
            validate=args.validate,
            dry_run=args.dry_run,
            verbose=args.verbose
        )
        return 0
    except BuildError as e:
        logger.error(str(e))
        return 1
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
