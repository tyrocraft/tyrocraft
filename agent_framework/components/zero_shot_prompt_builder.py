"""Zero-Shot Prompt Builder component.

Best for: Simple, common, self-explanatory tasks.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class ZeroShotPromptBuilder(BundledComponent):
    """Zero-Shot Direct prompt builder.

    The Zero-Shot method is ideal for:
    - Simple, common tasks
    - Self-explanatory operations
    - Tasks where examples aren't necessary
    - Direct questions with clear answers

    Input Schema: zero_shot_prompt_builder_input_schema (refs universal)
    Output Schema: zero_shot_prompt_builder_output_schema

    Example:
        >>> builder = ZeroShotPromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    component_name = "zero_shot_prompt_builder"
