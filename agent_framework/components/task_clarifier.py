"""Task Clarifier component implementation.

This component clarifies vague user tasks in a conversational style,
ensuring tasks are deeply specified to build agent-workflows.
"""
import json
import time
from enum import Enum
from typing import Any, Optional, Literal

from agent_framework.core import SchemaLoader, PromptLoader, PrebuiltAgentComponent


def terminal(text: str, color: Optional[Literal["green", "yellow", "red"]] = None) -> None:
    if color == "green":
        print("\033[92m{}\033[00m".format(text))
    elif color == "yellow":
        print("\033[93m{}\033[00m".format(text))
    elif color == "red":
        print("\033[91m{}\033[00m".format(text))
    else:
        print(text)



class TaskClarifier(PrebuiltAgentComponent):
    """Clarify vague Tasks for agent workflows.

    The TaskClarifier creates clarified tasks including:
    - task_specification
    - readiness_assessment
    - clarification_history

    Input Schema: task_clarifier_input_schema
    Output Schema: task_clarifier_output_schema

    Example:
        >>> clarifier = TaskClarifier(llm_client)
        ...
        >>> result = clarifier.execute_conversation()
        >>> metadata = clarifier.get_execution_metadata()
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
            accuracy_requirements: Literal["standard", "high", "critical"] = "high",
            target_directory: Optional[str] = None,
    ) -> dict[str, Any]:

        def construct_input_data(user_message: str, conversation_history: list[dict[str, str]] = []) -> dict[str, Any]:
            return {
                "user": user_message,
                "session_context": {"preferences": {"accuracy_requirements": accuracy_requirements}},
                "clarification_history": conversation_history
            }

        start_time = time.time()
        result = self.execute(input_data=construct_input_data(user_message=conversation_starter))

        while not result["readiness_assessment"]["is_complete"]:
            terminal(text=f">>> completeness_score: {result["readiness_assessment"]["completeness_score"]}/100", color="yellow")
            recent_clarification: str = result["task_specification"]["clarification_history"][-1]["question"]
            terminal(text=f"assistant: {recent_clarification}", color="yellow")

            if recent_answer := str(input("user: ")) is None:
                terminal(text="ValueError: Non-empty user input required.", color="red")
            result = self.execute(
                input_data=construct_input_data(
                    user_message=recent_answer,
                    conversation_history=result["task_specification"]["clarification_history"]
                )
            )
        total = time.time() - start_time
        # ToDo: update total_time (sec) in result

        terminal(text="TASK CLARIFICATION COMPLETE!", color="green")

        if target_directory is None:
            print(result)
        else:
            task_name: str = str(result['task_specification']['task_name']).replace(" ", "_").lower()
            output_path: str = f"{target_directory}/{task_name}.json"
            with open(output_path, "w") as file:
                json.dump(result, file, indent=4)
            terminal(text=f">>> clarified task exported to {output_path}", color="green")

        return result
