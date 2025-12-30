"""Prompt Loader for Agent Framework.

This module provides prompt loading and rendering functionality.
"""

import re
from pathlib import Path
from threading import Lock
from typing import Dict, List, Tuple, Optional


class PromptLoader:
    """Loads prompt templates from directory and provides rendering utilities.

    This class is responsible for:
    - Loading prompt template files from disk
    - Rendering templates with variable substitution
    - Caching loaded prompts for performance
    - Thread-safe operations
    - Validating prompt library structure

    The PromptLoader is thread-safe and supports concurrent usage.

    Attributes:
        prompt_directory: Path to the directory containing prompt files
        _prompt_cache: Cache of loaded prompts
        _lock: Thread lock for cache operations

    Example:
        >>> loader = PromptLoader("./prompts")
        >>> system_prompt = loader.load_prompt("task_decomposer", "system")
        >>> template = loader.load_prompt("task_decomposer", "user_template")
        >>> rendered = loader.render_prompt(template, {"task": "..."})
    """

    def __init__(self, prompt_directory: str = "./prompts/"):
        """Initialize the PromptLoader.

        Args:
            prompt_directory: Path to directory containing prompt files.
                Defaults to "./prompts/". The directory will be created
                if it doesn't exist.

        Raises:
            ValueError: If prompt_directory path is invalid
        """
        self.prompt_directory = Path(prompt_directory)
        self._prompt_cache: Dict[Tuple[str, str], str] = {}
        self._lock = Lock()

        # Create prompt directory if it doesn't exist
        self.prompt_directory.mkdir(parents=True, exist_ok=True)

    def load_prompt(
        self,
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
            >>> system_prompt = loader.load_prompt("task_decomposer", "system")
            >>> user_template = loader.load_prompt("task_decomposer", "user_template")
        """
        # Check cache first
        cache_key = (component_name, prompt_type)
        if cache_key in self._prompt_cache:
            return self._prompt_cache[cache_key]

        # Build prompt file path
        component_dir = self.prompt_directory / component_name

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
        with self._lock:
            self._prompt_cache[cache_key] = content

        return content

    def render_prompt(
        self,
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
            >>> rendered = loader.render_prompt(template, {"task_description": "Analyze data"})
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

    def get_available_prompts(self) -> Dict[str, List[str]]:
        """Get all available prompts organized by component.

        Returns:
            Dictionary mapping component names to lists of available prompt types

        Example:
            >>> prompts = loader.get_available_prompts()
            >>> print(prompts)
            {
                'task_decomposer': ['system', 'user_template'],
                'task_clarifier': ['system'],
                ...
            }
        """
        if not self.prompt_directory.exists():
            return {}

        available = {}

        # Iterate through component directories
        for component_dir in self.prompt_directory.iterdir():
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

    def validate_prompt_library(self) -> Tuple[bool, List[str]]:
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
            >>> is_valid, errors = loader.validate_prompt_library()
            >>> if not is_valid:
            ...     for error in errors:
            ...         print(f"  - {error}")
        """
        errors = []

        # Check if directory exists
        if not self.prompt_directory.exists():
            errors.append(f"Prompt directory does not exist: {self.prompt_directory}")
            return False, errors

        if not self.prompt_directory.is_dir():
            errors.append(f"Prompt path is not a directory: {self.prompt_directory}")
            return False, errors

        # Check each component directory
        component_dirs = [d for d in self.prompt_directory.iterdir() if d.is_dir()]

        if not component_dirs:
            errors.append(f"No component directories found in {self.prompt_directory}")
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

    def preload_prompts(self, component_prompts: List[Tuple[str, str]]) -> None:
        """Preload and cache multiple prompts for better performance.

        This method loads multiple prompts in advance,
        useful for initialization to avoid lazy-loading delays.

        Args:
            component_prompts: List of (component_name, prompt_type) tuples to preload

        Raises:
            FileNotFoundError: If any prompt file doesn't exist
            UnicodeDecodeError: If any file encoding is not UTF-8

        Example:
            >>> loader.preload_prompts([
            ...     ("task_decomposer", "system"),
            ...     ("task_decomposer", "user_template"),
            ...     ("task_clarifier", "system")
            ... ])
        """
        for component_name, prompt_type in component_prompts:
            self.load_prompt(component_name, prompt_type)

    def clear_cache(self) -> None:
        """Clear all cached prompts.

        This forces prompts to be reloaded from disk on next access.
        Useful for development when prompts are being modified.

        Example:
            >>> loader.clear_cache()  # Reload prompts from disk
        """
        with self._lock:
            self._prompt_cache.clear()


# Global prompt loader instance for backward compatibility
_GLOBAL_LOADER: Optional[PromptLoader] = None


def _get_global_loader() -> PromptLoader:
    """Get or create the global PromptLoader instance.

    Returns:
        Global PromptLoader instance
    """
    global _GLOBAL_LOADER
    if _GLOBAL_LOADER is None:
        _GLOBAL_LOADER = PromptLoader("./prompts/")
    return _GLOBAL_LOADER


def set_prompt_directory(directory: str = "./prompts/") -> None:
    """Set the global prompt directory.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Args:
        directory: Path to directory containing prompts

    Example:
        >>> set_prompt_directory("./prompts")
    """
    global _GLOBAL_LOADER
    _GLOBAL_LOADER = PromptLoader(directory)


def get_prompt_directory() -> Path:
    """Get the current prompt directory.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Returns:
        Path to prompt directory
    """
    loader = _get_global_loader()
    return loader.prompt_directory


def load_prompt(
    component_name: str,
    prompt_type: str = "system"
) -> str:
    """Load a prompt file for a specific component.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Args:
        component_name: Name of component (e.g., "task_decomposer")
        prompt_type: Type of prompt (e.g., "system", "user_template")

    Returns:
        Content of prompt file as string

    Example:
        >>> system_prompt = load_prompt("task_decomposer", "system")
    """
    loader = _get_global_loader()
    return loader.load_prompt(component_name, prompt_type)


def load_prompt_template(
    component_name: str,
    prompt_type: str = "system"
) -> str:
    """Load a prompt template (alias for load_prompt).

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Args:
        component_name: Name of component
        prompt_type: Type of prompt

    Returns:
        Prompt template content
    """
    return load_prompt(component_name, prompt_type)


def render_prompt(
    template: str,
    variables: Dict[str, str]
) -> str:
    """Render a prompt template with variable substitution.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Args:
        template: Prompt template string with {variable} placeholders
        variables: Dictionary of variable values

    Returns:
        Rendered prompt with variables substituted

    Example:
        >>> template = "Task: {task_description}"
        >>> rendered = render_prompt(template, {"task_description": "Analyze data"})
    """
    loader = _get_global_loader()
    return loader.render_prompt(template, variables)


def get_available_prompts() -> Dict[str, List[str]]:
    """Get all available prompts organized by component.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Returns:
        Dictionary mapping component names to lists of available prompt types
    """
    loader = _get_global_loader()
    return loader.get_available_prompts()


def validate_prompt_library() -> Tuple[bool, List[str]]:
    """Validate that the prompt library is properly structured.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Returns:
        Tuple of (is_valid, error_messages)
    """
    loader = _get_global_loader()
    return loader.validate_prompt_library()


def clear_prompt_cache() -> None:
    """Clear the prompt cache.

    DEPRECATED: This function is deprecated. Use PromptLoader class instead.

    Example:
        >>> clear_prompt_cache()  # Reload prompts from disk
    """
    loader = _get_global_loader()
    loader.clear_cache()
