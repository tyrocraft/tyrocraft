"""PrebuiltAgentComponent: an AgentComponent that loads its schemas and prompts by name.

This module provides a wrapper for AgentComponent that loads schemas and prompts
from pre-built files. It follows a convention-based approach for loading
configurations from the file system.
"""

from typing import Any, Dict, Literal, Optional, get_args

from .agent_component import AgentComponent, ChatCompletionsClient
from .prompt_loader import PromptLoader
from .schema_loader import SchemaLoader

AvailablePrebuiltComponents = Literal[
    "task_clarifier",
    "task_decomposer",
    "data_contract_designer",
    "model_recommender",
    "method_recommender",
    "tool_assigner",
    "tool_selector",
    "chain_of_thought_prompt_builder",
    "create_prompt_builder",
    "few_shot_prompt_builder",
    "react_prompt_builder",
    "rice_prompt_builder",
    "rtf_prompt_builder",
    "zero_shot_prompt_builder",
    "model_metadata_curator",
    "workflow_assembler",
    "workflow_recommender",
]


class PrebuiltAgentComponent(AgentComponent):
    """LLM Component that loads configuration from pre-built files.

    This class extends AgentComponent to automatically load schemas and prompts
    from the file system based on component name. It follows these conventions:

    File Structure:
    - Input schema: schemas/{component_name}_input_schema.json
    - Output schema: schemas/{component_name}_output_schema.json
    - System prompt: prompts/{component_name}/system.md
    - Correction prompt: prompts/{component_name}/correction.md (optional)

    This ensures that all prebuilt components work identically and follow
    consistent patterns for schema and prompt organization.

    With the default loaders, ``component_name`` must be one of the bundled
    ``AvailablePrebuiltComponents``. When both a ``schema_loader`` and a
    ``prompt_loader`` are passed, any name is accepted, so custom components
    can be loaded from your own schema and prompt directories.

    Attributes:
        component_name: Name of the component (used for loading files)
        (inherits all attributes from AgentComponent)
        llm_client: LLM client (must support OpenAI-compatible interface)

    Example:
        >>> # Create component that loads from files
        >>> component = PrebuiltAgentComponent(
        ...     component_name="task_decomposer",
        ...     llm_client=client,
        ...     llm_parameters={"temperature": 0.7}
        ... )
        >>>
        >>> # This automatically loads:
        >>> # - schemas/task_analyzer_input_schema.json
        >>> # - schemas/task_analyzer_output_schema.json
        >>> # - prompts/task_analyzer/system.md
        >>> # - prompts/task_analyzer/correction.md (if exists)
        >>>
        >>> result = component.execute({"task": "Analyze data"})
    """

    def __init__(
        self,
        component_name: str,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        llm_parameters: Optional[Dict[str, Any]] = None,
        max_retries: int = 3,
    ):
        """Initialize the PrebuiltAgentComponent.

        This constructor loads the input schema, output schema, system prompt,
        and optional correction prompt from the file system based on the
        component_name parameter.

        Args:
            component_name: Name of the component (used for file loading). Must be
                one of ``AvailablePrebuiltComponents`` unless both ``schema_loader``
                and ``prompt_loader`` are given.
            llm_client: LLM client (must support OpenAI-compatible interface)
            schema_loader: Existing SchemaLoader instance for loading input and output schemas (default: new instance)
            prompt_loader: Existing PromptLoader instance for loading system and correction prompts (default: new instance)
            llm_parameters: Optional LLM parameters (temperature, max_tokens, etc.)
            max_retries: Maximum retry attempts (default: 3)

        Raises:
            AssertionError: If parameters are not valid and class is not instanciable
                (e.g. an unknown component_name with the default loaders)
            FileNotFoundError: If required schema or prompt files don't exist
            ValueError: If loaded schemas are invalid
            json.JSONDecodeError: If schema files contain invalid JSON

        Example:
            >>> component = PrebuiltAgentComponent(
            ...     component_name="task_decomposer",
            ...     llm_client=client
            ... )
        """
        available_components = get_args(AvailablePrebuiltComponents)
        uses_custom_loaders = schema_loader is not None and prompt_loader is not None
        if not uses_custom_loaders and component_name not in available_components:
            raise AssertionError(
                f"Invalid component_name: {component_name}. Must be one of: {available_components} "
                "(or pass both schema_loader and prompt_loader for a custom component)"
            )
        self.component_name = component_name

        if schema_loader is None:
            schema_loader = SchemaLoader()
        if prompt_loader is None:
            prompt_loader = PromptLoader()
        if not isinstance(schema_loader, SchemaLoader):
            raise AssertionError(
                f"Invalid schema_loader: {type(schema_loader)}. Must be instance of SchemaLoader."
            )
        if not isinstance(prompt_loader, PromptLoader):
            raise AssertionError(
                f"Invalid prompt_loader: {type(prompt_loader)}. Must be instance of PromptLoader."
            )

        # Initialize parent class
        super().__init__(
            input_schema=schema_loader.get_resolved_schema(
                schema_name=f"{self.component_name}_input_schema"
            ),
            output_schema=schema_loader.get_resolved_schema(
                schema_name=f"{self.component_name}_output_schema"
            ),
            system_prompt=prompt_loader.load_prompt(self.component_name, prompt_type="system"),
            llm_client=llm_client,
            llm_parameters=llm_parameters,
            max_retries=max_retries,
            custom_correction_prompt=self._load_optional_prompt(prompt_loader, "correction"),
        )

    def _load_optional_prompt(self, prompt_loader: PromptLoader, prompt_type: str) -> Optional[str]:
        """Load a prompt that may legitimately be absent (e.g. the correction prompt).

        Returns:
            The prompt text, or None if no prompt file of that type exists.
        """
        try:
            return prompt_loader.load_prompt(self.component_name, prompt_type=prompt_type)
        except FileNotFoundError:
            return None


class BundledComponent(PrebuiltAgentComponent):
    """Base of the components in ``agent_framework.components``.

    A subclass sets ``component_name``; the constructor is the same for all of them.
    """

    component_name: str

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the component.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name=self.component_name,
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
