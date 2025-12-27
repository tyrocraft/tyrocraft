"""ReAct Prompt Builder component.

Best for: Tool-using agents, iterative problem-solving, multi-step tasks.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class ReactPromptBuilder(BasePromptBuilder):
    """ReAct (Reasoning + Acting) prompt builder.

    The ReAct method is ideal for:
    - Tool-using agents
    - Iterative problem-solving
    - Multi-step tasks requiring action and reflection
    - Tasks that need external data or computation

    Input Schema: react_prompt_builder_input_schema (refs universal)
    Output Schema: react_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = ReactPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the ReAct prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__("react", schema_manager, llm_client, max_retries, prompt_directory)
