"""Tool Selector component implementation.

This component chooses the MCP tools a subtask's agent may call, from the
tools discovered on the engine's MCP servers.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class ToolSelector(PrebuiltAgentComponent):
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

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the ToolSelector.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="tool_selector",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
