"""CREATE Prompt Builder component.

Best for: Complex generation, analysis, comprehensive outputs.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class CreatePromptBuilder(PrebuiltAgentComponent):
    """CREATE (Character, Request, Examples, Adjustments, Type, Extras) prompt builder.

    The CREATE method is ideal for:
    - Complex content generation
    - In-depth analysis tasks
    - Comprehensive reports and documentation
    - Tasks requiring nuanced character definition

    Input Schema: create_prompt_builder_input_schema (refs universal)
    Output Schema: create_output_prompt_builder_schema

    Example:
        >>> builder = CreatePromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the CREATE prompt builder.

        Args:
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader : PromptLoader instance for loading pre-built prompts
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="create_prompt_builder",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
