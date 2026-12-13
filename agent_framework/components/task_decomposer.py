"""Task Decomposer component implementation.

This component analyzes complex tasks and determines whether they should
be decomposed into smaller subtasks for better execution with targeted
prompt engineering methods.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class TaskDecomposer(PrebuiltAgentComponent):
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

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the TaskDecomposer.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="task_decomposer",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
