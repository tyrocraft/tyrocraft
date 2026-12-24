"""NodeExecutor: runs one node by its type and applies its error handling.

This module provides node execution functionality for workflow nodes.
"""

import asyncio
import contextlib
import contextvars
import copy
import importlib
import inspect
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
    Union,
    cast,
)
from urllib.parse import urlsplit

from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathParserError
from jsonschema import Draft7Validator
from openai import OpenAI

from ..dry_run import DryRunClient, full_instance, minimal_instance
from .agent_component import AgentComponent, ChatCompletionsClient, instruction_prompt
from .agent_memory import (
    CONTROL_GROUP,
    DEFAULT_CONTROL_SHARE,
    DEFAULT_MAX_INJECTED,
    DEFAULT_RETIRE_AFTER,
    LESSONS_GROUP,
    NodeMemory,
    extract_lessons,
    fingerprint,
    format_prompt,
    in_control_group,
    lesson_for_upstream,
    lesson_from_output,
)
from .assets import content_hash
from .data_router import DataRouter
from .effects import call as call_maybe_async
from .escalations import ACTIVE, EscalationStore
from .functions import BUILTIN_FUNCTIONS, FunctionContext, NodeFunction
from .llm_client import RequestScope, SyncLLMClient
from .mcp_tools import (
    DEFAULT_MAX_TOOL_CALLS,
    ApprovalHandler,
    MCPConfigError,
    MCPToolManager,
    NodeToolbox,
    ToolNotApprovedError,
)
from .model_discovery import client_endpoint, reported_max_tokens
from .model_registry import ModelRegistry
from .records import Escalation, Resolution
from .result_aggregator import ResultAggregator
from .schema_resolver import SchemaResolver
from .schema_validator import SchemaValidator
from .status_logger import (
    SUSPENDED,
    WorkflowStatusLogger,
    current_loop_iteration,
    current_node_run_id,
    current_parent_node,
    current_path,
    report_status,
)
from .status_logger import report_status_async as _status
from .workflow_exceptions import (
    ConditionEvaluationError,
    DataRoutingError,
    LoopExecutionError,
    NodeExecutionError,
    TokenBudgetExhaustedError,
    WorkflowCancelledError,
    WorkflowTimeoutError,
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
# The actions of a side-effecting tool call that waits for approval
TOOL_APPROVAL_ACTIONS: List[Dict[str, Any]] = [
    {"id": "approve", "label": "Approve the call", "outcome": "approve"},
    {
        "id": "reject",
        "label": "Reject the call",
        "outcome": "reject",
        "description": "The model is told the call was rejected, with your reason",
        "response_schema": {
            "type": ["object", "null"],
            "properties": {"reason": {"type": "string"}},
            "additionalProperties": False,
        },
    },
]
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
# A note from the person who asked for a retry, added to the retried task's prompt
_reviewer_note: ContextVar[Optional[str]] = ContextVar("reviewer_note", default=None)
# Errors that stop the workflow: not retried, not handled by error_handling
_STOP_ERRORS = (WorkflowTimeoutError, TokenBudgetExhaustedError, WorkflowCancelledError)
# inherited_constraints fields added to each task node's system prompt
PROMPT_CONSTRAINTS = ("domain", "tone", "audience")

#: Stands for a task node's input (after input_mapping) in task_prompt_template
INPUT_PLACEHOLDER = "<the node's input after input_mapping>"


def constraints_prompt(inherited_constraints: Optional[Dict[str, Any]]) -> str:
    """A "Constraints" section with the inherited domain, tone and audience that are set."""
    constraints = inherited_constraints or {}
    lines = [
        f"- {name.capitalize()}: {constraints[name]}"
        for name in PROMPT_CONSTRAINTS
        if constraints.get(name)
    ]
    return "\n\n## Constraints\n" + "\n".join(lines) if lines else ""


def task_prompt_template(
    node: Dict[str, Any], workflow_definition: Dict[str, Any], schema_resolver: SchemaResolver
) -> str:
    """The prompt a task node's first attempt sends, with a placeholder for its input.

    Built as a run builds it: the resolved system prompt, the workflow's
    inherited constraints and the output schema guidance (``simple`` level)
    around ``INPUT_PLACEHOLDER``. At run time memory may add "Lessons from
    previous runs" to the system prompt, and retries escalate the guidance.

    Raises:
        WorkflowSchemaResolutionError: If the prompt or a schema can't be resolved
    """
    node_id = node.get("node_id")
    resolved = schema_resolver.resolve_agent_component_config(node["agent_component"], node_id)
    system_prompt = resolved["system_prompt"] + constraints_prompt(
        workflow_definition.get("inherited_constraints")
    )
    return instruction_prompt(system_prompt, resolved["output_schema"], INPUT_PLACEHOLDER)


# (deadline, node_id, node_type, limit_seconds) of the innermost running node
# attempt with a time limit; nested nodes and LLM requests must end by then
_node_deadline: ContextVar[Optional[Tuple[float, str, str, float]]] = ContextVar(
    "node_deadline", default=None
)


def endpoint_host(client: Any) -> Optional[str]:
    """The ``host[:port]`` of a client's ``base_url`` (no credentials or path), if it has one."""
    base_url = getattr(client, "base_url", None)
    if base_url is None:
        return None
    try:
        parts = urlsplit(str(base_url))
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host:
        return None
    return f"{host}:{port}" if port else host


def timeout_to_seconds(spec: Any) -> Optional[float]:
    """Seconds of a ``{"value": ..., "unit": ...}`` timeout (unit default: seconds).

    None if ``spec`` has no positive value.
    """
    if not isinstance(spec, dict) or not spec.get("value"):
        return None
    return float(spec["value"]) * TIME_UNIT_SECONDS[spec.get("unit", "seconds")]


HookFunction = Callable[[Dict[str, Any]], Any]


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


async def _awaited(result: Any) -> Any:
    """``result``, awaited if it is awaitable (callbacks may be sync or async)."""
    return await result if inspect.isawaitable(result) else result


async def _execute_component(component: AgentComponent, input_data: Dict[str, Any]) -> Any:
    """Await the component's ``execute_async``; one without it executes in a thread."""
    if inspect.iscoroutinefunction(getattr(component, "execute_async", None)):
        return await component.execute_async(input_data)
    return await asyncio.to_thread(component.execute, input_data)


def _reviewer_note_prompt() -> str:
    """The note of a person who asked to retry the node, for its system prompt."""
    note = _reviewer_note.get()
    return f"\n\n## Reviewer Note\n\n{note}" if note else ""


class RunClock:
    """A run's clock: real time minus the time the run spent waiting for people.

    Deadlines (workflow and node timeouts) are kept on this clock, so waiting
    for a human doesn't use them up. While any node of the run waits, the clock
    stands still.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting = 0
        self._paused = 0.0
        self._since = 0.0

    def paused_seconds(self) -> float:
        """Seconds the run has waited for people so far."""
        with self._lock:
            return self._paused + (time.time() - self._since if self._waiting else 0.0)

    def now(self) -> float:
        """The run's time (``time.time()`` less the time spent waiting)."""
        return time.time() - self.paused_seconds()

    def to_real(self, run_time: float) -> float:
        """A time on this clock as ``time.time()`` (for APIs that take real deadlines)."""
        return run_time + self.paused_seconds()

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Stop the clock while the block runs (e.g. a node waits for a person)."""
        with self._lock:
            if not self._waiting:
                self._since = time.time()
            self._waiting += 1
        try:
            yield
        finally:
            with self._lock:
                self._waiting -= 1
                if not self._waiting:
                    self._paused += time.time() - self._since


@dataclass
class NodeExecutionResult:
    """Result of executing a single node.

    Attributes:
        node_id: The executed node's ID
        node_type: The type of node executed
        output: The output data from the node
        success: Whether execution succeeded
        error: Error message if execution failed
        execution_time_ms: Time taken to execute in milliseconds
        attempts: Number of execution attempts (for retries)
        confidence: Confidence score (for task nodes)
        metadata: Additional execution metadata
    """

    node_id: str
    node_type: str
    output: Dict[str, Any] = field(default_factory=dict)
    success: bool = True
    error: Optional[str] = None
    execution_time_ms: float = 0.0
    attempts: int = 1
    confidence: float = 1.0
    metadata: Dict[str, Any] = field(default_factory=dict)


#: Chooses and runs a conditional's or switch's branch (``NodeExecutor.set_branch_runner``)
BranchRunner = Callable[
    [Callable[[], Dict[str, Any]]],
    Awaitable[Tuple[Dict[str, Any], Optional[NodeExecutionResult]]],
]
#: Runs a workflow node's workflow (node ID, workflow_config, input): its output and run ID
WorkflowRunner = Callable[
    [str, Dict[str, Any], Dict[str, Any]], Awaitable[Tuple[Dict[str, Any], str]]
]


class NodeExecutor:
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

    def __init__(
        self,
        schema_resolver: SchemaResolver,
        llm_client: ChatCompletionsClient,
        data_router: DataRouter,
        result_aggregator: Optional[ResultAggregator] = None,
        workflow_id: Optional[str] = None,
        global_config: Optional[Dict[str, Any]] = None,
        inherited_constraints: Optional[Dict[str, Any]] = None,
        hooks: Optional[Dict[str, str]] = None,
        hook_functions: Optional[Dict[str, HookFunction]] = None,
        escalation_handlers: Optional[Dict[str, HookFunction]] = None,
        allow_import_hooks: bool = False,
        model_registry: Optional[ModelRegistry] = None,
        model_registry_path: Optional[str] = None,
        status_logger: Optional[WorkflowStatusLogger] = None,
        run_id: Optional[str] = None,
        mcp_tools: Optional[MCPToolManager] = None,
        tool_approval_handler: Optional[ApprovalHandler] = None,
        default_model: Optional[str] = None,
        model_endpoints: Optional[Mapping[str, ChatCompletionsClient]] = None,
        memory: Optional[NodeMemory] = None,
        workflow_version: Optional[str] = None,
        escalations: Optional[EscalationStore] = None,
        functions: Optional[Dict[str, NodeFunction]] = None,
        ancestors: Tuple[str, ...] = (),
        default_node_timeout: Optional[float] = None,
        node_timeout_override: Optional[float] = None,
        default_max_tokens: Optional[int] = None,
        max_tokens_override: Optional[int] = None,
        default_token_budget: Optional[int] = None,
        token_budget_override: Optional[int] = None,
    ):
        """Initialize the NodeExecutor.

        Args:
            schema_resolver: SchemaResolver for loading schemas and prompts
            llm_client: LLM client instance (OpenAI-compatible)
            data_router: DataRouter for handling data flow
            result_aggregator: Optional ResultAggregator instance
            workflow_id: Optional workflow ID for error messages
            global_config: Optional global configuration from workflow definition
            inherited_constraints: Optional inherited constraints from workflow definition
            hooks: Optional lifecycle hooks from workflow definition
            hook_functions: Registered hook functions, by name
            escalation_handlers: Registered escalation handlers, by name
            allow_import_hooks: Whether hooks and escalation handlers that are not
                registered are imported as ``module.function`` paths
            model_registry: Optional ModelRegistry instance for model validation
            model_registry_path: Optional path to model registry database
            status_logger: Optional status logger recording every node execution
            run_id: Id of the workflow run, for the status logger
            mcp_tools: The run's MCP connections, for task nodes with tools
            tool_approval_handler: Approves calls to side-effecting tools
            default_model: Model for task nodes for which nothing else chose one
                (no selected_model, recommender, registry selection or, without a
                registry, suggested_model)
            model_endpoints: Clients by model id; a task node whose model is listed
                is sent to that client instead of llm_client (see _client_for_model)
            memory: Optional agent memory: task nodes record lessons from their
                runs and get the most relevant ones in their system prompt
            workflow_version: Version of the workflow
            escalations: Where human nodes ask people and wait for their answer;
                also checked for cancel requests before each node starts
            functions: Registered functions for function nodes, by name (they
                win over the built-ins, see :mod:`~agent_framework.core.functions`)
            ancestors: The runs whose workflow nodes run this one, nearest
                first; suspended while it waits for a person
            default_node_timeout: Seconds per attempt of task nodes with no limit
            node_timeout_override: Seconds per attempt of every task node,
                whatever limit it has
            default_max_tokens: ``max_tokens`` of task nodes that end up with none
            max_tokens_override: ``max_tokens`` of every task node, whatever it
                sets (at most the model's known output limit)
            default_token_budget: Token budget if the workflow sets no integer one
            token_budget_override: Token budget, whatever the workflow sets
        """
        self._default_max_tokens = default_max_tokens
        self._max_tokens_override = max_tokens_override
        self._default_node_timeout = default_node_timeout
        self._node_timeout_override = node_timeout_override
        self._schema_resolver = schema_resolver
        self._status_logger = status_logger
        self._run_id = run_id or ""
        self._llm_client = llm_client
        self._data_router = data_router
        self._result_aggregator = result_aggregator or ResultAggregator(workflow_id)
        self._workflow_id = workflow_id
        self._global_config = global_config or {}
        self._inherited_constraints = inherited_constraints or {}
        self._constraint_timeout = self._get_node_timeout_from_constraints()
        # Integer token_budget: tokens all task nodes of the run may use (labels
        # such as "tight" are descriptive only). The engine's override replaces it,
        # its default applies without one
        budget = self._inherited_constraints.get("token_budget")
        if not isinstance(budget, int) or isinstance(budget, bool):
            budget = default_token_budget
        self._token_budget: Optional[int] = token_budget_override or budget
        self._tokens_used = 0
        self._token_lock = threading.Lock()
        # Set when a node was not started because the token budget was used up
        self.token_budget_error: Optional[TokenBudgetExhaustedError] = None
        # Set by the engine for each run (set_workflow_deadline)
        self._workflow_timeout: Optional[float] = None
        self._workflow_deadline: Optional[float] = None
        self._hooks = hooks or {}
        self._hook_functions = hook_functions if hook_functions is not None else {}
        self._escalation_handlers = escalation_handlers if escalation_handlers is not None else {}
        self._allow_import_hooks = allow_import_hooks
        self._mcp_tools = mcp_tools
        self._tool_approval_handler = tool_approval_handler
        self._default_model = default_model
        self._model_endpoints = dict(model_endpoints or {})
        self._memory = memory
        # Each task node's fingerprint and the lessons its prompt got, in this run
        self._recalled: Dict[str, Tuple[str, List[Dict[str, Any]]]] = {}
        self._workflow_version = workflow_version
        self._escalations = escalations
        self._functions = functions if functions is not None else {}
        self._ancestors = ancestors
        #: Set by cancel() (the async run's task was cancelled, or a cancel request)
        self.cancelled_by: Optional[str] = None
        # The tasks running nodes (each registered by its outermost node), their
        # loop, and those cancel() stopped (their nodes raise WorkflowCancelledError)
        self._tasks: Set[asyncio.Task[Any]] = set()
        self._stopped: Set[asyncio.Task[Any]] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        #: The run's in-flight LLM requests and tool calls, aborted by cancel()
        self.requests = RequestScope()
        # Deadlines are on the run's clock, which stops while people are asked
        self.clock = RunClock()
        # Clients derived from llm_client per registry endpoint_url, for this run
        self._endpoint_clients: Dict[str, ChatCompletionsClient] = {}
        self._endpoint_lock = threading.Lock()
        # Initialize model registry for model requirement validation
        self._model_registry = model_registry
        if self._model_registry is None and model_registry_path:
            self._model_registry = ModelRegistry(db_path=model_registry_path)
        # Callbacks for group node execution
        self._group_executor: Optional[Callable] = None
        self._node_executor_callback: Optional[Callable] = None
        self._branch_runner: Optional[BranchRunner] = None
        self._workflow_runner: Optional[WorkflowRunner] = None
        self._upstream_resolver: Optional[Callable[[str], List[str]]] = None
        self._retry_callback: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None

    def set_workflow_deadline(self, timeout: float, start_time: float) -> None:
        """Set the workflow's time budget: ``timeout`` seconds from ``start_time``.

        Call it when the run starts (``start_time`` from ``time.time()``): the
        run's clock equals real time until it first waits for a person.
        """
        self._workflow_timeout = timeout
        self._workflow_deadline = start_time + timeout

    def _current_deadline(self) -> Optional[float]:
        """The earliest of the workflow deadline and the enclosing node attempt's."""
        enclosing = _node_deadline.get()
        candidates = (self._workflow_deadline, enclosing[0] if enclosing else None)
        deadlines = [d for d in candidates if d is not None]
        return min(deadlines) if deadlines else None

    def _real_deadline(self) -> Optional[float]:
        """The current deadline as ``time.time()``, for LLM request timeouts."""
        deadline = self._current_deadline()
        return None if deadline is None else self.clock.to_real(deadline)

    def _timeout_error(self, node_id: str, node_type: str, limit: float) -> NodeExecutionError:
        return NodeExecutionError(
            node_id=node_id,
            node_type=node_type,
            original_error=TimeoutError(f"Node '{node_id}' exceeded its timeout of {limit:g}s"),
            workflow_id=self._workflow_id,
        )

    def _check_deadline(self, node_id: str) -> None:
        """Raise if the workflow budget or an enclosing node's time limit is used up.

        Raises:
            WorkflowTimeoutError: If the workflow budget is used up
            NodeExecutionError: If the time limit of the enclosing node attempt is
                used up (names that node)
        """
        now = self.clock.now()
        if self._workflow_deadline is not None and now > self._workflow_deadline:
            assert self._workflow_timeout is not None
            raise WorkflowTimeoutError(
                timeout_seconds=self._workflow_timeout,
                workflow_id=self._workflow_id,
                current_node=node_id,
            )
        enclosing = _node_deadline.get()
        if enclosing is not None and now > enclosing[0]:
            raise self._timeout_error(*enclosing[1:])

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
        or None, ...}``) and returns the decision and the branch's result (None
        without a branch). The engine's keeps the decision and the branch's result
        as checkpoints, so a resumed run doesn't decide a finished choice again
        (#306). Without one, ``decide`` is called and the branch runs through the
        node executor callback.
        """
        self._branch_runner = runner

    def set_workflow_runner(self, runner: WorkflowRunner) -> None:
        """Set the callback that runs a workflow node's workflow as a child run."""
        self._workflow_runner = runner

    def set_retry_callback(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        """Set the callback awaited with the node before each retry of it."""
        self._retry_callback = callback

    def set_upstream_resolver(self, resolver: Callable[[str], List[str]]) -> None:
        """Set the callback that lists a node's upstream nodes, nearest first.

        Used to find the model recommender whose output a task node inherits
        (auto-injection). Without it, only the node's direct dependencies count.
        """
        self._upstream_resolver = resolver

    async def _call_hook(self, hook_name: str, context: Dict[str, Any]) -> None:
        """Call a lifecycle hook if it exists (awaited if it is a coroutine function,
        else in a thread).

        Args:
            hook_name: Name of the hook (e.g., "on_node_start", "on_node_complete")
            context: Context data to pass to the hook function
        """
        hook_ref = self._hooks.get(hook_name)
        if not hook_ref:
            return

        try:
            hook_func = resolve_function(hook_ref, self._hook_functions, self._allow_import_hooks)
            await call_maybe_async(hook_func, context)
        except Exception as e:
            # Log hook errors but don't fail the node execution
            logger.warning(
                "Hook '%s' failed: %s", hook_name, e, exc_info=logger.isEnabledFor(logging.DEBUG)
            )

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
        ``max_retries`` times (default 2, so 3 attempts), then:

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
            0 if strategy == "fail" or node_type == "human" else self._max_retries(error_handling)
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
            raise await self._fail(node, error, start_time, attempts=attempts + human_retries)

    def _output_schema(self, node: Dict[str, Any]) -> Dict[str, Any]:
        """A task node's resolved output schema (any object for other nodes)."""
        source = (node.get("agent_component") or {}).get("output_schema")
        if not source:
            return {"type": "object"}
        return self._schema_resolver.resolve_schema(source, node.get("node_id"))

    @staticmethod
    def _max_retries(error_handling: Dict[str, Any]) -> int:
        """Retries after the first attempt (error_handling.max_retries, default 2)."""
        value = error_handling.get("max_retries", DEFAULT_MAX_RETRIES)
        return max(int(value), 0)

    def _time_limit(self, node: Dict[str, Any]) -> Optional[float]:
        """Seconds an attempt of the node may take (None: no limit of its own).

        The smallest of its ``timeout`` and the inherited
        ``max_node_execution_time_seconds``. For task nodes, the engine's override
        replaces both, and its default applies where neither is set.
        """
        is_task = node.get("node_type", "task") == "task"
        if is_task and self._node_timeout_override:
            return self._node_timeout_override
        own = (timeout_to_seconds(node.get("timeout")), self._constraint_timeout)
        limit = min((t for t in own if t), default=None)
        return self._default_node_timeout if limit is None and is_task else limit

    async def _execute_with_retries(
        self, node: Dict[str, Any], max_retries: int
    ) -> NodeExecutionResult:
        """Run a node up to 1 + max_retries times; raise the last error if every attempt fails.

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
                if self._retry_callback is not None:
                    await self._retry_callback(node)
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
                # E.g. a request that timed out: report the node's time limit
                timed_out = deadline is not None and self.clock.now() > deadline
                last_error = (
                    self._timeout_error(node_id, node_type, cast(float, limit)) if timed_out else e
                )
                if isinstance(getattr(e, "original_error", e), ToolNotApprovedError):
                    break  # a person's decision: don't ask again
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
        """Run the configured fallback node in place of a failed node."""
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        fallback_node_id = error_handling.get("fallback_node")
        if not fallback_node_id:
            raise await self._fail(node, primary_error, start_time)
        if not self._node_executor_callback:
            error = ValueError("Node executor callback not configured for fallback")
            raise await self._fail(node, error, start_time) from primary_error
        try:
            fallback_result = await _awaited(
                self._node_executor_callback({"node_id": fallback_node_id})
            )
        except Exception as fallback_error:
            combined = Exception(
                f"Primary execution failed: {primary_error}. "
                f"Fallback execution also failed: {fallback_error}"
            )
            await self._fail(node, fallback_error, start_time)
            raise NodeExecutionError(
                node_id=node_id,
                node_type=node_type,
                original_error=combined,
                workflow_id=self._workflow_id,
            ) from fallback_error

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
            if node_type == "task":
                result = await self._execute_task_node(node)
            elif node_type == "group":
                result = await self._execute_group_node(node)
            elif node_type == "conditional":
                result = await self._execute_conditional_node(node)
            elif node_type == "loop":
                result = await self._execute_loop_node(node)
            elif node_type == "aggregator":
                result = self._execute_aggregator_node(node)
            elif node_type == "switch":
                result = await self._execute_switch_node(node)
            elif node_type == "human":
                result = await self._execute_human_node(node)
            elif node_type == "function":
                result = await self._execute_function_node(node)
            elif node_type == "tool":
                result = await self._execute_tool_node(node)
            elif node_type == "workflow":
                result = await self._execute_workflow_node(node)
            else:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=ValueError(f"Unknown node type: {node_type}"),
                    workflow_id=self._workflow_id,
                )

            return result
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

    @property
    def tokens_used(self) -> int:
        """Total tokens reported by the task nodes of this run so far."""
        return self._tokens_used

    @property
    def token_budget(self) -> Optional[int]:
        """The run's token budget: the engine's override, the integer
        ``inherited_constraints.token_budget`` or the engine's default (None: no limit)."""
        return self._token_budget

    def check_token_budget(self, node_id: str) -> Optional[int]:
        """The tokens left in the budget (None without one); raise if none are left.

        Raises:
            TokenBudgetExhaustedError: If the budget is used up (the error is
                also kept in ``token_budget_error``)
        """
        if self._token_budget is None:
            return None
        with self._token_lock:
            remaining = self._token_budget - self._tokens_used
            if remaining > 0:
                return remaining
            error = TokenBudgetExhaustedError(
                self._token_budget, self._tokens_used, node_id, self._workflow_id
            )
            if self.token_budget_error is None:
                self.token_budget_error = error
        raise error

    def count_tokens(self, tokens: int) -> None:
        """Add tokens spent outside this executor (a resumed run's restored nodes)."""
        self._record_tokens(tokens)

    def _record_tokens(self, tokens: int) -> None:
        with self._token_lock:
            self._tokens_used += tokens

    def _constraints_prompt(self) -> str:
        """A "Constraints" section with the inherited domain, tone and audience that are set."""
        return constraints_prompt(self._inherited_constraints)

    def _memory_settings(self, agent_config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The global_config.memory settings if this task node uses memory, else None."""
        if self._memory is None or not agent_config.get("memory", True):
            return None
        settings: Dict[str, Any] = self._global_config.get("memory") or {}
        return settings if settings.get("enabled", True) else None

    def _recall(
        self, node_id: str, settings: Optional[Dict[str, Any]], node_fingerprint: str
    ) -> List[Dict[str, Any]]:
        """The lessons for the node's prompt (none without memory)."""
        if self._memory is None or settings is None:
            return []
        try:
            lessons = self._memory.recall(
                self._workflow_id or "unknown",
                node_id,
                node_fingerprint,
                limit=settings.get("max_injected", DEFAULT_MAX_INJECTED),
                workflow_scope=settings.get("workflow_scope", False),
                retire_after=settings.get("retire_after", DEFAULT_RETIRE_AFTER),
            )
        except Exception:
            logger.warning(f"Node {node_id}: recalling agent memory failed", exc_info=True)
            return []
        group = None
        node_run_id = current_node_run_id.get()
        if self._status_logger is not None and node_run_id:  # else nobody could compare
            if any(not m["pinned"] for m in lessons):
                share = settings.get("control_share", DEFAULT_CONTROL_SHARE)
                group = CONTROL_GROUP if in_control_group(node_run_id, share) else LESSONS_GROUP
            if group == CONTROL_GROUP:
                lessons = [m for m in lessons if m["pinned"]]
        self._log_memory(node_id, used=lessons, group=group)  # exactly what the prompt gets
        self._recalled[node_id] = (node_fingerprint, lessons)
        return lessons

    def _log_memory(self, node_id: str, **memory: Any) -> None:
        """Record on the node execution the lessons it used or learned (with a status logger)."""
        node_run_id = current_node_run_id.get()
        if self._status_logger is not None and node_run_id:
            report_status(
                self._status_logger.node_memory, self._run_id, node_run_id, node_id, **memory
            )

    def _log_request(
        self,
        component: AgentComponent,
        llm_parameters: Dict[str, Any],
        max_tokens_configured: Optional[int],
        system_prompt: str,
        toolbox: Optional[NodeToolbox],
    ) -> None:
        """Record on the node execution what its last LLM request was built from.

        With the asset snapshots, the lessons used and the reviewer note, this
        rebuilds the last request but for the data (input, earlier response):
        ``llm_parameters`` as sent, ``max_tokens_configured`` when the token
        budget capped them, ``llm_attempts`` (the prompt's guidance level),
        the errors a retry's prompt quoted and those of the last response,
        and hashes of the node's resolved system prompt and of each tool
        definition. The prompt's content is kept with ``capture_payloads``
        only (it can hold upstream data), tool definitions with ``record_assets``.
        """
        node_run_id = current_node_run_id.get()
        status = self._status_logger
        if status is None or not node_run_id:
            return
        metadata = component.get_execution_metadata()
        prompt_hash = content_hash(system_prompt)
        snapshots: List[Tuple[str, str, str]] = []
        if status.capture_payloads:
            snapshots.append((prompt_hash, "system_prompt", system_prompt))
        tools = []
        for spec in toolbox.specs if toolbox is not None else []:
            definition = json.dumps(spec.openai_tool(), sort_keys=True, ensure_ascii=False)
            tools.append(
                {"server": spec.server, "tool": spec.name, "hash": content_hash(definition)}
            )
            if status.record_assets:
                snapshots.append((tools[-1]["hash"], "tool", definition))
        request: Dict[str, Any] = {
            "llm_parameters": dict(llm_parameters),
            "llm_attempts": metadata.attempts,
            "correction_errors": metadata.correction_errors,
            "validation_errors": metadata.response_errors,
            "system_prompt_hash": prompt_hash,
            "tools": tools,
        }
        if llm_parameters.get("max_tokens") != max_tokens_configured:
            request["max_tokens_configured"] = max_tokens_configured
        report_status(status.node_request, node_run_id, request, snapshots)

    def _remember(
        self,
        node_id: str,
        component: AgentComponent,
        node_fingerprint: str,
        used: List[Dict[str, Any]],
        input_mapping: Dict[str, Any],
    ) -> None:
        """Record what the node's run taught; a memory failure never fails the node."""
        metadata = component.get_execution_metadata()
        if self._memory is None:
            return
        if not metadata.input_valid:
            self._teach_upstream(node_id, component, input_mapping)
            return
        if not metadata.output_valid and not metadata.validation_errors:
            return  # no answer (the request failed): neither a mistake nor a clean run
        lessons = extract_lessons(metadata, component.output_schema)
        try:
            self._memory.record(
                self._workflow_id or "unknown",
                node_id,
                node_fingerprint,
                lessons,
                run_id=self._run_id,
                node_run_id=current_node_run_id.get(),
                used=used,
            )
        except Exception:
            logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)
            return
        if lessons:
            self._log_memory(node_id, learned=lessons)

    def _propose(self, node: Dict[str, Any], lesson: str, responder: Optional[str]) -> None:
        """Propose what a person told or gave a failed task node as a lesson, if the
        workflow learns from people."""
        settings = self._memory_settings(node.get("agent_component") or {})
        if self._memory is None or not (settings or {}).get("learn_from_people"):
            return
        node_id = node.get("node_id", "unknown")
        if node.get("node_type", "task") != "task":
            return
        try:
            self._memory.propose(
                self._workflow_id or "unknown",
                node_id,
                lesson,
                run_id=self._run_id,
                node_run_id=current_node_run_id.get(),
                proposed_by=responder,
            )
        except Exception:
            logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)

    def _teach_upstream(
        self, node_id: str, component: AgentComponent, input_mapping: Dict[str, Any]
    ) -> None:
        """Record why the node's input was invalid for the nodes whose output it is."""
        taught = []
        for error in component.get_execution_metadata().validation_errors:
            found = lesson_for_upstream(error, component.input_schema, input_mapping, node_id)
            if self._memory is None or found is None or found in taught:
                continue
            source, lesson = found
            # Unknown in a resumed run that reuses the node's output: its latest run counts
            source_fingerprint, used = self._recalled.get(source, (None, []))
            try:
                stored = self._memory.teach(
                    self._workflow_id or "unknown",
                    source,
                    lesson,
                    run_id=self._run_id,
                    node_run_id=current_node_run_id.get(),
                    fingerprint=source_fingerprint,
                    used=any(m["lesson"] == lesson for m in used),
                )
            except Exception:
                logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)
                return
            if stored:
                taught.append(found)
        if taught:
            self._log_memory(node_id, learned=[f"[{source}] {lesson}" for source, lesson in taught])

    def _get_node_timeout_from_constraints(self) -> Optional[float]:
        """The inherited ``max_node_execution_time_seconds`` (None if not set).

        The free-text form in ``other_constraints``
        (``"max_node_execution_time_seconds: 30"``) still works but is deprecated.
        """
        if not self._inherited_constraints:
            return None
        typed = self._inherited_constraints.get("max_node_execution_time_seconds")
        if typed is not None:
            return float(typed)

        other_constraints = self._inherited_constraints.get("other_constraints", [])
        for constraint in other_constraints:
            if isinstance(constraint, str):
                # Look for patterns like "max_node_execution_time_seconds: 30"
                if "max_node_execution_time_seconds" in constraint.lower():
                    # Try to extract the number
                    parts = constraint.split(":")
                    if len(parts) >= 2:
                        try:
                            timeout = float(parts[1].strip())
                            logger.warning(
                                "'max_node_execution_time_seconds' in "
                                "inherited_constraints.other_constraints is deprecated; "
                                "use inherited_constraints.max_node_execution_time_seconds"
                            )
                            return timeout
                        except (ValueError, IndexError):
                            pass

        return None

    def _validate_model_requirements(self, model_id: str, requirements: Dict[str, Any]) -> bool:
        """Validate if a model meets the specified requirements.

        Args:
            model_id: The model identifier to validate
            requirements: Model requirements dictionary

        Returns:
            True if model meets all requirements, False otherwise
        """
        if not self._model_registry:
            # No registry available, cannot validate
            logger.warning("Model registry not available, skipping model requirement validation")
            return True

        # Get model from registry
        model = self._model_registry.get_model(model_id)
        if not model:
            logger.debug(f"Model {model_id} not found in registry")
            return False

        # Extract requirements
        required_caps = requirements.get("required_capabilities", [])
        min_context = requirements.get("min_context_window", 0)
        reasoning_depth = requirements.get("reasoning_depth")

        # Get model data
        capability_scores = model.get("capability_scores", {})
        model_context = model.get("basic_info", {}).get("context_window", 0)

        # Check required capabilities
        for cap in required_caps:
            cap_score = capability_scores.get(cap, 0.0)
            if cap_score < ModelRegistry.CAPABILITY_THRESHOLD_REQUIRED:
                logger.debug(
                    f"Model {model_id} does not meet required capability {cap}: "
                    f"score {cap_score} < {ModelRegistry.CAPABILITY_THRESHOLD_REQUIRED}"
                )
                return False

        # Check context window
        if min_context > 0 and model_context < min_context:
            logger.debug(
                f"Model {model_id} does not meet context window requirement: "
                f"{model_context} < {min_context}"
            )
            return False

        # Check reasoning depth
        if reasoning_depth:
            required_reasoning_score = ModelRegistry.REASONING_DEPTH_SCORES.get(
                reasoning_depth, 0.5
            )
            actual_reasoning_score = capability_scores.get("reasoning", 0.0)
            if actual_reasoning_score < required_reasoning_score:
                logger.debug(
                    f"Model {model_id} does not meet reasoning depth requirement: "
                    f"{actual_reasoning_score} < {required_reasoning_score}"
                )
                return False

        return True

    def _select_best_model(self, requirements: Dict[str, Any], node_id: str) -> Optional[str]:
        """Select the best model based on requirements with fallback logic.

        Implements the following fallback strategy:
        1. Try component-specific suggested_model if specified
        2. Fall back to global configuration suggested_model
        3. Query model registry for best fitting model

        Args:
            requirements: Model requirements dictionary
            node_id: Node ID for logging

        Returns:
            Selected model ID, or None if no suitable model found
        """
        # Step 1: Try component-specific suggested_model
        suggested_model = requirements.get("suggested_model")
        if suggested_model:
            if self._validate_model_requirements(suggested_model, requirements):
                logger.info(f"Node {node_id}: Using component-specific model {suggested_model}")
                return cast("Optional[str]", suggested_model)
            else:
                logger.warning(
                    f"Node {node_id}: Component-specific model {suggested_model} "
                    "does not meet requirements, falling back to global config"
                )

        # Step 2: Fall back to global configuration
        global_model_reqs = self._global_config.get("default_model_requirements", {})
        global_suggested_model = global_model_reqs.get("suggested_model")
        if global_suggested_model:
            if self._validate_model_requirements(global_suggested_model, requirements):
                logger.info(f"Node {node_id}: Using global config model {global_suggested_model}")
                return cast("Optional[str]", global_suggested_model)
            else:
                logger.warning(
                    f"Node {node_id}: Global config model {global_suggested_model} "
                    "does not meet requirements, querying registry for best fit"
                )

        # Step 3: Query model registry for best fit
        if not self._model_registry:
            logger.error(f"Node {node_id}: No model registry available and no valid model found")
            return None

        # Query registry for top models
        top_models = self._model_registry.query_models(
            requirements=requirements, top_n=1, min_score=0.5
        )

        if top_models:
            best_model = top_models[0]
            model_id = best_model.get("model_id")
            match_score = best_model.get("_match_score", 0.0)
            logger.info(
                f"Node {node_id}: Selected best fit model {model_id} "
                f"from registry (match score: {match_score:.2f})"
            )
            return model_id
        else:
            logger.error(f"Node {node_id}: No suitable model found in registry for requirements")
            return None

    def _client_for_model(self, model_id: Optional[str], node_id: str) -> ChatCompletionsClient:
        """The client to send a node using ``model_id`` to.

        1. The client given for the model in ``model_endpoints``
        2. A client for the model's registry ``deployment_config.endpoint_url``
           (``api_type`` ``"openai"`` or missing): derived from the engine's
           client with ``with_options(base_url=...)``, which keeps its API key,
           timeout and retry settings, created on first use and reused for the
           rest of the run. Needs the engine's client to be an ``openai.OpenAI``;
           otherwise the engine's client is used.
        3. The engine's client
        """
        if not model_id:
            return self._llm_client
        if model_id in self._model_endpoints:
            return self._model_endpoints[model_id]
        entry = self._model_registry.get_model(model_id) if self._model_registry else None
        deployment = (entry or {}).get("deployment_config")
        if not isinstance(deployment, dict) or not deployment.get("endpoint_url"):
            return self._llm_client
        url = str(deployment["endpoint_url"])
        if str(deployment.get("api_type") or "openai").lower() != "openai":
            logger.info(
                f"Node {node_id}: endpoint of model {model_id} has api_type "
                f"{deployment['api_type']!r}; using the engine's client"
            )
            return self._llm_client
        with self._endpoint_lock:
            client = self._endpoint_clients.get(url)
            if client is None:
                if not isinstance(self._llm_client, (OpenAI, SyncLLMClient)):
                    logger.info(
                        f"Node {node_id}: cannot derive a client for the endpoint of model "
                        f"{model_id} from a {type(self._llm_client).__name__}; using the "
                        "engine's client"
                    )
                    return self._llm_client
                client = self._llm_client.with_options(base_url=url)
                self._endpoint_clients[url] = client
        return client

    def _build_llm_parameters(
        self, agent_config: Dict[str, Any], resolved_config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Build LLM parameters from agent configuration.

        Extracts execution parameters (temperature, max_tokens, etc.) and
        model_id from the agent configuration to pass to AgentComponent.

        Args:
            agent_config: Raw agent component configuration from node
            resolved_config: Resolved configuration after schema resolution

        Returns:
            Dictionary of LLM parameters including model and execution params
        """
        llm_parameters = {}

        # Extract execution_config (temperature, max_tokens, etc.)
        execution_config = agent_config.get("execution_config", {})
        if execution_config:
            # Copy all execution parameters
            llm_parameters.update(execution_config)
            # The schema calls it stop_sequences; the OpenAI API expects "stop"
            if "stop_sequences" in llm_parameters:
                llm_parameters["stop"] = llm_parameters.pop("stop_sequences")

        # Extract model_id from model_requirements.selected_model if available
        model_reqs = agent_config.get("model_requirements", {})
        selected_model = model_reqs.get("selected_model")
        if selected_model:
            # The selected_model field is set by _select_best_model()
            llm_parameters["model"] = selected_model

        return llm_parameters

    def _resolve_config_templates(self, agent_config: Dict[str, Any], node_id: str) -> None:
        """Resolve ``${...}`` templates in an agent component configuration.

        Templates are allowed for every execution_config value and for
        model_requirements.selected_model, e.g.
        ``"temperature": "${recommend_model.output.recommendation.execution_parameters.temperature}"``.
        A template whose path does not exist falls back to the value in
        global_config.default_execution_config, if any; otherwise the node fails.

        Args:
            agent_config: Agent component configuration (modified in place)
            node_id: The node ID (for error messages)
        Raises:
            DataRoutingError: If a template cannot be resolved
            NodeExecutionError: If a resolved value is not valid for its field
        """
        defaults = self._global_config.get("default_execution_config", {})
        targets = [
            ("execution_config", agent_config.get("execution_config")),
            ("model_requirements", agent_config.get("model_requirements")),
        ]
        resolved_any = False
        for section, values in targets:
            if not isinstance(values, dict):
                continue
            for key, value in list(values.items()):
                if section == "model_requirements" and key != "selected_model":
                    continue
                if not DataRouter.is_template_string(value):
                    continue
                resolved = self._data_router.resolve_template_string(value)
                if resolved is None and section == "execution_config" and key in defaults:
                    resolved = defaults[key]
                if resolved is None:
                    raise DataRoutingError(
                        field_name=f"{section}.{key}",
                        source_path=value,
                        node_id=node_id,
                        reason="Template could not be resolved and no default is configured",
                        workflow_id=self._workflow_id,
                    )
                values[key] = resolved
                resolved_any = True

        if resolved_any:
            self._validate_execution_config(agent_config.get("execution_config", {}), node_id)

    def _validate_execution_config(self, execution_config: Dict[str, Any], node_id: str) -> None:
        """Check resolved execution parameters against the workflow schema.

        Args:
            execution_config: Resolved execution_config
            node_id: The node ID (for error messages)
        Raises:
            NodeExecutionError: If a value violates the schema (type or range)
        """
        try:
            schema = self._schema_resolver.get_workflow_node_property_schema(
                "agent_component", "execution_config"
            )
        except (FileNotFoundError, KeyError, AttributeError):
            return  # No full workflow schema available (e.g. custom schema directory)
        errors = sorted(
            f"{'.'.join(str(p) for p in error.path) or 'execution_config'}: {error.message}"
            for error in Draft7Validator(schema).iter_errors(execution_config)
        )
        if errors:
            raise NodeExecutionError(
                node_id=node_id,
                node_type="task",
                original_error=ValueError(
                    "Invalid execution_config after resolving templates: " + "; ".join(errors)
                ),
                workflow_id=self._workflow_id,
            )

    async def _execute_task_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a task node using AgentComponent (its requests and tool calls awaited).

        Args:
            node: Task node definition
        Returns:
            NodeExecutionResult with LLM output
        """
        node_id = node.get("node_id", "unknown")
        # Configuration, model selection, schemas and input: blocking work, in a thread
        (
            agent_config,
            model_reqs,
            resolved_config,
            input_data,
            llm_parameters,
            remaining,
            max_tokens,
        ) = await asyncio.to_thread(self._prepare_task_node, node)
        tools = agent_config.get("tools") or []
        memory = self._memory_settings(agent_config)
        toolbox = await self._node_toolbox(node_id, tools, agent_config) if tools else None
        node_fingerprint = fingerprint(
            resolved_config["system_prompt"], resolved_config["output_schema"]
        )
        llm_client, lessons = await asyncio.to_thread(
            lambda: (
                self._client_for_model(model_reqs.get("selected_model"), node_id),
                self._recall(node_id, memory, node_fingerprint),
            )
        )

        # Create AgentComponent
        max_retries = resolved_config.get("max_retries", 3)
        component = AgentComponent(
            input_schema=resolved_config["input_schema"],
            output_schema=resolved_config["output_schema"],
            system_prompt=resolved_config["system_prompt"]
            + self._constraints_prompt()
            + format_prompt(lessons, node_id)
            + _reviewer_note_prompt(),
            llm_client=llm_client,
            llm_parameters=llm_parameters,
            max_retries=max_retries,
            custom_correction_prompt=resolved_config.get("correction_prompt"),
            toolbox=toolbox,
            # Read before each request: the deadline moves while people are asked
            deadline=self._real_deadline,
        )
        # Execute; tokens of failed attempts count toward the budget too
        try:
            output = await _execute_component(component, input_data)
        finally:
            if remaining is not None:
                self._record_tokens(component.get_execution_metadata().total_tokens)
            if memory is not None:
                await asyncio.to_thread(
                    self._remember,
                    node_id,
                    component,
                    node_fingerprint,
                    lessons,
                    node.get("input_mapping") or {},
                )
            await asyncio.to_thread(
                self._log_request,
                component,
                llm_parameters,
                max_tokens,
                resolved_config["system_prompt"],
                toolbox,
            )
        exec_metadata = component.get_execution_metadata()
        # Convert ExecutionMetadata dataclass to dict for storage
        metadata_dict = {
            "attempts": exec_metadata.attempts,
            "confidence": exec_metadata.confidence,
            "validation_errors": exec_metadata.validation_errors,
            "input_valid": exec_metadata.input_valid,
            "output_valid": exec_metadata.output_valid,
            "requires_human_review": exec_metadata.requires_human_review,
            "total_tokens": exec_metadata.total_tokens,
            "execution_time_ms": exec_metadata.execution_time_ms,
        }
        if model_reqs.get("selected_model"):
            metadata_dict["model"] = model_reqs["selected_model"]
        host = endpoint_host(llm_client)
        if host:
            metadata_dict["endpoint_host"] = host
        if toolbox is not None:
            metadata_dict["tool_calls"] = exec_metadata.tool_calls
        return NodeExecutionResult(
            node_id=node_id,
            node_type="task",
            output=output,
            success=True,
            attempts=exec_metadata.attempts,
            confidence=exec_metadata.confidence,
            metadata=metadata_dict,
        )

    def _prepare_task_node(self, node: Dict[str, Any]) -> Tuple[Any, ...]:
        """A task node's agent config, model requirements, resolved config, input,
        LLM parameters, tokens left and configured ``max_tokens`` (blocking)."""
        node_id = node.get("node_id", "unknown")
        # Deep copy: defaults, injected parameters and resolved templates must not
        # leak back into the workflow definition (it may be executed again)
        agent_config = copy.deepcopy(node.get("agent_component", {}))

        # Precedence: explicit node config > upstream model recommender
        # (auto-injection, unless switched off) > global_config defaults
        inject = agent_config.get(
            "inject_recommendation",
            self._global_config.get("default_inject_recommendation", True),
        )
        if inject:
            if self._upstream_resolver is not None:
                upstream = self._upstream_resolver(node_id)
            else:
                upstream = list(node.get("dependencies", []))
            self._data_router.inject_execution_parameters(node_id, agent_config, upstream)

        # Apply global configuration defaults
        if self._global_config:
            # Apply default_model_requirements
            default_model_reqs = self._global_config.get("default_model_requirements", {})
            if default_model_reqs:
                node_model_reqs = agent_config.setdefault("model_requirements", {})
                for key, value in default_model_reqs.items():
                    if key not in node_model_reqs:
                        node_model_reqs[key] = value

            # Apply default_execution_config
            default_exec_config = self._global_config.get("default_execution_config", {})
            if default_exec_config:
                node_exec_config = agent_config.setdefault("execution_config", {})
                for key, value in default_exec_config.items():
                    if key not in node_exec_config:
                        node_exec_config[key] = value

            # Apply default_error_handling
            default_error_handling = self._global_config.get("default_error_handling", {})
            if default_error_handling:
                node_error_handling = agent_config.setdefault("error_handling", {})
                for key, value in default_error_handling.items():
                    if key not in node_error_handling:
                        node_error_handling[key] = value

        # Resolve ${...} templates in execution_config / model_requirements
        self._resolve_config_templates(agent_config, node_id)

        # A node with tools needs a model with native function calling
        tools = agent_config.get("tools") or []
        if tools:
            capabilities = agent_config.setdefault("model_requirements", {}).setdefault(
                "required_capabilities", []
            )
            if "function_calling" not in capabilities:
                capabilities.append("function_calling")

        # Validate and select model based on requirements. A model that is
        # already chosen (explicit, injected from a model recommender or
        # resolved from a template) wins; the registry only fills the gap.
        model_reqs = agent_config.get("model_requirements", {})
        if model_reqs.get("selected_model"):
            logger.info(
                f"Node {node_id}: Using selected model {model_reqs['selected_model']} "
                "(explicit, recommended or templated); skipping registry selection"
            )
        elif model_reqs and self._model_registry:
            # Select the best model based on requirements with fallback logic
            selected_model = self._select_best_model(model_reqs, node_id)

            if selected_model is None:
                # No suitable model found
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type="task",
                    original_error=ValueError(
                        f"No suitable model found for requirements: {model_reqs}"
                    ),
                    workflow_id=self._workflow_id,
                )

            # Update model_requirements with selected model
            model_reqs["selected_model"] = selected_model
            agent_config["model_requirements"] = model_reqs

            logger.info(
                f"Node {node_id}: Model requirement enforcement complete. "
                f"Selected model: {selected_model}"
            )
        elif model_reqs.get("suggested_model"):
            # No registry: use the suggested model (node's, else global) as is
            model_reqs["selected_model"] = model_reqs["suggested_model"]
            logger.info(
                f"Node {node_id}: Using suggested model {model_reqs['selected_model']}; "
                "without a model registry it could not be checked against the "
                "model requirements"
            )
        # Lowest precedence: the engine's default model
        if not model_reqs.get("selected_model") and self._default_model:
            model_reqs = agent_config.setdefault("model_requirements", {})
            model_reqs["selected_model"] = self._default_model

        # Resolve schemas and prompts
        resolved_config = self._schema_resolver.resolve_agent_component_config(
            agent_config, node_id
        )
        # Get input data from router
        input_mapping = node.get("input_mapping", {})
        input_data = self._data_router.route_input(input_mapping, node_id)
        self._record_input(node_id, input_data)

        # Build LLM parameters from execution_config and model selection
        llm_parameters = self._build_llm_parameters(agent_config, resolved_config)
        # No tokens left: don't start the node. Otherwise cap max_tokens at them.
        remaining = self.check_token_budget(node_id)
        self._apply_max_tokens_settings(llm_parameters, node_id)
        max_tokens = llm_parameters.get("max_tokens")
        if remaining is not None:
            llm_parameters["max_tokens"] = (
                remaining if max_tokens is None else min(max_tokens, remaining)
            )

        return (
            agent_config,
            model_reqs,
            resolved_config,
            input_data,
            llm_parameters,
            remaining,
            max_tokens,
        )

    def _apply_max_tokens_settings(self, llm_parameters: Dict[str, Any], node_id: str) -> None:
        """Set ``max_tokens`` to the engine's override, at most the model's output
        limit where one is known, or to its default if there is none (blocking)."""
        if self._max_tokens_override:
            limit = self._output_limit(llm_parameters.get("model"), node_id)
            if limit and limit < self._max_tokens_override:
                logger.info(
                    f"Node {node_id}: max_tokens override {self._max_tokens_override} lowered "
                    f"to the output limit of {llm_parameters['model']}, {limit}"
                )
            llm_parameters["max_tokens"] = min(
                self._max_tokens_override, limit or self._max_tokens_override
            )
        elif self._default_max_tokens and llm_parameters.get("max_tokens") is None:
            llm_parameters["max_tokens"] = self._default_max_tokens

    def _output_limit(self, model_id: Optional[str], node_id: str) -> Optional[int]:
        """The most output tokens of a model: the model registry's
        ``constraints.max_tokens_limit``, else what its server reports; None if
        neither says (never an assumed limit)."""
        if not model_id:
            return None
        entry = self._model_registry.get_model(model_id) if self._model_registry else None
        limit = ((entry or {}).get("constraints") or {}).get("max_tokens_limit")
        if isinstance(limit, int) and limit > 0:
            return limit
        endpoint = client_endpoint(self._client_for_model(model_id, node_id))
        return reported_max_tokens(*endpoint, model_id) if endpoint else None

    async def _node_toolbox(
        self, node_id: str, tools: List[Dict[str, Any]], agent_config: Dict[str, Any]
    ) -> NodeToolbox:
        """The MCP tools of a task or tool node, connecting to their servers as needed."""
        if self._mcp_tools is None:
            raise MCPConfigError(
                f"Node '{node_id}' has tools, but the engine has no MCP servers (mcp_servers)"
            )
        listener = None
        if self._status_logger is not None:
            status_logger, run_id = self._status_logger, self._run_id

            def listener(call: Dict[str, Any]) -> None:
                report_status(status_logger.tool_called, run_id, call)

        return await NodeToolbox.open(
            self._mcp_tools,
            tools,
            max_tool_calls=agent_config.get("max_tool_calls", DEFAULT_MAX_TOOL_CALLS),
            approval_handler=self._tool_approval_handler
            or (self._approve_tool_call if self._can_ask_people() else None),
            workflow_id=self._workflow_id,
            node_id=node_id,
            listener=listener,
        )

    async def _execute_group_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a group node containing sub-nodes.

        Args:
            node: Group node definition
        Returns:
            NodeExecutionResult with combined outputs
        """
        node_id = node.get("node_id", "unknown")
        group_nodes = node.get("group_nodes", [])
        # The schema names this field "group_execution"; "group_execution_strategy"
        # is still accepted for backward compatibility.
        execution_strategy = node.get(
            "group_execution", node.get("group_execution_strategy", "sequential")
        )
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
                if match:
                    path_expr, operator, value_str = match.groups()
                    try:
                        # Parse and evaluate JSONPath expression
                        jsonpath_expr = jsonpath_parse(path_expr)
                        matches = jsonpath_expr.find(context)
                        if matches:
                            left_value = matches[0].value
                            right_value = self._parse_condition_value(value_str, context)
                            return self._compare_values(left_value, operator, right_value)
                        else:
                            # No matches found - treat as None/False
                            return False
                    except JsonPathParserError as e:
                        raise ConditionEvaluationError(
                            condition=condition,
                            node_id=node_id,
                            reason=f"Invalid JSONPath expression: {e}",
                            workflow_id=self._workflow_id,
                        ) from e
                else:
                    # Pattern: just a JSONPath (truthy check)
                    try:
                        jsonpath_expr = jsonpath_parse(condition.strip())
                        matches = jsonpath_expr.find(context)
                        if matches:
                            return bool(matches[0].value)
                        else:
                            return False
                    except JsonPathParserError as e:
                        raise ConditionEvaluationError(
                            condition=condition,
                            node_id=node_id,
                            reason=f"Invalid JSONPath expression: {e}",
                            workflow_id=self._workflow_id,
                        ) from e

            # Fall back to simple path resolution for backward compatibility
            # Simple pattern matching for common conditions
            # Pattern: path operator value
            # >= and <= must come before > and < (see the JSONPath branch above)
            match = re.match(r"^\s*(\S+)\s*(>=|<=|==|!=|>|<)\s*(.+?)\s*$", condition)
            if match:
                path, operator, value_str = match.groups()
                left_value = self._resolve_condition_path(path, context)
                right_value = self._parse_condition_value(value_str, context)
                return self._compare_values(left_value, operator, right_value)
            # Pattern: just a path (truthy check)
            left_value = self._resolve_condition_path(condition.strip(), context)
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

    def _resolve_condition_path(self, path: str, context: Dict[str, Any]) -> Any:
        """Resolve a path in the condition context.

        Args:
            path: Dot-separated path
            context: Evaluation context
        Returns:
            Value at the path
        """
        parts = path.split(".")
        current = context
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None
        return current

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
        return self._resolve_condition_path(value_str, context)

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

    async def _execute_loop_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a loop node.

        Args:
            node: Loop node definition
        Returns:
            NodeExecutionResult with accumulated outputs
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
                items = self._resolve_condition_path(iterate_over, self._build_condition_context())
                if not items:
                    items = []
                filter_condition = loop_config.get("filter_condition")
                filtered_out = 0

                # Iterate over each item
                for iteration, item in enumerate(items):  # noqa: B007 - for LoopExecutionError
                    # max_iterations counts processed items, not skipped ones
                    if len(iteration_results) >= max_iterations:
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
                        results = await self._run_loop_body(
                            node_id, loop_body, len(iteration_results)
                        )

                        # Store iteration output
                        iteration_output = {r.node_id: r.output for r in results}
                        iteration_results.append(iteration_output)
                    finally:
                        # Clean up current item
                        self._data_router.clear_node_output(f"{node_id}_current_item")

                # Adjust iteration count for metadata (enumerate is 0-based)
                actual_iterations = len(iteration_results)

                return NodeExecutionResult(
                    node_id=node_id,
                    node_type="loop",
                    output={"iterations": actual_iterations, "results": iteration_results},
                    success=True,
                    metadata={
                        "condition_type": condition_type,
                        "max_iterations": max_iterations,
                        "actual_iterations": actual_iterations,
                        "items_total": len(items),
                        "items_filtered_out": filtered_out,
                    },
                )

            # Handle other loop types (count, until_condition, until_success)
            while iteration < max_iterations:
                iteration += 1
                # Check condition before executing (for count type, just iterate)
                if condition_type == "until_condition":
                    # The schema names this field "success_condition"; "condition"
                    # is still accepted for backward compatibility.
                    condition = loop_config.get(
                        "success_condition", loop_config.get("condition", "")
                    )
                    if self._evaluate_condition(condition, node_id):
                        break
                # Execute loop body
                results = await self._run_loop_body(node_id, loop_body, len(iteration_results))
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
                output={"iterations": iteration, "results": iteration_results},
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
                result = await _awaited(callback({"node_id": decision["branch"]}))
        if result is not None and result.success:
            self._data_router.store_output(decision["branch"], result.output)
        return decision, result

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

    async def _execute_workflow_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Run the node's workflow (``workflow_config``) as a child run on the node's
        mapped input; its output is the node's (see
        :mod:`~agent_framework.core.subworkflows`)."""
        node_id = node.get("node_id", "unknown")
        if self._workflow_runner is None:
            raise ValueError("Workflow nodes need the engine's workflow runner")
        config = node.get("workflow_config") or {}
        input_data = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, input_data)
        output, run_id = await self._workflow_runner(node_id, config, input_data)
        return NodeExecutionResult(
            node_id=node_id,
            node_type="workflow",
            output=output,
            success=True,
            metadata={"workflow": config.get("workflow"), "child_run_id": run_id},
        )

    async def _execute_tool_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Call the node's MCP tool (``tool_config``) with its mapped input as arguments; the
        result, checked against ``tool_config.output_schema`` if given, is the node's output.

        Side-effecting tools need approval as in a task node, and a failed or not approved
        call fails the node (the latter without retries). A dry run calls no tool: it answers with a value of the output
        schema.
        """
        node_id = node.get("node_id", "unknown")
        config = node.get("tool_config") or {}
        name = f"{config.get('server')}/{config.get('tool')}"
        input_data = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, input_data)
        schema = None
        if config.get("output_schema"):
            schema = self._schema_resolver.resolve_schema(config["output_schema"], node_id)
        if isinstance(self._llm_client, DryRunClient):
            output = minimal_instance(schema, schema) if schema else {}
        else:
            toolbox = await self._node_toolbox(node_id, [config], {})
            result = await toolbox.result_async(toolbox.specs[0], input_data)
            if result.is_error:
                error = ToolNotApprovedError if result.denied else ValueError
                raise error(f"Tool '{name}' failed: {result.text}")
            output = result.output()
        if schema is not None:
            valid, errors = SchemaValidator.validate(output, schema)
            if not valid:
                raise ValueError(f"Tool '{name}' output is invalid: " + "; ".join(errors))
        return NodeExecutionResult(
            node_id=node_id,
            node_type="tool",
            output=output,
            success=True,
            metadata={"tool": name},
        )

    async def _execute_function_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Call the node's function on its mapped input (see
        :mod:`~agent_framework.core.functions`); its result, checked against
        ``function_config.output_schema`` if given, is the node's output."""
        node_id = node.get("node_id", "unknown")
        config = node.get("function_config") or {}
        name = str(config.get("function") or "")
        function = self._functions.get(name) or BUILTIN_FUNCTIONS.get(name)
        if function is None:
            raise ValueError(
                f"Unknown function '{name}': not built in, nor registered with register_function"
            )
        input_data = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, input_data)
        context = FunctionContext(
            node_id=node_id,
            workflow_id=self._workflow_id,
            run_id=self._run_id or None,
            available=self._data_router.available,
            schema_loader=self._schema_resolver.schema_loader,
            tool_approval=self._tool_approval_handler is not None or self._escalations is not None,
        )
        output = await call_maybe_async(function, input_data, context)
        if not isinstance(output, dict):
            raise TypeError(f"Function '{name}' returned {type(output).__name__}, not a dict")
        if config.get("output_schema"):
            schema = self._schema_resolver.resolve_schema(config["output_schema"], node_id)
            valid, errors = SchemaValidator.validate(output, schema)
            if not valid:
                raise ValueError(f"Function '{name}' output is invalid: " + "; ".join(errors))
        return NodeExecutionResult(
            node_id=node_id,
            node_type="function",
            output=output,
            success=True,
            metadata={"function": name},
        )

    async def _execute_human_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Ask a person (an escalation) and wait for the answer.

        The node's mapped input is the escalation's context. The chosen action's
        outcome decides: ``continue`` outputs ``{action, response, responder}``,
        ``skip`` skips the node, ``fail`` fails it (then its error handling
        applies; it is not retried). In a dry run (``DryRunClient``) the first
        action is taken with a placeholder response, and nobody is asked.
        """
        node_id = node.get("node_id", "unknown")
        config = node.get("human_config") or {}
        context = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, context)
        actions = [
            {
                **action,
                "response_schema": (
                    self._schema_resolver.resolve_schema(action["response_schema"], node_id)
                    if action.get("response_schema")
                    else None
                ),
            }
            for action in config.get("actions", [])
        ]
        escalation_id = None
        if isinstance(self._llm_client, DryRunClient):
            first = actions[0]
            schema = first["response_schema"]
            resolution = Resolution(
                action=first["id"],
                outcome=first.get("outcome"),
                response=full_instance(schema) if schema else None,
                responder="dry-run",
            )
        elif self._escalations is None:
            raise ValueError(
                f"Human node '{node_id}' needs an escalation store "
                "(WorkflowEngine(..., escalations=EscalationStore(store)))"
            )
        else:
            resolution, escalation_id = await self._ask_person(
                "human_task",
                config.get("title") or node.get("name") or node_id,
                actions,
                node_id=node_id,
                message=config.get("message", ""),
                severity=config.get("severity", "medium"),
                context=context,
                timeout_seconds=config.get("timeout_seconds"),
                on_timeout=config.get("on_timeout"),
            )
        action, outcome, responder = resolution.action, resolution.outcome, resolution.responder
        metadata = {"escalation_id": escalation_id, "action": action, "responder": responder}
        if outcome == "fail":
            raise ValueError(f"{responder} chose '{action}', which fails the node")
        if outcome == "skip":
            return NodeExecutionResult(
                node_id=node_id,
                node_type="human",
                success=True,
                output={},
                metadata={**metadata, "skipped_due_to_error": f"{responder} chose '{action}'"},
            )
        return NodeExecutionResult(
            node_id=node_id,
            node_type="human",
            success=True,
            output={
                "action": action,
                "response": resolution.response,
                "responder": responder,
            },
            metadata=metadata,
        )

    async def _ask_person(
        self,
        kind: str,
        title: str,
        actions: List[Dict[str, Any]],
        *,
        node_id: str,
        message: str = "",
        severity: str = "medium",
        context: Any = None,
        timeout_seconds: Optional[float] = None,
        on_timeout: Optional[str] = None,
    ) -> Tuple[Resolution, str]:
        """Open an escalation and wait for its resolution; the run's clock stops.

        While it waits, the run is ``suspended`` and the node execution ``waiting``.
        A resumed run takes over the escalation its lost attempt asked at the
        node's checkpoint path (``EscalationStore.resume``): still open, it waits for it; already
        answered, it uses the answer.

        Returns:
            The resolution and the escalation's ID
        Raises:
            WorkflowCancelledError: If the run is cancelled meanwhile
        """
        store = cast(EscalationStore, self._escalations)
        node_run_id = current_node_run_id.get()
        # The node's checkpoint path (#306): the same node on a rerun, whatever its title
        path = "/".join(current_path.get()) or node_id

        def take_over_or_open() -> Escalation:
            return store.resume(self._run_id, path, kind, node_run_id) or store.create(
                kind,
                title,
                actions,
                run_id=self._run_id,
                workflow_id=self._workflow_id,
                version=self._workflow_version,
                node_id=node_id,
                node_run_id=node_run_id,
                path=path,
                message=message,
                severity=severity,
                context=context,
                timeout_seconds=timeout_seconds,
                on_timeout=on_timeout,
            )

        escalation = await asyncio.to_thread(take_over_or_open)
        escalation_id = escalation.escalation_id
        status = self._status_logger if escalation.status in ACTIVE else None
        if status is not None:
            for run_id in (self._run_id, *self._ancestors):  # a child run suspends its parents
                await _status(status.run_suspended, run_id)
            if node_run_id:
                await _status(status.node_waiting, node_run_id, escalation_id)

        def heartbeat() -> None:
            for run_id in (self._run_id, *self._ancestors):  # parent runs wait too
                store.heartbeat(run_id)

        interrupted = False
        try:
            with self.clock.paused():
                resolution = await store.wait_async(
                    escalation_id,
                    heartbeat_seconds=store.poll_seconds * 5,
                    on_heartbeat=heartbeat,
                    cancelled=lambda: self.cancelled_by,
                )
        except asyncio.CancelledError:
            interrupted = True
            raise
        finally:
            # A cancelled run's status is no longer this attempt's to change
            if status is not None and self.cancelled_by is None and not interrupted:
                if node_run_id:
                    await _status(status.node_resumed, node_run_id)
                await self.resume_if_idle((self._run_id, *self._ancestors))
        if self.cancelled_by is not None:  # e.g. the worker lost the run meanwhile
            raise WorkflowCancelledError(self._workflow_id, self.cancelled_by)
        return resolution, escalation_id

    async def resume_if_idle(self, run_ids: Tuple[str, ...]) -> None:
        """Resume suspended runs (a run, then the runs whose workflow nodes run it) up
        to the first that still waits: for its own escalation or a suspended child run."""
        store, status = self._escalations, self._status_logger
        if store is None or status is None:
            return
        for run_id in run_ids:
            if await asyncio.to_thread(store.query, status=ACTIVE, run_id=run_id) or (
                await _status(status.has_suspended_child, run_id)
            ):
                return
            run = await _status(status.get_run, run_id, include_nodes=False)
            if run is not None and run.status == SUSPENDED:
                await _status(status.run_resumed, run_id)

    async def _approve_tool_call(self, call: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Ask a person to approve a side-effecting tool call (the toolbox's approval handler).

        Used when the engine has an escalation store and no tool_approval_handler.
        Returns whether it was approved and the reason given for a rejection.
        """
        resolution, _ = await self._ask_person(
            "tool_approval",
            f"Approve {call['server']}.{call['tool']}",
            TOOL_APPROVAL_ACTIONS,
            node_id=call.get("node_id") or "unknown",
            message=(
                f"Node '{call.get('node_id')}' wants to call {call['server']}.{call['tool']}, "
                "which changes something. Approve the call or reject it."
            ),
            severity="high",
            context={
                "server": call["server"],
                "tool": call["tool"],
                "arguments": call["arguments"],
            },
        )
        reason = (resolution.response or {}).get("reason")
        return resolution.action == "approve", reason

    def _can_ask_people(self) -> bool:
        """Whether nodes can wait for people: an escalation store, and not a dry run."""
        return self._escalations is not None and not isinstance(self._llm_client, DryRunClient)

    def _record_input(self, node_id: str, input_data: Any) -> None:
        """Record a node's input, if the status logger captures payloads."""
        status_logger = self._status_logger
        if status_logger is not None and status_logger.capture_payloads:
            node_run_id = current_node_run_id.get()
            if node_run_id:
                report_status(
                    status_logger.record_payload,
                    self._run_id,
                    "input",
                    input_data,
                    node_run_id=node_run_id,
                    node_id=node_id,
                )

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

    async def _execute_switch_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a switch/case node for multi-way routing.

        Evaluates a switch field and routes execution to the matching case node.
        Falls back to default case if no match is found.

        Args:
            node: Switch node definition with switch_config containing:
                - switch_field: JSONPath to field containing switch value
                - cases: Mapping of case values to node IDs
                - default: Optional default node ID
        Returns:
            NodeExecutionResult from the selected case branch
        """
        node_id = node.get("node_id", "unknown")
        switch_config = node.get("switch_config", {})
        switch_field = switch_config.get("switch_field", "")
        cases = switch_config.get("cases", {})
        default_case = switch_config.get("default")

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
            return {"branch": branch, "switch_value": switch_value, "matched_case": matched_case}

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
            context = self._build_condition_context()

            # Try JSONPath first if it starts with $
            if switch_field.strip().startswith("$"):
                try:
                    jsonpath_expr = jsonpath_parse(switch_field.strip())
                    matches = jsonpath_expr.find(context)
                    if matches:
                        return matches[0].value
                    return None
                except JsonPathParserError as e:
                    raise ConditionEvaluationError(
                        condition=switch_field,
                        node_id=node_id,
                        reason=f"Invalid JSONPath expression: {e}",
                        workflow_id=self._workflow_id,
                    ) from e

            # Fall back to simple path resolution
            return self._resolve_condition_path(switch_field, context)

        except ConditionEvaluationError:
            raise
        except Exception as e:
            raise ConditionEvaluationError(
                condition=switch_field,
                node_id=node_id,
                reason=str(e),
                workflow_id=self._workflow_id,
            ) from e
