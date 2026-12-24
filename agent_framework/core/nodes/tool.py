"""Tool nodes: an MCP tool call without a model."""

import asyncio
from typing import Any, Dict

from ...dry_run import DryRunClient, minimal_instance
from ..mcp_tools import ToolNotApprovedError
from ..schema_validator import SchemaValidator
from .base import NodeBase, NodeExecutionResult


class ToolNodes(NodeBase):
    """Runs tool nodes."""

    async def _execute_tool_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Call the node's MCP tool (``tool_config``) with its mapped input as arguments; the
        result, checked against ``tool_config.output_schema`` if given, is the node's output.

        Side-effecting tools need approval as in a task node, and a failed or not approved
        call fails the node (the latter without retries). A dry run calls no tool: it answers with a value of the output
        schema.
        """
        node_id = node.get("node_id", "unknown")
        config = node.get("tool_config") or {}
        name = f"{config.get('server')}/{config.get('tool')}"
        input_data = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, input_data)
        schema = None
        if config.get("output_schema"):
            schema = self._schema_resolver.resolve_schema(config["output_schema"], node_id)
        if isinstance(self._llm_client, DryRunClient):
            output = minimal_instance(schema, schema) if schema else {}
        else:
            toolbox = await self._node_toolbox(node_id, [config], {})
            result = await toolbox.result_async(toolbox.specs[0], input_data)
            if result.is_error:
                error = ToolNotApprovedError if result.denied else ValueError
                raise error(f"Tool '{name}' failed: {result.text}")
            output = result.output()
        if schema is not None:
            valid, errors = SchemaValidator.validate(output, schema)
            if not valid:
                raise ValueError(f"Tool '{name}' output is invalid: " + "; ".join(errors))
        return NodeExecutionResult(
            node_id=node_id,
            node_type="tool",
            output=output,
            success=True,
            metadata={"tool": name},
        )
