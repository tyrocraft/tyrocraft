"""Conditional nodes: one of two branches."""

from typing import Any, Dict

from .base import NodeExecutionResult
from .conditions import ConditionBase


class ConditionalNodes(ConditionBase):
    """Runs conditional nodes."""

    async def _execute_conditional_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a conditional node.
        Evaluates the condition and executes the appropriate branch.

        Args:
            node: Conditional node definition
        Returns:
            NodeExecutionResult from the selected branch
        """
        node_id = node.get("node_id", "unknown")
        conditional_config = node.get("conditional_config", {})
        condition = conditional_config.get("condition", "")

        def decide() -> Dict[str, Any]:
            condition_result = self._evaluate_condition(condition, node_id)
            branch = conditional_config.get("if_true" if condition_result else "if_false")
            return {"branch": branch, "condition_result": condition_result}

        decision, branch_result = await self._choose_branch(node_id, "conditional", decide)
        condition_result, branch_id = decision["condition_result"], decision["branch"]
        if branch_result is None:
            # No branch to execute
            return NodeExecutionResult(
                node_id=node_id,
                node_type="conditional",
                output={"condition_result": condition_result, "branch_executed": None},
                success=True,
            )
        return NodeExecutionResult(
            node_id=node_id,
            node_type="conditional",
            output={
                "condition_result": condition_result,
                "branch_executed": branch_id,
                "branch_output": branch_result.output,
            },
            success=branch_result.success,
            error=branch_result.error,
            metadata={"evaluated_condition": condition},
        )
