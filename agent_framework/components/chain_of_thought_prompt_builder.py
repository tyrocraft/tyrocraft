"""Chain-of-Thought Prompt Builder component.

Best for: Multi-step reasoning, logical deduction, transparent reasoning.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class ChainOfThoughtPromptBuilder(BundledComponent):
    """Chain-of-Thought prompt builder.

    The Chain-of-Thought method is ideal for:
    - Multi-step reasoning tasks
    - Logical deduction and problem-solving
    - Tasks requiring transparent reasoning
    - Complex mathematical or analytical problems

    Input Schema: chain_of_thought_prompt_builder_input_schema (refs universal)
    Output Schema: chain_of_thought_prompt_builder_output_schema

    Example:
        >>> builder = ChainOfThoughtPromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    component_name = "chain_of_thought_prompt_builder"
