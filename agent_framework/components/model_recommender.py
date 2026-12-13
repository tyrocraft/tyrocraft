"""Model Recommender component implementation.

This component selects the optimal LLM model and execution parameters
for a given subtask based on requirements and available models.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class ModelRecommender(PrebuiltAgentComponent):
    """Recommends optimal LLM model for task execution.

    The ModelRecommender analyzes task requirements and selects the most
    appropriate LLM model from available options, considering:
    - Required capabilities
    - Token requirements
    - Structured output needs
    - Performance characteristics
    - Cost and latency tradeoffs

    Input Schema: model_recommender_input_schema
    Output Schema: model_recommender_output_schema

    Example:
        >>> recommender = ModelRecommender(llm_client)
        >>>
        >>> input_data = {
        ...     "subtask_id": "task_1",
        ...     "orchestration_requirements": {
        ...         "model_capabilities": {
        ...             "required_capabilities": ["reasoning", "json_output"],
        ...             "structured_output": "json_schema",
        ...             "structured_output_required": True
        ...         },
        ...         "execution_parameters": {
        ...             "temperature": {"minimum": 0.0, "maximum": 0.3},
        ...             "estimated_tokens": {"minimum": 500, "maximum": 2000}
        ...         }
        ...     },
        ...     "available_models": [...]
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
        """Initialize the ModelRecommender.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="model_recommender",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
