"""Data Contract Designer component implementation.

This component designs comprehensive data contracts and schemas for
agent inputs and outputs, ensuring clear data flow specifications.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class DataContractDesigner(PrebuiltAgentComponent):
    """Designs data contracts and schemas for agent workflows.

    The DataContractDesigner creates comprehensive data contracts including:
    - Input/output schemas
    - Data validation rules
    - Type definitions
    - Documentation and examples

    Input Schema: data_contract_designer_input_schema
    Output Schema: data_contract_designer_output_schema

    Example:
        >>> designer = DataContractDesigner(llm_client)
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
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the DataContractDesigner.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="data_contract_designer",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
