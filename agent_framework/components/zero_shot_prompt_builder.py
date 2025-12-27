"""Zero-Shot Prompt Builder component.

Best for: Simple, common, self-explanatory tasks.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class ZeroShotPromptBuilder(BasePromptBuilder):
    """Zero-Shot Direct prompt builder.

    The Zero-Shot method is ideal for:
    - Simple, common tasks
    - Self-explanatory operations
    - Tasks where examples aren't necessary
    - Direct questions with clear answers

    Input Schema: zero_shot_prompt_builder_input_schema (refs universal)
    Output Schema: zero_shot_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = ZeroShotPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the Zero-Shot prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__("zero_shot", schema_manager, llm_client, max_retries, prompt_directory)
