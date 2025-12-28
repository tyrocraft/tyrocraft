"""CREATE Prompt Builder component.

Best for: Complex generation, analysis, comprehensive outputs.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class CreatePromptBuilder(BasePromptBuilder):
    """CREATE (Character, Request, Examples, Adjustments, Type, Extras) prompt builder.

    The CREATE method is ideal for:
    - Complex content generation
    - In-depth analysis tasks
    - Comprehensive reports and documentation
    - Tasks requiring nuanced character definition

    Input Schema: create_prompt_builder_input_schema (refs universal)
    Output Schema: create_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = CreatePromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3
    ):
        """Initialize the CREATE prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__(
            builder_name="create",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries
        )