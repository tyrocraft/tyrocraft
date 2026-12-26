"""Tool Assigner component implementation.

This component makes the steps of a fixed plan, e.g. of a BPMN file, calls of the
available tools, for a workflow that runs without a model.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class ToolAssigner(BundledComponent):
    """Finds the tool that does a whole step in one call, for each step of a fixed plan.

    The TaskDecomposer does this for the plans it makes; a given plan names no tools.

    Input Schema: tool_assigner_input_schema
    Output Schema: tool_assigner_output_schema

    Example:
        >>> assigner = ToolAssigner(llm_client)
        >>> result = assigner.execute({
        ...     "steps": ["add_vat"],
        ...     "execution_plan": process.execution_plan,
        ...     "available_tools": tools,
        ... })
        >>> result["assignments"]
        [{'subtask_id': 'add_vat', 'reason': '...', 'tool': 'basic/calculate'}]
    """

    component_name = "tool_assigner"
