"""NodeExecutor: runs one node by its type and applies its error handling.

This module provides node execution functionality for workflow nodes.
"""

import asyncio
import contextlib
import contextvars
import importlib
import logging
import threading
import time
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Union,
    cast,
)

from .agent_memory import (
    lesson_from_output,
)
from .effects import call as call_maybe_async
from .nodes.aggregator import AggregatorNodes
from .nodes.base import (
    _STOP_ERRORS,
    BranchRunner,
    HookFunction,
    NodeExecutionResult,
    WorkflowRunner,
    _awaited,
    _node_deadline,
)
from .nodes.conditional import ConditionalNodes
from .nodes.function import FunctionNodes
from .nodes.group import GroupNodes
from .nodes.human import HumanNodes
from .nodes.loop import LoopNodes
from .nodes.switch import SwitchNodes
from .nodes.task import TaskNodes, _reviewer_note
from .nodes.tool import ToolNodes
from .nodes.workflow import WorkflowNodes
from .status_logger import (
    WorkflowStatusLogger,
    current_node_run_id,
    current_parent_node,
    current_path,
)
from .status_logger import report_status_async as _status
from .workflow_exceptions import (
    NodeExecutionError,
    WorkflowCancelledError,
    is_rejection,
    root_cause,
)

logger = logging.getLogger(__name__)

# error_handling.strategy values (common/enums.json error_handling_strategy)
ERROR_HANDLING_STRATEGIES = ("retry", "skip", "fallback", "escalate", "fail")
# Retries after the first attempt when error_handling.max_retries is not set
DEFAULT_MAX_RETRIES = 2
# Wait before retry n: n * RETRY_BACKOFF_SECONDS
RETRY_BACKOFF_SECONDS = 0.1
# Seconds per time unit (common/enums.json time_unit)
TIME_UNIT_SECONDS = {"milliseconds": 0.001, "seconds": 1.0, "minutes": 60.0, "hours": 3600.0}
# The actions a person may take on a node whose error handling escalates and
# waits (error_handling.wait_for_human); provide_output gets the node's output schema
FAILURE_ACTIONS: Dict[str, Dict[str, Any]] = {
    "retry": {
        "id": "retry",
        "label": "Retry",
        "outcome": "retry",
        "description": "Run the node once more; a note is added to a task node's prompt",
        "response_schema": {
            "type": ["object", "null"],
            "properties": {"note": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    "provide_output": {
        "id": "provide_output",
        "label": "Provide the output",
        "outcome": "continue",
        "description": "Enter the node's output yourself",
    },
    "skip": {"id": "skip", "label": "Skip the node", "outcome": "skip"},
    "fail": {"id": "fail", "label": "Fail the node", "outcome": "fail"},
}


def timeout_to_seconds(spec: Any) -> Optional[float]:
    """Seconds of a ``{"value": ..., "unit": ...}`` timeout (unit default: seconds).

    None if ``spec`` has no positive value.
    """
    if not isinstance(spec, dict) or not spec.get("value"):
        return None
    return float(spec["value"]) * TIME_UNIT_SECONDS[spec.get("unit", "seconds")]


def resolve_function(
    ref: str, registered: Dict[str, HookFunction], allow_import: bool
) -> HookFunction:
    """The function a hook or escalation_handler names.

    A registered name wins. Otherwise, only with ``allow_import`` (the engine's
    ``allow_import_hooks``), ``ref`` is imported as a ``module.function`` path.

    Raises:
        ValueError: If ``ref`` is not registered and import paths are not allowed
    """
    if ref in registered:
        return registered[ref]
    if not allow_import:
        raise ValueError(
            f"'{ref}' is not a registered function and import paths are not allowed "
            "(allow_import_hooks=False)"
        )
    module_path, func_name = ref.rsplit(".", 1)
    return cast(HookFunction, getattr(importlib.import_module(module_path), func_name))


async def call_hook(
    name: str,
    ref: str,
    registered: Dict[str, HookFunction],
    allow_import: bool,
    context: Dict[str, Any],
    log: logging.Logger,
) -> None:
    """Call the lifecycle hook ``name`` with ``context`` (awaited if it is a coroutine
    function, else in a thread). Its errors are logged to ``log`` and don't fail the run.

    ``ref`` names the function, as in :func:`resolve_function`.
    """
    try:
        await call_maybe_async(resolve_function(ref, registered, allow_import), context)
    except Exception as e:
        log.warning("Hook '%s' failed: %s", name, e, exc_info=log.isEnabledFor(logging.DEBUG))


class NodeExecutor(
    TaskNodes,
    GroupNodes,
    AggregatorNodes,
    ConditionalNodes,
    LoopNodes,
    SwitchNodes,
    HumanNodes,
    FunctionNodes,
    ToolNodes,
    WorkflowNodes,
):
    """Executes individual workflow nodes.

    This class is responsible for:
    - Executing task nodes using AgentComponent
    - Executing group nodes (sequential or parallel sub-nodes)
    - Executing conditional nodes (branch selection)
    - Executing loop nodes (iteration control)
    - Executing aggregator nodes (result combination)

    The NodeExecutor works with SchemaResolver for loading configurations
    and DataRouter for data flow between nodes.

    Attributes:
        schema_resolver: Resolver for schemas and prompts
        llm_client: LLM client for task node execution
        data_router: Data router for input/output mapping

    Example:
        >>> executor = NodeExecutor(
        ...     schema_resolver=resolver,
        ...     llm_client=llm_client,
        ...     data_router=router
        ... )
        >>> result = executor.execute_node(node_definition)
    """

    def set_workflow_deadline(self, timeout: float, start_time: float) -> None:
        """Set the workflow's time budget: ``timeout`` seconds from ``start_time``.

        Call it when the run starts (``start_time`` from ``time.time()``): the
        run's clock equals real time until it first waits for a person.
        """
        self._workflow_timeout = timeout
        self._workflow_deadline = start_time + timeout

    def set_group_executor(
        self,
        executor: Callable[
            [List[str], str],
            Union[List[NodeExecutionResult], Awaitable[List[NodeExecutionResult]]],
        ],
    ) -> None:
        """Set the callback for executing group nodes.

        This callback is called when a group node needs to execute its
        sub-nodes. The callback receives the list of node IDs and the
        execution strategy.

        Args:
            executor: Callback function (node_ids, strategy) -> results (or an
                awaitable of them)
        """
        self._group_executor = executor

    def set_node_executor_callback(
        self,
        callback: Callable[
            [Dict[str, Any]], Union[NodeExecutionResult, Awaitable[NodeExecutionResult]]
        ],
    ) -> None:
        """Set the callback for executing individual nodes.

        This callback is used for conditional and loop nodes to execute
        their branches.

        Args:
            callback: Callback function (node_definition) -> result (or an awaitable of it)
        """
        self._node_executor_callback = callback

    def set_branch_runner(self, runner: BranchRunner) -> None:
        """Set the callback that chooses and runs the branch of a conditional or switch.

        It gets a ``decide`` function returning the decision (``{"branch": node ID
        or None, ...}``), or an awaitable of it if the engine asks for extra checks,
        and returns the decision and the branch's result (None
        without a branch). The engine's keeps the decision and the branch's result
        as checkpoints, so a resumed run doesn't decide a finished choice again
        (#306). Without one, ``decide`` is called and the branch runs through the
        node executor callback.
        """
        self._branch_runner = runner

    def set_workflow_runner(self, runner: WorkflowRunner) -> None:
        """Set the callback that runs a workflow node's workflow as a child run."""
        self._workflow_runner = runner

    def set_forget_callback(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Set the callback awaited when the running node, an ``until_success`` loop, starts
        over or used up its iterations: what its nodes returned must not be used again."""
        self._forget_callback = callback

    def set_upstream_resolver(self, resolver: Callable[[str], List[str]]) -> None:
        """Set the callback that lists a node's upstream nodes, nearest first.

        Used to find the model recommender whose output a task node inherits
        (auto-injection). Without it, only the node's direct dependencies count.
        """
        self._upstream_resolver = resolver

    async def _call_hook(self, hook_name: str, context: Dict[str, Any]) -> None:
        """Call a lifecycle hook if the workflow has it (see call_hook)."""
        if ref := self._hooks.get(hook_name):
            functions, allow_import = self._hook_functions, self._allow_import_hooks
            await call_hook(hook_name, ref, functions, allow_import, context, logger)

    def execute_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """:meth:`execute_node_async`, blocking (``asyncio.run``; in a thread of its own
        when an event loop is running in this one)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.execute_node_async(node))
        outcome: List[Any] = []
        context = contextvars.copy_context()

        def run() -> None:
            try:
                outcome.append(context.run(asyncio.run, self.execute_node_async(node)))
            except BaseException as e:  # noqa: BLE001 - re-raised in the caller
                outcome.append(e)

        thread = threading.Thread(target=run, name="workflow-node")
        thread.start()
        thread.join()
        if isinstance(outcome[0], BaseException):
            raise outcome[0]
        return cast(NodeExecutionResult, outcome[0])

    async def execute_node_async(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a single workflow node.

        Dispatches to the appropriate executor based on node type.
        Applies error handling strategy if configured. With a status logger,
        records the node's start and outcome; nodes it runs itself (group,
        loop, switch and conditional children) are recorded with it as parent.

        The node runs in the calling task (its LLM requests, tool calls, hooks and
        waits are awaited; store writes and other blocking work run in threads).
        :meth:`cancel` cancels the tasks running nodes: their nodes raise
        WorkflowCancelledError.

        Args:
            node: Node definition dictionary
        Returns:
            NodeExecutionResult with output or error
        Raises:
            NodeExecutionError: If execution fails
        """
        task = asyncio.current_task()
        owner = task is not None and task not in self._tasks
        if owner:
            assert task is not None
            self._loop = asyncio.get_running_loop()
            self._tasks.add(task)
        try:
            return await self._execute_node(node)
        except asyncio.CancelledError:
            stopped = self._stop_error()  # not turned into WorkflowCancelledError yet
            if stopped is None:
                raise
            raise stopped from None
        finally:
            if owner:
                assert task is not None
                self._tasks.discard(task)
                self._stopped.discard(task)

    async def _execute_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """execute_node_async, once the task is registered. A node of a task stopped by
        :meth:`cancel` is recorded as failed with WorkflowCancelledError."""
        await self._check_cancelled()
        if self._status_logger is None:
            return await self._execute_node_with_strategy(node)

        node_run_id = await _status(
            self._status_logger.node_started, self._run_id, self._workflow_id, node
        )
        parent_token = current_parent_node.set(node.get("node_id", "unknown"))
        node_run_token = current_node_run_id.set(node_run_id)
        try:
            result = await self._execute_node_with_strategy(node)
            if self.cancelled_by is not None:  # aborted meanwhile: discard its result
                raise WorkflowCancelledError(self._workflow_id, self.cancelled_by)
        except asyncio.CancelledError:
            # Stopped by cancel(): WorkflowCancelledError; else the task was cancelled
            # (e.g. the worker lost the run): the node fails, the task stays cancelled
            stopped = self._stop_error()
            if node_run_id:
                await self._record_node_failure(
                    node_run_id,
                    stopped or WorkflowCancelledError(self._workflow_id, "task cancelled"),
                    only_if_open=True,
                )
            if stopped is None:
                raise
            raise stopped from None
        except Exception as e:
            if node_run_id:
                await self._record_node_failure(node_run_id, e)
            raise
        finally:
            current_node_run_id.reset(node_run_token)
            current_parent_node.reset(parent_token)
        if node_run_id:
            await _status(self._status_logger.node_finished, node_run_id, result=result)
            if self._status_logger.capture_payloads:
                await _status(
                    self._status_logger.record_payload,
                    self._run_id,
                    "output",
                    result.output,
                    node_run_id=node_run_id,
                    node_id=node.get("node_id"),
                )
        return result

    async def _record_node_failure(
        self, node_run_id: str, error: BaseException, only_if_open: bool = False
    ) -> None:
        """Record a node execution as failed. Once the run is cancelled, only while its
        record is still open: an aborted node that ends after its record was closed
        (e.g. failed by a resumed attempt) changes nothing."""
        await _status(
            cast(WorkflowStatusLogger, self._status_logger).node_finished,
            node_run_id,
            error=error,
            only_if_open=only_if_open or self.cancelled_by is not None,
        )

    def cancel(self, cancelled_by: str, stop_nodes: bool = True) -> None:
        """Stop the run: every node that starts from now on raises WorkflowCancelledError,
        and (with ``stop_nodes``) the tasks running nodes are cancelled, so their
        nodes raise it too: in-flight LLM requests, tool calls, hooks, retry
        backoffs and waits for people end at once. Nodes that finish anyway are
        recorded as cancelled, not with their result.

        The engine passes ``stop_nodes=False`` when the run's own task was
        cancelled: its node tasks are cancelled with it (and stay cancelled).

        Not aborted, but no longer waited for: requests of synchronous LLM clients
        and synchronous hooks (they run in threads, which finish on their own)."""
        self.cancelled_by = cancelled_by
        workflow_id = self._workflow_id
        self.requests.abort(lambda: WorkflowCancelledError(workflow_id, cancelled_by))
        loop = self._loop
        if not stop_nodes or loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._stop_nodes()
        else:
            with contextlib.suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(self._stop_nodes)

    def _stop_nodes(self) -> None:
        """Cancel the tasks running nodes (on their loop)."""
        for task in list(self._tasks - self._stopped):
            self._stopped.add(task)
            task.cancel()

    def _stop_error(self) -> Optional[WorkflowCancelledError]:
        """For a CancelledError in a task :meth:`cancel` stopped: the error its node
        raises instead (once per stop); else None."""
        task = asyncio.current_task()
        if task is None or task not in self._stopped:
            return None
        self._stopped.discard(task)
        task.uncancel()
        return WorkflowCancelledError(self._workflow_id, self.cancelled_by or "cancelled")

    async def _check_cancelled(self) -> None:
        """Raise WorkflowCancelledError if someone asked to cancel the run."""
        if self.cancelled_by is not None:
            raise WorkflowCancelledError(self._workflow_id, self.cancelled_by)
        if self._escalations is None:
            return
        cancelled_by = await asyncio.to_thread(self._escalations.cancel_requested, self._run_id)
        if cancelled_by is not None:
            raise WorkflowCancelledError(self._workflow_id, cancelled_by)

    async def _execute_node_with_strategy(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a node with its error handling strategy (see execute_node).

        Every strategy except ``fail`` first retries a failing node up to
        ``max_retries`` times (default 2, so 3 attempts; 0 for an ``until_success``
        loop, whose iterations are its attempts; a person's decision in it is not
        retried), then:

        - ``retry``: fails the node
        - ``skip``: returns an empty successful result marking the error
        - ``fallback``: runs ``fallback_node`` in its place
        - ``escalate``: calls ``escalation_handler``, then fails the node; with
          ``wait_for_human`` (and an escalation store) a person decides instead
          (see ``_decide_failure``)
        - ``fail``: fails the node after the first failed attempt
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")

        # Get error handling configuration (node-level overrides global)
        error_handling = self._get_error_handling_config(node)
        strategy = error_handling.get("strategy", "retry")
        if strategy not in ERROR_HANDLING_STRATEGIES:
            strategy = "retry"

        # Call on_node_start hook
        await self._call_hook(
            "on_node_start",
            {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "timestamp": time.time(),
            },
        )

        start_time = time.time()
        # A person's decision (a human node's "fail" action) is not retried
        max_retries = (
            0
            if strategy == "fail" or node_type == "human"
            else self._max_retries(node, error_handling)
        )
        try:
            result = await self._execute_with_retries(node, max_retries)
        except _STOP_ERRORS:
            raise
        except Exception as e:
            error = e
        else:
            result.metadata["error_handling_strategy"] = strategy
            result.metadata["max_retries"] = max_retries
            if strategy == "fallback":
                result.metadata["fallback_used"] = False
            await self._complete(node, result, start_time)
            return result

        if strategy == "skip":
            result = NodeExecutionResult(
                node_id=node_id,
                node_type=node_type,
                success=True,
                output={},
                attempts=max_retries + 1,
                metadata={
                    "error_handling_strategy": "skip",
                    "skipped_due_to_error": str(error),
                    "error_type": type(error).__name__,
                    "error_cause": type(root_cause(error)).__name__,
                },
            )
            await self._complete(node, result, start_time)
            return result
        if strategy == "fallback":
            return await self._run_fallback(node, error_handling, error, start_time)
        if strategy == "escalate":
            await self._escalate(node, error_handling, error)
            if error_handling.get("wait_for_human") and self._can_ask_people():
                return await self._decide_failure(
                    node, error_handling, error, start_time, max_retries + 1
                )
        raise await self._fail(node, error, start_time, attempts=max_retries + 1)

    async def _decide_failure(
        self,
        node: Dict[str, Any],
        error_handling: Dict[str, Any],
        error: Exception,
        start_time: float,
        attempts: int,
    ) -> NodeExecutionResult:
        """Ask a person what to do with a failed node (``wait_for_human``), until it ends.

        ``retry`` runs the node once more (with the person's note in a task
        node's prompt) and asks again if it fails; ``provide_output`` uses the
        person's response as the output; ``skip`` skips the node; ``fail`` fails it.
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        config = error_handling.get("escalation") or {}
        actions = [
            {**FAILURE_ACTIONS[action_id]}
            for action_id in config.get("actions") or list(FAILURE_ACTIONS)
        ]
        for action in actions:
            if action["id"] == "provide_output":
                action["response_schema"] = self._output_schema(node)
        human_retries = 0
        while True:
            resolution, escalation_id = await self._ask_person(
                "node_failure",
                config.get("title") or f"Node '{node_id}' failed",
                actions,
                node_id=node_id,
                message=config.get("message") or f"{type(error).__name__}: {error}",
                severity=config.get("severity", "high"),
                context={
                    "node_id": node_id,
                    "node_type": node_type,
                    "error": str(error),
                    "error_type": type(error).__name__,
                    "attempts": attempts + human_retries,
                },
                timeout_seconds=config.get("timeout_seconds"),
                on_timeout=config.get("on_timeout"),
            )
            outcome = resolution.outcome
            metadata = {
                "error_handling_strategy": "escalate",
                "escalation_id": escalation_id,
                "action": resolution.action,
                "responder": resolution.responder,
                "human_retries": human_retries,
            }
            if outcome == "retry":
                human_retries += 1
                note = (resolution.response or {}).get("note")
                token = _reviewer_note.set(note)
                try:
                    result = await self._execute_with_retries(node, 0)
                except _STOP_ERRORS:
                    raise
                except Exception as e:
                    error = e
                    continue
                finally:
                    _reviewer_note.reset(token)
                result.metadata.update({**metadata, "human_retries": human_retries})
                if note and result.success:
                    await asyncio.to_thread(self._propose, node, note, resolution.responder)
                await self._complete(node, result, start_time)
                return result
            if outcome == "continue":
                result = NodeExecutionResult(
                    node_id=node_id,
                    node_type=node_type,
                    success=True,
                    output=resolution.response or {},
                    attempts=attempts + human_retries,
                    metadata={**metadata, "output_provided_by": resolution.responder},
                )
                if resolution.response:
                    lesson = lesson_from_output(resolution.response)
                    await asyncio.to_thread(self._propose, node, lesson, resolution.responder)
                await self._complete(node, result, start_time)
                return result
            if outcome == "skip":
                result = NodeExecutionResult(
                    node_id=node_id,
                    node_type=node_type,
                    success=True,
                    output={},
                    attempts=attempts + human_retries,
                    metadata={
                        **metadata,
                        "skipped_due_to_error": str(error),
                        "error_type": type(error).__name__,
                    },
                )
                await self._complete(node, result, start_time)
                return result
            failure = await self._fail(node, error, start_time, attempts=attempts + human_retries)
            failure.rejected = True
            raise failure

    def _output_schema(self, node: Dict[str, Any]) -> Dict[str, Any]:
        """A task node's resolved output schema (any object for other nodes)."""
        source = (node.get("agent_component") or {}).get("output_schema")
        if not source:
            return {"type": "object"}
        return self._schema_resolver.resolve_schema(source, node.get("node_id"))

    @staticmethod
    def _max_retries(node: Dict[str, Any], error_handling: Dict[str, Any]) -> int:
        """Retries after the first attempt (error_handling.max_retries, default 2; 0 for
        an ``until_success`` loop)."""
        repeats = (node.get("loop_config") or {}).get("condition_type") == "until_success"
        value = error_handling.get("max_retries", 0 if repeats else DEFAULT_MAX_RETRIES)
        return max(int(value), 0)

    def _time_limit(self, node: Dict[str, Any]) -> Optional[float]:
        """Seconds an attempt of the node may take (None: no limit of its own).

        The smallest of its ``timeout`` and the inherited
        ``max_node_execution_time_seconds``. For task nodes, the engine's override
        replaces both, and its default applies where neither is set.
        """
        is_task = node.get("node_type", "task") == "task"
        if is_task and self._limits.node_timeout_override_seconds:
            return self._limits.node_timeout_override_seconds
        own = (timeout_to_seconds(node.get("timeout")), self._constraint_timeout)
        limit = min((t for t in own if t), default=None)
        default = self._limits.default_node_timeout_seconds
        return default if limit is None and is_task else limit

    async def _execute_with_retries(
        self, node: Dict[str, Any], max_retries: int
    ) -> NodeExecutionResult:
        """Run a node up to 1 + max_retries times; raise the last error if every attempt fails.
        A person's decision (``is_rejection``), also in a nested node, is raised at once.

        Each attempt has the node's time limit (``_time_limit``). Nested nodes and LLM
        requests get the time left (see ``_current_deadline``); an attempt that
        runs past the limit fails. Before each attempt the workflow budget and
        any enclosing node's limit are checked (``_check_deadline``).

        Raises:
            WorkflowTimeoutError: If the workflow budget is used up (not retried)
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        limit = self._time_limit(node)
        last_error: Optional[Exception] = None
        for attempt in range(1, max_retries + 2):
            if attempt > 1:
                await asyncio.sleep(RETRY_BACKOFF_SECONDS * (attempt - 1))  # cancel() ends it
                await self._check_cancelled()
            self._check_deadline(node_id)
            deadline = self.clock.now() + limit if limit else None
            enclosing = _node_deadline.get()
            token = None
            if deadline is not None and (enclosing is None or deadline < enclosing[0]):
                assert limit is not None
                token = _node_deadline.set((deadline, node_id, node_type, limit))
            try:
                result = await self._execute_node_impl(node)
                if deadline is not None and self.clock.now() > deadline:
                    raise self._timeout_error(node_id, node_type, cast(float, limit))
            except _STOP_ERRORS:
                raise
            except Exception as e:
                if is_rejection(e):
                    raise  # don't ask again
                # E.g. a request that timed out: report the node's time limit
                timed_out = deadline is not None and self.clock.now() > deadline
                last_error = (
                    self._timeout_error(node_id, node_type, cast(float, limit)) if timed_out else e
                )
                continue
            finally:
                if token is not None:
                    _node_deadline.reset(token)
            result.attempts = attempt
            if self._inherited_constraints:
                result.metadata["inherited_constraints_applied"] = True
                if self._constraint_timeout:
                    result.metadata["max_execution_time_seconds"] = self._constraint_timeout
            return result
        assert last_error is not None
        raise last_error

    async def _complete(
        self, node: Dict[str, Any], result: NodeExecutionResult, start_time: float
    ) -> None:
        """Set the elapsed time and call the on_node_complete hook."""
        result.execution_time_ms = (time.time() - start_time) * 1000
        await self._call_hook(
            "on_node_complete",
            {
                "node_id": node.get("node_id", "unknown"),
                "node_type": node.get("node_type", "task"),
                "workflow_id": self._workflow_id,
                "output": result.output,
                "execution_time_ms": result.execution_time_ms,
                "success": result.success,
                "timestamp": time.time(),
            },
        )

    async def _fail(
        self,
        node: Dict[str, Any],
        error: Exception,
        start_time: float,
        attempts: int = 0,
    ) -> NodeExecutionError:
        """Call the on_node_error hook and return the error to raise."""
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        await self._call_hook(
            "on_node_error",
            {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "error": str(error),
                "error_type": type(error).__name__,
                "execution_time_ms": (time.time() - start_time) * 1000,
                "timestamp": time.time(),
            },
        )
        if isinstance(error, NodeExecutionError):
            return error
        failure = NodeExecutionError(
            node_id=node_id,
            node_type=node_type,
            original_error=error,
            workflow_id=self._workflow_id,
            attempts=attempts,
        )
        failure.__cause__ = error
        return failure

    async def _run_fallback(
        self,
        node: Dict[str, Any],
        error_handling: Dict[str, Any],
        primary_error: Exception,
        start_time: float,
    ) -> NodeExecutionResult:
        """Run the configured fallback node in place of a failed node, under a path of its
        own: what either keeps for a retry isn't the other's."""
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        fallback_node_id = error_handling.get("fallback_node")
        if not fallback_node_id:
            raise await self._fail(node, primary_error, start_time)
        if not self._node_executor_callback:
            error = ValueError("Node executor callback not configured for fallback")
            raise await self._fail(node, error, start_time) from primary_error
        path_token = current_path.set((*current_path.get(), fallback_node_id))
        try:
            fallback_result = await _awaited(
                self._node_executor_callback({"node_id": fallback_node_id})
            )
        except Exception as fallback_error:
            combined = Exception(
                f"Primary execution failed: {primary_error}. "
                f"Fallback execution also failed: {fallback_error}"
            )
            combined.__cause__ = primary_error
            await self._fail(node, fallback_error, start_time)
            raise NodeExecutionError(
                node_id=node_id,
                node_type=node_type,
                original_error=combined,
                workflow_id=self._workflow_id,
            ) from fallback_error
        finally:
            current_path.reset(path_token)

        result = NodeExecutionResult(
            node_id=node_id,
            node_type=node_type,
            output=fallback_result.output,
            success=fallback_result.success,
            error=fallback_result.error,
            attempts=fallback_result.attempts,
            confidence=fallback_result.confidence,
            metadata={
                **fallback_result.metadata,
                "error_handling_strategy": "fallback",
                "fallback_used": True,
                "fallback_node": fallback_node_id,
                "primary_error": str(primary_error),
                "primary_error_type": type(primary_error).__name__,
            },
        )
        await self._complete(node, result, start_time)
        return result

    async def _escalate(
        self, node: Dict[str, Any], error_handling: Dict[str, Any], error: Exception
    ) -> None:
        """Call the configured escalation handler with the error context."""
        escalation_handler = error_handling.get("escalation_handler")
        if not escalation_handler:
            return
        try:
            handler_func = resolve_function(
                escalation_handler, self._escalation_handlers, self._allow_import_hooks
            )
            await call_maybe_async(
                handler_func,
                {
                    "node_id": node.get("node_id", "unknown"),
                    "node_type": node.get("node_type", "task"),
                    "workflow_id": self._workflow_id,
                    "error": str(error),
                    "error_type": type(error).__name__,
                    "timestamp": time.time(),
                },
            )
        except Exception as handler_error:
            logger.warning("Escalation handler '%s' failed: %s", escalation_handler, handler_error)

    def _get_error_handling_config(self, node: Dict[str, Any]) -> Dict[str, Any]:
        """Get error handling configuration for a node.

        Node-level configuration takes precedence over global configuration.

        Args:
            node: Node definition
        Returns:
            Error handling configuration dictionary
        """
        # Start with global default
        error_handling = self._global_config.get("default_error_handling", {}).copy()

        # Override with node-level config
        node_error_handling = node.get("error_handling", {})
        error_handling.update(node_error_handling)

        return cast("Dict[str, Any]", error_handling)

    async def _execute_node_impl(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a node without error handling.

        Internal implementation that dispatches to the appropriate executor
        based on node type.

        Args:
            node: Node definition dictionary
        Returns:
            NodeExecutionResult with output or error
        Raises:
            NodeExecutionError: If execution fails
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")

        try:
            run = getattr(self, f"_execute_{node_type}_node", None)
            if run is None:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=ValueError(f"Unknown node type: {node_type}"),
                    workflow_id=self._workflow_id,
                )
            return cast(NodeExecutionResult, await _awaited(run(node)))
        except Exception as e:
            if isinstance(e, (NodeExecutionError, *_STOP_ERRORS)):
                raise
            else:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=e,
                    workflow_id=self._workflow_id,
                ) from e
