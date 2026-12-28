"""Conditional nodes: one of two branches."""

from typing import Any, Dict, Optional, Set

from ...dry_run import DryRunClient
from .base import NodeExecutionResult
from .conditions import ConditionBase


class ConditionalNodes(ConditionBase):
    """Runs conditional nodes."""

    async def _execute_conditional_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a conditional node.
        Evaluates the condition and executes the appropriate branch. With a ``control``, a
        random share of the cases that only its condition sends to a person go there too;
        then ``condition_result`` is that of the branch taken, and the output has
        ``control: true``.

        Args:
            node: Conditional node definition
        Returns:
            NodeExecutionResult from the selected branch
        """
        node_id = node.get("node_id", "unknown")
        conditional_config = node.get("conditional_config", {})
        condition = conditional_config.get("condition", "")

        branches = (conditional_config.get("if_true"), conditional_config.get("if_false"))
        control = conditional_config.get("control")
        asked = await self._asked_before(filter(None, branches)) if control else set()

        def decide() -> Dict[str, Any]:
            condition_result = self._evaluate_condition(condition, node_id)
            if checked := self._is_checked(conditional_config, condition_result, node_id, asked):
                condition_result = not condition_result
            branch = conditional_config.get("if_true" if condition_result else "if_false")
            decision = {"branch": branch, "condition_result": condition_result}
            return {**decision, "control": True} if checked else decision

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
                **({"control": True} if decision.get("control") else {}),
            },
            success=branch_result.success,
            error=branch_result.error,
            metadata={"evaluated_condition": condition},
        )

    def _is_checked(
        self, config: Dict[str, Any], result: bool, node_id: str, asked: Set[str]
    ) -> bool:
        """Whether a person is asked although the condition's ``result`` asks nobody (see
        :meth:`_is_check`). The control's condition is always evaluated: a mistake in it fails
        every such run, not a random share."""
        control = config.get("control")
        if not control or isinstance(self._llm_client, DryRunClient):
            return False
        taken, other = ("if_true", "if_false") if result else ("if_false", "if_true")
        if self._is_human(config.get(taken)):
            return False
        if self._evaluate_condition(control["condition"], node_id) is result:
            return False
        return self._is_check(config.get(other), config.get(taken), control["share"], asked)

    def _is_human(self, node_id: Optional[str]) -> bool:
        nodes = self._definition.get("nodes", [])
        return any(n["node_id"] == node_id and n.get("node_type") == "human" for n in nodes)
