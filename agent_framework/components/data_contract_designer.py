"""Data Contract Designer component implementation.

This component designs comprehensive data contracts and schemas for
agent inputs and outputs, ensuring clear data flow specifications.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class DataContractDesigner(BundledComponent):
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

    component_name = "data_contract_designer"
