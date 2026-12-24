"""ReAct Prompt Builder component.

Best for: Tool-using agents, iterative problem-solving, multi-step tasks.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class ReactPromptBuilder(BundledComponent):
    """ReAct (Reasoning + Acting) prompt builder.

    The ReAct method is ideal for:
    - Tool-using agents
    - Iterative problem-solving
    - Multi-step tasks requiring action and reflection
    - Tasks that need external data or computation

    Input Schema: react_prompt_builder_input_schema (refs universal)
    Output Schema: react_prompt_builder_output_schema

    Example:
        >>> builder = ReactPromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    component_name = "react_prompt_builder"
