"""Base Prompt Builder component.

This module provides the base class for all prompt builder components.
All prompt builders follow the same convention-based approach.
"""
from enum import Enum
from typing import Any

from agent_framework.core import BaseLLMComponent, SchemaManager


class AvailablePromptBuilders(str, Enum):
    chain_of_thought = "chain_of_thought"
    create = "create"
    few_shot = "few_shot"
    react = "react"
    rice = "react"
    rtf = "rtf"
    zero_shot = "zero_shot"


class BasePromptBuilder(BaseLLMComponent):
    """Base class for all prompt builders.

    This class provides a standard implementation for prompt builders.
    All prompt builders use the universal_prompt_builder_input_schema
    and method-specific output schemas following naming conventions.

    Subclasses only need to provide the builder_name in their __init__.
    No other customization is required - everything follows conventions:
    - Input schema: {builder_name}_prompt_builder_input_schema.json
    - Output schema: {builder_name}_output_schema.json
    - System prompt: prompts/{builder_name}_prompt_builder/system.md
    """

    def __init__(
        self,
        builder_name: Enum[AvailablePromptBuilders],
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3
    ):
        """Initialize the prompt builder.

        Args:
            builder_name: Name of the specific builder (e.g., "rice", "create")
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
        """
        self.builder_name = builder_name
        super().__init__(
            component_name=f"{builder_name}_prompt_builder",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory="./agent_framework/prompts/"
        )
