"""ReAct Prompt Builder component.

Best for: Tool-using agents, iterative problem-solving, multi-step tasks.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class ReactPromptBuilder(PrebuiltAgentComponent):
    """ReAct (Reasoning + Acting) prompt builder.

    The ReAct method is ideal for:
    - Tool-using agents
    - Iterative problem-solving
    - Multi-step tasks requiring action and reflection
    - Tasks that need external data or computation

    Input Schema: react_prompt_builder_input_schema (refs universal)
    Output Schema: react_prompt_builder_output_schema

    Example:
        >>> builder = ReactPromptBuilder(llm_client)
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
        """Initialize the ReAct prompt builder.

        Args:
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader : PromptLoader instance for loading pre-built prompts
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="react_prompt_builder",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
