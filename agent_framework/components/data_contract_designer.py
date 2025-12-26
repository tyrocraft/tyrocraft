"""Data Contract Designer component implementation.

This component designs comprehensive data contracts and schemas for
agent inputs and outputs, ensuring clear data flow specifications.
"""

from typing import Any, Dict, Tuple

from agent_framework.core import BaseLLMComponent, SchemaManager
from agent_framework.core.prompt_loader import load_prompt


class DataContractDesigner(BaseLLMComponent):
    """Designs data contracts and schemas for agent workflows.

    The DataContractDesigner creates comprehensive data contracts including:
    - Input/output schemas
    - Data validation rules
    - Type definitions
    - Documentation and examples

    Input Schema: data_contract_designer_input_schema
    Output Schema: data_contract_designer_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> designer = DataContractDesigner(schema_manager, llm_client)
        >>>
        >>> input_data = {
        ...     "task_description": "Process customer orders",
        ...     "data_requirements": {
        ...         "inputs": ["customer_id", "items", "payment_method"],
        ...         "outputs": ["order_id", "confirmation"]
        ...     }
        ... }
        >>>
        >>> result = designer.execute(input_data)
        >>> metadata = designer.get_execution_metadata()
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the DataContractDesigner.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__(
            component_name="data_contract_designer",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory=prompt_directory
        )

    def get_input_schema_name(self) -> str:
        """Return the input schema name.

        Returns:
            "data_contract_designer_input_schema"
        """
        return "data_contract_designer_input_schema"

    def get_output_schema_name(self) -> str:
        """Return the output schema name.

        Returns:
            "data_contract_designer_output_schema"
        """
        return "data_contract_designer_output_schema"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        """Prepare prompts for data contract design.

        Args:
            input_data: Validated input containing task and data requirements

        Returns:
            Tuple of (system_prompt, user_prompt)
        """
        import json

        # Load system prompt
        system_prompt = load_prompt("data_contract_designer", "system")

        # Create user prompt from input data
        user_prompt = f"""Please design a data contract for the following requirements:

{json.dumps(input_data, indent=2)}

Provide your data contract design in JSON format."""

        return system_prompt, user_prompt
