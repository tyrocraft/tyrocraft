"""Aggregator nodes: the outputs of several nodes combined."""

from typing import Any, Dict, List

from .base import NodeBase, NodeExecutionResult


class AggregatorNodes(NodeBase):
    """Runs aggregator nodes."""

    def _execute_aggregator_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute an aggregator node.

        Args:
            node: Aggregator node definition
        Returns:
            NodeExecutionResult with aggregated output
        """
        node_id = node.get("node_id", "unknown")
        aggregation_config = node.get("aggregation_config", {})
        source_nodes = aggregation_config.get("source_nodes", [])
        strategy = aggregation_config.get("strategy", "merge")
        # Collect results from source nodes
        results: List[Dict[str, Any]] = []
        for source_id in source_nodes:
            output = self._data_router.get_output(source_id)
            if output is not None:
                results.append(output)
        # Aggregate results
        aggregated = self._result_aggregator.aggregate(results, strategy, aggregation_config)
        return NodeExecutionResult(
            node_id=node_id,
            node_type="aggregator",
            output=aggregated,
            success=True,
            metadata={"strategy": strategy, "source_count": len(results)},
        )
