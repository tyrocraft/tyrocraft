"""Task Decomposer component implementation.

This component analyzes complex tasks and determines whether they should
be decomposed into smaller subtasks for better execution with targeted
prompt engineering methods.
"""

from typing import Any, Dict, Tuple

from agent_framework.core import BaseLLMComponent, SchemaManager
from agent_framework.core.prompt_loader import load_prompt, render_prompt


class TaskDecomposer(BaseLLMComponent):
    """Decomposes complex tasks into structured subtask workflows.

    The TaskDecomposer analyzes a task description and determines:
    - Whether decomposition is needed
    - How to break down the task into subtasks
    - Dependencies between subtasks
    - Execution strategy (sequential, parallel, DAG)

    Input Schema: task_decomposer_input
    Output Schema: task_decomposer_output

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> decomposer = TaskDecomposer(schema_manager, llm_client)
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
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the TaskDecomposer.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__(
            component_name="task_decomposer",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory=prompt_directory
        )

    def get_input_schema_name(self) -> str:
        """Return the input schema name.

        Returns:
            "task_decomposer_input"
        """
        return "task_decomposer_input"

    def get_output_schema_name(self) -> str:
        """Return the output schema name.

        Returns:
            "task_decomposer_output"
        """
        return "task_decomposer_output"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        """Prepare prompts for task decomposition.

        Loads the system prompt and creates a user prompt from the
        input data.

        Args:
            input_data: Validated input containing:
                - task_description: The task to analyze
                - user_context: Optional context about the user/domain

        Returns:
            Tuple of (system_prompt, user_prompt)
        """
        # Load system prompt (contains full decomposition instructions)
        system_prompt = load_prompt("task_decomposer", "system")

        # Create user prompt from input data
        task_description = input_data["task_description"]
        user_context = input_data.get("user_context", "")

        if user_context:
            user_prompt = f"""Task Description:
{task_description}

Context:
{user_context}

Please analyze this task and provide your decomposition analysis in JSON format."""
        else:
            user_prompt = f"""Task Description:
{task_description}

Please analyze this task and provide your decomposition analysis in JSON format."""

        return system_prompt, user_prompt
