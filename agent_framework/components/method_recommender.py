"""Method Recommender component implementation.

This component selects the optimal prompt engineering method for
a given task based on task characteristics and requirements.
"""

from typing import Any, Dict, Tuple

from agent_framework.core import BaseLLMComponent, SchemaManager
from agent_framework.core.prompt_loader import load_prompt


class MethodRecommender(BaseLLMComponent):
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

    Input Schema: prompt_method_recommender_schema
    Output Schema: prompt_method_recommender_schema (contains both input/output)

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> recommender = MethodRecommender(schema_manager, llm_client)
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
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the MethodRecommender.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__(
            component_name="method_recommender",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory=prompt_directory
        )

    def get_input_schema_name(self) -> str:
        """Return the input schema name.

        Returns:
            "prompt_method_recommender_schema"
        """
        return "prompt_method_recommender_schema"

    def get_output_schema_name(self) -> str:
        """Return the output schema name.

        Returns:
            "prompt_method_recommender_schema"
        """
        return "prompt_method_recommender_schema"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        """Prepare prompts for method recommendation.

        Args:
            input_data: Validated input containing subtask specification

        Returns:
            Tuple of (system_prompt, user_prompt)
        """
        import json

        # Load system prompt
        system_prompt = load_prompt("method_recommender", "system")

        # Create user prompt from input data
        user_prompt = f"""Please recommend the optimal prompt engineering method for the following task:

{json.dumps(input_data, indent=2)}

Provide your method recommendation in JSON format."""

        return system_prompt, user_prompt
