"""Few-Shot Prompt Builder component.

Best for: Pattern matching, style replication, example-driven tasks.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class FewShotPromptBuilder(BasePromptBuilder):
    """Few-Shot prompt builder.

    The Few-Shot method is ideal for:
    - Pattern matching tasks
    - Style replication
    - Example-driven learning
    - Tasks where showing examples is more effective than explaining

    Input Schema: few_shot_prompt_builder_input_schema (refs universal)
    Output Schema: few_shot_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = FewShotPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the Few-Shot prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__("few_shot", schema_manager, llm_client, max_retries, prompt_directory)
