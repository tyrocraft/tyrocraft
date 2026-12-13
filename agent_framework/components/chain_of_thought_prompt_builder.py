"""Chain-of-Thought Prompt Builder component.

Best for: Multi-step reasoning, logical deduction, transparent reasoning.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class ChainOfThoughtPromptBuilder(PrebuiltAgentComponent):
    """Chain-of-Thought prompt builder.

    The Chain-of-Thought method is ideal for:
    - Multi-step reasoning tasks
    - Logical deduction and problem-solving
    - Tasks requiring transparent reasoning
    - Complex mathematical or analytical problems

    Input Schema: chain_of_thought_prompt_builder_input_schema (refs universal)
    Output Schema: chain_of_thought_prompt_builder_output_schema

    Example:
        >>> builder = ChainOfThoughtPromptBuilder(llm_client)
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
        """Initialize the Chain-of-Thought prompt builder.

        Args:
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader : PromptLoader instance for loading pre-built prompts
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="chain_of_thought_prompt_builder",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
