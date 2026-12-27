"""Tool nodes: an MCP tool call without a model."""

import asyncio
import logging
from typing import Any, Dict, Optional, cast

from ...dry_run import DryRunClient, minimal_instance
from ..escalations import EscalationStore
from ..mcp_tools import (
    Approval,
    ApprovalHandler,
    MCPConfigError,
    ToolConnectionError,
    ToolNotApprovedError,
)
from ..records import Escalation
from ..schema_validator import SchemaValidator
from ..status_logger import current_path
from .base import NodeBase, NodeExecutionResult

logger = logging.getLogger(__name__)


class ToolNodes(NodeBase):
    """Runs tool nodes."""

    async def _execute_tool_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Call the node's MCP tool (``tool_config``) with its mapped input as arguments; the
        result, checked against ``tool_config.output_schema`` if given, is the node's output.

        Side-effecting tools need approval as in a task node, unless a person approved this
        call before or the engine lets the tool run unattended. A failed or not approved
        call fails the node (the latter without retries). In a dry run see
        :meth:`_dry_run_output`.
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
            output = await self._dry_run_output(node_id, config, input_data, schema)
        else:
            toolbox = await self._node_toolbox(
                node_id, [config], {}, self._fixed_call_approval(name)
            )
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

    async def _dry_run_output(
        self, node_id: str, config: Dict[str, Any], input_data: Dict[str, Any], schema: Any
    ) -> Any:
        """A tool node's output in a dry run: a placeholder of the output schema. Only servers
        with ``dry_run`` are called, never for a tool with side effects, and if that gives no
        valid output, e.g. as the arguments are placeholders, it is a placeholder too."""
        server = self._mcp_tools.servers.get(config["server"]) if self._mcp_tools else None
        # Declared: not even connected to. Else its server may call the tool destructive
        if server is not None and server.dry_run and not server.has_side_effects(config["tool"]):
            try:
                toolbox = await self._node_toolbox(node_id, [config], {})
                if not toolbox.specs[0].side_effects:
                    result = await toolbox.result_async(toolbox.specs[0], input_data)
                    output = result.output()
                    if not result.is_error and (
                        schema is None or SchemaValidator.validate(output, schema)[0]
                    ):
                        return output
            except (MCPConfigError, ToolConnectionError) as e:
                logger.warning("Dry run: node %s gets a placeholder: %s", node_id, e)
        return minimal_instance(schema, schema) if schema else {}

    def _fixed_call_approval(self, tool: str) -> Optional[ApprovalHandler]:
        """How the calls of a tool node are approved, whose arguments no model chose (None:
        as a task node's). An engine's ``tool_approval_handler`` comes before it."""
        if tool in self._unattended_tools:
            return lambda call: Approval(True, unattended=True)
        return self._approve_fixed_call if self._can_ask_people() else None

    async def _approve_fixed_call(self, call: Dict[str, Any]) -> Approval:
        """Use a person's approval of exactly this call at a human node before it
        (``approves``), else ask."""
        node_id = call["node_id"]
        approvers = [
            node["node_id"]
            for node in self._definition.get("nodes", [])
            for action in (node.get("human_config") or {}).get("actions") or []
            if node_id in (action.get("approves") or [])
        ]
        if approvers:
            store = cast(EscalationStore, self._escalations)
            path = "/".join(current_path.get()) or node_id
            shown = {key: call[key] for key in ("node_id", "server", "tool", "arguments")}

            def use_approval() -> Optional[Escalation]:
                run_ids = [self._run_id, *self._resumed_runs()]
                return store.use_approval(run_ids, approvers, path, shown)

            used = await asyncio.to_thread(use_approval)
            if used is not None:
                by = used.resolution.responder if used.resolution else None
                return Approval(True, escalation_id=used.escalation_id, approved_by=by)
        return await self._approve_tool_call(call)
