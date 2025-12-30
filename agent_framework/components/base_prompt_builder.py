"""Base Prompt Builder component.

This module provides the base class for all prompt builder components.
All prompt builders follow the same convention-based approach.
"""
from enum import Enum
from typing import Any

from agent_framework.core import SchemaLoader, PromptLoader, PrebuiltLLMComponent


class AvailablePromptBuilders(str, Enum):
    chain_of_thought = "chain_of_thought"
    create = "create"
    few_shot = "few_shot"
    react = "react"
    rice = "react"
    rtf = "rtf"
    zero_shot = "zero_shot"


class BasePromptBuilder(PrebuiltLLMComponent):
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
        llm_client: Any,
        schema_loader: SchemaLoader = SchemaLoader(),
        prompt_loader: PromptLoader = PromptLoader(),
        max_retries: int = 3
    ):
        """Initialize the prompt builder.

        Args:
            builder_name: Name of the specific builder (e.g., "rice", "create")
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
        """
        self.builder_name = builder_name
        super().__init__(
            component_name=f"{builder_name}_prompt_builder",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries
        )
