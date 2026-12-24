"""Method Recommender component implementation.

This component selects the optimal prompt engineering method for
a given task based on task characteristics and requirements.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class MethodRecommender(BundledComponent):
    """Recommends optimal prompt engineering method for tasks.

    The MethodRecommender analyzes task characteristics and selects the most
    appropriate prompt engineering method from available options:
    - RICE (Role, Instructions, Context, Examples)
    - CREATE (Character, Request, Examples, Adjustments, Type, Extras)
    - Chain-of-Thought
    - Few-Shot
    - RTF (Role, Task, Format)
    - Zero-Shot Direct
    - ReAct (Reasoning + Acting)

    Input Schema: prompt_method_recommender_input_schema
    Output Schema: prompt_method_recommender_output_schema

    Example:
        >>> recommender = MethodRecommender(llm_client)
        >>>
        >>> input_data = {
        ...     "subtask_specification": {
        ...         "description": "Extract key findings from research papers",
        ...         "operation_type": "extraction",
        ...         "context": {"domain": "academic research"}
        ...     }
        ... }
        >>>
        >>> result = recommender.execute(input_data)
        >>> metadata = recommender.get_execution_metadata()
    """

    component_name = "method_recommender"
