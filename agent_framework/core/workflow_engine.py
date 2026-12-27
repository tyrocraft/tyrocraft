"""WorkflowEngine: validates, builds and executes workflows.

This module provides the main workflow orchestration engine.
"""

import asyncio
import contextvars
import copy
import functools
import itertools
import logging
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
    Union,
    cast,
)

from ..dry_run import DryRunClient
from .agent_component import ChatCompletionsClient, validate_llm_client
from .agent_memory import NodeMemory
from .assets import AssetCatalog, used_assets
from .availability import (
    Available,
    available_models,
    available_tools,
    uses_available,
)
from .builder_workflows import (
    MAX_BUILDER_WORKFLOWS,
    check_offer,
    has_tools,
    workflow_record,
)
from .checkpoints import CheckpointStore, Restored, current_path, path_key
from .data_router import DataRouter
from .dependency_graph import (
    DependencyGraph,
    collect_child_node_ids,
    execution_plan,
    get_child_node_ids,
    upstream_node_ids,
)
from .escalations import EscalationStore
from .functions import BUILTIN_FUNCTIONS, FunctionError, NodeFunction
from .limits import RunLimits
from .llm_client import as_sync_client, request_scope
from .mapping_fields import field_problems, source_schemas
from .mcp_tools import (
    ApprovalHandler,
    MCPServerConfig,
    MCPToolManager,
    load_mcp_config,
    resolve_approval_handler,
)
from .node_executor import (
    HookFunction,
    NodeExecutionResult,
    NodeExecutor,
    call_hook,
    timeout_to_seconds,
)
from .nodes.base import _STOP_ERRORS, _finished_members
from .prompt_loader import PromptLoader
from .result_aggregator import ResultAggregator
from .resume import Resumption
from .schema_loader import SchemaLoader
from .schema_resolver import SchemaResolver
from .schema_validator import SchemaValidator
from .status_logger import (
    QUEUED,
    RUNNING,
    SUSPENDED,
    WorkflowStatusLogger,
    current_node_run_id,
    current_run_id,
    report_status_async,
)
from .subworkflows import (
    ChildRunError,
    check_pins,
    child_run_id,
    load_workflow_file,
    pinned_config,
    task_node_paths,
)
from .workflow_exceptions import (
    TokenBudgetExhaustedError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowTimeoutError,
    WorkflowValidationError,
    is_rejection,
    root_cause,
)
from .workflow_validator import WorkflowValidator

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: How often a run checks for cancel requests (``EscalationStore.cancel_run``)
CANCEL_POLL_SECONDS = 1.0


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


def _check_argument(valid: bool, name: str, got: Any, expected: str) -> None:
    """Refuse an invalid argument of the engine's constructor."""
    if not valid:
        raise AssertionError(f"Invalid {name}: {got}. Must be {expected}.")


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and value > 0


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


class WorkflowEngine:
    """Main orchestration engine for executing agent workflows.

    The WorkflowEngine is the central class that:
    1. Validates workflow definitions against the schema
    2. Resolves all schema references and file paths
    3. Builds a dependency graph from node dependencies
    4. Schedules nodes based on execution strategy and dependencies
    5. Instantiates AgentComponents for each task node
    6. Routes data according to input/output mappings
    7. Aggregates results from parallel/group nodes
    8. Produces final workflow output

    The engine supports multiple execution strategies:
    - sequential: Execute nodes one at a time in dependency order
    - parallel: Execute independent nodes concurrently
    - dag: Execute nodes respecting dependency graph
    - single_task: Execute a single task node

    Attributes:
        schema_loader: SchemaLoader for loading schemas
        prompt_loader: PromptLoader for loading prompts
        llm_client: LLM client for executing task nodes
        max_parallel: Maximum number of parallel node executions

    Example:
        >>> engine = WorkflowEngine(
        ...     llm_client=llm_client,
        ...     schema_loader=schema_loader,
        ...     prompt_loader=prompt_loader,
        ...     default_model="Qwen/Qwen2.5-7B-Instruct",
        ... )
        >>> result = engine.execute(workflow_definition, workflow_input)
    """

    def __init__(
        self,
        llm_client: Optional[ChatCompletionsClient] = None,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_parallel: int = 10,
        default_timeout_seconds: int = 1800,
        model_registry_path: Optional[str] = None,
        status_logger: Optional[WorkflowStatusLogger] = None,
        mcp_servers: Optional[Union[str, Path, Mapping[str, Any]]] = None,
        tool_approval_handler: Optional[Union[str, ApprovalHandler]] = None,
        default_model: Optional[str] = None,
        allow_import_hooks: bool = False,
        model_endpoints: Optional[Mapping[str, ChatCompletionsClient]] = None,
        memory: Optional[NodeMemory] = None,
        schema_dirs: Optional[Sequence[Union[str, Path]]] = None,
        prompt_dirs: Optional[Sequence[Union[str, Path]]] = None,
        escalations: Optional[EscalationStore] = None,
        assets: Optional[AssetCatalog] = None,
        recommendations: Union[bool, Mapping[str, Any]] = False,
        checkpoints: Optional[CheckpointStore] = None,
        workflows_dir: Optional[Union[str, Path]] = None,
        default_node_timeout_seconds: Optional[int] = None,
        timeout_override_seconds: Optional[int] = None,
        node_timeout_override_seconds: Optional[int] = None,
        default_max_tokens: Optional[int] = None,
        max_tokens_override: Optional[int] = None,
        default_token_budget: Optional[int] = None,
        token_budget_override: Optional[int] = None,
        unattended_tools: Iterable[str] = (),
        builder_workflows: Iterable[str] = (),
        max_builder_workflows: int = MAX_BUILDER_WORKFLOWS,
    ):
        """Initialize the WorkflowEngine.

        Args:
            schema_loader: Optional SchemaLoader instance
            prompt_loader: Optional PromptLoader instance
            schema_dirs: Your schema directories, searched before the bundled
                schemas (shorthand for ``schema_loader=SchemaLoader(schema_dirs)``)
            prompt_dirs: Your prompt directories, searched before the bundled
                prompts (shorthand for ``prompt_loader=PromptLoader(prompt_dirs)``)
            assets: Instead of directories, the project's asset catalog that
                workflows' schemas and prompts are read from, e.g.
                ``AssetCatalog(StoreAssets(store), [bundled_assets()])``
                (shorthand for both loaders with ``assets=assets``)
            llm_client: LLM client for task node execution; optional for workflows
                without task nodes (a run of one with task nodes is refused)
            max_parallel: Maximum parallel node executions
            default_timeout_seconds: Timeout of workflows that set none
                (``global_config.workflow_timeout``)
            default_node_timeout_seconds: Time limit per attempt of task nodes that
                have none (``timeout`` or an inherited constraint; default: no limit)
            timeout_override_seconds: Timeout of every workflow, whatever it sets
                (``execute(timeout_seconds=...)`` still wins)
            node_timeout_override_seconds: Time limit per attempt of every task
                node, whatever it or an inherited constraint sets
            default_max_tokens: ``max_tokens`` of task nodes that end up with none
                (default: not sent, the server decides)
            max_tokens_override: ``max_tokens`` of every task node, whatever it
                sets; lowered to the model's output limit if the model registry
                or the server gives one
            default_token_budget: Token budget of runs whose workflow sets no
                integer ``inherited_constraints.token_budget`` (default: no limit)
            token_budget_override: Token budget of every run, whatever its
                workflow sets; a child run has its own
            model_registry_path: Optional path to model registry database
            status_logger: Optional WorkflowStatusLogger recording the status of
                every run and node execution
            escalations: Where ``human`` nodes ask people and wait for their
                answer (see agent_framework.core.escalations); its run records
                also carry cancel requests, checked before each node starts.
                Without a status_logger, one on the same store is created.
            mcp_servers: MCP servers whose tools nodes may call: a mapping or the
                path of an mcp.json-style file (see agent_framework.core.mcp_tools).
            tool_approval_handler: Callable (or ``module.function`` path) that
                approves each call to a side-effecting tool; receives
                ``{workflow_id, node_id, server, tool, arguments}``, returns a bool
            unattended_tools: Side-effecting tools (``"<server>/<tool>"``) that ``tool``
                nodes may call without asking a person; calls that a model chooses
                still ask. A tool_approval_handler decides on these calls too
            builder_workflows: The workflows that the workflow builder may use as steps
                (``"clarify.json"``, ``"prebuilt:<file>"``; default: none)
            max_builder_workflows: The most workflows to offer it; with more, a build fails
            default_model: Model for task nodes for which nothing else chose one
                (no ``selected_model``, model recommender or registry
                selection), including the nodes of ``build()``. Without it such
                a node fails.
            allow_import_hooks: Whether ``hooks`` and ``escalation_handler`` values
                that are not registered (``register_hook``,
                ``register_escalation_handler``) are imported as
                ``module.function`` paths. Off by default: a workflow definition
                could otherwise run any importable function. Only enable it for
                definitions you trust.
            model_endpoints: Clients by model id. A task node whose model is listed
                is sent to that client. Otherwise, if the model's registry entry has
                a ``deployment_config.endpoint_url`` (``api_type`` ``"openai"`` or
                missing), the node goes to a client for that URL, derived from
                ``llm_client`` (must be an ``openai.OpenAI``) with its API key,
                timeout and retry settings; one per URL, created on first use in
                each run. Every other node goes to ``llm_client``. The host of the
                endpoint is recorded as ``endpoint_host`` in the node's metadata.
            memory: Optional NodeMemory: task nodes record lessons about their
                runs and get the most relevant ones in their system prompt,
                per workflow_id and node (see ``global_config.memory``)
            recommendations: True, with a status logger and ``escalations``:
                refresh the workflow's recommendations Inbox item after each run
                but dry runs (see ``agent_framework.core.recommendations``); a
                mapping, even an empty one, does too and gives the options
                (``last``, ``delta``, ``min_executions``, ``error_share``)
            checkpoints: Save a checkpoint after each finished top-level node and
                group or loop body member; a run executed again under its run ID
                (re-claimed by a worker) restores them and skips those nodes (see
                ``agent_framework.core.checkpoints``)
            workflows_dir: The directory of the workflow files that ``workflow``
                nodes name (with ``assets``, its workflows are used instead;
                ``prebuilt:<file>`` names a prebuilt workflow either way; see
                ``agent_framework.core.subworkflows``)

        Raises:
            TypeError: If a given llm_client or a model_endpoints client lacks a callable
                chat.completions.create
            MCPConfigError: If mcp_servers or tool_approval_handler is invalid
        """
        self.set_llm_client(llm_client)
        for name, value, cls in (
            ("schema_loader", schema_loader, SchemaLoader),
            ("prompt_loader", prompt_loader, PromptLoader),
            ("memory", memory, NodeMemory),
            ("status_logger", status_logger, WorkflowStatusLogger),
            ("escalations", escalations, EscalationStore),
        ):
            valid = value is None or isinstance(value, cls)
            _check_argument(valid, name, type(value), f"{cls.__name__}-instance")
        for name, number in (
            ("max_parallel", max_parallel),
            ("default_timeout_seconds", default_timeout_seconds),
        ):
            _check_argument(_is_positive_int(number), name, type(number), "positive int-type")
        limits = RunLimits(
            default_node_timeout_seconds=default_node_timeout_seconds,
            timeout_override_seconds=timeout_override_seconds,
            node_timeout_override_seconds=node_timeout_override_seconds,
            default_max_tokens=default_max_tokens,
            max_tokens_override=max_tokens_override,
            default_token_budget=default_token_budget,
            token_budget_override=token_budget_override,
        )
        for name, limit in vars(limits).items():
            valid = limit is None or _is_positive_int(limit)
            _check_argument(valid, name, repr(limit), "positive int-type")
        for name, text in (
            ("model_registry_path", model_registry_path),
            ("default_model", default_model),
        ):
            valid = text is None or _is_text(text)
            _check_argument(valid, name, type(text), "non-empty str-type")
        valid = isinstance(allow_import_hooks, bool)
        _check_argument(valid, "allow_import_hooks", type(allow_import_hooks), "bool-type")
        valid = model_endpoints is None or isinstance(model_endpoints, Mapping)
        _check_argument(valid, "model_endpoints", type(model_endpoints), "Mapping-type")
        for model_id, client in (model_endpoints or {}).items():
            valid = _is_text(model_id)
            _check_argument(valid, "model_endpoints key", repr(model_id), "non-empty str-type")
            validate_llm_client(as_sync_client(client))
        if escalations is not None and status_logger is None:
            # Suspended runs, heartbeats and cancel requests live on the run records
            status_logger = WorkflowStatusLogger(store=escalations.store)
        self._escalations = escalations
        self._recommendations = recommendations
        self._checkpoints = checkpoints
        self._restored: Dict[str, Restored] = {}
        # Kept branch decisions of conditionals/switches by path (#306)
        self._choices: Dict[str, Dict[str, Any]] = {}

        self._status_logger = status_logger
        self._memory = memory
        self._run_id = ""
        if schema_loader is not None and schema_dirs is not None:
            raise ValueError("Pass schema_loader or schema_dirs, not both")
        if prompt_loader is not None and prompt_dirs is not None:
            raise ValueError("Pass prompt_loader or prompt_dirs, not both")
        if assets is not None and any(
            x is not None for x in (schema_loader, schema_dirs, prompt_loader, prompt_dirs)
        ):
            raise ValueError("Pass assets or the loaders and directories, not both")
        self._schema_loader = schema_loader or SchemaLoader(schema_dirs, assets=assets)
        self._prompt_loader = prompt_loader or PromptLoader(prompt_dirs, assets=assets)
        self._assets = assets
        self._workflows_dir = workflows_dir
        #: The run and node ID of the workflow node running this engine's run (a child run)
        self._parent: Optional[Tuple[str, str]] = None
        #: The runs whose workflow nodes run this one, nearest first
        self._ancestors: Tuple[str, ...] = ()
        self._max_parallel = max_parallel
        self._node_limit = max_parallel  # of the run, which may set its own
        #: The running run's event loop (nested parallel groups run on it)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._scope_token: Optional[contextvars.Token[Any]] = None
        self._default_timeout_seconds = default_timeout_seconds
        self._limits = limits
        self._model_registry_path = model_registry_path
        self._default_model = default_model
        self._model_endpoints = {
            model_id: as_sync_client(client) for model_id, client in (model_endpoints or {}).items()
        }
        self._mcp_servers: Dict[str, MCPServerConfig] = (
            load_mcp_config(mcp_servers) if mcp_servers is not None else {}
        )
        self._tool_approval_handler = resolve_approval_handler(tool_approval_handler)
        self._unattended_tools = frozenset(unattended_tools)
        self._builder_workflows = list(dict.fromkeys(builder_workflows))
        self._max_builder_workflows = max_builder_workflows
        self._mcp_tools: Optional[MCPToolManager] = None
        # Initialize validators and resolvers
        self._validator = WorkflowValidator(self._schema_loader)
        self._schema_resolver = SchemaResolver(self._schema_loader, self._prompt_loader)
        self._result_aggregator = ResultAggregator()
        # Execution state
        self._current_workflow: Optional[Dict[str, Any]] = None
        self._dependency_graph: Optional[DependencyGraph] = None
        self._data_router: Optional[DataRouter] = None
        self._node_executor: Optional[NodeExecutor] = None
        self._global_config: Dict[str, Any] = {}
        self._inherited_constraints: Dict[str, Any] = {}
        self._hooks: Dict[str, str] = {}
        self._allow_import_hooks = allow_import_hooks
        self._hook_functions: Dict[str, HookFunction] = {}
        self._functions: Dict[str, NodeFunction] = {}
        self._escalation_handlers: Dict[str, HookFunction] = {}
        # Node IDs that are executed by a parent (group/loop/conditional/switch)
        # node and must therefore not be scheduled at the top level.
        self._child_node_ids: Set[str] = set()

    # ------------------------------------------------------------------
    # Execution state accessors (only valid while a workflow is executing)
    # ------------------------------------------------------------------

    @property
    def _graph(self) -> DependencyGraph:
        if self._dependency_graph is None:
            raise RuntimeError("No workflow is being executed")
        return self._dependency_graph

    @property
    def _router(self) -> DataRouter:
        if self._data_router is None:
            raise RuntimeError("No workflow is being executed")
        return self._data_router

    @property
    def _executor(self) -> NodeExecutor:
        if self._node_executor is None:
            raise RuntimeError("No workflow is being executed")
        return self._node_executor

    @property
    def _workflow(self) -> Dict[str, Any]:
        if self._current_workflow is None:
            raise RuntimeError("No workflow is being executed")
        return self._current_workflow

    def validate(self, workflow_definition: Dict[str, Any]) -> tuple[bool, List[str]]:
        """Validate a workflow definition.

        Besides the definition itself, reports hooks and escalation handlers
        that name no registered function (or, with ``allow_import_hooks``, no
        ``module.function`` path).

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        is_valid, errors = self._validator.validate(workflow_definition)
        function_errors = self._function_reference_errors(workflow_definition)
        function_errors += self._workflow_node_errors(workflow_definition, check_children=True)
        return is_valid and not function_errors, errors + function_errors

    def preflight(
        self, workflow_definition: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> List[str]:
        """The problems that would stop a run of this definition with this input.

        :meth:`validate`, then the checks :meth:`execute` makes before the first
        node runs: every MCP server the nodes' tools name is configured, the
        engine has an LLM client if the workflow has task nodes and an
        escalation store if it has human nodes, the workflow's schemas can be found,
        no node reads a field that its source can't have, and the input satisfies the
        workflow's input schema. Use it to refuse a run before starting it (e.g. in
        a background thread).

        Returns:
            The error messages; empty if the run can start
        """
        valid, errors = self.validate(workflow_definition)
        if not valid:
            return errors
        resolver = SchemaResolver(self._schema_loader, self._prompt_loader)
        schemas, problems = source_schemas(workflow_definition, resolver)
        problems += field_problems(workflow_definition, schemas)[0]
        if problems:
            return problems
        try:
            self._validate_tool_servers(workflow_definition)
            self._validate_escalations(workflow_definition)
            self._validate_llm_client(workflow_definition)
            self._validate_workflow_input(workflow_definition, workflow_input)
        except WorkflowValidationError as e:
            return list(e.errors)
        return []

    def _function_reference_errors(self, workflow_definition: Dict[str, Any]) -> List[str]:
        """Hooks, escalation handlers and function nodes' functions that name no
        function this engine may call.

        A name is known if it is registered or, with ``allow_import_hooks``, a
        ``module.function`` path; paths are only checked syntactically (not
        imported) at validation time.
        """

        def known(ref: Any, registered: Dict[str, HookFunction]) -> bool:
            return ref in registered or (
                self._allow_import_hooks and isinstance(ref, str) and "." in ref
            )

        errors: List[str] = []
        hooks = workflow_definition.get("hooks")
        for hook_name, ref in (hooks if isinstance(hooks, dict) else {}).items():
            if not known(ref, self._hook_functions):
                errors.append(
                    f"Hook '{hook_name}' references unknown function '{ref}' "
                    "(register it with register_hook)"
                )
        global_config = workflow_definition.get("global_config")
        default_handling = (
            global_config.get("default_error_handling") if isinstance(global_config, dict) else None
        )
        owners = [("global_config.default_error_handling", default_handling)] + [
            (f"Node '{node.get('node_id')}' error_handling", node.get("error_handling"))
            for node in workflow_definition.get("nodes", [])
            if isinstance(node, dict)
        ]
        for owner, handling in owners:
            ref = handling.get("escalation_handler") if isinstance(handling, dict) else None
            if ref is not None and not known(ref, self._escalation_handlers):
                errors.append(
                    f"{owner} references unknown escalation_handler '{ref}' "
                    "(register it with register_escalation_handler)"
                )
        for node in workflow_definition.get("nodes", []):
            config = node.get("function_config") if isinstance(node, dict) else None
            name = config.get("function") if isinstance(config, dict) else None
            if name is not None and name not in self._functions and name not in BUILTIN_FUNCTIONS:
                errors.append(
                    f"Node '{node.get('node_id')}' references unknown function '{name}' "
                    "(register it with register_function)"
                )
        return errors

    def build(
        self,
        task_clarifier_output: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
        available_models: Optional[List[Dict[str, Any]]] = None,
        run_id: Optional[str] = None,
        execution_plan: Optional[Dict[str, Any]] = None,
        without_model: bool = False,
    ) -> WorkflowExecutionResult:
        """Build a new workflow from task clarifier output.

        Runs the prebuilt workflow builder (``workflows/workflow_builder.json``):
        decompose the task, design data contracts, then per subtask recommend a
        method, build the prompt and recommend a model; its last node (the
        built-in function ``assemble_workflow``) assembles the workflow definition
        deterministically and validates it. A thin wrapper: executing that
        workflow with ``{"task_clarifier_output": ...}`` does the same.

        The model recommender only chooses from real, available models: the
        ``available_models`` given here or, without them, every model in the
        engine's model registry (``model_registry_path``) followed by those the
        ``llm_client``'s base URL serves (an OpenAI SDK client's; see
        :func:`~agent_framework.core.model_discovery.discover_models`), at most
        50, or, if there are none, the ``default_model`` alone with assumed
        capabilities (no tool calling). Its output schema allows only those
        model ids (``x-available``, see :mod:`~agent_framework.core.availability`),
        so any other choice fails validation and is retried with a correction.
        The builder's own nodes run on the engine's ``default_model``.

        With MCP servers (``mcp_servers``), the tool selector chooses each
        subtask's tools from the tools those servers offer (discovered at build
        time, at most 100), with the same restriction to real tool ids. The
        built workflow is invalid if a subtask with tools got a model without
        the ``function_calling`` capability, or a side-effecting tool while the
        engine has no ``tool_approval_handler``. If none of the available models
        has the capability, the tool selector is skipped: only steps that are one
        tool call use tools. Without MCP servers the built workflow uses none.

        With ``builder_workflows``, a step can be a run of one of them (a ``workflow``
        node), if the data contracts fit its input and output.

        Args:
            task_clarifier_output: Output from task clarifier containing
                task specification and metadata
            timeout_seconds: Optional timeout override for the build process
            available_models: The models the built workflow may use, in the
                ModelRecommender ``available_models`` format (see
                ``ModelRegistry.list_models_for_recommender()``). Defaults to
                the models of the registry and the base URL, as above.
            run_id: The meta-workflow run's id (see :meth:`execute_async`)
            execution_plan: A plan to build as it is, instead of the task
                decomposer's, e.g. of :func:`~agent_framework.core.bpmn.read_bpmn`
            without_model: Build a workflow that runs without an LLM client: only tool
                calls, people and control flow. The build fails if a step needs a
                model; the errors name each such step and why

        Returns:
            WorkflowExecutionResult whose output holds ``workflow_definition`` and
            ``validation`` (``is_valid``, ``errors`` and ``warnings``: control flow of
            the task that could not be built). ``success`` is False if the
            meta-workflow failed, the outputs could not be assembled or the
            assembled definition is invalid (then the output still holds both).
            The builder's intermediate outputs (``decompose_task``,
            ``design_contracts``, ``subtask_processing``, ...) are in
            ``metadata["intermediate_outputs"]``.

        Example:
            >>> from agent_framework.core import WorkflowEngine
            >>> engine = WorkflowEngine(llm_client, default_model="Qwen/Qwen2.5-7B-Instruct")
            >>> result = engine.build(task_clarifier_output)
            >>> new_workflow = result.output["workflow_definition"]
            >>> engine.execute(new_workflow, workflow_input)

        Raises:
            WorkflowValidationError: If the engine has no ``llm_client``
            WorkflowError: If no models are available (no ``available_models``,
                none in the registry or at the base URL, and no ``default_model``),
                the MCP tools cannot be discovered, or one of the ``builder_workflows``
                can't be offered
        """
        from . import get_workflow_builder_definition

        builder = get_workflow_builder_definition()
        self._validate_llm_client(builder)
        if available_models is None:
            available_models = self._build_models()
        if not available_models:
            raise WorkflowError(
                "No models available for the model recommender: pass available_models "
                "to build(), configure a non-empty model registry (model_registry_path), "
                "a server that lists its models or a default_model"
            )
        tools = self._discover_tools()
        result = self.execute(
            workflow_definition=builder,
            workflow_input={
                "task_clarifier_output": task_clarifier_output,
                **({"execution_plan": execution_plan} if execution_plan else {}),
                **({"without_model": True} if without_model else {}),
            },
            timeout_seconds=timeout_seconds,
            run_id=run_id,
            available={
                "models": available_models,
                "tools": tools,
                "workflows": self._discover_workflows(tools),
            },
        )
        assembled = result.node_results.get("assemble")
        if not result.success and assembled is not None and assembled.output:
            result.output = assembled.output  # the invalid definition and its errors
        return result

    def _build_models(self) -> List[Dict[str, Any]]:
        """The models :meth:`build` chooses from by default (see
        :func:`~agent_framework.core.availability.available_models`)."""
        return available_models(self._llm_client, self._model_registry_path, self._default_model)

    def _discover_tools(self) -> List[Dict[str, Any]]:
        """Every tool of the engine's MCP servers, as tool selector candidates.

        Raises:
            WorkflowError: If a server cannot be reached or there are too many tools
        """
        return available_tools(self._mcp_servers)

    def _discover_workflows(
        self, tools: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        """The ``builder_workflows`` as records (see
        :mod:`~agent_framework.core.builder_workflows`); ``tools``: the available tools, if known.

        Raises:
            WorkflowError: One can't be offered, there are too many, or the tools they
                call can't be discovered
        """
        if len(self._builder_workflows) > self._max_builder_workflows:
            raise WorkflowError(
                f"{len(self._builder_workflows)} workflows are offered to the workflow builder; "
                f"a run takes at most {self._max_builder_workflows}. Offer fewer, or raise "
                "max_builder_workflows."
            )
        offered = {}
        for file in self._builder_workflows:
            if problem := self.offer_problem(file):
                raise WorkflowError(
                    f"The workflow '{file}' can't be offered to the workflow builder: {problem}"
                )
            offered[file] = self._load_workflow({"workflow": file})
        if tools is None and any(has_tools(d, self._load_workflow) for d in offered.values()):
            tools = self._discover_tools()
        resolver = SchemaResolver(self._schema_loader, self._prompt_loader)
        return [
            workflow_record(file, definition, self._load_workflow, resolver, tools)
            for file, definition in offered.items()
        ]

    def offer_problem(self, file: str) -> Optional[str]:
        """Why the workflow in ``file`` can't be one of the ``builder_workflows`` (None: it can)."""
        try:
            definition = self._load_workflow({"workflow": file})
            valid, errors = self.validate(definition)
            if not valid:
                return f"it is invalid: {'; '.join(errors)}"
            check_offer(definition, SchemaResolver(self._schema_loader, self._prompt_loader))
        except WorkflowError as e:
            return str(e)
        return None

    async def _run_available(
        self, workflow_definition: Dict[str, Any], given: Optional[Available]
    ) -> Optional[Available]:
        """The models, tools and workflows a run that uses them chooses from (None for one
        that doesn't): those it kept when it started, if it resumes; else ``given``, and
        each other kind it uses determined now, then kept.

        Raises:
            WorkflowError: The run uses the models and there are none, or the tools or
                workflows cannot be discovered
        """
        kinds = uses_available(workflow_definition, self._schema_resolver.resolve_schema)
        if not kinds:
            return None
        checkpoints = self._checkpoints
        if checkpoints is not None:
            kept = await report_status_async(checkpoints.available, self._run_id)
            if kept is not None and kinds <= kept.keys():
                return cast(Available, kept)
            # A changed workflow that resumes a run may use a kind that one didn't
            given = cast(Available, {**(given or {}), **(kept or {})})
        result: Available = {kind: list(records) for kind, records in (given or {}).items()}
        if "models" in kinds and "models" not in result:
            result["models"] = await asyncio.to_thread(self._build_models)
        if "tools" in kinds and "tools" not in result:
            result["tools"] = await asyncio.to_thread(self._discover_tools)
        if "workflows" in kinds and "workflows" not in result:
            result["workflows"] = await asyncio.to_thread(
                self._discover_workflows, result.get("tools")
            )
        if "models" in kinds and not result["models"]:
            raise WorkflowError(
                "No models available: set a default model, a model registry or a base URL "
                "that serves models"
            )
        if checkpoints is not None:
            await report_status_async(checkpoints.save_available, self._run_id, result)
        return result

    def execute(
        self,
        workflow_definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
        run_id: Optional[str] = None,
        available: Optional[Available] = None,
    ) -> WorkflowExecutionResult:
        """Execute a complete workflow and block until it is done.

        Runs :meth:`execute_async` with ``asyncio.run``; called while an event
        loop is running in this thread, it does so in a new thread. Arguments,
        result and errors are those of :meth:`execute_async`.
        """
        run = functools.partial(
            asyncio.run,
            self.execute_async(
                workflow_definition, workflow_input, timeout_seconds, run_id, available
            ),
        )
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return run()
        with ThreadPoolExecutor(max_workers=1) as thread:
            return thread.submit(contextvars.copy_context().run, run).result()

    async def execute_async(
        self,
        workflow_definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
        run_id: Optional[str] = None,
        available: Optional[Available] = None,
    ) -> WorkflowExecutionResult:
        """Execute a complete workflow.

        Nodes that may run together (parallel and DAG strategies, and the
        members of nested parallel groups) run as ``asyncio`` tasks, at most
        ``max_parallel`` at a time. Node logic runs in these tasks (no thread
        per node): LLM requests, tool calls, hooks, waits for people and retry
        backoffs are awaited; store writes and other blocking work (schema
        loading, synchronous hooks and LLM clients) run in threads.

        Cancelling the awaiting task cancels the run: in-flight LLM requests,
        tool calls and waits are cancelled with it, nodes not yet started don't
        start, and the run and its open nodes are recorded as cancelled. A cancel request (``EscalationStore.cancel_run``,
        checked every ``CANCEL_POLL_SECONDS``) does the same, and the run
        finishes as cancelled ("Cancelled by X").

        This is the main entry point for workflow execution. It:
        1. Validates the workflow definition
        2. Initializes execution context
        3. Builds dependency graph
        4. Executes nodes according to strategy
        5. Collects and returns results

        Every run gets an id (``run_id``, else a new one), returned in
        ``result.metadata["run_id"]``; with a status logger, the run and each
        node execution are recorded under it.

        Args:
            workflow_definition: The workflow definition
            workflow_input: Input data for the workflow
            timeout_seconds: Optional timeout override
            run_id: The run's id, e.g. of a run recorded as queued before
            available: The models and/or tools (``{"models": [...], "tools":
                [...]}``) the run chooses from, for a workflow that uses them
                (``x-available`` markers and ``available.*`` sources, see
                :mod:`~agent_framework.core.availability`); a kind not given is
                determined when the run starts: the model registry's and the
                base URL's models (else the default model), the MCP servers' tools
        Returns:
            WorkflowExecutionResult with output and metadata
        Raises:
            WorkflowValidationError: If validation fails
            WorkflowTimeoutError: If execution times out
            NodeExecutionError: If a node fails

        An engine can execute several runs at the same time, in threads or tasks: each
        works on its own copy of the engine, which holds the run's state.
        """
        return await self._for_run()._execute_here(
            workflow_definition, workflow_input, timeout_seconds, run_id, available
        )

    def _for_run(self) -> "WorkflowEngine":
        """A copy of the engine with its configuration, for the state of one run."""
        run = copy.copy(self)
        run._schema_resolver = SchemaResolver(self._schema_loader, self._prompt_loader)
        run._restored, run._choices = {}, {}
        # A parent run's: a child that fails before it has its own must not touch them
        run._scope_token, run._mcp_tools, run._node_executor = None, None, None
        return run

    async def _execute_here(
        self,
        workflow_definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float],
        run_id: Optional[str],
        available: Optional[Available],
    ) -> WorkflowExecutionResult:
        """:meth:`execute_async` on this engine, the run's own."""
        run_id = run_id or uuid.uuid4().hex
        self._run_id = run_id
        run_token = current_run_id.set(run_id)
        self._loop = asyncio.get_running_loop()
        try:
            return await self._execute_run(
                run_id, workflow_definition, workflow_input, timeout_seconds, available
            )
        finally:
            current_run_id.reset(run_token)
            self._loop = None

    async def _execute_run(
        self,
        run_id: str,
        workflow_definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float],
        available: Optional[Available] = None,
    ) -> WorkflowExecutionResult:
        """execute() for one run, with its status recorded."""
        status = self._status_logger
        capture = bool(status and status.capture_payloads)
        if status:
            # Only a child run passes its parent (status loggers may predate it)
            parent = {"parent": self._parent} if self._parent else {}
            await report_status_async(
                status.workflow_started, run_id, workflow_definition, **parent
            )
            if status.record_assets:
                await report_status_async(self._record_assets, status, run_id, workflow_definition)
            if capture:
                await report_status_async(status.record_payload, run_id, "input", workflow_input)
        if self._checkpoints is not None:
            start = await report_status_async(self._checkpoints.start, run_id)
            if start and start.get("finished"):  # executed again after it ended: start over
                await report_status_async(self._checkpoints.clear, run_id)
        try:
            result = await self._execute(
                workflow_definition, workflow_input, timeout_seconds, available
            )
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
                await self._finish_checkpoints(run_id, success=False)
            raise
        result.metadata["run_id"] = run_id
        # The run has ended, whatever happens to its task: half recorded, it would run again
        end = asyncio.ensure_future(self._record_end(run_id, workflow_definition, result, capture))
        try:
            await asyncio.shield(end)
        except asyncio.CancelledError:
            await end
            raise
        return result

    async def _record_end(
        self,
        run_id: str,
        workflow_definition: Dict[str, Any],
        result: WorkflowExecutionResult,
        capture: bool,
    ) -> None:
        """Record the output and the end of a run, then let go of its checkpoints."""
        status = self._status_logger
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
        await self._finish_checkpoints(run_id, result.success)
        if not status:
            return
        if (
            self._recommendations is not False
            and self._escalations is not None
            and not isinstance(self._llm_client, DryRunClient)
        ):
            from .recommendations import refresh_recommendations  # only if switched on

            options = (
                dict(self._recommendations) if isinstance(self._recommendations, Mapping) else {}
            )
            await report_status_async(
                refresh_recommendations,
                status,
                workflow_definition.get("workflow_id", "unknown"),
                definition=workflow_definition,
                **options,
            )

    def _record_assets(
        self, status: WorkflowStatusLogger, run_id: str, workflow_definition: Dict[str, Any]
    ) -> None:
        """Record the workflow, schema and prompt versions the run uses."""
        used = used_assets(
            workflow_definition, self._schema_loader.assets, self._prompt_loader.assets
        )
        status.assets_used(run_id, used)

    async def _execute(
        self,
        workflow_definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        timeout_seconds: Optional[float] = None,
        available: Optional[Available] = None,
    ) -> WorkflowExecutionResult:
        """Execute a workflow (see execute); failures are returned as a result."""
        start_time = time.time()
        workflow_id = workflow_definition.get("workflow_id", "unknown")

        # Determine timeout: parameter > override > global_config > default
        timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._limits.timeout_override_seconds
        )
        if timeout is None:
            global_config = workflow_definition.get("global_config", {})
            workflow_timeout_config = global_config.get("workflow_timeout", {})
            if isinstance(workflow_timeout_config, dict):
                timeout = workflow_timeout_config.get("timeout_seconds") or timeout_to_seconds(
                    workflow_timeout_config
                )
            if timeout is None:
                timeout = self._default_timeout_seconds

        try:
            # Step 1: Validate workflow definition
            self._validate_workflow(workflow_definition)
            self._validate_tool_servers(workflow_definition)
            self._validate_escalations(workflow_definition)
            if workflow_errors := self._workflow_node_errors(workflow_definition):
                raise WorkflowValidationError(workflow_errors, workflow_id)
            self._validate_llm_client(workflow_definition)
            # The models and tools the run chooses from, kept with it (x-available)
            self._schema_resolver.available = await self._run_available(
                workflow_definition, available
            )
            # Step 2: Validate workflow input
            typed_input = self._validate_workflow_input(workflow_definition, workflow_input)
            # Step 3: Initialize execution context
            self._initialize_execution(workflow_definition, typed_input)
            resumes = await self._restore_checkpoints()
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
                await self._mark_started(workflow_definition, workflow_input)

            # Step 4: Execute nodes based on strategy
            strategy = workflow_definition.get("execution_strategy", "sequential")
            node_results = await self._watching_cancel_requests(
                self._execute_with_strategy(strategy, timeout, start_time)
            )
            # Step 5: Build workflow output
            output = self._build_workflow_output(workflow_definition)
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
            # Clean up execution state
            if self._mcp_tools is not None:
                await self._mcp_tools.aclose()
            self._cleanup_execution()

    def _validate_workflow(self, workflow_definition: Dict[str, Any]) -> None:
        """Validate the workflow definition before it runs.

        Uses the same :class:`WorkflowValidator` checks as :meth:`validate`,
        which refuse missing nodes, dependency cycles and run cycles whatever
        the ``validation`` flags say.

        Args:
            workflow_definition: The workflow definition
        Raises:
            WorkflowValidationError: If validation fails
        """
        self._validator.validate_and_raise(workflow_definition)

    def _workflow_node_errors(
        self,
        workflow_definition: Dict[str, Any],
        check_children: bool = False,
        calling: Tuple[str, ...] = (),
    ) -> List[str]:
        """Workflow nodes' workflows that can't be loaded, aren't what they pin
        or call the workflow (directly or through others); with ``check_children``,
        also the validation errors of the workflows they run."""
        calling = (*calling, str(workflow_definition.get("workflow_id")))
        errors: List[str] = []
        for node in workflow_definition.get("nodes", []):
            config = node.get("workflow_config") if isinstance(node, dict) else None
            if not isinstance(config, dict) or not isinstance(config.get("workflow"), str):
                continue
            file = config["workflow"]
            where = f"Node '{node.get('node_id')}' workflow '{file}'"
            try:
                child = self._load_workflow(config)
            except WorkflowError as e:
                errors.append(f"Node '{node.get('node_id')}': {e}")
                continue
            if child["workflow_id"] in calling:
                errors.append(
                    f"{where} ({child['workflow_id']}) calls "
                    f"{' -> '.join(calling)}: a workflow must not call itself"
                )
                continue
            child_errors = self._workflow_node_errors(child, check_children, calling)
            if check_children:
                child_errors = (
                    self._validator.validate(child)[1]
                    + self._function_reference_errors(child)
                    + child_errors
                )
            errors.extend(f"{where}: {error}" for error in child_errors)
        return errors

    def _load_workflow(self, config: Dict[str, Any], log: bool = False) -> Dict[str, Any]:
        """The workflow definition a ``workflow_config`` names; with ``log``, a warning about
        its version is logged.

        Raises:
            WorkflowError: It can't be loaded or isn't what the config pins
        """
        file = str(config.get("workflow"))
        definition = load_workflow_file(file, self._workflows_dir, self._assets)
        # Without the run's available lists, which would change the schemas
        resolver = SchemaResolver(self._schema_loader, self._prompt_loader)
        warning = check_pins(config, definition, resolver)
        if warning and log:
            logger.warning(warning)
        return definition

    def pin_workflow(self, file: str) -> Dict[str, Any]:
        """The ``workflow_config`` of a workflow node that runs the workflow in ``file``,
        pinned to its current version and its input and output schemas.

        Raises:
            WorkflowError: The workflow or one of its schemas can't be loaded
        """
        definition = load_workflow_file(file, self._workflows_dir, self._assets)
        return pinned_config(
            file, definition, SchemaResolver(self._schema_loader, self._prompt_loader)
        )

    def _validate_tool_servers(self, workflow_definition: Dict[str, Any]) -> None:
        """Check that every MCP server the nodes' tools name is configured, and none is off.

        Raises:
            WorkflowValidationError: If a node names an unconfigured server, or a server or
                tool that is switched off
        """
        errors = []
        for node in workflow_definition.get("nodes", []):
            calls = [node["tool_config"]] if node.get("tool_config") else []
            for tool in calls + node.get("agent_component", {}).get("tools", []):
                server = self._mcp_servers.get(tool.get("server", ""))
                if server is not None and (off := server.off(tool.get("tool", ""))):
                    errors.append(f"Node '{node.get('node_id')}': {off}")
                if server is None:
                    errors.append(
                        f"Node '{node.get('node_id')}' uses tool '{tool.get('tool')}' of MCP "
                        f"server '{tool.get('server')}', which is not configured on the engine "
                        f"(configured: {sorted(self._mcp_servers) or 'none'})"
                    )
        if errors:
            raise WorkflowValidationError(
                errors, workflow_definition.get("workflow_id"), workflow_definition
            )

    def _validate_escalations(self, workflow_definition: Dict[str, Any]) -> None:
        """Check that the engine has an escalation store if a node may ask people.

        Human nodes and error handling with ``wait_for_human`` need one. A dry
        run (``DryRunClient``) needs none: human nodes take their first action
        and failures escalate without waiting.

        Raises:
            WorkflowValidationError: If a node would have nobody to ask
        """
        if self._escalations is not None or isinstance(self._llm_client, DryRunClient):
            return
        hint = "WorkflowEngine(..., escalations=EscalationStore(store))"
        global_config = workflow_definition.get("global_config") or {}
        default_handling = global_config.get("default_error_handling") or {}
        errors = []
        for node in workflow_definition.get("nodes", []):
            if not isinstance(node, dict):
                continue
            node_id = node.get("node_id")
            if node.get("node_type") == "human":
                errors.append(f"Human node '{node_id}' needs an escalation store: {hint}")
            handling = {**default_handling, **(node.get("error_handling") or {})}
            if handling.get("strategy") == "escalate" and handling.get("wait_for_human"):
                errors.append(
                    f"Node '{node_id}' error_handling waits for a person (wait_for_human) "
                    f"and needs an escalation store: {hint}"
                )
        if errors:
            raise WorkflowValidationError(
                errors, workflow_definition.get("workflow_id"), workflow_definition
            )

    def nodes_without_client(self, workflow_definition: Dict[str, Any]) -> List[str]:
        """The task nodes that can't run as the engine has no ``llm_client``, those of
        workflows run by workflow nodes included
        (see :func:`~agent_framework.core.subworkflows.task_node_paths`)."""
        if self._llm_client is not None:
            return []
        return task_node_paths(workflow_definition, self._load_workflow)

    def _validate_llm_client(self, workflow_definition: Dict[str, Any]) -> None:
        """Check that the engine has an LLM client if the workflow has task nodes.

        Raises:
            WorkflowValidationError: If a task node would have no model to call
        """
        if paths := self.nodes_without_client(workflow_definition):
            raise WorkflowValidationError(
                [
                    f"Task node '{path}' needs a model, but the engine has no LLM client: "
                    "WorkflowEngine(llm_client=..., default_model=...)"
                    for path in paths
                ],
                workflow_definition.get("workflow_id"),
                workflow_definition,
            )

    def _validate_workflow_input(
        self, workflow_definition: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Validate the workflow input against the input schema.

        Args:
            workflow_definition: The workflow definition
            workflow_input: The workflow input data (not modified)
        Returns:
            The input for the nodes: with ``validation.coerce_types`` a converted copy
        Raises:
            WorkflowValidationError: If input validation fails
        """
        workflow_schemas = self._schema_resolver.resolve_workflow_schemas(workflow_definition)
        input_schema = workflow_schemas.get("input_schema")
        if input_schema:
            input_settings = workflow_definition["workflow_input"].get("validation") or {}
            if input_settings.get("coerce_types"):
                workflow_input = SchemaValidator.coerce_types(workflow_input, input_schema)
            is_valid, errors = SchemaValidator.validate(workflow_input, input_schema)
            if not is_valid:
                raise WorkflowValidationError(
                    errors=[f"Input validation: {e}" for e in errors],
                    workflow_id=workflow_definition.get("workflow_id"),
                )
        return workflow_input

    async def _call_hook(self, hook_name: str, context: Dict[str, Any]) -> None:
        """Call a lifecycle hook if the workflow has it (see call_hook)."""
        if ref := self._hooks.get(hook_name):
            functions, allow_import = self._hook_functions, self._allow_import_hooks
            await call_hook(hook_name, ref, functions, allow_import, context, logger)

    def _initialize_execution(
        self, workflow_definition: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> None:
        """Initialize the execution context.

        Creates the dependency graph, data router, and node executor.

        Args:
            workflow_definition: The workflow definition
            workflow_input: The workflow input data
        """
        workflow_id = workflow_definition.get("workflow_id", "unknown")
        # Extract and store global configuration
        self._global_config = workflow_definition.get("global_config", {})

        # Extract and store inherited constraints
        self._inherited_constraints = workflow_definition.get("inherited_constraints", {})

        # Extract and store lifecycle hooks
        self._hooks = workflow_definition.get("hooks", {})

        # For this run only: a child run's workflow doesn't inherit it
        self._node_limit = self._global_config.get("max_parallel_nodes", self._max_parallel)

        # Store current workflow
        self._current_workflow = workflow_definition
        # Build dependency graph
        self._dependency_graph = DependencyGraph(workflow_definition)
        self._child_node_ids = collect_child_node_ids(workflow_definition)
        # Initialize data router
        self._data_router = DataRouter(
            workflow_input, workflow_id, available=self._schema_resolver.available
        )
        # MCP connections of this run: opened on first use, closed at the end
        # (on the run's event loop, where the nodes await the tools)
        self._mcp_tools = (
            MCPToolManager(self._mcp_servers, loop=asyncio.get_running_loop())
            if self._mcp_servers
            else None
        )
        # Initialize node executor
        self._node_executor = NodeExecutor(
            schema_resolver=self._schema_resolver,
            llm_client=self._llm_client,
            data_router=self._data_router,
            result_aggregator=self._result_aggregator,
            workflow_id=workflow_id,
            global_config=self._global_config,
            inherited_constraints=self._inherited_constraints,
            hooks=self._hooks,
            hook_functions=self._hook_functions,
            escalation_handlers=self._escalation_handlers,
            allow_import_hooks=self._allow_import_hooks,
            model_registry_path=self._model_registry_path,
            status_logger=self._status_logger,
            run_id=self._run_id,
            mcp_tools=self._mcp_tools,
            tool_approval_handler=self._tool_approval_handler,
            default_model=self._default_model,
            model_endpoints=self._model_endpoints,
            memory=self._memory,
            workflow_version=workflow_definition.get("version"),
            escalations=self._escalations,
            functions=self._functions,
            ancestors=self._ancestors,
            limits=self._limits,
            unattended_tools=self._unattended_tools,
            definition=workflow_definition,
            resumed_runs=self._resumed_runs,
        )
        # Set up callbacks for group/conditional execution
        self._executor.set_group_executor(self._execute_group)
        self._executor.set_node_executor_callback(self._execute_single_node)
        self._executor.set_branch_runner(self._run_branch)
        self._executor.set_workflow_runner(self._run_workflow)
        self._executor.set_upstream_resolver(self._upstream_nodes)
        self._executor.set_retry_callback(self._set_attempt_aside)
        # The run's LLM requests and tool calls wait in the executor's scope
        self._scope_token = request_scope.set(self._executor.requests)

    def _upstream_nodes(self, node_id: str) -> List[str]:
        """The nodes upstream of a node, nearest first (see ``upstream_node_ids``)."""
        assert self._current_workflow is not None
        return upstream_node_ids(self._current_workflow.get("nodes", []), node_id)

    def _resumed_runs(self) -> List[str]:
        """The runs this one resumes, the latest first."""
        found: List[str] = []
        checkpoints, run_id = self._checkpoints, self._run_id
        while checkpoints and (resumes := checkpoints.resumes(run_id)):
            run_id = resumes["resumed_from"]
            found.append(run_id)
        return found

    def _cleanup_execution(self) -> None:
        """Clean up execution state."""
        if self._scope_token is not None:
            request_scope.reset(self._scope_token)
            self._scope_token = None
        if self._mcp_tools is not None:
            self._mcp_tools.close()
            self._mcp_tools = None
        self._current_workflow = None
        self._dependency_graph = None
        self._data_router = None
        self._node_executor = None
        self._global_config = {}
        self._inherited_constraints = {}
        self._hooks = {}
        self._child_node_ids = set()
        self._restored = {}
        self._choices = {}
        self._schema_resolver.available = None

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
        now = self._node_executor.clock.now() if self._node_executor is not None else time.time()
        if now - start_time > timeout:
            raise WorkflowTimeoutError(
                timeout_seconds=timeout,
                current_node=current_node,
                workflow_id=self._workflow.get("workflow_id"),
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
            # They still use the run's state, which the caller clears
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

        A node restored from a checkpoint (:meth:`_restore_checkpoints`) is not
        executed again; any other node is (:meth:`_execute_top_level_node_async`)
        and its result checkpointed.
        """
        return await self._checkpointed(node_id, self._execute_top_level_node_async)

    async def _run_child_node(self, node_id: str) -> NodeExecutionResult:
        """Run a member of a group or loop body, or restore it from its checkpoint
        (keyed by its path: a container's children are checkpointed too, #294)."""
        return await self._checkpointed(node_id, self._execute_member)

    async def _run_branch(
        self, decide: Callable[[], Dict[str, Any]]
    ) -> Tuple[Dict[str, Any], Optional[NodeExecutionResult]]:
        """Choose the branch of the conditional or switch now running (``decide``)
        and run it, checkpointed under the container's path plus its node ID.

        The decision is kept before the branch runs: a resumed container takes it
        instead of deciding again (#306).
        """
        key = path_key(current_path.get())
        decision = self._choices.pop(key, None)
        if decision is None:
            decision = decide()
            if decision["branch"] and self._checkpoints is not None:
                await report_status_async(
                    self._checkpoints.save_choice, self._run_id, key, decision
                )
        if not decision["branch"]:
            return decision, None
        return decision, await self._checkpointed(
            decision["branch"], self._execute_single_node_by_id
        )

    async def _checkpointed(
        self, node_id: str, execute: Callable[[str], Awaitable[NodeExecutionResult]]
    ) -> NodeExecutionResult:
        """Restore the node at the current path plus ``node_id`` from its checkpoint,
        or execute it (nested nodes see that path) and checkpoint its result."""
        path = (*current_path.get(), node_id)
        key = path_key(path)
        restored = self._restored.pop(key, None)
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
        await self._save_checkpoint(result, key)
        return result

    # ------------------------------------------------------------ workflow nodes

    async def _run_workflow(
        self, node_id: str, config: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], str]:
        """Run a workflow node's workflow as a child run (see
        :mod:`~agent_framework.core.subworkflows`).

        The child runs on a copy of this engine, with its own run state and
        status record; this run's clock stops meanwhile (the child keeps its
        own timeout). While it waits for a person, this run is suspended too.

        Returns:
            The child run's output and its run ID
        Raises:
            ChildRunError: The child run failed (or couldn't start)
        """
        file = str(config.get("workflow"))
        definition = await asyncio.to_thread(self._load_workflow, config, True)
        path = path_key(current_path.get()) or node_id
        run_id = await asyncio.to_thread(self._child_run_id, path)
        await report_status_async(self._resume_child_run, run_id, path, definition, workflow_input)
        status = self._status_logger
        node_run_id = current_node_run_id.get()
        if status is not None and node_run_id:
            await report_status_async(status.node_child_run, node_run_id, run_id)
        child = self._for_run()
        child._parent = (self._run_id, node_id)
        child._ancestors = (self._run_id, *self._ancestors)
        run = child.execute_async(
            definition, workflow_input, run_id=run_id, available=self._schema_resolver.available
        )
        try:
            with self._executor.clock.paused():
                # A fresh context: the child's nodes are not nested in this node
                result = await asyncio.create_task(run, context=contextvars.Context())
        except WorkflowError as e:
            raise ChildRunError(f"Workflow '{file}' (run {run_id}) failed: {e}", run_id) from e
        finally:
            await self._executor.resume_if_idle((self._run_id, *self._ancestors))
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
        for attempt in itertools.count(1):
            run_id = child_run_id(self._run_id, path, attempt)
            status = self._status_logger
            record = status.get_run(run_id, include_nodes=False) if status is not None else None
            if record is None or record.status in (QUEUED, RUNNING, SUSPENDED):
                break
        return run_id

    def _resume_child_run(
        self, run_id: str, path: str, definition: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> None:
        """If this run resumes another one, let the child run of the workflow node at
        ``path`` resume the one that got furthest there with the same input, as
        :mod:`~agent_framework.core.resume` plans it."""
        checkpoints = self._checkpoints
        if checkpoints is None or checkpoints.started(run_id) or checkpoints.resumes(run_id):
            return
        resumption = self.resumption(checkpoints, self._status_logger)
        child = resumption.child_to_resume(self._run_id, path, definition, workflow_input)
        if child is not None:
            plan = resumption.plan(child, definition)
            checkpoints.resume(child, run_id, plan.docs, plan.fresh, plan.repeated[child])

    def resumption(
        self, checkpoints: CheckpointStore, status: Optional[WorkflowStatusLogger]
    ) -> Resumption:
        """Plans what runs on this engine reuse of the runs in ``checkpoints``."""
        return Resumption(
            checkpoints,
            status,
            self._load_workflow,
            self._schema_loader.assets,
            self._prompt_loader.assets,
        )

    # ------------------------------------------------------------ checkpoints

    async def _restore_checkpoints(self) -> bool:
        """Load the run's checkpoints (none unless it is executing again) and count
        on from their token count; whether the run resumes (it had started)."""
        checkpoints = self._checkpoints
        if checkpoints is None:
            return False
        self._restored = await report_status_async(checkpoints.load, self._run_id) or {}
        self._choices = await report_status_async(checkpoints.choices, self._run_id) or {}
        tokens = await report_status_async(checkpoints.tokens_used, self._run_id)
        self._executor.count_tokens(tokens or 0)
        resumes = bool(await report_status_async(checkpoints.started, self._run_id))
        if resumes:
            logger.info(
                "Run %s resumes: %d finished node(s) restored from checkpoints",
                self._run_id,
                len(self._restored),
            )
        return resumes

    async def _mark_started(
        self, workflow_definition: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> None:
        """Checkpoint that the run started (its on_start hooks ran) and what it runs."""
        if self._checkpoints is not None:
            await report_status_async(
                self._checkpoints.mark_started, self._run_id, workflow_definition, workflow_input
            )

    async def _set_attempt_aside(self, node: Dict[str, Any]) -> None:
        """Before a container is retried: it runs its children again, so what its failed
        attempt checkpointed is no longer the run's state (a parallel group keeps the
        members that finished, see :meth:`_run_parallel_group`)."""
        children = get_child_node_ids(node)
        if self._checkpoints is None or not children:
            return
        path = path_key(current_path.get())
        paths = [path]
        if node.get("node_type") == "group" and node.get("group_execution") == "parallel":
            finished = _finished_members.get() or {}
            paths = [f"{path}/{child}" for child in children if child not in finished]
        for path in paths:
            for restored in (self._restored, self._choices):
                for key in [k for k in restored if k == path or k.startswith(f"{path}/")]:
                    del restored[key]
            await report_status_async(self._checkpoints.new_attempt, self._run_id, path)

    async def _save_checkpoint(self, result: NodeExecutionResult, path: str) -> None:
        """Checkpoint a finished node under its path: its result and the outputs it
        stored in the data router (its own and its child nodes')."""
        if self._checkpoints is None:
            return
        node_ids = {result.node_id} | self._graph.get_contained_node_ids(result.node_id)
        outputs = {
            node_id: output
            for node_id, output in self._router.node_outputs.items()
            if node_id in node_ids
        }
        if result.success:
            outputs[result.node_id] = result.output
        await report_status_async(
            self._checkpoints.save, self._run_id, result, outputs, self._executor.tokens_used, path
        )

    async def _finish_checkpoints(self, run_id: str, success: bool) -> None:
        """Delete the checkpoints of a finished run (kept for a run that resumes it
        unless it succeeded), and cancel the escalations kept for its resumed nodes
        that they didn't ask again."""
        if self._checkpoints is not None:
            finish = self._checkpoints.clear if success else self._checkpoints.finish
            await report_status_async(finish, run_id)
            if self._escalations is not None:
                await report_status_async(self._escalations.drop_resumable, run_id)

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
        escalations, executor, run_id = self._escalations, self._executor, self._run_id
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
        ``max_parallel`` at a time; return each one's result or error, in order. When
        the group is retried, those that finished keep their result."""
        limit = asyncio.Semaphore(self._node_limit)
        members = _finished_members.get()
        finished = {} if members is None else members

        async def run(node_id: str) -> NodeExecutionResult:
            async with limit:
                if node_id not in finished:
                    finished[node_id] = await self._run_child_node(node_id)
                return finished[node_id]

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

    def _build_workflow_output(self, workflow_definition: Dict[str, Any]) -> Dict[str, Any]:
        """Build the final workflow output.

        Args:
            workflow_definition: The workflow definition
        Returns:
            Workflow output dictionary
        """
        output_nodes = [self._graph.get_node(node_id) for node_id in self._output_node_ids()]
        return self._router.build_workflow_output(output_nodes)

    def _output_node_ids(self) -> List[str]:
        """The workflow's output nodes: the marked ones, else the top-level leaf nodes."""
        return self._graph.get_workflow_output_nodes(exclude=self._child_node_ids)

    def get_execution_plan(self, workflow_definition: Dict[str, Any]) -> Dict[str, Any]:
        """Get the execution plan for a workflow without executing.

        Validates the definition (as :meth:`validate`), then returns
        :func:`~agent_framework.core.dependency_graph.execution_plan`.

        Args:
            workflow_definition: The workflow definition
        Returns:
            ``{"valid": False, "errors": [...]}`` for an invalid definition,
            else ``{"valid": True, ...}`` with the plan: order, parallel
            groups, contained nodes, critical path and output nodes.
        """
        is_valid, errors = self.validate(workflow_definition)
        if not is_valid:
            return {"valid": False, "errors": errors}
        return {"valid": True, **execution_plan(workflow_definition)}

    def register_custom_aggregator(
        self, name: str, aggregator: Callable[[List[Dict[str, Any]]], Dict[str, Any]]
    ) -> None:
        """Register a custom result aggregation function.

        Args:
            name: Name identifier for the aggregator
            aggregator: Aggregation function
        """
        self._result_aggregator.register_custom_aggregator(name, aggregator)

    def register_function(self, name: str, function: NodeFunction) -> None:
        """Register a function that ``function`` nodes call by ``name``.

        It takes the node's mapped input and a
        :class:`~agent_framework.core.functions.FunctionContext` and returns the
        node's output (a dict), or an awaitable of it. A registered function wins
        over a built-in of the same name (see :mod:`~agent_framework.core.functions`).
        """
        self._functions[name] = function

    def register_hook(self, name: str, hook: HookFunction) -> None:
        """Register a lifecycle hook function that workflow ``hooks`` can name.

        Args:
            name: Name used as a hook value in workflow definitions
            hook: Function called with the hook's context dict
        """
        self._hook_functions[name] = hook

    def register_escalation_handler(self, name: str, handler: HookFunction) -> None:
        """Register an escalation handler that ``error_handling.escalation_handler`` can name.

        Args:
            name: Name used as ``escalation_handler`` in workflow definitions
            handler: Function called with the error context before the node fails
        """
        self._escalation_handlers[name] = handler

    def set_llm_client(self, llm_client: Optional[ChatCompletionsClient]) -> None:
        """Set or update the LLM client.

        Args:
            llm_client: LLM client instance; None: only workflows without task
                nodes can run

        Raises:
            TypeError: If a given llm_client lacks a callable chat.completions.create
        """
        if llm_client is not None:
            llm_client = as_sync_client(llm_client)
            validate_llm_client(llm_client)
        self._llm_client = llm_client

    def get_workflow_schema(self) -> Dict[str, Any]:
        """Get the workflow definition schema.

        Returns:
            The resolved workflow definition schema
        """
        return self._schema_loader.get_resolved_schema("workflow_definition_schema")
