"""Task Clarifier component implementation.

This component clarifies vague user tasks in a conversational style,
ensuring tasks are deeply specified to build agent-workflows.
"""

import json
import time
from typing import Any, Dict, Literal, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


def terminal(text: str, color: Optional[Literal["green", "yellow", "red"]] = None) -> None:
    if color == "green":
        print(f"\033[92m{text}\033[00m")
    elif color == "yellow":
        print(f"\033[93m{text}\033[00m")
    elif color == "red":
        print(f"\033[91m{text}\033[00m")
    else:
        print(text)


class TaskClarifier(PrebuiltAgentComponent):
    """Transform vague user tasks into well-specified task definitions for agent workflows.

    The TaskClarifier implements a conversational interaction loop that iteratively
    refines user requests through targeted questions until the task specification
    reaches sufficient completeness (>= 75/100 score) to proceed to task decomposition.

    **Conversational Flow**:
    1. User provides initial task request
    2. LLM analyzes and asks clarifying questions
    3. User answers, providing more detail
    4. Loop continues until completeness threshold reached
    5. Returns fully specified task with end-to-end flow definition

    **Output Components**:
    - task_specification: Detailed task definition with input/processing/output flow
    - readiness_assessment: Completeness score and confidence level
    - clarification_history: Full Q&A conversation record
    - metadata: Conversation turns count, timestamp, version

    **Schemas**:
    - Input: task_clarifier_input_schema.json
    - Output: task_clarifier_output_schema.json

    **Usage**:
        >>> clarifier = TaskClarifier(llm_client)
        >>> # Interactive clarification with terminal I/O
        >>> result = clarifier.execute_conversation(
        ...     conversation_starter="Analyze customer feedback",
        ...     accuracy_requirements="high",
        ...     target_directory="./output"
        ... )
        >>> print(result["task_specification"]["task_name"])
        >>> print(result["readiness_assessment"]["completeness_score"])
    """

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the TaskClarifier.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="task_clarifier",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )

    def execute_conversation(
        self,
        conversation_starter: str = "Help me to clarify my vague task.",
        accuracy_requirements: Literal["standard", "high", "critical"] = "high",
        target_directory: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute interactive task clarification conversation loop.

        Runs a conversational clarification session via terminal I/O, iteratively
        asking questions and gathering user responses until the task specification
        reaches completeness threshold (>= 75/100). Tracks total clarification time.

        Args:
            conversation_starter: Initial user message to start clarification.
                Defaults to generic prompt.
            accuracy_requirements: Required accuracy level, affects clarification depth.
                - "standard": Basic clarification
                - "high": Thorough clarification (default)
                - "critical": Maximum detail and precision
            target_directory: Optional output directory for clarified task JSON export.
                If None, prints result to console. If provided, saves as
                {task_name}.json in the specified directory.

        Returns:
            dict: TaskClarifier output containing:
                - task_specification: Complete task definition with end-to-end flow
                - readiness_assessment: is_complete, completeness_score, confidence
                - metadata: conversation_turns, clarification_timestamp, version,
                           total_clarification_time

        Raises:
            ValueError: If user provides empty input during conversation.

        Example:
            >>> clarifier = TaskClarifier(llm_client)
            >>> result = clarifier.execute_conversation(
            ...     conversation_starter="Build a customer analytics dashboard",
            ...     accuracy_requirements="critical",
            ...     target_directory="./clarified_tasks"
            ... )
            >>> # Interactive session with colored terminal output:
            >>> # Yellow: Questions and progress (completeness score)
            >>> # Red: Errors (empty input)
            >>> # Green: Completion message and export confirmation
        """

        def construct_input_data(
            user_message: str, conversation_history: Optional[list[dict[str, str]]] = None
        ) -> dict[str, Any]:
            return {
                "user": user_message,
                "session_context": {
                    "preferences": {"accuracy_requirements": accuracy_requirements}
                },
                "clarification_history": conversation_history or [],
            }

        start_time = time.time()
        result = self.execute(input_data=construct_input_data(user_message=conversation_starter))

        while not result["readiness_assessment"]["is_complete"]:
            completeness_score = result["readiness_assessment"]["completeness_score"]
            terminal(text=f">>> completeness_score: {completeness_score}/100", color="yellow")
            recent_clarification: str = result["task_specification"]["clarification_history"][-1][
                "question"
            ]
            terminal(text=f"assistant: {recent_clarification}", color="yellow")

            recent_answer = input("user: ").strip()
            if not recent_answer:
                terminal(text="ValueError: Non-empty user input required.", color="red")
                continue
            result = self.execute(
                input_data=construct_input_data(
                    user_message=recent_answer,
                    conversation_history=result["task_specification"]["clarification_history"],
                )
            )
        total_time_seconds = time.time() - start_time

        # Add total_clarification_time to metadata
        result["metadata"]["total_clarification_time"] = {
            "value": round(total_time_seconds, 2),
            "unit": "seconds",
        }

        terminal(text="TASK CLARIFICATION COMPLETE!", color="green")

        if target_directory is None:
            print(result)
        else:
            task_name: str = (
                str(result["task_specification"]["task_name"]).replace(" ", "_").lower()
            )
            output_path: str = f"{target_directory}/{task_name}.json"
            with open(output_path, "w") as file:
                json.dump(result, file, indent=4)
            terminal(text=f">>> clarified task exported to {output_path}", color="green")

        return result
