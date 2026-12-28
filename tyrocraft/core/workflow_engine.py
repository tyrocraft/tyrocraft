"""WorkflowEngine: validates, builds and executes workflows.

This module provides the main workflow orchestration engine.
"""

import asyncio
import contextvars
import functools
import inspect
import logging
import warnings
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from ..dry_run import DryRunClient
from .agent_component import ChatCompletionsClient, validate_llm_client
from .agent_memory import NodeMemory
from .assets import AssetCatalog
from .availability import (
    Available,
)
from .builder_workflows import (
    MAX_BUILDER_WORKFLOWS,
)
from .building import WorkflowBuilding
from .checkpoints import CheckpointStore
from .decision_limits import ExtraChecks
from .dependency_graph import (
    execution_plan,
)
from .escalations import EscalationStore
from .functions import BUILTIN_FUNCTIONS, NodeFunction
from .limits import RunLimits
from .llm_client import as_sync_client
from .mapping_fields import field_problems, source_schemas
from .mcp_tools import (
    ApprovalHandler,
    MCPServerConfig,
    load_mcp_config,
    resolve_approval_handler,
)
from .node_executor import (
    HookFunction,
)
from .prompt_loader import PromptLoader
from .result_aggregator import ResultAggregator
from .resume import Resumption
from .run import Run, WorkflowExecutionResult
from .schema_loader import SchemaLoader
from .schema_resolver import SchemaResolver
from .schema_validator import SchemaValidator
from .status_logger import (
    WorkflowStatusLogger,
)
from .subworkflows import (
    check_pins,
    load_workflow_file,
    pinned_config,
    task_node_paths,
)
from .workflow_exceptions import (
    WorkflowError,
    WorkflowValidationError,
)
from .workflow_validator import WorkflowValidator

logger = logging.getLogger(__name__)


def _check_argument(valid: bool, name: str, got: Any, expected: str) -> None:
    """Refuse an invalid argument of the engine's constructor."""
    if not valid:
        raise AssertionError(f"Invalid {name}: {got}. Must be {expected}.")


#: The engine's arguments after ``llm_client`` in the order in which they could be given
_BY_POSITION = (
    *("schema_loader", "prompt_loader", "max_parallel", "default_timeout_seconds"),
    *("model_registry_path", "status_logger", "mcp_servers", "tool_approval_handler"),
    *("default_model", "allow_import_hooks", "model_endpoints", "memory", "schema_dirs"),
    *("prompt_dirs", "escalations", "assets", "recommendations", "checkpoints", "workflows_dir"),
    *("default_node_timeout_seconds", "timeout_override_seconds", "node_timeout_override_seconds"),
    *("default_max_tokens", "max_tokens_override", "default_token_budget", "token_budget_override"),
    *("unattended_tools", "builder_workflows", "max_builder_workflows"),
)


def _positional(values: Tuple[Any, ...], options: Dict[str, Any]) -> Dict[str, Any]:
    """Deprecated: ``options`` with the arguments after ``llm_client`` given by position.

    One that is also given by name is refused, unless that value is the default: Python doesn't
    say whether it was given."""
    if len(values) > len(_BY_POSITION):
        raise TypeError(f"WorkflowEngine takes at most {len(_BY_POSITION) + 1} arguments")
    given = dict(zip(_BY_POSITION, values, strict=False))
    defaults = inspect.signature(WorkflowEngine.__init__).parameters
    if twice := [name for name in given if options[name] is not defaults[name].default]:
        raise TypeError(f"WorkflowEngine got multiple values for {', '.join(twice)}")
    message = f"{', '.join(given)}: give the arguments after llm_client by name"
    warnings.warn(message, DeprecationWarning, stacklevel=3)
    return {**options, **given}


def _run_limits(limits: Optional[RunLimits], given: Dict[str, int]) -> RunLimits:
    """``limits``, or one of the deprecated arguments ``given``."""
    valid = limits is None or isinstance(limits, RunLimits)
    _check_argument(valid, "limits", type(limits), "RunLimits-instance")
    if not given:
        return limits or RunLimits()
    if limits is not None:
        raise ValueError(f"Pass limits or {', '.join(given)}, not both")
    message = f"{', '.join(given)}: pass limits=RunLimits(...) instead"
    warnings.warn(message, DeprecationWarning, stacklevel=3)
    return RunLimits(**given)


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
        *deprecated: Any,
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
        limits: Optional[RunLimits] = None,
    ):
        """Initialize the WorkflowEngine.

        What most need: ``llm_client`` and ``default_model``; ``schema_dirs`` and
        ``prompt_dirs`` for files of your own, ``status_logger`` to record runs,
        ``escalations`` for people, ``mcp_servers`` for tools.

        Give the arguments after ``llm_client`` by name; by position they still work, with a
        ``DeprecationWarning``.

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
            limits: The time and token limits of its runs (:class:`RunLimits`). The arguments
                with the names of its fields are deprecated
            model_registry_path: Optional path to model registry database
            status_logger: Optional WorkflowStatusLogger recording the status of
                every run and node execution
            escalations: Where ``human`` nodes ask people and wait for their
                answer (see tyrocraft.core.escalations); its run records
                also carry cancel requests, checked before each node starts.
                Without a status_logger, one on the same store is created.
            mcp_servers: MCP servers whose tools nodes may call: a mapping or the
                path of an mcp.json-style file (see tyrocraft.core.mcp_tools).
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
                but dry runs (see ``tyrocraft.core.recommendations``); a
                mapping, even an empty one, does too and gives the options
                (``last``, ``delta``, ``min_executions``, ``error_share``, ...);
                with ``extra_check_share``, runs ask people about a few more cases
                (see ``tyrocraft.core.decision_limits.ExtraChecks``)
            checkpoints: Save a checkpoint after each finished top-level node and
                group or loop body member; a run executed again under its run ID
                (re-claimed by a worker) restores them and skips those nodes (see
                ``tyrocraft.core.checkpoints``)
            workflows_dir: The directory of the workflow files that ``workflow``
                nodes name (with ``assets``, its workflows are used instead;
                ``prebuilt:<file>`` names a prebuilt workflow either way; see
                ``tyrocraft.core.subworkflows``)

        Raises:
            TypeError: If a given llm_client or a model_endpoints client lacks a callable
                chat.completions.create
            MCPConfigError: If mcp_servers or tool_approval_handler is invalid
        """
        if deprecated:
            options = {k: v for k, v in locals().items() if k in _BY_POSITION or k == "limits"}
            # This class's own: a subclass may take other arguments
            WorkflowEngine.__init__(self, llm_client, **_positional(deprecated, options))
            return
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
        given = {
            "default_node_timeout_seconds": default_node_timeout_seconds,
            "timeout_override_seconds": timeout_override_seconds,
            "node_timeout_override_seconds": node_timeout_override_seconds,
            "default_max_tokens": default_max_tokens,
            "max_tokens_override": max_tokens_override,
            "default_token_budget": default_token_budget,
            "token_budget_override": token_budget_override,
        }
        limits = _run_limits(limits, {k: v for k, v in given.items() if v is not None})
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
        if isinstance(recommendations, Mapping) and "certainty" in recommendations:
            from .recommendations import check_certainty  # only if switched on

            check_certainty(recommendations["certainty"])  # later it would only be logged
        self._recommendations = recommendations
        self._extra_checks = ExtraChecks.of(recommendations)
        self._checkpoints = checkpoints
        self._status_logger = status_logger
        self._memory = memory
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
        #: Only on the copy that starts a child run: the runs whose workflow nodes run it,
        #: nearest first, and the workflow node's ID
        self._caller: Optional[Tuple[Tuple[str, ...], str]] = None
        self._max_parallel = max_parallel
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
        # Initialize validators
        self._validator = WorkflowValidator(self._schema_loader)
        self._result_aggregator = ResultAggregator()
        self._allow_import_hooks = allow_import_hooks
        self._hook_functions: Dict[str, HookFunction] = {}
        self._functions: Dict[str, NodeFunction] = {}
        self._escalation_handlers: Dict[str, HookFunction] = {}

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
            self._validate_workflow_input(workflow_definition, workflow_input, resolver)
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
        :func:`~tyrocraft.core.model_discovery.discover_models`), at most
        50, or, if there are none, the ``default_model`` alone with assumed
        capabilities (no tool calling). Its output schema allows only those
        model ids (``x-available``, see :mod:`~tyrocraft.core.availability`),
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
                decomposer's, e.g. of :func:`~tyrocraft.core.bpmn.read_bpmn`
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
            >>> from tyrocraft.core import WorkflowEngine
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
        return self._builder.build(
            task_clarifier_output,
            timeout_seconds,
            available_models,
            run_id,
            execution_plan,
            without_model,
        )

    def offer_problem(self, file: str) -> Optional[str]:
        """Why the workflow in ``file`` can't be one of the ``builder_workflows`` (None: it can)."""
        return self._builder.offer_problem(file)

    @property
    def _builder(self) -> WorkflowBuilding:
        return WorkflowBuilding(self)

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
                :mod:`~tyrocraft.core.availability`); a kind not given is
                determined when the run starts: the model registry's and the
                base URL's models (else the default model), the MCP servers' tools
        Returns:
            WorkflowExecutionResult with output and metadata
        Raises:
            WorkflowValidationError: If validation fails
            WorkflowTimeoutError: If execution times out
            NodeExecutionError: If a node fails

        An engine can execute several runs at the same time, in threads or tasks: the
        state of each is in a :class:`~tyrocraft.core.run.Run` of its own.
        """
        run = Run(self, workflow_definition, run_id)
        return await run.execute(workflow_input, timeout_seconds, available)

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
        (see :func:`~tyrocraft.core.subworkflows.task_node_paths`)."""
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
        self,
        workflow_definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        resolver: SchemaResolver,
    ) -> Dict[str, Any]:
        """Validate the workflow input against the input schema.

        Args:
            workflow_definition: The workflow definition
            workflow_input: The workflow input data (not modified)
            resolver: Resolves the input schema
        Returns:
            The input for the nodes: with ``validation.coerce_types`` a converted copy
        Raises:
            WorkflowValidationError: If input validation fails
        """
        workflow_schemas = resolver.resolve_workflow_schemas(workflow_definition)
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

    def get_execution_plan(self, workflow_definition: Dict[str, Any]) -> Dict[str, Any]:
        """Get the execution plan for a workflow without executing.

        Validates the definition (as :meth:`validate`), then returns
        :func:`~tyrocraft.core.dependency_graph.execution_plan`.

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
        :class:`~tyrocraft.core.functions.FunctionContext` and returns the
        node's output (a dict), or an awaitable of it. A registered function wins
        over a built-in of the same name (see :mod:`~tyrocraft.core.functions`).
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
