"""Prompt loading utilities for agent-builder framework.

This module provides functions for loading, caching, and rendering prompt templates
used by framework components.
"""

import os
import re
from pathlib import Path
from typing import Dict, List, Tuple, Optional


# Global prompt cache for performance
_PROMPT_CACHE: Dict[Tuple[str, str], str] = {}
_PROMPT_DIRECTORY: Optional[Path] = None


def set_prompt_directory(directory: str = "./prompts/") -> None:
    """Set the global prompt directory.

    Args:
        directory: Path to directory containing prompts

    Example:
        >>> set_prompt_directory("./prompts")
    """
    global _PROMPT_DIRECTORY
    _PROMPT_DIRECTORY = Path(directory)


def get_prompt_directory() -> Path:
    """Get the current prompt directory.

    Returns:
        Path to prompt directory

    Raises:
        RuntimeError: If prompt directory hasn't been set
    """
    if _PROMPT_DIRECTORY is None:
        # Default to ./prompts relative to current directory
        return Path("./prompts")
    return _PROMPT_DIRECTORY


def load_prompt(
    component_name: str,
    prompt_type: str = "system"
) -> str:
    """Load a prompt file for a specific component.

    Prompts are organized in subdirectories by component name.
    Supported file extensions: .md, .txt

    Args:
        component_name: Name of component (e.g., "task_decomposer")
        prompt_type: Type of prompt (e.g., "system", "user_template")

    Returns:
        Content of prompt file as string

    Raises:
        FileNotFoundError: If prompt file doesn't exist
        UnicodeDecodeError: If file encoding is not UTF-8

    Example:
        >>> system_prompt = load_prompt("task_decomposer", "system")
        >>> user_template = load_prompt("task_decomposer", "user_template")
    """
    # Check cache first
    cache_key = (component_name, prompt_type)
    if cache_key in _PROMPT_CACHE:
        return _PROMPT_CACHE[cache_key]

    # Build prompt file path
    prompt_dir = get_prompt_directory()
    component_dir = prompt_dir / component_name

    # Try different extensions
    for ext in ['.md', '.txt']:
        prompt_path = component_dir / f"{prompt_type}{ext}"
        if prompt_path.exists():
            break
    else:
        # No file found with any extension
        raise FileNotFoundError(
            f"Prompt file not found for component '{component_name}', "
            f"type '{prompt_type}'\n"
            f"Searched in: {component_dir}\n"
            f"Expected files: {prompt_type}.md or {prompt_type}.txt"
        )

    # Load prompt content
    try:
        with open(prompt_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except UnicodeDecodeError as e:
        raise UnicodeDecodeError(
            e.encoding,
            e.object,
            e.start,
            e.end,
            f"Prompt file {prompt_path} must be UTF-8 encoded"
        )

    # Cache and return
    _PROMPT_CACHE[cache_key] = content
    return content


def load_prompt_template(
    component_name: str,
    prompt_type: str = "system"
) -> str:
    """Load a prompt template (alias for load_prompt).

    This is an alias for load_prompt() that makes it clearer when
    loading templates that will be rendered with variables.

    Args:
        component_name: Name of component
        prompt_type: Type of prompt

    Returns:
        Prompt template content

    Example:
        >>> template = load_prompt_template("task_decomposer", "user_template")
        >>> rendered = render_prompt(template, {"task": "..."})
    """
    return load_prompt(component_name, prompt_type)


def render_prompt(
    template: str,
    variables: Dict[str, str]
) -> str:
    """Render a prompt template with variable substitution.

    Supports two variable formats:
    - {variable_name} - Required variable, raises error if missing
    - {variable_name:default_value} - Optional variable with default

    Args:
        template: Prompt template string with {variable} placeholders
        variables: Dictionary of variable values

    Returns:
        Rendered prompt with variables substituted

    Raises:
        ValueError: If a required variable is missing

    Example:
        >>> template = "Task: {task_description}\\nContext: {context:none}"
        >>> rendered = render_prompt(template, {"task_description": "Analyze data"})
        >>> # Result: "Task: Analyze data\\nContext: none"
    """
    result = template

    # Find all variable placeholders
    pattern = r'\{([^}]+)\}'
    matches = re.finditer(pattern, template)

    for match in matches:
        placeholder = match.group(0)  # Full placeholder: {var} or {var:default}
        var_spec = match.group(1)     # Variable spec: var or var:default

        # Check if variable has default value
        if ':' in var_spec:
            var_name, default_value = var_spec.split(':', 1)
            value = variables.get(var_name, default_value)
        else:
            var_name = var_spec
            if var_name not in variables:
                raise ValueError(
                    f"Missing required variable '{var_name}' for template.\n"
                    f"Template: {template[:100]}...\n"
                    f"Available variables: {list(variables.keys())}"
                )
            value = variables[var_name]

        # Replace placeholder with value
        result = result.replace(placeholder, value)

    return result


def get_available_prompts() -> Dict[str, List[str]]:
    """Get all available prompts organized by component.

    Returns:
        Dictionary mapping component names to lists of available prompt types

    Example:
        >>> prompts = get_available_prompts()
        >>> print(prompts)
        {
            'task_decomposer': ['system', 'user_template'],
            'task_clarifier': ['system'],
            ...
        }
    """
    prompt_dir = get_prompt_directory()

    if not prompt_dir.exists():
        return {}

    available = {}

    # Iterate through component directories
    for component_dir in prompt_dir.iterdir():
        if not component_dir.is_dir():
            continue

        component_name = component_dir.name
        prompts = []

        # Find all prompt files in component directory
        for prompt_file in component_dir.iterdir():
            if prompt_file.is_file() and prompt_file.suffix in ['.md', '.txt']:
                # Remove extension to get prompt type
                prompt_type = prompt_file.stem
                prompts.append(prompt_type)

        if prompts:
            available[component_name] = sorted(prompts)

    return available


def validate_prompt_library() -> Tuple[bool, List[str]]:
    """Validate that the prompt library is properly structured.

    Checks:
    - Prompt directory exists
    - All prompt files are valid UTF-8
    - Component directories contain at least one prompt

    Returns:
        Tuple of (is_valid, error_messages):
            - is_valid: True if library is valid, False otherwise
            - error_messages: List of validation errors (empty if valid)

    Example:
        >>> is_valid, errors = validate_prompt_library()
        >>> if not is_valid:
        ...     for error in errors:
        ...         print(f"  - {error}")
    """
    errors = []
    prompt_dir = get_prompt_directory()

    # Check if directory exists
    if not prompt_dir.exists():
        errors.append(f"Prompt directory does not exist: {prompt_dir}")
        return False, errors

    if not prompt_dir.is_dir():
        errors.append(f"Prompt path is not a directory: {prompt_dir}")
        return False, errors

    # Check each component directory
    component_dirs = [d for d in prompt_dir.iterdir() if d.is_dir()]

    if not component_dirs:
        errors.append(f"No component directories found in {prompt_dir}")
        return False, errors

    for component_dir in component_dirs:
        component_name = component_dir.name

        # Find prompt files
        prompt_files = [
            f for f in component_dir.iterdir()
            if f.is_file() and f.suffix in ['.md', '.txt']
        ]

        if not prompt_files:
            errors.append(
                f"Component '{component_name}' has no prompt files "
                f"(.md or .txt) in {component_dir}"
            )
            continue

        # Validate each prompt file
        for prompt_file in prompt_files:
            try:
                with open(prompt_file, 'r', encoding='utf-8') as f:
                    f.read()
            except UnicodeDecodeError:
                errors.append(
                    f"Prompt file {prompt_file} is not valid UTF-8"
                )
            except Exception as e:
                errors.append(
                    f"Error reading prompt file {prompt_file}: {e}"
                )

    is_valid = len(errors) == 0
    return is_valid, errors


def clear_prompt_cache() -> None:
    """Clear the prompt cache.

    Forces prompts to be reloaded from disk on next access.
    Useful for development when prompts are being modified.

    Example:
        >>> clear_prompt_cache()  # Reload prompts from disk
    """
    global _PROMPT_CACHE
    _PROMPT_CACHE.clear()
