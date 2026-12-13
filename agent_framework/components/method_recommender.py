"""Method Recommender component implementation.

This component selects the optimal prompt engineering method for
a given task based on task characteristics and requirements.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class MethodRecommender(PrebuiltAgentComponent):
    """Recommends optimal prompt engineering method for tasks.

    The MethodRecommender analyzes task characteristics and selects the most
    appropriate prompt engineering method from available options:
    - RICE (Role, Instructions, Context, Examples)
    - CREATE (Character, Request, Examples, Adjustments, Type, Extras)
    - Chain-of-Thought
    - Few-Shot
    - RTF (Role, Task, Format)
    - Zero-Shot Direct
    - ReAct (Reasoning + Acting)

    Input Schema: prompt_method_recommender_input_schema
    Output Schema: prompt_method_recommender_output_schema

    Example:
        >>> recommender = MethodRecommender(llm_client)
        >>>
        >>> input_data = {
        ...     "subtask_specification": {
        ...         "description": "Extract key findings from research papers",
        ...         "operation_type": "extraction",
        ...         "context": {"domain": "academic research"}
        ...     }
        ... }
        >>>
        >>> result = recommender.execute(input_data)
        >>> metadata = recommender.get_execution_metadata()
    """

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the MethodRecommender.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="method_recommender",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
