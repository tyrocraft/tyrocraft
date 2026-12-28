"""Conditions and branches: what conditional, switch and loop nodes share."""

import asyncio
import re
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, cast

from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathParserError

from ...dry_run import DryRunClient
from ..agent_memory import in_control_group
from ..dependency_graph import asks_person
from ..schema_utils import get_value_by_path
from ..status_logger import current_node_run_id, current_path
from ..workflow_exceptions import ConditionEvaluationError, NodeExecutionError
from .base import NodeBase, NodeExecutionResult, _awaited, asked_as_check


class ConditionBase(NodeBase):
    """Evaluates conditions against the workflow's data and runs the chosen branch."""

    def _evaluate_condition(
        self, condition: str, node_id: str, extra_context: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Evaluate a condition expression.

        Supports both JSONPath and simple expressions:
        - JSONPath: "$.input.document_type == 'contract'"
        - JSONPath: "$.workflow_input.items[0].price > 100"
        - Simple: "node_id.output.field == value"
        - Simple: "workflow_input.field > 10"
        - Simple: "node_id.output.success"

        Args:
            condition: Condition expression
            node_id: Node ID for error messages
            extra_context: Additional names for the expression (e.g. ``item`` in a
                loop filter); they take precedence over node outputs of the same name
        Returns:
            Boolean result of condition evaluation
        Raises:
            ConditionEvaluationError: If condition cannot be evaluated
        """
        if not condition:
            return True
        try:
            # Build evaluation context
            context = self._build_condition_context()
            if extra_context:
                context.update(extra_context)

            # Try JSONPath first if condition starts with $
            if condition.strip().startswith("$"):
                # Parse JSONPath condition
                # Pattern: JSONPath operator value
                # Note: >= and <= must come before > and < in the regex alternation
                match = re.match(r"^(\$\S+)\s*(>=|<=|==|!=|>|<)\s*(.+)$", condition.strip())
                path = match.group(1) if match else condition.strip()
                values = self._jsonpath_values(path, context, condition, node_id)
                if not values:
                    return False
                if not match:
                    # Pattern: just a JSONPath (truthy check)
                    return bool(values[0])
                _, operator, value_str = match.groups()
                right_value = self._parse_condition_value(value_str, context)
                return self._compare_values(values[0], operator, right_value)

            # Fall back to simple path resolution for backward compatibility
            # Simple pattern matching for common conditions
            # Pattern: path operator value
            # >= and <= must come before > and < (see the JSONPath branch above)
            match = re.match(r"^\s*(\S+)\s*(>=|<=|==|!=|>|<)\s*(.+?)\s*$", condition)
            if match:
                path, operator, value_str = match.groups()
                left_value = get_value_by_path(context, path)
                right_value = self._parse_condition_value(value_str, context)
                return self._compare_values(left_value, operator, right_value)
            # Pattern: just a path (truthy check)
            left_value = get_value_by_path(context, condition.strip())
            return bool(left_value)
        except ConditionEvaluationError:
            raise
        except Exception as e:
            raise ConditionEvaluationError(
                condition=condition,
                node_id=node_id,
                reason=str(e),
                workflow_id=self._workflow_id,
            ) from e

    def _build_condition_context(self) -> Dict[str, Any]:
        """Build the context for condition evaluation.

        Returns:
            Dictionary with workflow_input, available and node outputs
        """
        context = {
            "workflow_input": self._data_router.workflow_input,
            "available": self._data_router.available,
        }
        for node_id, output in self._data_router.node_outputs.items():
            context[node_id] = {"output": output}
        return context

    def _read_path(self, path: str, node_id: str) -> Any:
        """The value at a dot path or JSONPath (its first match) in the condition
        context, or None.

        Raises:
            ConditionEvaluationError: If the JSONPath is invalid
        """
        context = self._build_condition_context()
        if path.strip().startswith("$"):
            values = self._jsonpath_values(path.strip(), context, path, node_id)
            return values[0] if values else None
        return get_value_by_path(context, path)

    def _jsonpath_values(
        self, path: str, context: Dict[str, Any], condition: str, node_id: str
    ) -> List[Any]:
        """The values a JSONPath finds in the condition context.

        Raises:
            ConditionEvaluationError: If the JSONPath is invalid (names ``condition``)
        """
        try:
            return [match.value for match in jsonpath_parse(path).find(context)]
        except JsonPathParserError as e:
            raise ConditionEvaluationError(
                condition=condition,
                node_id=node_id,
                reason=f"Invalid JSONPath expression: {e}",
                workflow_id=self._workflow_id,
            ) from e

    def _parse_condition_value(self, value_str: str, context: Dict[str, Any]) -> Any:
        """Parse a condition value string.

        Args:
            value_str: String representation of value
            context: Evaluation context
        Returns:
            Parsed value (number, string, boolean, or resolved path)
        """
        value_str = value_str.strip()
        # Boolean
        if value_str.lower() == "true":
            return True
        if value_str.lower() == "false":
            return False
        # None
        if value_str.lower() == "none" or value_str.lower() == "null":
            return None
        # String (quoted)
        if (value_str.startswith('"') and value_str.endswith('"')) or (
            value_str.startswith("'") and value_str.endswith("'")
        ):
            return value_str[1:-1]
        # Number
        try:
            if "." in value_str:
                return float(value_str)
            return int(value_str)
        except ValueError:
            pass
        # Path reference
        return get_value_by_path(context, value_str)

    def _compare_values(self, left: Any, operator: str, right: Any) -> bool:
        """Compare two values using an operator.

        Args:
            left: Left operand
            operator: Comparison operator
            right: Right operand
        Returns:
            Boolean result
        """
        if operator == "==":
            return cast("bool", left == right)
        elif operator == "!=":
            return cast("bool", left != right)
        elif operator == ">":
            return cast("bool", left > right)
        elif operator == ">=":
            return cast("bool", left >= right)
        elif operator == "<":
            return cast("bool", left < right)
        elif operator == "<=":
            return cast("bool", left <= right)
        else:
            raise ValueError(f"Unknown operator: {operator}")

    async def _asked_before(self, people: Iterable[Any]) -> Set[str]:
        """Which of these human nodes, the branches of the running node, asked in this run
        before, in an earlier attempt of the nodes around it: a ``control`` that draws again
        must not drop an answer."""
        if self._escalations is None or isinstance(self._llm_client, DryRunClient):
            return set()
        path = current_path.get()
        return {
            person
            for person in set(people)
            if await asyncio.to_thread(
                self._escalations.was_asked, self._run_id, "/".join((*path, person)), "human_task"
            )
        }

    def _is_check(
        self, person: Optional[str], branch: Optional[str], share: float, asked: Set[str]
    ) -> bool:
        """Whether a ``control`` sends this case to a person instead of its ``branch``: a
        ``share`` of the cases at random, but the same for the node's own retries, and always
        if the person was ``asked`` before. Never if the branch asks a person itself, and not
        in a dry run."""
        nodes = {n["node_id"]: n for n in self._definition.get("nodes", [])}
        if isinstance(self._llm_client, DryRunClient) or asks_person(branch, nodes):
            return False
        if nodes.get(person or "", {}).get("node_type") != "human":
            return False
        return person in asked or in_control_group(
            current_node_run_id.get() or uuid.uuid4().hex, share
        )

    async def _choose_branch(
        self, node_id: str, node_type: str, decide: Callable[[], Dict[str, Any]]
    ) -> Tuple[Dict[str, Any], Optional[NodeExecutionResult]]:
        """Choose the branch of a conditional or switch with ``decide`` and run it
        (through the branch runner, if set: see :meth:`set_branch_runner`).

        Returns the decision and the branch's result (None without a branch). A
        successful branch's output is also stored under its own node ID, so later
        nodes can map ``<branch>.output`` as well as the container's
        ``branch_output`` (which the next loop iteration replaces).
        """
        callback = self._node_executor_callback
        if self._branch_runner is not None:
            decision, result = await self._branch_runner(decide)
        else:
            decision, result = decide(), None
            if decision["branch"]:
                if callback is None:
                    raise NodeExecutionError(
                        node_id=node_id,
                        node_type=node_type,
                        original_error=ValueError("Node executor callback not configured"),
                        workflow_id=self._workflow_id,
                    )
                with asked_as_check(decision):
                    result = await _awaited(callback({"node_id": decision["branch"]}))
        if result is not None and result.success:
            self._data_router.store_output(decision["branch"], result.output)
        return decision, result
