"""CREATE Prompt Builder component.

Best for: Complex generation, analysis, comprehensive outputs.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class CreatePromptBuilder(BundledComponent):
    """CREATE (Character, Request, Examples, Adjustments, Type, Extras) prompt builder.

    The CREATE method is ideal for:
    - Complex content generation
    - In-depth analysis tasks
    - Comprehensive reports and documentation
    - Tasks requiring nuanced character definition

    Input Schema: create_prompt_builder_input_schema (refs universal)
    Output Schema: create_output_prompt_builder_schema

    Example:
        >>> builder = CreatePromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    component_name = "create_prompt_builder"
