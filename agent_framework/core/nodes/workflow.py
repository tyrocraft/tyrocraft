"""Workflow nodes: another workflow run as one node."""

import asyncio
from typing import Any, Dict

from .base import NodeBase, NodeExecutionResult


class WorkflowNodes(NodeBase):
    """Runs workflow nodes."""

    async def _execute_workflow_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Run the node's workflow (``workflow_config``) as a child run on the node's
        mapped input; its output is the node's (see
        :mod:`~agent_framework.core.subworkflows`)."""
        node_id = node.get("node_id", "unknown")
        if self._workflow_runner is None:
            raise ValueError("Workflow nodes need the engine's workflow runner")
        config = node.get("workflow_config") or {}
        input_data = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, input_data)
        output, run_id = await self._workflow_runner(node_id, config, input_data)
        return NodeExecutionResult(
            node_id=node_id,
            node_type="workflow",
            output=output,
            success=True,
            metadata={"workflow": config.get("workflow"), "child_run_id": run_id},
        )
