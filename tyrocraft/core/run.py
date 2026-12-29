"""Run: one run of a workflow, from its start to its result."""

import asyncio
import contextvars
import copy
import functools
import itertools
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Coroutine,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
    TypeVar,
    Union,
)

from ..dry_run import DryRunClient
from .assets import used_assets
from .availability import Available
from .checkpoints import current_path, path_key
from .data_router import DataRouter
from .dependency_graph import DependencyGraph, collect_child_node_ids, upstream_node_ids
from .functions import FunctionError
from .llm_client import request_scope
from .mcp_tools import MCPToolManager
from .node_executor import NodeExecutionResult, NodeExecutor, call_hook, timeout_to_seconds
from .nodes.base import _STOP_ERRORS, Decide, asked_as_check
from .run_checkpoints import RunCheckpoints
from .schema_resolver import SchemaResolver
from .status_logger import (
    QUEUED,
    RUNNING,
    SUSPENDED,
    WorkflowStatusLogger,
    current_node_run_id,
    current_run_id,
    report_status_async,
)
from .subworkflows import ChildRunError, child_run_id
from .workflow_exceptions import (
    TokenBudgetExhaustedError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowTimeoutError,
    WorkflowValidationError,
    is_rejection,
    root_cause,
)

if TYPE_CHECKING:
    from .workflow_engine import WorkflowEngine

# Logs as the engine: "tyrocraft.core.workflow_engine"
logger = logging.getLogger("tyrocraft.core.workflow_engine")

T = TypeVar("T")

#: How often a run checks for cancel requests (``EscalationStore.cancel_run``)
CANCEL_POLL_SECONDS = 1.0


async def _to_its_end(coroutine: Coroutine[Any, Any, None]) -> None:
    """Await ``coroutine`` to its end, also if this task is cancelled meanwhile."""
    task = asyncio.ensure_future(coroutine)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


@dataclass
class WorkflowExecutionResult:
    """Result of executing a workflow.

    Attributes:
        workflow_id: The workflow ID
        success: Whether execution completed successfully
        output: The workflow output data
        error: Error message if execution failed
        execution_time_ms: Total execution time in milliseconds
        node_results: Dictionary of individual node results
        nodes_executed: Number of nodes successfully executed
        nodes_failed: Number of nodes that failed
        metadata: Additional execution metadata
        tags: Workflow tags for categorization and search
    """

    workflow_id: str
    success: bool = True
    output: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    execution_time_ms: float = 0.0
    node_results: Dict[str, NodeExecutionResult] = field(default_factory=dict)
    nodes_executed: int = 0
    nodes_failed: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)


class Run:
    """One run of a workflow: its state, and what executes and records its nodes.

    ``WorkflowEngine.execute_async`` creates one for each run. The configuration is that of
    the engine when the run started: a copy, which the run only reads.
    """

    # What the nodes run on, set once the workflow and its input are valid (_initialize)
    _graph: DependencyGraph
    _router: DataRouter
    _executor: NodeExecutor
    #: Nodes that a parent (group/loop/conditional/switch) node executes, which must
    #: therefore not be scheduled at the top level
    _child_node_ids: Set[str]
    #: The most nodes at a time: the engine's ``max_parallel`` or the workflow's own
    _node_limit: int

    def __init__(
        self,
        engine: "WorkflowEngine",
        workflow_definition: Dict[str, Any],
        run_id: Optional[str] = None,
    ):
        self._engine = copy.copy(engine)
        self._definition = workflow_definition
        self._global_config: Dict[str, Any] = workflow_definition.get("global_config", {})
        self._run_id = run_id or uuid.uuid4().hex
        #: The runs whose workflow nodes run this one, nearest first
        self._ancestors: Tuple[str, ...] = ()
        #: The run and node ID of the workflow node running this run (a child run)
        self._parent: Optional[Tuple[str, str]] = None
        if self._engine._caller:
            self._ancestors, node_id = self._engine._caller
            self._engine._caller = None  # a run that one of the nodes starts isn't a child
            self._parent = (self._ancestors[0], node_id)
        self._checkpoints = RunCheckpoints(engine._checkpoints, self._run_id, engine._escalations)
        self._schema_resolver = SchemaResolver(engine._schema_loader, engine._prompt_loader)
        # Set by _initialize: a run refused before that calls no hooks
        self._hooks: Dict[str, str] = {}
        self._mcp_tools: Optional[MCPToolManager] = None
        self._scope_token: Optional[contextvars.Token[Any]] = None

    async def execute(
        self,
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
        available: Optional[Available] = None,
    ) -> WorkflowExecutionResult:
        """See :meth:`WorkflowEngine.execute_async`."""
        run_token = current_run_id.set(self._run_id)
        try:
            return await self._execute_recorded(workflow_input, timeout_seconds, available)
        finally:
            current_run_id.reset(run_token)

    async def _execute_recorded(
        self,
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float],
        available: Optional[Available],
    ) -> WorkflowExecutionResult:
        """The run, with its status recorded."""
        run_id, workflow_definition = self._run_id, self._definition
        status = self._engine._status_logger
        capture = bool(status and status.capture_payloads)
        if status:
            # Only a child run passes these (status loggers may predate them)
            child: Dict[str, Any] = {}
            if self._parent:
                child["parent"] = self._parent
                if resumed := await report_status_async(self._checkpoints.resumed_runs):
                    child["resumed_from"] = resumed[0]
            await report_status_async(status.workflow_started, run_id, workflow_definition, **child)
            if status.record_assets:
                await report_status_async(self._record_assets, status)
            if capture:
                await report_status_async(status.record_payload, run_id, "input", workflow_input)
        await self._checkpoints.start_over()
        try:
            result = await self._execute(workflow_input, timeout_seconds, available)
        except BaseException as e:
            if status:
                cancelled = isinstance(e, asyncio.CancelledError)
                await report_status_async(
                    status.workflow_finished,
                    run_id,
                    success=False,
                    error="Cancelled: the run's task was cancelled"
                    if cancelled
                    else f"{type(e).__name__}: {e}",
                    cancelled=cancelled,
                )
            if not isinstance(e, asyncio.CancelledError):
                # A cancelled task (e.g. its worker lost the job) may resume elsewhere
                await self._checkpoints.finish(success=False)
            raise
        result.metadata["run_id"] = run_id
        # The run has ended, whatever happens to its task: half recorded, it would run again
        await _to_its_end(self._record_end(result, capture))
        return result

    async def _record_end(self, result: WorkflowExecutionResult, capture: bool) -> None:
        """Record the output and the end of the run, then let go of its checkpoints."""
        status, run_id, engine = self._engine._status_logger, self._run_id, self._engine
        if status:
            if capture:
                await report_status_async(status.record_payload, run_id, "output", result.output)
            await report_status_async(
                status.workflow_finished,
                run_id,
                success=result.success,
                error=result.error,
                nodes_executed=result.nodes_executed,
                nodes_failed=result.nodes_failed,
                cancelled=bool(result.metadata.get("cancelled")),
            )
        await self._checkpoints.finish(result.success)
        if not status:
            return
        if (
            engine._recommendations is not False
            and engine._escalations is not None
            and not isinstance(engine._llm_client, DryRunClient)
        ):
            from .recommendations import refresh_recommendations  # only if switched on

            options = (
                dict(engine._recommendations)
                if isinstance(engine._recommendations, Mapping)
                else {}
            )
            await report_status_async(
                refresh_recommendations,
                status,
                self._definition.get("workflow_id", "unknown"),
                definition=self._definition,
                **options,
            )

    def _record_assets(self, status: WorkflowStatusLogger) -> None:
        """Record the workflow, schema and prompt versions the run uses."""
        engine = self._engine
        used = used_assets(
            self._definition, engine._schema_loader.assets, engine._prompt_loader.assets
        )
        status.assets_used(self._run_id, used)

    async def _execute(
        self,
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float],
        available: Optional[Available],
    ) -> WorkflowExecutionResult:
        """Execute the workflow (see execute); failures are returned as a result."""
        engine, workflow_definition = self._engine, self._definition
        start_time = time.time()
        workflow_id = workflow_definition.get("workflow_id", "unknown")

        # Determine timeout: parameter > override > global_config > default
        timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else engine._limits.timeout_override_seconds
        )
        if timeout is None:
            workflow_timeout_config = self._global_config.get("workflow_timeout", {})
            if isinstance(workflow_timeout_config, dict):
                timeout = workflow_timeout_config.get("timeout_seconds") or timeout_to_seconds(
                    workflow_timeout_config
                )
            if timeout is None:
                timeout = engine._default_timeout_seconds

        try:
            # Step 1: Validate workflow definition
            engine._validate_workflow(workflow_definition)
            engine._validate_tool_servers(workflow_definition)
            engine._validate_escalations(workflow_definition)
            if workflow_errors := engine._workflow_node_errors(workflow_definition):
                raise WorkflowValidationError(workflow_errors, workflow_id)
            engine._validate_llm_client(workflow_definition)
            # The models and tools the run chooses from, kept with it (x-available)
            self._schema_resolver.available = await engine._builder.run_available(
                workflow_definition, available, self._checkpoints
            )
            # Step 2: Validate workflow input
            typed_input = engine._validate_workflow_input(
                workflow_definition, workflow_input, self._schema_resolver
            )
            # Step 3: Initialize execution context
            self._initialize(typed_input)
            resumes = await self._checkpoints.restore(self._executor)
            self._executor.set_workflow_deadline(timeout, start_time)

            # Call on_start hook (once per run: not again when it resumes)
            if not resumes:
                await self._call_hook(
                    "on_start",
                    {
                        "workflow_id": workflow_id,
                        "workflow_input": typed_input,
                        "timestamp": time.time(),
                    },
                )
                # As given: a resumed run converts it again and compares it with this one
                await self._checkpoints.mark_started(workflow_definition, workflow_input)

            # Step 4: Execute nodes based on strategy
            strategy = workflow_definition.get("execution_strategy", "sequential")
            node_results = await self._watching_cancel_requests(
                self._execute_with_strategy(strategy, timeout, start_time)
            )
            # Step 5: Build workflow output
            output = self._build_workflow_output()
            elapsed_ms = (time.time() - start_time) * 1000

            # Extract metadata and tags from workflow definition
            workflow_metadata = workflow_definition.get("metadata", {})
            workflow_tags = workflow_definition.get("tags", [])

            # Merge workflow metadata with execution metadata
            combined_metadata = {
                **workflow_metadata,
                "execution_strategy": strategy,
                "total_nodes": len(node_results),
            }
            self._apply_intermediate_output_policy(node_results, combined_metadata)

            # The workflow fails if any node failed that may not fail gracefully,
            # or if a node was not started because the token budget was used up
            budget_error = self._executor.token_budget_error
            if self._executor.token_budget is not None:
                combined_metadata["tokens_used"] = self._executor.tokens_used
            if budget_error:
                combined_metadata["token_budget_exhausted"] = True
            critical_failures = [
                r
                for r in node_results.values()
                if not r.success
                and not r.metadata.get("can_fail_gracefully", False)
                and not r.metadata.get("token_budget_exhausted")
            ]
            errors = [str(budget_error)] if budget_error else []
            errors += [f"Node '{r.node_id}' failed: {r.error}" for r in critical_failures]
            error = "; ".join(errors) or None

            result = WorkflowExecutionResult(
                workflow_id=workflow_id,
                success=error is None,
                error=error,
                output=output,
                execution_time_ms=elapsed_ms,
                node_results=node_results,
                nodes_executed=len([r for r in node_results.values() if r.success]),
                nodes_failed=len([r for r in node_results.values() if not r.success]),
                metadata=combined_metadata,
                tags=workflow_tags,
            )

            if error:
                await self._call_hook(
                    "on_error",
                    {
                        "workflow_id": workflow_id,
                        "error": error,
                        "error_type": (
                            "TokenBudgetExhaustedError" if budget_error else "NodeExecutionError"
                        ),
                        "execution_time_ms": elapsed_ms,
                        "timestamp": time.time(),
                    },
                )
                return result

            # Call on_complete hook
            await self._call_hook(
                "on_complete",
                {
                    "workflow_id": workflow_id,
                    "result": output,
                    "execution_time_ms": elapsed_ms,
                    "nodes_executed": result.nodes_executed,
                    "nodes_failed": result.nodes_failed,
                    "timestamp": time.time(),
                },
            )

            return result
        except WorkflowError as e:
            elapsed_ms = (time.time() - start_time) * 1000

            # Call on_error hook
            await self._call_hook(
                "on_error",
                {
                    "workflow_id": workflow_id,
                    "error": str(e),
                    "error_type": type(e).__name__,
                    "execution_time_ms": elapsed_ms,
                    "timestamp": time.time(),
                },
            )

            # Extract metadata and tags from workflow definition
            workflow_metadata = dict(workflow_definition.get("metadata", {}))
            workflow_tags = workflow_definition.get("tags", [])
            if isinstance(e, WorkflowCancelledError):
                workflow_metadata["cancelled"] = True

            return WorkflowExecutionResult(
                workflow_id=workflow_id,
                success=False,
                error=str(e),
                execution_time_ms=elapsed_ms,
                metadata=workflow_metadata,
                tags=workflow_tags,
            )
        except Exception as e:
            elapsed_ms = (time.time() - start_time) * 1000

            # Call on_error hook
            await self._call_hook(
                "on_error",
                {
                    "workflow_id": workflow_id,
                    "error": str(e),
                    "error_type": type(e).__name__,
                    "execution_time_ms": elapsed_ms,
                    "timestamp": time.time(),
                },
            )

            # Extract metadata and tags from workflow definition
            workflow_metadata = workflow_definition.get("metadata", {})
            workflow_tags = workflow_definition.get("tags", [])

            return WorkflowExecutionResult(
                workflow_id=workflow_id,
                success=False,
                error=f"Unexpected error: {e}",
                execution_time_ms=elapsed_ms,
                metadata=workflow_metadata,
                tags=workflow_tags,
            )
        finally:
            if self._scope_token is not None:
                request_scope.reset(self._scope_token)
                # Its callbacks refer to this run: free both now, not when gc finds the cycle
                del self._executor
            if self._mcp_tools is not None:
                await _to_its_end(self._mcp_tools.aclose())  # else its servers go on

    async def _call_hook(self, hook_name: str, context: Dict[str, Any]) -> None:
        """Call a lifecycle hook if the workflow has it (see call_hook)."""
        if ref := self._hooks.get(hook_name):
            functions, allow_import = self._engine._hook_functions, self._engine._allow_import_hooks
            await call_hook(hook_name, ref, functions, allow_import, context, logger)

    def _initialize(self, workflow_input: Dict[str, Any]) -> None:
        """Create what the nodes run on: the dependency graph, data router and node
        executor, for the validated workflow and its input."""
        workflow_definition, engine = self._definition, self._engine
        workflow_id = workflow_definition.get("workflow_id", "unknown")
        self._hooks = workflow_definition.get("hooks", {})
        # For this run only: a child run's workflow doesn't inherit it
        self._node_limit = self._global_config.get("max_parallel_nodes", engine._max_parallel)
        self._graph = DependencyGraph(workflow_definition)
        self._child_node_ids = collect_child_node_ids(workflow_definition)
        self._router = DataRouter(
            workflow_input, workflow_id, available=self._schema_resolver.available
        )
        # MCP connections of this run: opened on first use, closed at the end
        # (on the run's event loop, where the nodes await the tools)
        self._mcp_tools = (
            MCPToolManager(engine._mcp_servers, loop=asyncio.get_running_loop())
            if engine._mcp_servers
            else None
        )
        # Initialize node executor
        self._executor = NodeExecutor(
            schema_resolver=self._schema_resolver,
            llm_client=engine._llm_client,
            data_router=self._router,
            result_aggregator=engine._result_aggregator,
            workflow_id=workflow_id,
            global_config=self._global_config,
            inherited_constraints=workflow_definition.get("inherited_constraints", {}),
            hooks=self._hooks,
            hook_functions=engine._hook_functions,
            escalation_handlers=engine._escalation_handlers,
            allow_import_hooks=engine._allow_import_hooks,
            model_registry_path=engine._model_registry_path,
            status_logger=engine._status_logger,
            run_id=self._run_id,
            mcp_tools=self._mcp_tools,
            tool_approval_handler=engine._tool_approval_handler,
            default_model=engine._default_model,
            model_endpoints=engine._model_endpoints,
            memory=engine._memory,
            workflow_version=workflow_definition.get("version"),
            escalations=engine._escalations,
            functions=engine._functions,
            ancestors=self._ancestors,
            limits=engine._limits,
            unattended_tools=engine._unattended_tools,
            definition=workflow_definition,
            resumed_runs=self._checkpoints.resumed_runs,
            extra_checks=engine._extra_checks,
        )
        # Set up callbacks for group/conditional execution
        self._executor.set_group_executor(self._execute_group)
        self._executor.set_node_executor_callback(self._execute_single_node)
        self._executor.set_branch_runner(self._run_branch)
        self._executor.set_workflow_runner(self._run_workflow)
        self._executor.set_upstream_resolver(self._upstream_nodes)
        self._executor.set_forget_callback(self._checkpoints.forget)
        # The run's LLM requests and tool calls wait in the executor's scope
        self._scope_token = request_scope.set(self._executor.requests)

    def _upstream_nodes(self, node_id: str) -> List[str]:
        """The nodes upstream of a node, nearest first (see ``upstream_node_ids``)."""
        return upstream_node_ids(self._definition.get("nodes", []), node_id)

    def _is_graceful_failure(self, node_id: str) -> bool:
        """Whether a failure of this node may be tolerated (orchestration hint).

        Args:
            node_id: The node ID
        Returns:
            True if the node's orchestration_hints set can_fail_gracefully and not
            critical_for_success (which overrides it)
        """
        hints = self._graph.get_node(node_id).get("orchestration_hints", {})
        return bool(hints.get("can_fail_gracefully")) and not hints.get("critical_for_success")

    def _check_timeout(
        self, timeout: float, start_time: float, current_node: Optional[str] = None
    ) -> None:
        """Raise WorkflowTimeoutError if the workflow exceeded its time budget.

        Args:
            timeout: Timeout in seconds
            start_time: Execution start time
            current_node: Node being executed (for the error message)
        Raises:
            WorkflowTimeoutError: If the timeout was exceeded
        """
        # The run's clock, which stands still while people are asked
        now = self._executor.clock.now()
        if now - start_time > timeout:
            raise WorkflowTimeoutError(
                timeout_seconds=timeout,
                current_node=current_node,
                workflow_id=self._definition.get("workflow_id"),
            )

    def _token_budget_exhausted(self, node_id: str) -> bool:
        """Whether the token budget is used up, so that node_id and later nodes must not start."""
        try:
            self._executor.check_token_budget(node_id)
        except TokenBudgetExhaustedError:
            return True
        return False

    async def _execute_with_strategy(
        self, strategy: str, time_limit: float, start_time: float
    ) -> Dict[str, NodeExecutionResult]:
        """Execute nodes according to the specified strategy.

        Args:
            strategy: Execution strategy name
            time_limit: Timeout in seconds
            start_time: Execution start time
        Returns:
            Dictionary of node results
        Raises:
            WorkflowTimeoutError: If execution times out
        """
        if strategy == "sequential":
            return await self._execute_sequential(time_limit, start_time)
        elif strategy == "parallel":
            return await self._execute_parallel(time_limit, start_time)
        elif strategy == "dag":
            return await self._execute_dag(time_limit, start_time)
        elif strategy == "single_task":
            return await self._execute_single_task(time_limit, start_time)
        else:
            # Default to DAG execution
            return await self._execute_dag(time_limit, start_time)

    async def _execute_sequential(
        self, time_limit: float, start_time: float
    ) -> Dict[str, NodeExecutionResult]:
        """Execute nodes sequentially in dependency order.

        Args:
            time_limit: Timeout in seconds
            start_time: Execution start time
        Returns:
            Dictionary of node results
        """
        results: Dict[str, NodeExecutionResult] = {}
        for node_id in self._graph.get_execution_order():
            # Child nodes are executed by their container node
            if node_id in self._child_node_ids:
                continue
            self._check_timeout(time_limit, start_time, current_node=node_id)
            if self._token_budget_exhausted(node_id):
                break
            # Execute node
            result = await self._run_top_level_node(node_id)
            results[node_id] = result
            self._check_timeout(time_limit, start_time, current_node=node_id)
            # Store output for downstream nodes
            if result.success:
                self._router.store_output(node_id, result.output)
            elif not result.metadata["can_fail_gracefully"]:
                # Stop execution for critical nodes
                break
            # Otherwise continue with next node
        return results

    async def _execute_parallel(
        self, time_limit: float, start_time: float
    ) -> Dict[str, NodeExecutionResult]:
        """Execute nodes in parallel, each as soon as the nodes it waits for are done.

        When more nodes are ready than ``max_parallel`` allows, those with the longest
        chain of nodes after them start first (:meth:`_by_remaining_chain`).

        Args:
            time_limit: Timeout in seconds
            start_time: Execution start time
        Returns:
            Dictionary of node results
        """
        results: Dict[str, NodeExecutionResult] = {}
        graph = self._graph.scheduling_graph()  # children run via their container
        chains = graph.get_remaining_chains()
        tasks: Dict[asyncio.Task[NodeExecutionResult], str] = {}  # in flight, as started
        started: Set[str] = set()
        starting = True  # False: in-flight nodes finish, nothing new starts

        try:
            while True:
                self._check_timeout(time_limit, start_time)
                ready_nodes = [
                    node_id
                    for node_id in graph.get_ready_nodes(set(results))
                    if starting and node_id not in started
                ]
                if ready_nodes and self._token_budget_exhausted(ready_nodes[0]):
                    starting, ready_nodes = False, []
                free = self._node_limit - len(tasks)
                for node_id in self._by_remaining_chain(ready_nodes, chains)[:free]:
                    started.add(node_id)
                    tasks[asyncio.create_task(self._run_top_level_node(node_id))] = node_id
                if not tasks:
                    return results  # No more nodes to execute

                finished, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in [task for task in tasks if task in finished]:
                    node_id = tasks.pop(task)
                    done = results[node_id] = task.result()
                    if done.success:
                        self._router.store_output(node_id, done.output)
                    elif not done.metadata["can_fail_gracefully"]:
                        # Let in-flight nodes finish, but schedule nothing new
                        starting = False
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            # They still use the run's connections, which the caller closes
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        except BaseException:
            # In-flight nodes finish before the error propagates
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def _execute_dag(
        self, time_limit: float, start_time: float
    ) -> Dict[str, NodeExecutionResult]:
        """Execute nodes respecting the dependency DAG.

        Similar to parallel execution but respects dependencies.

        Args:
            time_limit: Timeout in seconds
            start_time: Execution start time
        Returns:
            Dictionary of node results
        """
        return await self._execute_parallel(time_limit, start_time)

    async def _execute_single_task(
        self, time_limit: float, start_time: float
    ) -> Dict[str, NodeExecutionResult]:
        """Execute a single task node.

        Used for workflows with only one top-level node (the validator rejects more).

        Args:
            time_limit: Timeout in seconds
            start_time: Execution start time
        Returns:
            Dictionary with single node result
        """
        nodes = [
            node_id
            for node_id in self._graph.get_execution_order()
            if node_id not in self._child_node_ids
        ]
        if not nodes:
            return {}
        node_id = nodes[0]
        result = await self._run_top_level_node(node_id)
        self._check_timeout(time_limit, start_time, current_node=node_id)
        if result.success:
            self._router.store_output(node_id, result.output)
        return {node_id: result}

    async def _run_top_level_node(self, node_id: str) -> NodeExecutionResult:
        """Run a top-level node, or restore it from its checkpoint.

        A node restored from a checkpoint (:meth:`RunCheckpoints.restore`) is not
        executed again; any other node is (:meth:`_execute_top_level_node_async`)
        and its result checkpointed.
        """
        return await self._checkpointed(node_id, self._execute_top_level_node_async)

    async def _run_child_node(self, node_id: str) -> NodeExecutionResult:
        """Run a member of a group or loop body, or restore it (keyed by its path: a
        container's children are checkpointed too, #294). If a node around it is retried,
        a member that finished keeps its result."""
        return await self._checkpointed(node_id, self._execute_member)

    async def _run_branch(
        self, decide: Decide
    ) -> Tuple[Dict[str, Any], Optional[NodeExecutionResult]]:
        """Choose the branch of the conditional or switch now running (``decide``)
        and run it, checkpointed under the container's path plus its node ID.

        The decision is kept before the branch runs: a resumed container takes it
        instead of deciding again (#306).
        """
        decision = await self._checkpoints.choose(path_key(current_path.get()), decide)
        if not decision["branch"]:
            return decision, None
        with asked_as_check(decision):
            return decision, await self._checkpointed(
                decision["branch"], self._execute_single_node_by_id
            )

    async def _checkpointed(
        self, node_id: str, execute: Callable[[str], Awaitable[NodeExecutionResult]]
    ) -> NodeExecutionResult:
        """Restore the node at the current path plus ``node_id`` if it finished before the
        run was executed again, or a node around it retried; else execute it (nested nodes
        see that path) and keep its result."""
        path = (*current_path.get(), node_id)
        key = path_key(path)
        restored = self._checkpoints.take(key)
        if restored is not None:
            result, outputs = restored
            for output_node_id, output in outputs.items():
                self._router.store_output(output_node_id, output)
            return result
        token = current_path.set(path)
        try:
            result = await execute(node_id)
        finally:
            current_path.reset(token)
        await self._checkpoints.save(
            result, key, self._graph, self._router, self._executor.tokens_used
        )
        return result

    async def _run_workflow(
        self, node_id: str, config: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], str]:
        """Run a workflow node's workflow as a child run (see
        :mod:`~tyrocraft.core.subworkflows`).

        The child is a :class:`Run` of its own, with its own status record; this run's
        clock stops meanwhile (the child keeps its own timeout). While it waits for a
        person, this run is suspended too.

        Returns:
            The child run's output and its run ID
        Raises:
            ChildRunError: The child run failed (or couldn't start)
        """
        file = str(config.get("workflow"))
        checkpoints = self._checkpoints.for_children()
        definition = await asyncio.to_thread(self._engine._load_workflow, config, True)
        path = path_key(current_path.get()) or node_id
        run_id = await asyncio.to_thread(self._child_run_id, path)
        await self._checkpoints.resume_child(
            functools.partial(self._engine.resumption, status=self._engine._status_logger),
            run_id,
            path,
            definition,
            workflow_input,
        )
        status = self._engine._status_logger
        node_run_id = current_node_run_id.get()
        if status is not None and node_run_id:
            await report_status_async(status.node_child_run, node_run_id, run_id)
        ancestors = (self._run_id, *self._ancestors)
        # A copy: what a subclass's execute_async sets on it is for this child run only
        engine = copy.copy(self._engine)
        engine._checkpoints = checkpoints
        engine._caller = (ancestors, node_id)
        run = engine.execute_async(
            definition, workflow_input, run_id=run_id, available=self._schema_resolver.available
        )
        try:
            with self._executor.clock.paused():
                # A fresh context: the child's nodes are not nested in this node
                result = await asyncio.create_task(run, context=contextvars.Context())
        except WorkflowError as e:
            raise ChildRunError(f"Workflow '{file}' (run {run_id}) failed: {e}", run_id) from e
        finally:
            await self._executor.resume_if_idle(ancestors)
        if not result.success:
            raise ChildRunError(
                f"Workflow '{file}' (run {run_id}) failed: {result.error}",
                run_id,
                result.output,
                rejected=any(
                    r.metadata.get("rejected") and not r.metadata["can_fail_gracefully"]
                    for r in result.node_results.values()
                ),
            )
        return result.output, run_id

    def _child_run_id(self, path: str) -> str:
        """The run ID for the workflow node at ``path``: derived from this run's, so a
        resumed run resumes its child run; the next one if that run already finished
        (e.g. the node is retried)."""
        checkpoints = self._checkpoints.for_children()
        run_id = ""
        for attempt in itertools.count(1):
            run_id = child_run_id(self._run_id, path, attempt)
            if (checkpoints.start(run_id) or {}).get("finished"):
                continue
            status = self._engine._status_logger
            record = status.get_run(run_id, include_nodes=False) if status is not None else None
            if record is None or record.status in (QUEUED, RUNNING, SUSPENDED):
                break
        return run_id

    async def _execute_top_level_node_async(self, node_id: str) -> NodeExecutionResult:
        """Run _execute_top_level_node (in this task).

        If the awaiting task is cancelled, the run is cancelled: the node's
        in-flight LLM requests, tool calls and waits are cancelled with it, and
        nodes that start from then on raise WorkflowCancelledError.
        """
        try:
            return await self._execute_top_level_node(node_id)
        except asyncio.CancelledError:
            self._executor.cancel("task cancelled", stop_nodes=False)
            raise

    async def _watching_cancel_requests(self, work: Awaitable[T]) -> T:
        """Await ``work`` while checking for a cancel request of the run every
        ``CANCEL_POLL_SECONDS``; one cancels the executor (``NodeExecutor.cancel``),
        which aborts in-flight requests: their nodes raise WorkflowCancelledError."""
        escalations, executor, run_id = self._engine._escalations, self._executor, self._run_id
        if escalations is None:
            return await work

        async def watch() -> None:
            while executor.cancelled_by is None:
                await asyncio.sleep(CANCEL_POLL_SECONDS)
                cancelled_by = await report_status_async(escalations.cancel_requested, run_id)
                if cancelled_by is not None:
                    executor.cancel(cancelled_by)

        watcher = asyncio.create_task(watch())
        try:
            return await work
        finally:
            watcher.cancel()

    async def _execute_top_level_node(self, node_id: str) -> NodeExecutionResult:
        """Execute a top-level node and turn node failures into failed results.

        A node whose error handling is exhausted raises NodeExecutionError. At the
        top level that must not abort the whole workflow: the failure is recorded
        as a result so that orchestration hints (can_fail_gracefully) can decide
        whether execution continues.

        Args:
            node_id: The node ID
        Returns:
            NodeExecutionResult (failed if the node raised); its metadata always
            contains "can_fail_gracefully"
        """
        try:
            result = await self._execute_single_node_by_id(node_id)
        except (WorkflowTimeoutError, WorkflowValidationError, WorkflowCancelledError):
            raise
        except TokenBudgetExhaustedError as e:
            # Raised by a task node inside this (container) node: it did not finish
            result = NodeExecutionResult(
                node_id=node_id,
                node_type=self._graph.get_node_type(node_id),
                success=False,
                error=str(e),
                metadata={"token_budget_exhausted": True},
            )
        except Exception as e:
            result = self._failed_result(node_id, e)
        result.metadata["can_fail_gracefully"] = self._is_graceful_failure(node_id)
        return result

    def _failed_result(self, node_id: str, error: Exception) -> NodeExecutionResult:
        """The failed result of a node that raised ``error``."""
        cause = root_cause(error)
        return NodeExecutionResult(
            node_id=node_id,
            node_type=self._graph.get_node_type(node_id),
            success=False,
            error=str(error),
            # A function's or child run's failure may keep an output to inspect
            output=(
                (cause.output or {}) if isinstance(cause, (FunctionError, ChildRunError)) else {}
            ),
            # Tells a workflow node that this run (its child) must not be retried
            metadata={"rejected": True} if is_rejection(error) else {},
        )

    async def _execute_member(self, node_id: str) -> NodeExecutionResult:
        """Execute a member of a group or loop body. As at the top level, the failure of
        one that may fail gracefully is a failed result; any other is raised."""
        try:
            return await self._execute_single_node_by_id(node_id)
        except (*_STOP_ERRORS, WorkflowValidationError):
            raise
        except Exception as e:
            if not self._is_graceful_failure(node_id):
                raise
            logger.warning("Node '%s' failed, its container goes on without it: %s", node_id, e)
            result = self._failed_result(node_id, e)
            result.metadata["can_fail_gracefully"] = True
            return result

    async def _execute_single_node_by_id(self, node_id: str) -> NodeExecutionResult:
        """Execute a single node by its ID.

        Args:
            node_id: The node ID
        Returns:
            NodeExecutionResult
        """
        node = self._graph.get_node(node_id)
        return await self._executor.execute_node_async(node)

    async def _execute_single_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a single node definition.

        Used as callback for conditional/loop nodes.

        Args:
            node: Node definition or node reference
        Returns:
            NodeExecutionResult
        """
        if "node_id" in node and len(node) == 1:
            # This is a reference, look up the actual node
            return await self._execute_single_node_by_id(node["node_id"])
        else:
            # This is a full node definition
            return await self._executor.execute_node_async(node)

    async def _execute_group(self, node_ids: List[str], strategy: str) -> List[NodeExecutionResult]:
        """Execute a group of nodes.

        Args:
            node_ids: List of node IDs to execute; nodes that another listed
                container executes itself are skipped here
            strategy: Execution strategy (sequential or parallel); a sequential
                group stops at the first failure that is not can_fail_gracefully
        Returns:
            List of NodeExecutionResults of the nodes that ran. A failed one has
            ``can_fail_gracefully`` in its metadata if the group goes on without it
        Raises:
            Exception: The error of the member that failed (of several in a parallel
                group: one that stops the run, else a person's rejection, else none:
                they are failed results)
        """
        results: List[NodeExecutionResult] = []
        # As at the top level, nodes run by another container in the same body
        # (e.g. the cases of a switch inside a loop body) are left to it.
        nested: Set[str] = set()
        for node_id in node_ids:
            nested.update(self._graph.get_contained_node_ids(node_id))
        node_ids = [node_id for node_id in node_ids if node_id not in nested]
        if strategy == "parallel":
            # The members run as tasks of their own (with this task's context:
            # nested nodes keep their parent for status logging)
            outcomes = await self._run_parallel_group(node_ids)
            for node_id, outcome in zip(node_ids, outcomes, strict=True):
                if isinstance(outcome, BaseException):
                    outcome = NodeExecutionResult(
                        node_id=node_id, node_type="unknown", success=False, error=str(outcome)
                    )
                else:
                    self._store_member_output(outcome)
                results.append(outcome)
            errors = [o for o in outcomes if isinstance(o, BaseException)]
            stops = [e for e in errors if isinstance(e, _STOP_ERRORS)]
            final: List[BaseException] = [*stops, *(e for e in errors if is_rejection(e))]
            if final or len(errors) == 1:
                raise (final or errors)[0]
        else:
            # Sequential (also the default). A member that raises (its error handling is
            # exhausted) fails the group or loop: later members don't run.
            for node_id in node_ids:
                result = await self._run_child_node(node_id)
                results.append(result)
                self._store_member_output(result)
                if not result.success and not result.metadata.get("can_fail_gracefully"):
                    break
        return results

    def _store_member_output(self, result: NodeExecutionResult) -> None:
        """Store a member's output; a failed one has none (nor that of an earlier loop
        iteration)."""
        if result.success:
            self._router.store_output(result.node_id, result.output)
        else:
            self._router.clear_node_output(result.node_id)

    async def _run_parallel_group(
        self, node_ids: List[str]
    ) -> List[Union[NodeExecutionResult, BaseException]]:
        """Run the members of a nested parallel group as tasks, at most
        ``max_parallel`` at a time; return each one's result or error, in order."""
        limit = asyncio.Semaphore(self._node_limit)

        async def run(node_id: str) -> NodeExecutionResult:
            async with limit:
                return await self._run_child_node(node_id)

        return await asyncio.gather(*(run(node_id) for node_id in node_ids), return_exceptions=True)

    def _apply_intermediate_output_policy(
        self,
        node_results: Dict[str, NodeExecutionResult],
        metadata: Dict[str, Any],
    ) -> None:
        """Apply global_config.preserve_intermediate_outputs (default: true).

        - true: every stored node output, including nodes run inside groups,
          loops and branches, is returned in metadata["intermediate_outputs"]
          (keyed by node_id).
        - false: intermediate outputs are dropped; only nodes that feed the
          workflow output (output_mapping.is_workflow_output) keep their
          output in node_results.

        Outputs cannot be freed while the workflow runs, because conditions,
        template strings and parameter injection may read any earlier output.

        Args:
            node_results: Top-level node results (modified in place)
            metadata: Execution metadata (modified in place)
        """
        if self._global_config.get("preserve_intermediate_outputs", True):
            metadata["intermediate_outputs"] = {
                node_id: output
                for node_id, output in self._router.node_outputs.items()
                # Skip virtual entries such as a for_each loop's current item
                if node_id in self._graph
            }
            return

        output_node_ids = set(self._output_node_ids())
        for node_id, result in node_results.items():
            if node_id not in output_node_ids:
                result.output = {}

    def _by_remaining_chain(self, ready_nodes: List[str], chains: Dict[str, int]) -> List[str]:
        """Ready nodes in the order to start them: the longest chain of nodes that starts
        with the node first (its recorded duration would take a store query per run); of
        equal ones, those with the ``parallel_candidate`` hint, then as in the definition.

        Args:
            ready_nodes: Node IDs ready for execution, in definition order
            chains: How many nodes each one's chain has (get_remaining_chains)
        Returns:
            Reordered list
        """

        def rank(node_id: str) -> Tuple[int, bool]:
            hints = self._graph.get_node(node_id).get("orchestration_hints", {})
            return -chains[node_id], not hints.get("parallel_candidate", False)

        return sorted(ready_nodes, key=rank)

    def _build_workflow_output(self) -> Dict[str, Any]:
        """The workflow's output, from its output nodes."""
        output_nodes = [self._graph.get_node(node_id) for node_id in self._output_node_ids()]
        return self._router.build_workflow_output(output_nodes)

    def _output_node_ids(self) -> List[str]:
        """The workflow's output nodes: the marked ones, else the top-level leaf nodes."""
        return self._graph.get_workflow_output_nodes(exclude=self._child_node_ids)
