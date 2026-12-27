"""Group nodes: sub-nodes run in sequence or in parallel."""

from typing import Any, Dict

from ..workflow_exceptions import NodeExecutionError
from .base import NodeBase, NodeExecutionResult


class GroupNodes(NodeBase):
    """Runs group nodes."""

    async def _execute_group_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a group node containing sub-nodes.

        Args:
            node: Group node definition
        Returns:
            NodeExecutionResult with the combined outputs of the members that succeeded
        """
        node_id = node.get("node_id", "unknown")
        group_nodes = node.get("group_nodes", [])
        execution_strategy = node.get("group_execution", "sequential")
        if not self._group_executor:
            raise NodeExecutionError(
                node_id=node_id,
                node_type="group",
                original_error=ValueError("Group executor not configured"),
                workflow_id=self._workflow_id,
            )
        # Execute sub-nodes
        results = await self._run_members(node_id, "group", group_nodes, execution_strategy)
        # Combine outputs
        combined_output: Dict[str, Any] = {}
        for result in results:
            combined_output[result.node_id] = result.output
        return NodeExecutionResult(
            node_id=node_id,
            node_type="group",
            output=combined_output,
            success=True,
            metadata={"sub_node_count": len(results)},
        )
