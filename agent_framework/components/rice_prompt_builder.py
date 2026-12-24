"""RICE Prompt Builder component.

Best for: Structured extraction, transformation, classification tasks.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class RicePromptBuilder(BundledComponent):
    """RICE (Role, Instructions, Context, Examples) prompt builder.

    The RICE method is ideal for:
    - Structured data extraction
    - Data transformation tasks
    - Classification and categorization
    - Tasks requiring clear role definition and examples

    Input Schema: rice_prompt_builder_input_schema (refs universal)
    Output Schema: rice_prompt_builder_output_schema

    Example:
        >>> builder = RicePromptBuilder(llm_client)
        >>>
        >>> input_data = {
        ...     "subtask": {...},
        ...     "method_recommendation": {"recommended_method": "RICE"}
        ... }
        >>>
        >>> result = builder.execute(input_data)
    """

    component_name = "rice_prompt_builder"
