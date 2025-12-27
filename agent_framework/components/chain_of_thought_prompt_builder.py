"""Chain-of-Thought Prompt Builder component.

Best for: Multi-step reasoning, logical deduction, transparent reasoning.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class ChainOfThoughtPromptBuilder(BasePromptBuilder):
    """Chain-of-Thought prompt builder.

    The Chain-of-Thought method is ideal for:
    - Multi-step reasoning tasks
    - Logical deduction and problem-solving
    - Tasks requiring transparent reasoning
    - Complex mathematical or analytical problems

    Input Schema: chain_of_thought_prompt_builder_input_schema (refs universal)
    Output Schema: chain_of_thought_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = ChainOfThoughtPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the Chain-of-Thought prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__("chain_of_thought", schema_manager, llm_client, max_retries, prompt_directory)
