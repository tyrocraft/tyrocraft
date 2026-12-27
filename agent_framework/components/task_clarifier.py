"""Task Clarifier component implementation.

This component clarifies vague user tasks in a conversational style,
ensuring tasks are deeply specified to build agent-workflows.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class TaskClarifier(BundledComponent):
    """Transform vague user tasks into well-specified task definitions for agent workflows.

    Each call is one turn of a conversation: it takes the user's words and the questions
    answered so far, and gives the next question, or the complete task (>= 75/100 score).
    The prebuilt workflow *Clarify a task* holds the whole conversation (in the Studio:
    *Describe it*).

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
        >>> turn = clarifier.execute({"user": "Analyze customer feedback", "clarification_history": []})
        >>> turn["readiness_assessment"]["is_complete"]
        False
        >>> turn["task_specification"]["clarification_history"][-1]["question"]  # ask the user
    """

    component_name = "task_clarifier"
