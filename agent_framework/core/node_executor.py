"""Node Executor for Workflow Engine.

This module provides node execution functionality for workflow nodes.
"""

import copy
import importlib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, cast

from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathParserError
from jsonschema import Draft7Validator
from openai import OpenAI

from .agent_component import AgentComponent
from .data_router import DataRouter
from .model_registry import ModelRegistry
from .result_aggregator import ResultAggregator
from .schema_resolver import SchemaResolver
from .status_logger import (
    WorkflowStatusLogger,
    current_loop_iteration,
    current_parent_node,
    report_status,
)
from .workflow_exceptions import (
    ConditionEvaluationError,
    DataRoutingError,
    LoopExecutionError,
    NodeExecutionError,
)

logger = logging.getLogger(__name__)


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
        llm_client: OpenAI,
        data_router: DataRouter,
        result_aggregator: Optional[ResultAggregator] = None,
        workflow_id: Optional[str] = None,
        global_config: Optional[Dict[str, Any]] = None,
        inherited_constraints: Optional[Dict[str, Any]] = None,
        hooks: Optional[Dict[str, str]] = None,
        model_registry: Optional[ModelRegistry] = None,
        model_registry_path: Optional[str] = None,
        status_logger: Optional[WorkflowStatusLogger] = None,
        run_id: Optional[str] = None,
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
            model_registry: Optional ModelRegistry instance for model validation
            model_registry_path: Optional path to model registry database
            status_logger: Optional status logger recording every node execution
            run_id: Id of the workflow run, for the status logger
        """
        self._schema_resolver = schema_resolver
        self._status_logger = status_logger
        self._run_id = run_id or ""
        self._llm_client = llm_client
        self._data_router = data_router
        self._result_aggregator = result_aggregator or ResultAggregator(workflow_id)
        self._workflow_id = workflow_id
        self._global_config = global_config or {}
        self._inherited_constraints = inherited_constraints or {}
        self._hooks = hooks or {}
        # Initialize model registry for model requirement validation
        self._model_registry = model_registry
        if self._model_registry is None and model_registry_path:
            self._model_registry = ModelRegistry(db_path=model_registry_path)
        # Callbacks for group node execution
        self._group_executor: Optional[Callable] = None
        self._node_executor_callback: Optional[Callable] = None

    def set_group_executor(
        self, executor: Callable[[List[str], str], List[NodeExecutionResult]]
    ) -> None:
        """Set the callback for executing group nodes.

        This callback is called when a group node needs to execute its
        sub-nodes. The callback receives the list of node IDs and the
        execution strategy.

        Args:
            executor: Callback function (node_ids, strategy) -> results
        """
        self._group_executor = executor

    def set_node_executor_callback(
        self, callback: Callable[[Dict[str, Any]], NodeExecutionResult]
    ) -> None:
        """Set the callback for executing individual nodes.

        This callback is used for conditional and loop nodes to execute
        their branches.

        Args:
            callback: Callback function (node_definition) -> result
        """
        self._node_executor_callback = callback

    def _call_hook(self, hook_name: str, context: Dict[str, Any]) -> None:
        """Call a lifecycle hook if it exists.

        Args:
            hook_name: Name of the hook (e.g., "on_node_start", "on_node_complete")
            context: Context data to pass to the hook function
        """
        hook_ref = self._hooks.get(hook_name)
        if not hook_ref:
            return

        try:
            # Parse the hook reference (e.g., "hooks.workflow.on_node_start")
            module_path, func_name = hook_ref.rsplit(".", 1)
            # Import the module and get the function
            module = importlib.import_module(module_path)
            hook_func = getattr(module, func_name)
            # Call the hook function with context
            hook_func(context)
        except Exception as e:
            # Log hook errors but don't fail the node execution
            # In a production system, this should use proper logging
            print(f"Warning: Hook '{hook_name}' failed: {e}")

    def execute_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a single workflow node.

        Dispatches to the appropriate executor based on node type.
        Applies error handling strategy if configured. With a status logger,
        records the node's start and outcome; nodes it runs itself (group,
        loop, switch and conditional children) are recorded with it as parent.

        Args:
            node: Node definition dictionary
        Returns:
            NodeExecutionResult with output or error
        Raises:
            NodeExecutionError: If execution fails
        """
        if self._status_logger is None:
            return self._execute_node_with_strategy(node)

        node_run_id = report_status(
            self._status_logger.node_started, self._run_id, self._workflow_id, node
        )
        parent_token = current_parent_node.set(node.get("node_id", "unknown"))
        try:
            result = self._execute_node_with_strategy(node)
        except Exception as e:
            if node_run_id:
                report_status(self._status_logger.node_finished, node_run_id, error=e)
            raise
        finally:
            current_parent_node.reset(parent_token)
        if node_run_id:
            report_status(self._status_logger.node_finished, node_run_id, result=result)
        return result

    def _execute_node_with_strategy(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a node with its error handling strategy (see execute_node)."""
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")

        # Get error handling configuration (node-level overrides global)
        error_handling = self._get_error_handling_config(node)
        strategy = error_handling.get("strategy", "retry")

        # Call on_node_start hook
        self._call_hook(
            "on_node_start",
            {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "timestamp": time.time(),
            },
        )

        # Execute node with error handling strategy
        if strategy == "retry":
            return self._execute_with_retry(node, error_handling)
        elif strategy == "skip":
            return self._execute_with_skip(node, error_handling)
        elif strategy == "fallback":
            return self._execute_with_fallback(node, error_handling)
        elif strategy == "escalate":
            return self._execute_with_escalate(node, error_handling)
        else:
            # Default to retry strategy
            return self._execute_with_retry(node, error_handling)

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

    def _execute_with_retry(
        self, node: Dict[str, Any], error_handling: Dict[str, Any]
    ) -> NodeExecutionResult:
        """Execute node with retry strategy.

        Retries execution on failure up to max_retries.

        Args:
            node: Node definition
            error_handling: Error handling configuration
        Returns:
            NodeExecutionResult
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        # max_retries counts attempts; 0 (no retries) still runs the node once
        max_retries = max(error_handling.get("max_retries", 3), 1)
        start_time = time.time()

        # Check inherited constraints before execution
        node_timeout = self._get_node_timeout_from_constraints()

        last_error = None
        for attempt in range(1, max_retries + 1):
            try:
                result = self._execute_node_impl(node)

                elapsed_ms = (time.time() - start_time) * 1000

                # Check if node execution exceeded constraint timeout
                if node_timeout and elapsed_ms > (node_timeout * 1000):
                    raise NodeExecutionError(
                        node_id=node_id,
                        node_type=node_type,
                        original_error=TimeoutError(
                            f"Node execution time {elapsed_ms:.2f}ms exceeded "
                            f"constraint limit of {node_timeout}s"
                        ),
                        workflow_id=self._workflow_id,
                    )

                result.execution_time_ms = elapsed_ms
                result.attempts = attempt

                # Add constraint information to metadata
                if self._inherited_constraints:
                    result.metadata["inherited_constraints_applied"] = True
                    if node_timeout:
                        result.metadata["max_execution_time_seconds"] = node_timeout

                # Add error handling info to metadata
                result.metadata["error_handling_strategy"] = "retry"
                result.metadata["max_retries"] = max_retries

                # Call on_node_complete hook
                self._call_hook(
                    "on_node_complete",
                    {
                        "node_id": node_id,
                        "node_type": node_type,
                        "workflow_id": self._workflow_id,
                        "output": result.output,
                        "execution_time_ms": elapsed_ms,
                        "success": result.success,
                        "timestamp": time.time(),
                    },
                )

                return result
            except Exception as e:
                last_error = e
                if attempt == max_retries:
                    # Final attempt failed
                    break
                # Wait before retrying (optional exponential backoff)
                if attempt < max_retries:
                    import time as time_module

                    time_module.sleep(0.1 * attempt)

        # All retries exhausted
        elapsed_ms = (time.time() - start_time) * 1000

        # Call on_node_error hook
        self._call_hook(
            "on_node_error",
            {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "error": str(last_error),
                "error_type": type(last_error).__name__,
                "execution_time_ms": elapsed_ms,
                "timestamp": time.time(),
            },
        )

        if isinstance(last_error, NodeExecutionError):
            raise last_error
        else:
            raise NodeExecutionError(
                node_id=node_id,
                node_type=node_type,
                original_error=last_error or RuntimeError("Node was not executed"),
                workflow_id=self._workflow_id,
                attempts=max_retries,
            )

    def _execute_with_skip(
        self, node: Dict[str, Any], error_handling: Dict[str, Any]
    ) -> NodeExecutionResult:
        """Execute node with skip strategy.

        If execution fails, mark as success and continue.

        Args:
            node: Node definition
            error_handling: Error handling configuration
        Returns:
            NodeExecutionResult (always success=True)
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        start_time = time.time()

        # Check inherited constraints before execution
        node_timeout = self._get_node_timeout_from_constraints()

        try:
            result = self._execute_node_impl(node)

            elapsed_ms = (time.time() - start_time) * 1000

            # Check if node execution exceeded constraint timeout
            if node_timeout and elapsed_ms > (node_timeout * 1000):
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=TimeoutError(
                        f"Node execution time {elapsed_ms:.2f}ms exceeded "
                        f"constraint limit of {node_timeout}s"
                    ),
                    workflow_id=self._workflow_id,
                )

            result.execution_time_ms = elapsed_ms

            # Add constraint information to metadata
            if self._inherited_constraints:
                result.metadata["inherited_constraints_applied"] = True
                if node_timeout:
                    result.metadata["max_execution_time_seconds"] = node_timeout

            # Add error handling info to metadata
            result.metadata["error_handling_strategy"] = "skip"

            # Call on_node_complete hook
            self._call_hook(
                "on_node_complete",
                {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "output": result.output,
                    "execution_time_ms": elapsed_ms,
                    "success": result.success,
                    "timestamp": time.time(),
                },
            )

            return result
        except Exception as e:
            # Skip the error and continue
            elapsed_ms = (time.time() - start_time) * 1000

            # Call on_node_complete (not on_node_error since we're skipping)
            self._call_hook(
                "on_node_complete",
                {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "output": {},
                    "execution_time_ms": elapsed_ms,
                    "success": True,
                    "timestamp": time.time(),
                },
            )

            return NodeExecutionResult(
                node_id=node_id,
                node_type=node_type,
                success=True,  # Mark as success
                output={},
                execution_time_ms=elapsed_ms,
                metadata={
                    "error_handling_strategy": "skip",
                    "skipped_due_to_error": str(e),
                    "error_type": type(e).__name__,
                },
            )

    def _execute_with_fallback(
        self, node: Dict[str, Any], error_handling: Dict[str, Any]
    ) -> NodeExecutionResult:
        """Execute node with fallback strategy.

        If execution fails, execute the fallback node instead.

        Args:
            node: Node definition
            error_handling: Error handling configuration
        Returns:
            NodeExecutionResult from primary or fallback node
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        start_time = time.time()

        # Check inherited constraints before execution
        node_timeout = self._get_node_timeout_from_constraints()

        try:
            result = self._execute_node_impl(node)

            elapsed_ms = (time.time() - start_time) * 1000

            # Check if node execution exceeded constraint timeout
            if node_timeout and elapsed_ms > (node_timeout * 1000):
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=TimeoutError(
                        f"Node execution time {elapsed_ms:.2f}ms exceeded "
                        f"constraint limit of {node_timeout}s"
                    ),
                    workflow_id=self._workflow_id,
                )

            result.execution_time_ms = elapsed_ms

            # Add constraint information to metadata
            if self._inherited_constraints:
                result.metadata["inherited_constraints_applied"] = True
                if node_timeout:
                    result.metadata["max_execution_time_seconds"] = node_timeout

            # Add error handling info to metadata
            result.metadata["error_handling_strategy"] = "fallback"
            result.metadata["fallback_used"] = False

            # Call on_node_complete hook
            self._call_hook(
                "on_node_complete",
                {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "output": result.output,
                    "execution_time_ms": elapsed_ms,
                    "success": result.success,
                    "timestamp": time.time(),
                },
            )

            return result
        except Exception as e:
            # Execute fallback node
            fallback_node_id = error_handling.get("fallback_node")
            if not fallback_node_id:
                # No fallback configured, raise the error
                elapsed_ms = (time.time() - start_time) * 1000

                # Call on_node_error hook
                self._call_hook(
                    "on_node_error",
                    {
                        "node_id": node_id,
                        "node_type": node_type,
                        "workflow_id": self._workflow_id,
                        "error": str(e),
                        "error_type": type(e).__name__,
                        "execution_time_ms": elapsed_ms,
                        "timestamp": time.time(),
                    },
                )

                if isinstance(e, NodeExecutionError):
                    raise
                else:
                    raise NodeExecutionError(
                        node_id=node_id,
                        node_type=node_type,
                        original_error=e,
                        workflow_id=self._workflow_id,
                    ) from e

            if not self._node_executor_callback:
                elapsed_ms = (time.time() - start_time) * 1000

                # Call on_node_error hook
                self._call_hook(
                    "on_node_error",
                    {
                        "node_id": node_id,
                        "node_type": node_type,
                        "workflow_id": self._workflow_id,
                        "error": "Node executor callback not configured",
                        "error_type": "ValueError",
                        "execution_time_ms": elapsed_ms,
                        "timestamp": time.time(),
                    },
                )

                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=ValueError("Node executor callback not configured for fallback"),
                    workflow_id=self._workflow_id,
                ) from e

            # Execute fallback node
            try:
                fallback_result = self._node_executor_callback({"node_id": fallback_node_id})

                elapsed_ms = (time.time() - start_time) * 1000

                # Wrap fallback result with original node_id
                result = NodeExecutionResult(
                    node_id=node_id,
                    node_type=node_type,
                    output=fallback_result.output,
                    success=fallback_result.success,
                    error=fallback_result.error,
                    execution_time_ms=elapsed_ms,
                    attempts=fallback_result.attempts,
                    confidence=fallback_result.confidence,
                    metadata={
                        **fallback_result.metadata,
                        "error_handling_strategy": "fallback",
                        "fallback_used": True,
                        "fallback_node": fallback_node_id,
                        "primary_error": str(e),
                        "primary_error_type": type(e).__name__,
                    },
                )

                # Call on_node_complete hook
                self._call_hook(
                    "on_node_complete",
                    {
                        "node_id": node_id,
                        "node_type": node_type,
                        "workflow_id": self._workflow_id,
                        "output": result.output,
                        "execution_time_ms": elapsed_ms,
                        "success": result.success,
                        "timestamp": time.time(),
                    },
                )

                return result
            except Exception as fallback_error:
                elapsed_ms = (time.time() - start_time) * 1000

                # Call on_node_error hook
                self._call_hook(
                    "on_node_error",
                    {
                        "node_id": node_id,
                        "node_type": node_type,
                        "workflow_id": self._workflow_id,
                        "error": str(fallback_error),
                        "error_type": type(fallback_error).__name__,
                        "execution_time_ms": elapsed_ms,
                        "timestamp": time.time(),
                    },
                )

                # Both primary and fallback failed
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=Exception(
                        f"Primary execution failed: {e}. Fallback execution also failed: {fallback_error}"
                    ),
                    workflow_id=self._workflow_id,
                ) from fallback_error

    def _execute_with_escalate(
        self, node: Dict[str, Any], error_handling: Dict[str, Any]
    ) -> NodeExecutionResult:
        """Execute node with escalate strategy.

        If execution fails, call the escalation handler.

        Args:
            node: Node definition
            error_handling: Error handling configuration
        Returns:
            NodeExecutionResult
        Raises:
            NodeExecutionError: Always raises after calling escalation handler
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")
        start_time = time.time()

        # Check inherited constraints before execution
        node_timeout = self._get_node_timeout_from_constraints()

        try:
            result = self._execute_node_impl(node)

            elapsed_ms = (time.time() - start_time) * 1000

            # Check if node execution exceeded constraint timeout
            if node_timeout and elapsed_ms > (node_timeout * 1000):
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=TimeoutError(
                        f"Node execution time {elapsed_ms:.2f}ms exceeded "
                        f"constraint limit of {node_timeout}s"
                    ),
                    workflow_id=self._workflow_id,
                )

            result.execution_time_ms = elapsed_ms

            # Add constraint information to metadata
            if self._inherited_constraints:
                result.metadata["inherited_constraints_applied"] = True
                if node_timeout:
                    result.metadata["max_execution_time_seconds"] = node_timeout

            # Add error handling info to metadata
            result.metadata["error_handling_strategy"] = "escalate"

            # Call on_node_complete hook
            self._call_hook(
                "on_node_complete",
                {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "output": result.output,
                    "execution_time_ms": elapsed_ms,
                    "success": result.success,
                    "timestamp": time.time(),
                },
            )

            return result
        except Exception as e:
            # Call escalation handler
            escalation_handler = error_handling.get("escalation_handler")
            if escalation_handler:
                try:
                    # Parse the handler reference (e.g., "handlers.error.escalate")
                    module_path, func_name = escalation_handler.rsplit(".", 1)
                    # Import the module and get the function
                    module = importlib.import_module(module_path)
                    handler_func = getattr(module, func_name)
                    # Call the handler with error context
                    handler_func(
                        {
                            "node_id": node_id,
                            "node_type": node_type,
                            "workflow_id": self._workflow_id,
                            "error": str(e),
                            "error_type": type(e).__name__,
                            "timestamp": time.time(),
                        }
                    )
                except Exception as handler_error:
                    print(
                        f"Warning: Escalation handler '{escalation_handler}' failed: {handler_error}"
                    )

            elapsed_ms = (time.time() - start_time) * 1000

            # Call on_node_error hook
            self._call_hook(
                "on_node_error",
                {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "error": str(e),
                    "error_type": type(e).__name__,
                    "execution_time_ms": elapsed_ms,
                    "timestamp": time.time(),
                },
            )

            # Always raise the error after escalation
            if isinstance(e, NodeExecutionError):
                raise
            else:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=e,
                    workflow_id=self._workflow_id,
                ) from e

    def _execute_node_impl(self, node: Dict[str, Any]) -> NodeExecutionResult:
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
                result = self._execute_task_node(node)
            elif node_type == "group":
                result = self._execute_group_node(node)
            elif node_type == "conditional":
                result = self._execute_conditional_node(node)
            elif node_type == "loop":
                result = self._execute_loop_node(node)
            elif node_type == "aggregator":
                result = self._execute_aggregator_node(node)
            elif node_type == "switch":
                result = self._execute_switch_node(node)
            else:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=ValueError(f"Unknown node type: {node_type}"),
                    workflow_id=self._workflow_id,
                )

            return result
        except Exception as e:
            if isinstance(e, NodeExecutionError):
                raise
            else:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=e,
                    workflow_id=self._workflow_id,
                ) from e

    def _get_node_timeout_from_constraints(self) -> Optional[float]:
        """Extract node timeout from inherited constraints.

        Looks for max_node_execution_time_seconds in other_constraints array.

        Returns:
            Timeout in seconds, or None if not specified
        """
        if not self._inherited_constraints:
            return None

        # Check for max_node_execution_time_seconds in other_constraints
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

    def _execute_task_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a task node using AgentComponent.

        Args:
            node: Task node definition
        Returns:
            NodeExecutionResult with LLM output
        """
        node_id = node.get("node_id", "unknown")
        # Deep copy: defaults, injected parameters and resolved templates must not
        # leak back into the workflow definition (it may be executed again)
        agent_config = copy.deepcopy(node.get("agent_component", {}))

        # Precedence: explicit node config > upstream model recommender
        # (auto-injection) > global_config defaults
        self._data_router.inject_execution_parameters(node_id, agent_config)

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

        # Resolve schemas and prompts
        resolved_config = self._schema_resolver.resolve_agent_component_config(
            agent_config, node_id
        )
        # Get input data from router
        input_mapping = node.get("input_mapping", {})
        input_data = self._data_router.route_input(input_mapping, node_id)

        # Build LLM parameters from execution_config and model selection
        llm_parameters = self._build_llm_parameters(agent_config, resolved_config)

        # Create AgentComponent
        max_retries = resolved_config.get("max_retries", 3)
        component = AgentComponent(
            input_schema=resolved_config["input_schema"],
            output_schema=resolved_config["output_schema"],
            system_prompt=resolved_config["system_prompt"],
            llm_client=self._llm_client,
            llm_parameters=llm_parameters,
            max_retries=max_retries,
            custom_correction_prompt=resolved_config.get("correction_prompt"),
        )
        # Execute
        output = component.execute(input_data)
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
        return NodeExecutionResult(
            node_id=node_id,
            node_type="task",
            output=output,
            success=True,
            attempts=exec_metadata.attempts,
            confidence=exec_metadata.confidence,
            metadata=metadata_dict,
        )

    def _execute_group_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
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
        results = self._group_executor(group_nodes, execution_strategy)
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

    def _execute_conditional_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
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
        # Evaluate condition
        condition_result = self._evaluate_condition(condition, node_id)
        # Determine which branch to execute
        if condition_result:
            branch_id = conditional_config.get("if_true")
        else:
            branch_id = conditional_config.get("if_false")
        if not branch_id:
            # No branch to execute
            return NodeExecutionResult(
                node_id=node_id,
                node_type="conditional",
                output={"condition_result": condition_result, "branch_executed": None},
                success=True,
            )
        # Execute the branch
        if not self._node_executor_callback:
            raise NodeExecutionError(
                node_id=node_id,
                node_type="conditional",
                original_error=ValueError("Node executor callback not configured"),
                workflow_id=self._workflow_id,
            )
        # Get branch node definition from the callback
        branch_result = self._node_executor_callback({"node_id": branch_id})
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

    def _evaluate_condition(self, condition: str, node_id: str) -> bool:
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
            Dictionary with workflow_input and node outputs
        """
        context = {"workflow_input": self._data_router.workflow_input}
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

    def _execute_loop_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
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

                # Iterate over each item
                for iteration, item in enumerate(items):
                    if iteration >= max_iterations:
                        break

                    # Inject current item into data router
                    self._data_router.store_output(f"{node_id}_current_item", item)

                    try:
                        # Execute loop body with current item available
                        results = self._run_loop_body(loop_body, len(iteration_results))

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
                results = self._run_loop_body(loop_body, len(iteration_results))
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
        except Exception as e:
            raise LoopExecutionError(
                node_id=node_id,
                iteration=iteration,
                max_iterations=max_iterations,
                reason=str(e),
                workflow_id=self._workflow_id,
            ) from e

    def _run_loop_body(self, loop_body: List[str], iteration: int) -> List[NodeExecutionResult]:
        """Run one loop iteration; the status logger records the (0-based) iteration."""
        assert self._group_executor is not None
        token = current_loop_iteration.set(iteration)
        try:
            return cast(List[NodeExecutionResult], self._group_executor(loop_body, "sequential"))
        finally:
            current_loop_iteration.reset(token)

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

    def _execute_switch_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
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

        # Evaluate the switch field to get the value
        switch_value = self._evaluate_switch_field(switch_field, node_id)

        # Convert switch value to string for case matching
        switch_value_str = str(switch_value) if switch_value is not None else None

        # Find matching case
        target_node_id = None
        matched_case = None

        if switch_value_str is not None and switch_value_str in cases:
            target_node_id = cases[switch_value_str]
            matched_case = switch_value_str
        elif default_case:
            target_node_id = default_case
            matched_case = "default"

        if not target_node_id:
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

        # Execute the target branch
        if not self._node_executor_callback:
            raise NodeExecutionError(
                node_id=node_id,
                node_type="switch",
                original_error=ValueError("Node executor callback not configured"),
                workflow_id=self._workflow_id,
            )

        branch_result = self._node_executor_callback({"node_id": target_node_id})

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
