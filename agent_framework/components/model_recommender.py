"""Model Recommender component implementation.

This component selects the optimal LLM model and execution parameters
for a given subtask based on requirements and available models.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class ModelRecommender(BundledComponent):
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

    component_name = "model_recommender"
