"""Task Decomposer component implementation.

This component analyzes complex tasks and determines whether they should
be decomposed into smaller subtasks for better execution with targeted
prompt engineering methods.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class TaskDecomposer(BundledComponent):
    """Decomposes complex tasks into structured subtask workflows.

    The TaskDecomposer analyzes a task description and determines:
    - Whether decomposition is needed
    - How to break down the task into subtasks
    - Dependencies between subtasks
    - Execution strategy (sequential, parallel, DAG)

    Input Schema: task_decomposer_input_schema
    Output Schema: task_decomposer_output_schema

    Example:
        >>> decomposer = TaskDecomposer(llm_client)
        >>>
        >>> input_data = {
        ...     "task_description": "Analyze Q4 sales data and create executive report",
        ...     "user_context": "E-commerce company with 50k products"
        ... }
        >>>
        >>> result = decomposer.execute(input_data)
        >>> metadata = decomposer.get_execution_metadata()
        >>>
        >>> if result["decomposition_analysis"]["requires_decomposition"]:
        ...     subtasks = result["execution_plan"]["subtasks"]
        ...     print(f"Decomposed into {len(subtasks)} subtasks")
    """

    component_name = "task_decomposer"
