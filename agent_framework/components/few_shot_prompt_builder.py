"""Few-Shot Prompt Builder component.

Best for: Pattern matching, style replication, example-driven tasks.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class FewShotPromptBuilder(BundledComponent):
    """Few-Shot prompt builder.

    The Few-Shot method is ideal for:
    - Pattern matching tasks
    - Style replication
    - Example-driven learning
    - Tasks where showing examples is more effective than explaining

    Input Schema: few_shot_prompt_builder_input_schema (refs universal)
    Output Schema: few_shot_prompt_builder_output_schema

    Example:
        >>> builder = FewShotPromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    component_name = "few_shot_prompt_builder"
