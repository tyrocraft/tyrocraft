"""What the node types share: the run's state, its limits, tools and questions to people."""

import asyncio
import inspect
import logging
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Collection,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
    cast,
)

from ...dry_run import DryRunClient
from ..agent_component import ChatCompletionsClient
from ..agent_memory import NodeMemory
from ..data_router import DataRouter
from ..decision_limits import ExtraChecks
from ..escalations import ACTIVE, EscalationStore
from ..functions import NodeFunction
from ..limits import RunLimits
from ..llm_client import RequestScope
from ..mcp_tools import (
    DEFAULT_MAX_TOOL_CALLS,
    Approval,
    ApprovalHandler,
    MCPConfigError,
    MCPToolManager,
    NodeToolbox,
)
from ..model_registry import ModelRegistry
from ..records import Escalation, Resolution
from ..result_aggregator import ResultAggregator
from ..schema_resolver import SchemaResolver
from ..status_logger import (
    SUSPENDED,
    WorkflowStatusLogger,
    current_node_run_id,
    current_path,
    report_status,
)
from ..status_logger import report_status_async as _status
from ..workflow_exceptions import (
    NodeExecutionError,
    TokenBudgetExhaustedError,
    WorkflowCancelledError,
    WorkflowTimeoutError,
)

# The node types log as the executor: "tyrocraft.core.node_executor"
logger = logging.getLogger("tyrocraft.core.node_executor")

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

# Errors that stop the workflow: not retried, not handled by error_handling
_STOP_ERRORS = (WorkflowTimeoutError, TokenBudgetExhaustedError, WorkflowCancelledError)

# (deadline, node_id, node_type, limit_seconds) of the innermost running node
# attempt with a time limit; nested nodes and LLM requests must end by then
_node_deadline: ContextVar[Optional[Tuple[float, str, str, float]]] = ContextVar(
    "node_deadline", default=None
)

# Whether the running human node is only asked at random, to check a limit
_is_check: ContextVar[bool] = ContextVar("is_check", default=False)


@contextmanager
def asked_as_check(decision: Mapping[str, Any]) -> Iterator[None]:
    """Run the branch of a conditional's ``decision``: if its ``control`` chose it, the
    escalation of the branch, a human node, says so."""
    token = _is_check.set(bool(decision.get("control")))
    try:
        yield
    finally:
        _is_check.reset(token)


def is_limit_check() -> bool:
    """Whether the running human node is only asked at random, to check a limit."""
    return _is_check.get()


def checkpoint_path(node_id: str) -> str:
    """The running node's checkpoint path: the same on a rerun, whatever its title."""
    return "/".join(current_path.get()) or node_id


HookFunction = Callable[[Dict[str, Any]], Any]
#: Chooses a branch: the decision, or what gives it when awaited
Decide = Callable[[], Union[Dict[str, Any], Awaitable[Dict[str, Any]]]]


async def _awaited(result: Any) -> Any:
    """``result``, awaited if it is awaitable (callbacks may be sync or async)."""
    return await result if inspect.isawaitable(result) else result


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
class LoopProgress:
    """What a loop decided, so that a retry of it or of a node around it decides the same."""

    #: A for_each loop's items
    items: Optional[List[Any]] = None
    #: By item index: whether it passed the filter. Of an until_condition loop: the
    #: iterations that started
    runs: Dict[int, bool] = field(default_factory=dict)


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
    [Decide],
    Awaitable[Tuple[Dict[str, Any], Optional[NodeExecutionResult]]],
]

#: Runs a workflow node's workflow (node ID, workflow_config, input): its output and run ID
WorkflowRunner = Callable[
    [str, Dict[str, Any], Dict[str, Any]], Awaitable[Tuple[Dict[str, Any], str]]
]


class NodeBase:
    """The state of a run's NodeExecutor and what more than one node type needs."""

    def __init__(
        self,
        schema_resolver: SchemaResolver,
        llm_client: Optional[ChatCompletionsClient],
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
        limits: Optional[RunLimits] = None,
        unattended_tools: Collection[str] = (),
        definition: Optional[Dict[str, Any]] = None,
        resumed_runs: Callable[[], List[str]] = list,
        extra_checks: Optional[ExtraChecks] = None,
    ):
        """Initialize the NodeExecutor.

        Args:
            schema_resolver: SchemaResolver for loading schemas and prompts
            llm_client: LLM client instance (OpenAI-compatible); None: task nodes fail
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
                win over the built-ins, see :mod:`~tyrocraft.core.functions`)
            ancestors: The runs whose workflow nodes run this one, nearest
                first; suspended while it waits for a person
            limits: The engine's time and token limits (default: none)
            unattended_tools: Tools (``"<server>/<tool>"``) that tool nodes may call
                without approval
            definition: The workflow, for human nodes that approve calls of others
            resumed_runs: Lists the runs this one resumes, whose approvals still count
            extra_checks: Random checks of the cases that a limit asks nobody about
        """
        self._extra_checks = extra_checks
        self._unattended_tools = frozenset(unattended_tools)
        self._definition = definition or {}
        self._resumed_runs = resumed_runs
        self._limits = limits or RunLimits()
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
            budget = self._limits.default_token_budget
        self._token_budget: Optional[int] = self._limits.token_budget_override or budget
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
        self._forget_callback: Optional[Callable[[], Awaitable[None]]] = None
        # What the loops that started decided, by path
        self._loops: Dict[Tuple[str, ...], LoopProgress] = {}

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

    async def _node_toolbox(
        self,
        node_id: str,
        tools: List[Dict[str, Any]],
        agent_config: Dict[str, Any],
        approval_handler: Optional[ApprovalHandler] = None,
    ) -> NodeToolbox:
        """The MCP tools of a task or tool node, connecting to their servers as needed.
        ``approval_handler``: approves calls if the engine has no handler (default: a person)."""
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
            or approval_handler
            or (self._approve_tool_call if self._can_ask_people() else None),
            workflow_id=self._workflow_id,
            node_id=node_id,
            listener=listener,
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
        calls: Sequence[Dict[str, Any]] = (),
        checked_field: Optional[str] = None,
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
        path = checkpoint_path(node_id)
        # Only if needed: a store of a user's own may not know them
        check: Dict[str, Any] = {}
        if kind == "human_task" and is_limit_check():
            check["control"] = True
        if checked_field:
            check["checked_field"] = checked_field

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
                calls=calls,
                **check,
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

    async def _approve_tool_call(self, call: Dict[str, Any]) -> Approval:
        """Ask a person to approve a side-effecting tool call (the toolbox's approval handler).

        Used when the engine has an escalation store and no tool_approval_handler.
        """
        resolution, escalation_id = await self._ask_person(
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
        return Approval(resolution.action == "approve", reason, escalation_id, resolution.responder)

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

    async def _run_members(
        self, node_id: str, node_type: str, member_ids: List[str], strategy: str
    ) -> List[NodeExecutionResult]:
        """Run the members of a group or loop body (``strategy``: sequential or parallel).

        Returns:
            The results of those that succeeded; a failure that is tolerated
            (``can_fail_gracefully``) is left out
        Raises:
            NodeExecutionError: Naming the other failed members, unless their own error
                is raised
        """
        assert self._group_executor is not None
        results = cast(
            List[NodeExecutionResult], await _awaited(self._group_executor(member_ids, strategy))
        )
        failed = [r for r in results if not r.success]
        errors = [r for r in failed if not r.metadata.get("can_fail_gracefully")]
        if errors:
            reasons = "; ".join(f"{r.node_id}: {r.error}" for r in errors)
            raise NodeExecutionError(
                node_id=node_id,
                node_type=node_type,
                original_error=RuntimeError(
                    f"{node_type.capitalize()} execution failed: {reasons}"
                ),
                workflow_id=self._workflow_id,
            )
        return [r for r in results if r.success]
