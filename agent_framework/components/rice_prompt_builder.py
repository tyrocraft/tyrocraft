"""RICE Prompt Builder component.

Best for: Structured extraction, transformation, classification tasks.
"""

from typing import Optional

from openai import OpenAI

from agent_framework.core import PrebuiltAgentComponent, PromptLoader, SchemaLoader


class RicePromptBuilder(PrebuiltAgentComponent):
    """RICE (Role, Instructions, Context, Examples) prompt builder.

    The RICE method is ideal for:
    - Structured data extraction
    - Data transformation tasks
    - Classification and categorization
    - Tasks requiring clear role definition and examples

    Input Schema: rice_prompt_builder_input_schema (refs universal)
    Output Schema: rice_prompt_builder_output_schema

    Example:
        >>> builder = RicePromptBuilder(llm_client)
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
        llm_client: OpenAI,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
    ):
        """Initialize the RICE prompt builder.

        Args:
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader : PromptLoader instance for loading pre-built prompts
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
        """
        super().__init__(
            component_name="rice_prompt_builder",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
        )
