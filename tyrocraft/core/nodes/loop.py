"""Loop nodes: a body repeated by count, condition or item."""

import asyncio
from contextlib import contextmanager
from typing import Any, Coroutine, Dict, Iterator, List, Set, Tuple, cast

from ..data_router import DataLayer
from ..status_logger import current_loop_iteration, current_path
from ..workflow_exceptions import LoopExecutionError, NodeExecutionError, is_rejection
from .base import _STOP_ERRORS, LoopProgress, NodeExecutionResult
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
        if condition_type == "until_success" and current_path.get() in self._loops:
            # A retry of the loop or of a node around it: it starts over
            await self._forget_results()
        progress = self._loops.setdefault(current_path.get(), LoopProgress())
        if condition_type == "for_each":
            return await self._execute_for_each(
                node_id, loop_config, loop_body, max_iterations, progress
            )

        # The other loop types: count, until_condition, until_success
        iteration_results: List[Dict[str, Any]] = []
        iteration = 0
        while iteration < max_iterations:
            iteration += 1
            try:
                with self._loop_errors(node_id, iteration, max_iterations):
                    # Check condition before executing (for count type, just iterate)
                    # In a retry of the loop, an iteration that had started goes on: the
                    # outputs are those of later ones until the finished ones are restored
                    if condition_type == "until_condition" and iteration not in progress.runs:
                        condition = loop_config.get("success_condition", "")
                        if self._evaluate_condition(condition, node_id):
                            break  # this iteration doesn't run
                        progress.runs[iteration] = True
                    # Execute loop body
                    results = await self._run_loop_body(node_id, loop_body, iteration - 1)
            except LoopExecutionError as e:
                # until_success tries again, unless a person rejected
                if condition_type != "until_success" or is_rejection(e):
                    raise
                if iteration >= max_iterations:
                    await self._forget_results()
                    raise
                iteration_results.append({})
                continue
            # Store iteration output
            iteration_results.append({r.node_id: r.output for r in results})
            if condition_type == "until_success":
                break
            # Count-based iteration
            if condition_type == "count":
                count = loop_config.get("count", max_iterations)
                if iteration >= count:
                    break
        return NodeExecutionResult(
            node_id=node_id,
            node_type="loop",
            output=_loop_output(loop_config, iteration_results),
            success=True,
            metadata={
                "condition_type": condition_type,
                "max_iterations": max_iterations,
                "actual_iterations": len(iteration_results),
            },
        )

    async def _forget_results(self) -> None:
        """Let the running ``until_success`` loop start over: each of its iterations runs all
        its nodes. Before it fails, too, for a run that resumes this one."""
        path = current_path.get()
        self._loops = {at: p for at, p in self._loops.items() if at[: len(path)] != path}
        if self._forget_callback is not None:
            await self._forget_callback()

    async def _execute_for_each(
        self,
        node_id: str,
        loop_config: Dict[str, Any],
        loop_body: List[str],
        max_iterations: int,
        progress: LoopProgress,
    ) -> NodeExecutionResult:
        """Execute a for_each loop: one iteration for each item that passes the filter,
        up to ``max_parallel_iterations`` (default 1) at a time. A retry keeps the items and
        what the filter said (``progress``), so that each iteration has the same item."""
        limit = loop_config.get("max_parallel_iterations", 1)
        filter_condition = loop_config.get("filter_condition")
        with self._loop_errors(node_id, 0, max_iterations):
            if progress.items is None:
                found = self._read_path(loop_config.get("iterate_over", ""), node_id)
                progress.items = list(found or [])
        items = progress.items
        filtered_out = 0
        started = 0  # iterations, without the skipped items

        def selected() -> Iterator[Tuple[int, int, Any]]:
            """The items to process with their index and iteration number, in order. An
            item is only looked at when its iteration can start."""
            nonlocal filtered_out, started
            for index, item in enumerate(items):
                # max_iterations counts processed items, not skipped ones
                if started >= max_iterations:
                    return
                with self._loop_errors(node_id, index, max_iterations):
                    if filter_condition and index not in progress.runs:
                        progress.runs[index] = self._evaluate_condition(
                            filter_condition, node_id, {"item": item}
                        )
                    if not progress.runs.get(index, True):
                        filtered_out += 1
                        continue
                    if limit > 1:  # else the first task node that starts checks it
                        self.check_token_budget(node_id)
                started += 1
                yield index, started - 1, item

        async def run(index: int, iteration: int, item: Any) -> Dict[str, Any]:
            """One iteration, with its item available: its nodes' outputs."""
            with self._loop_errors(node_id, index, max_iterations):
                self._data_router.store_output(f"{node_id}_current_item", item)
                try:
                    results = await self._run_loop_body(node_id, loop_body, iteration)
                finally:
                    self._data_router.clear_node_output(f"{node_id}_current_item")
            return {r.node_id: r.output for r in results}

        if limit > 1:
            iteration_results = await self._run_side_by_side(
                (run(*selection) for selection in selected()), limit
            )
        else:
            iteration_results = [await run(*selection) for selection in selected()]
        return NodeExecutionResult(
            node_id=node_id,
            node_type="loop",
            output=_loop_output(loop_config, iteration_results),
            success=True,
            metadata={
                "condition_type": "for_each",
                "max_iterations": max_iterations,
                "actual_iterations": started,
                "items_total": len(items),
                "items_filtered_out": filtered_out,
            },
        )

    async def _run_side_by_side(
        self, iterations: Iterator[Coroutine[Any, Any, Dict[str, Any]]], limit: int
    ) -> List[Dict[str, Any]]:
        """Run a loop's iterations, at most ``limit`` at a time; their results in order.

        Each has a data layer of its own. All are merged in order at the end, so later
        nodes read the outputs of the last iteration, not of the one that finished last.

        Once an iteration fails no other starts, and the running ones finish. Then the
        first error is raised, one that stops the run before others, then a person's
        rejection. A cancelled loop cancels its running iterations.
        """
        tasks: List[asyncio.Task[Dict[str, Any]]] = []
        running: Set[asyncio.Task[Dict[str, Any]]] = set()
        layers: List[DataLayer] = []
        not_started: List[BaseException] = []  # why the next iteration could not start
        starting = True
        try:
            while True:
                while starting and len(running) < limit:
                    try:
                        iteration = next(iterations, None)
                    except Exception as e:
                        not_started.append(e)
                        iteration = None
                    if iteration is None:
                        starting = False
                        break
                    with self._data_router.own_layer() as layer:
                        task = asyncio.create_task(iteration)
                    layers.append(layer)
                    tasks.append(task)
                    running.add(task)
                if not running:
                    break
                done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                if any(task.cancelled() or task.exception() for task in done):
                    starting = False
        except asyncio.CancelledError:
            # Stopped by cancel(), which stops the iterations' nodes too and lets no other
            # start: cancelled again, they would not wait until their end is recorded
            if asyncio.current_task() not in self._stopped:
                for task in running:
                    task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
            raise
        finally:
            for layer in layers:
                self._data_router.merge_layer(layer)
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        errors = [o for o in outcomes if isinstance(o, BaseException)] + not_started
        if errors:
            stops: List[BaseException] = [e for e in errors if isinstance(e, _STOP_ERRORS)]
            raise (stops or [e for e in errors if is_rejection(e)] or errors)[0]
        return cast(List[Dict[str, Any]], outcomes)

    @contextmanager
    def _loop_errors(self, node_id: str, iteration: int, max_iterations: int) -> Iterator[None]:
        """Raise what fails in the block as the loop's LoopExecutionError."""
        try:
            yield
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
        """Run one loop iteration (see ``_run_members``); the status logger records the
        (0-based) iteration.

        No iteration starts once the workflow budget or a time limit is used up.
        """
        self._check_deadline(node_id)
        token = current_loop_iteration.set(iteration)
        # Checkpoints of the body's nodes are keyed by the iteration (#294)
        path_token = current_path.set((*current_path.get(), str(iteration)))
        try:
            return await self._run_members(node_id, "loop", loop_body, "sequential")
        finally:
            current_path.reset(path_token)
            current_loop_iteration.reset(token)


def _loop_output(loop_config: Dict[str, Any], results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """A loop's output from its iterations' ``results`` in order; with
    ``accumulate_results: false`` it holds only the last one's."""
    iterations = len(results)
    if not loop_config.get("accumulate_results", True):
        results = results[-1:]
    return {"iterations": iterations, "results": results}
