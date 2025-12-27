"""RICE Prompt Builder component.

Best for: Structured extraction, transformation, classification tasks.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class RicePromptBuilder(BasePromptBuilder):
    """RICE (Role, Instructions, Context, Examples) prompt builder.

    The RICE method is ideal for:
    - Structured data extraction
    - Data transformation tasks
    - Classification and categorization
    - Tasks requiring clear role definition and examples

    Input Schema: rice_prompt_builder_input_schema (refs universal)
    Output Schema: rice_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = RicePromptBuilder(schema_manager, llm_client)
        >>>
        >>> input_data = {
        ...     "subtask": {...},
        ...     "method_recommendation": {"recommended_method": "RICE"}
        ... }
        >>>
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the RICE prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__("rice", schema_manager, llm_client, max_retries, prompt_directory)
