"""Loop nodes: a body repeated by count, condition or item."""

from typing import Any, Dict, List, cast

from ..schema_utils import get_value_by_path
from ..status_logger import current_loop_iteration, current_path
from ..workflow_exceptions import LoopExecutionError, NodeExecutionError
from .base import _STOP_ERRORS, NodeExecutionResult, _awaited
from .conditions import ConditionBase


class LoopNodes(ConditionBase):
    """Runs loop nodes."""

    async def _execute_loop_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a loop node.

        Args:
            node: Loop node definition
        Returns:
            NodeExecutionResult with the iteration count and the iterations' outputs (the
            last one's only with ``accumulate_results: false``)
        """
        node_id = node.get("node_id", "unknown")
        loop_config = node.get("loop_config", {})
        condition_type = loop_config.get("condition_type", "count")
        max_iterations = loop_config.get("max_iterations", 10)
        loop_body = loop_config.get("loop_body", [])
        if not self._group_executor:
            raise NodeExecutionError(
                node_id=node_id,
                node_type="loop",
                original_error=ValueError("Group executor not configured"),
                workflow_id=self._workflow_id,
            )
        iteration_results: List[Dict[str, Any]] = []
        iteration = 0
        try:
            # Handle for_each separately to properly inject current item
            if condition_type == "for_each":
                iterate_over = loop_config.get("iterate_over", "")
                items = get_value_by_path(self._build_condition_context(), iterate_over)
                if not items:
                    items = []
                filter_condition = loop_config.get("filter_condition")
                filtered_out = 0
                started = 0  # iterations, without the skipped items

                # Iterate over each item
                for iteration, item in enumerate(items):  # noqa: B007 - for LoopExecutionError
                    # max_iterations counts processed items, not skipped ones
                    if started >= max_iterations:
                        break
                    if filter_condition and not self._evaluate_condition(
                        filter_condition, node_id, {"item": item}
                    ):
                        filtered_out += 1
                        continue

                    # Inject current item into data router
                    self._data_router.store_output(f"{node_id}_current_item", item)

                    try:
                        # Execute loop body with current item available
                        started += 1
                        results = await self._run_loop_body(node_id, loop_body, started - 1)

                        # Store iteration output
                        iteration_output = {r.node_id: r.output for r in results}
                        iteration_results.append(iteration_output)
                    finally:
                        # Clean up current item
                        self._data_router.clear_node_output(f"{node_id}_current_item")

                return NodeExecutionResult(
                    node_id=node_id,
                    node_type="loop",
                    output=_loop_output(loop_config, started, iteration_results),
                    success=True,
                    metadata={
                        "condition_type": condition_type,
                        "max_iterations": max_iterations,
                        "actual_iterations": started,
                        "items_total": len(items),
                        "items_filtered_out": filtered_out,
                    },
                )

            # Handle other loop types (count, until_condition, until_success)
            while iteration < max_iterations:
                iteration += 1
                # Check condition before executing (for count type, just iterate)
                if condition_type == "until_condition":
                    condition = loop_config.get("success_condition", "")
                    if self._evaluate_condition(condition, node_id):
                        break
                # Execute loop body
                results = await self._run_loop_body(node_id, loop_body, iteration - 1)
                # Store iteration output
                iteration_output = {r.node_id: r.output for r in results}
                iteration_results.append(iteration_output)
                # Check for success condition
                if condition_type == "until_success":
                    all_success = all(r.success for r in results)
                    if all_success:
                        break
                # Count-based iteration
                if condition_type == "count":
                    count = loop_config.get("count", max_iterations)
                    if iteration >= count:
                        break
            return NodeExecutionResult(
                node_id=node_id,
                node_type="loop",
                output=_loop_output(loop_config, iteration, iteration_results),
                success=True,
                metadata={
                    "condition_type": condition_type,
                    "max_iterations": max_iterations,
                    "actual_iterations": iteration,
                },
            )
        except _STOP_ERRORS:
            raise
        except Exception as e:
            raise LoopExecutionError(
                node_id=node_id,
                iteration=iteration,
                max_iterations=max_iterations,
                reason=str(e),
                workflow_id=self._workflow_id,
            ) from e

    async def _run_loop_body(
        self, node_id: str, loop_body: List[str], iteration: int
    ) -> List[NodeExecutionResult]:
        """Run one loop iteration; the status logger records the (0-based) iteration.

        No iteration starts once the workflow budget or a time limit is used up.
        """
        assert self._group_executor is not None
        self._check_deadline(node_id)
        token = current_loop_iteration.set(iteration)
        # Checkpoints of the body's nodes are keyed by the iteration (#294)
        path_token = current_path.set((*current_path.get(), str(iteration)))
        try:
            return cast(
                List[NodeExecutionResult],
                await _awaited(self._group_executor(loop_body, "sequential")),
            )
        finally:
            current_path.reset(path_token)
            current_loop_iteration.reset(token)


def _loop_output(
    loop_config: Dict[str, Any], iterations: int, results: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """A loop's output from its iterations' ``results`` in order; with
    ``accumulate_results: false`` it holds only the last one's."""
    if not loop_config.get("accumulate_results", True):
        results = results[-1:]
    return {"iterations": iterations, "results": results}
