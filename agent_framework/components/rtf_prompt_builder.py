"""RTF Prompt Builder component.

Best for: Straightforward tasks with clear requirements.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class RtfPromptBuilder(BundledComponent):
    """RTF (Role, Task, Format) prompt builder.

    The RTF method is ideal for:
    - Straightforward tasks
    - Clear, well-defined requirements
    - Tasks with simple input-output relationships
    - Direct transformations and generations

    Input Schema: rtf_prompt_builder_input_schema (refs universal)
    Output Schema: rtf_prompt_builder_output_schema

    Example:
        >>> builder = RtfPromptBuilder(llm_client)
        >>> result = builder.execute(input_data)
    """

    component_name = "rtf_prompt_builder"
