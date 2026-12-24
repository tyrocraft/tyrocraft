"""Group nodes: sub-nodes run in sequence or in parallel."""

from typing import Any, Dict

from ..workflow_exceptions import NodeExecutionError
from .base import NodeBase, NodeExecutionResult, _awaited


class GroupNodes(NodeBase):
    """Runs group nodes."""

    async def _execute_group_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a group node containing sub-nodes.

        Args:
            node: Group node definition
        Returns:
            NodeExecutionResult with combined outputs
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
        results = await _awaited(self._group_executor(group_nodes, execution_strategy))
        # Check for failures
        failed_nodes = [r for r in results if not r.success]
        if failed_nodes:
            errors = "; ".join(f"{r.node_id}: {r.error}" for r in failed_nodes)
            return NodeExecutionResult(
                node_id=node_id,
                node_type="group",
                success=False,
                error=f"Group execution failed: {errors}",
            )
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
