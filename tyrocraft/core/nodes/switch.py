"""Switch nodes: the branch of a matching case."""

from typing import Any, Dict

from ..workflow_exceptions import ConditionEvaluationError
from .base import NodeExecutionResult
from .conditions import ConditionBase


class SwitchNodes(ConditionBase):
    """Runs switch nodes."""

    async def _execute_switch_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a switch/case node for multi-way routing.

        Evaluates a switch field and routes execution to the matching case node.
        Falls back to default case if no match is found. With a ``control``, a random share
        of the cases that it names go to its human node instead of theirs; then the output has
        ``control: true``.

        Args:
            node: Switch node definition with switch_config containing:
                - switch_field: JSONPath to field containing switch value
                - cases: Mapping of case values to node IDs
                - default: Optional default node ID
                - control: Optional random checks of cases that no longer go to a person
        Returns:
            NodeExecutionResult from the selected case branch
        """
        node_id = node.get("node_id", "unknown")
        switch_config = node.get("switch_config", {})
        switch_field = switch_config.get("switch_field", "")
        cases = switch_config.get("cases", {})
        default_case = switch_config.get("default")
        control = switch_config.get("control") or {}

        def decide() -> Dict[str, Any]:
            switch_value = self._evaluate_switch_field(switch_field, node_id)
            # Case values match as strings; else the default case, if any
            switch_value_str = str(switch_value) if switch_value is not None else None
            if switch_value_str is not None and switch_value_str in cases:
                branch, matched_case = cases[switch_value_str], switch_value_str
            elif default_case:
                branch, matched_case = default_case, "default"
            else:
                branch, matched_case = None, None
            decision = {
                "branch": branch,
                "switch_value": switch_value,
                "matched_case": matched_case,
            }
            person = control.get("cases", {}).get(switch_value_str)
            if (
                self._is_human(person)
                and not self._is_human(branch)
                and self._is_drawn(control["share"])
            ):
                return {**decision, "branch": person, "control": True}
            return decision

        decision, branch_result = await self._choose_branch(node_id, "switch", decide)
        switch_value, matched_case = decision["switch_value"], decision["matched_case"]
        target_node_id = decision["branch"]
        if branch_result is None:
            # No matching case and no default
            return NodeExecutionResult(
                node_id=node_id,
                node_type="switch",
                output={
                    "switch_value": switch_value,
                    "matched_case": None,
                    "branch_executed": None,
                },
                success=True,
                metadata={
                    "switch_field": switch_field,
                    "available_cases": list(cases.keys()),
                    "has_default": default_case is not None,
                },
            )

        return NodeExecutionResult(
            node_id=node_id,
            node_type="switch",
            output={
                "switch_value": switch_value,
                "matched_case": matched_case,
                "branch_executed": target_node_id,
                "branch_output": branch_result.output,
                **({"control": True} if decision.get("control") else {}),
            },
            success=branch_result.success,
            error=branch_result.error,
            metadata={
                "switch_field": switch_field,
                "available_cases": list(cases.keys()),
                "has_default": default_case is not None,
            },
        )

    def _evaluate_switch_field(self, switch_field: str, node_id: str) -> Any:
        """Evaluate the switch field to get the switch value.

        Supports both JSONPath expressions (starting with $) and simple
        dot-notation paths.

        Args:
            switch_field: JSONPath or simple path to the switch value
            node_id: Node ID for error messages
        Returns:
            The value at the specified path
        Raises:
            ConditionEvaluationError: If the field cannot be evaluated
        """
        if not switch_field:
            return None

        try:
            return self._read_path(switch_field, node_id)
        except ConditionEvaluationError:
            raise
        except Exception as e:
            raise ConditionEvaluationError(
                condition=switch_field,
                node_id=node_id,
                reason=str(e),
                workflow_id=self._workflow_id,
            ) from e
