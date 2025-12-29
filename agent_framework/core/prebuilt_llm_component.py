"""Prebuilt LLM Component for Agent Framework.

This module provides a wrapper for LLMComponent that loads schemas and prompts
from pre-built files. It follows a convention-based approach for loading
configurations from the file system.
"""

from pathlib import Path
from typing import Any, Dict, Optional

from .llm_component import LLMComponent
from .schema_loader import SchemaLoader
from .prompt_loader import load_prompt, set_prompt_directory


class PrebuiltLLMComponent(LLMComponent):
    """LLM Component that loads configuration from pre-built files.

    This class extends LLMComponent to automatically load schemas and prompts
    from the file system based on component name. It follows these conventions:

    File Structure:
    - Input schema: schemas/{component_name}_input.json
    - Output schema: schemas/{component_name}_output.json
    - System prompt: prompts/{component_name}/system.md
    - Correction prompt: prompts/{component_name}/correction.md (optional)

    This ensures that all prebuilt LLMComponents work identically and follow
    consistent patterns for schema and prompt organization.

    Attributes:
        component_name: Name of the component (used for loading files)
        schema_directory: Directory containing schema files
        prompt_directory: Directory containing prompt files
        (inherits all attributes from LLMComponent)

    Example:
        >>> # Create component that loads from files
        >>> component = PrebuiltLLMComponent(
        ...     component_name="task_analyzer",
        ...     llm_client=client,
        ...     schema_directory="./schemas",
        ...     prompt_directory="./prompts",
        ...     llm_parameters={"temperature": 0.7}
        ... )
        >>>
        >>> # This automatically loads:
        >>> # - schemas/task_analyzer_input.json
        >>> # - schemas/task_analyzer_output.json
        >>> # - prompts/task_analyzer/system.md
        >>> # - prompts/task_analyzer/correction.md (if exists)
        >>>
        >>> result = component.execute({"task": "Analyze data"})
    """

    def __init__(
        self,
        component_name: str,
        llm_client: Any,
        schema_directory: str = "./schemas/",
        prompt_directory: str = "./prompts/",
        llm_parameters: Optional[Dict[str, Any]] = None,
        max_retries: int = 3
    ):
        """Initialize the PrebuiltLLMComponent.

        This constructor loads the input schema, output schema, system prompt,
        and optional correction prompt from the file system based on the
        component_name parameter.

        Args:
            component_name: Name of the component (used for file loading)
            llm_client: LLM client (must support OpenAI-compatible interface)
            schema_directory: Directory containing schema files (default: "./schemas/")
            prompt_directory: Directory containing prompt files (default: "./prompts/")
            llm_parameters: Optional LLM parameters (temperature, max_tokens, etc.)
            max_retries: Maximum retry attempts (default: 3)

        Raises:
            FileNotFoundError: If required schema or prompt files don't exist
            ValueError: If loaded schemas are invalid
            json.JSONDecodeError: If schema files contain invalid JSON

        Example:
            >>> component = PrebuiltLLMComponent(
            ...     component_name="task_analyzer",
            ...     llm_client=client
            ... )
        """
        self.component_name = component_name
        self.schema_directory = Path(schema_directory)
        self.prompt_directory = Path(prompt_directory)

        # Set global prompt directory for prompt_loader
        set_prompt_directory(str(self.prompt_directory))

        # Load schemas
        input_schema = self._load_input_schema()
        output_schema = self._load_output_schema()

        # Load prompts
        system_prompt = self._load_system_prompt()
        custom_correction_prompt = self._load_correction_prompt()

        # Initialize parent class
        super().__init__(
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt=system_prompt,
            llm_client=llm_client,
            llm_parameters=llm_parameters,
            max_retries=max_retries,
            custom_correction_prompt=custom_correction_prompt
        )

    def _load_input_schema(self) -> Dict[str, Any]:
        """Load input schema from file.

        Expected file path: schemas/{component_name}_input.json

        Returns:
            Input schema dictionary

        Raises:
            FileNotFoundError: If schema file doesn't exist
            json.JSONDecodeError: If schema file contains invalid JSON
        """
        schema_loader = SchemaLoader(str(self.schema_directory))
        schema_name = f"{self.component_name}_input"

        try:
            schema = schema_loader.get_resolved_schema(schema_name)
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Input schema not found for component '{self.component_name}'\n"
                f"Expected file: {self.schema_directory}/{schema_name}.json"
            )

        return schema

    def _load_output_schema(self) -> Dict[str, Any]:
        """Load output schema from file.

        Expected file path: schemas/{component_name}_output.json

        Returns:
            Output schema dictionary

        Raises:
            FileNotFoundError: If schema file doesn't exist
            json.JSONDecodeError: If schema file contains invalid JSON
        """
        schema_loader = SchemaLoader(str(self.schema_directory))
        schema_name = f"{self.component_name}_output"

        try:
            schema = schema_loader.get_resolved_schema(schema_name)
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Output schema not found for component '{self.component_name}'\n"
                f"Expected file: {self.schema_directory}/{schema_name}.json"
            )

        return schema

    def _load_system_prompt(self) -> str:
        """Load system prompt from file.

        Expected file path: prompts/{component_name}/system.md

        Returns:
            System prompt string

        Raises:
            FileNotFoundError: If prompt file doesn't exist
        """
        try:
            prompt = load_prompt(self.component_name, "system")
        except FileNotFoundError:
            raise FileNotFoundError(
                f"System prompt not found for component '{self.component_name}'\n"
                f"Expected file: {self.prompt_directory}/{self.component_name}/system.md"
            )

        return prompt

    def _load_correction_prompt(self) -> Optional[str]:
        """Load correction prompt from file (if exists).

        Expected file path: prompts/{component_name}/correction.md

        Returns:
            Correction prompt string, or None if file doesn't exist
        """
        try:
            prompt = load_prompt(self.component_name, "correction")
            return prompt
        except FileNotFoundError:
            # Correction prompt is optional
            return None
