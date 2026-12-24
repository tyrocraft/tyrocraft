"""Tool Selector component implementation.

This component chooses the MCP tools a subtask's agent may call, from the
tools discovered on the engine's MCP servers.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class ToolSelector(BundledComponent):
    """Chooses the MCP tools for one subtask (possibly none).

    It maps the subtask's needs, including the tool needs the method
    recommender describes in prose, to concrete tools from ``available_tools``.
    WorkflowEngine.build() restricts its output to the ids of the tools it
    discovered, so it cannot choose a tool that does not exist.

    Input Schema: tool_selector_input_schema
    Output Schema: tool_selector_output_schema

    Example:
        >>> selector = ToolSelector(llm_client)
        >>> result = selector.execute({
        ...     "subtask": enriched_subtask,
        ...     "method_recommendation": method_recommender_output,
        ...     "available_tools": [
        ...         {"tool_id": "crm/lookup_customer", "server": "crm",
        ...          "tool": "lookup_customer", "description": "Look up a customer",
        ...          "parameters": ["query"], "side_effects": False},
        ...     ],
        ... })
        >>> result["selected_tools"]
        [{'tool_id': 'crm/lookup_customer', 'purpose': '...'}]
    """

    component_name = "tool_selector"
