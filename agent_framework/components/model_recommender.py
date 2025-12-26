"""Model Recommender component implementation.

This component selects the optimal LLM model and execution parameters
for a given subtask based on requirements and available models.
"""

from typing import Any, Dict, Tuple

from agent_framework.core import BaseLLMComponent, SchemaManager
from agent_framework.core.prompt_loader import load_prompt


class ModelRecommender(BaseLLMComponent):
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
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> recommender = ModelRecommender(schema_manager, llm_client)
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
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the ModelRecommender.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__(
            component_name="model_recommender",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory=prompt_directory
        )

    def get_input_schema_name(self) -> str:
        """Return the input schema name.

        Returns:
            "model_recommender_input_schema"
        """
        return "model_recommender_input_schema"

    def get_output_schema_name(self) -> str:
        """Return the output schema name.

        Returns:
            "model_recommender_output_schema"
        """
        return "model_recommender_output_schema"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        """Prepare prompts for model recommendation.

        Args:
            input_data: Validated input containing subtask requirements and available models

        Returns:
            Tuple of (system_prompt, user_prompt)
        """
        import json

        # Load system prompt
        system_prompt = load_prompt("model_recommender", "system")

        # Create user prompt from input data
        user_prompt = f"""Please recommend the optimal model for the following subtask:

{json.dumps(input_data, indent=2)}

Provide your model recommendation in JSON format."""

        return system_prompt, user_prompt
