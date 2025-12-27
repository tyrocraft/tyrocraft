"""RTF Prompt Builder component.

Best for: Straightforward tasks with clear requirements.
"""

from typing import Any

from agent_framework.core import SchemaManager
from .base_prompt_builder import BasePromptBuilder


class RtfPromptBuilder(BasePromptBuilder):
    """RTF (Role, Task, Format) prompt builder.

    The RTF method is ideal for:
    - Straightforward tasks
    - Clear, well-defined requirements
    - Tasks with simple input-output relationships
    - Direct transformations and generations

    Input Schema: rtf_prompt_builder_input_schema (refs universal)
    Output Schema: rtf_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = RtfPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the RTF prompt builder.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__("rtf", schema_manager, llm_client, max_retries, prompt_directory)
