"""Task Clarifier component implementation.

This component clarifies vague user tasks in a conversational style,
ensuring tasks are deeply specified to build agent-workflows.
"""
import json
from typing import Any, Optional

from agent_framework.core import SchemaLoader, PromptLoader, PrebuiltAgentComponent


class TaskClarifier(PrebuiltAgentComponent):
    """Clarify vague Tasks for agent workflows.

    The TaskClarifier creates clarified tasks including:
    - ...

    Input Schema: task_clarifier_input_schema (ToDo: not needed? > very simple)
    Output Schema: task_clarifier_output_schema

    Example:
        >>> designer = TaskClarifier(llm_client)
        ...
        >>> result = designer.execute_conversation()
        >>> metadata = designer.get_execution_metadata()
    """

    def __init__(
        self,
        llm_client: Any,
        schema_loader: SchemaLoader = SchemaLoader(),
        prompt_loader: PromptLoader = PromptLoader(),
        max_retries: int = 3
    ):
        """Initialize the TaskClarifier.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
        """
        super().__init__(
            component_name="task_clarifier",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries
        )

    def execute_conversation(
            self,
            conversation_starter: str = "Help me to clarify my vague task.",
            target_directory: Optional[str] = None
    ) -> None:
        result = self.execute(input_data={"user": conversation_starter})
        while not result["readiness_assessment"]["is_complete"]:
            print(f">>> completeness_score: {result["readiness_assessment"]["completeness_score"]}/100")
            recent_clarification: str = result["task_specification"]["clarification_history"][-1]["question"]
            print(f"assistant: {recent_clarification}")
            recent_answer: str = str(input("user: "))
            result = self.execute(input_data={"user": recent_answer})

        # return clarified task
        if target_directory is None:
            print("TASK CLARIFICATION COMPLETE!")
            print(result)
        else:
            task_name: str = str(result['task_specification']['task_name']).replace(" ", "_").lower()
            with open(f"{target_directory}/{task_name}.json", "w") as file:
                json.dump(result, file, indent=4)
