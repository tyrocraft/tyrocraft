"""Node Executor for Workflow Engine.

This module provides node execution functionality for workflow nodes.
"""
import importlib
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .agent_component import AgentComponent
from .schema_resolver import SchemaResolver
from .data_router import DataRouter
from .result_aggregator import ResultAggregator
from .workflow_exceptions import (
    NodeExecutionError,
    ConditionEvaluationError,
    LoopExecutionError,
)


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
        llm_client: Any,
        data_router: DataRouter,
        result_aggregator: Optional[ResultAggregator] = None,
        workflow_id: Optional[str] = None,
        global_config: Optional[Dict[str, Any]] = None,
        inherited_constraints: Optional[Dict[str, Any]] = None,
        hooks: Optional[Dict[str, str]] = None,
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
        """
        self._schema_resolver = schema_resolver
        self._llm_client = llm_client
        self._data_router = data_router
        self._result_aggregator = result_aggregator or ResultAggregator(workflow_id)
        self._workflow_id = workflow_id
        self._global_config = global_config or {}
        self._inherited_constraints = inherited_constraints or {}
        self._hooks = hooks or {}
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
        Applies error handling strategy if configured.

        Args:
            node: Node definition dictionary
        Returns:
            NodeExecutionResult with output or error
        Raises:
            NodeExecutionError: If execution fails
        """
        node_id = node.get("node_id", "unknown")
        node_type = node.get("node_type", "task")

        # Get error handling configuration (node-level overrides global)
        error_handling = self._get_error_handling_config(node)
        strategy = error_handling.get("strategy", "retry")

        # Call on_node_start hook
        self._call_hook("on_node_start", {
            "node_id": node_id,
            "node_type": node_type,
            "workflow_id": self._workflow_id,
            "timestamp": time.time(),
        })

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

        return error_handling

    def _execute_with_retry(self, node: Dict[str, Any], error_handling: Dict[str, Any]) -> NodeExecutionResult:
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
        max_retries = error_handling.get("max_retries", 3)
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
                self._call_hook("on_node_complete", {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "output": result.output,
                    "execution_time_ms": elapsed_ms,
                    "success": result.success,
                    "timestamp": time.time(),
                })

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
        self._call_hook("on_node_error", {
            "node_id": node_id,
            "node_type": node_type,
            "workflow_id": self._workflow_id,
            "error": str(last_error),
            "error_type": type(last_error).__name__,
            "execution_time_ms": elapsed_ms,
            "timestamp": time.time(),
        })

        if isinstance(last_error, NodeExecutionError):
            raise last_error
        else:
            raise NodeExecutionError(
                node_id=node_id,
                node_type=node_type,
                original_error=last_error,
                workflow_id=self._workflow_id,
                attempts=max_retries,
            )

    def _execute_with_skip(self, node: Dict[str, Any], error_handling: Dict[str, Any]) -> NodeExecutionResult:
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
            self._call_hook("on_node_complete", {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "output": result.output,
                "execution_time_ms": elapsed_ms,
                "success": result.success,
                "timestamp": time.time(),
            })

            return result
        except Exception as e:
            # Skip the error and continue
            elapsed_ms = (time.time() - start_time) * 1000

            # Call on_node_complete (not on_node_error since we're skipping)
            self._call_hook("on_node_complete", {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "output": {},
                "execution_time_ms": elapsed_ms,
                "success": True,
                "timestamp": time.time(),
            })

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

    def _execute_with_fallback(self, node: Dict[str, Any], error_handling: Dict[str, Any]) -> NodeExecutionResult:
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
            self._call_hook("on_node_complete", {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "output": result.output,
                "execution_time_ms": elapsed_ms,
                "success": result.success,
                "timestamp": time.time(),
            })

            return result
        except Exception as e:
            # Execute fallback node
            fallback_node_id = error_handling.get("fallback_node")
            if not fallback_node_id:
                # No fallback configured, raise the error
                elapsed_ms = (time.time() - start_time) * 1000

                # Call on_node_error hook
                self._call_hook("on_node_error", {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "error": str(e),
                    "error_type": type(e).__name__,
                    "execution_time_ms": elapsed_ms,
                    "timestamp": time.time(),
                })

                if isinstance(e, NodeExecutionError):
                    raise
                else:
                    raise NodeExecutionError(
                        node_id=node_id,
                        node_type=node_type,
                        original_error=e,
                        workflow_id=self._workflow_id,
                    )

            if not self._node_executor_callback:
                elapsed_ms = (time.time() - start_time) * 1000

                # Call on_node_error hook
                self._call_hook("on_node_error", {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "error": "Node executor callback not configured",
                    "error_type": "ValueError",
                    "execution_time_ms": elapsed_ms,
                    "timestamp": time.time(),
                })

                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=ValueError("Node executor callback not configured for fallback"),
                    workflow_id=self._workflow_id,
                )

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
                self._call_hook("on_node_complete", {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "output": result.output,
                    "execution_time_ms": elapsed_ms,
                    "success": result.success,
                    "timestamp": time.time(),
                })

                return result
            except Exception as fallback_error:
                elapsed_ms = (time.time() - start_time) * 1000

                # Call on_node_error hook
                self._call_hook("on_node_error", {
                    "node_id": node_id,
                    "node_type": node_type,
                    "workflow_id": self._workflow_id,
                    "error": str(fallback_error),
                    "error_type": type(fallback_error).__name__,
                    "execution_time_ms": elapsed_ms,
                    "timestamp": time.time(),
                })

                # Both primary and fallback failed
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=Exception(
                        f"Primary execution failed: {e}. Fallback execution also failed: {fallback_error}"
                    ),
                    workflow_id=self._workflow_id,
                )

    def _execute_with_escalate(self, node: Dict[str, Any], error_handling: Dict[str, Any]) -> NodeExecutionResult:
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
            self._call_hook("on_node_complete", {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "output": result.output,
                "execution_time_ms": elapsed_ms,
                "success": result.success,
                "timestamp": time.time(),
            })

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
                    handler_func({
                        "node_id": node_id,
                        "node_type": node_type,
                        "workflow_id": self._workflow_id,
                        "error": str(e),
                        "error_type": type(e).__name__,
                        "timestamp": time.time(),
                    })
                except Exception as handler_error:
                    print(f"Warning: Escalation handler '{escalation_handler}' failed: {handler_error}")

            elapsed_ms = (time.time() - start_time) * 1000

            # Call on_node_error hook
            self._call_hook("on_node_error", {
                "node_id": node_id,
                "node_type": node_type,
                "workflow_id": self._workflow_id,
                "error": str(e),
                "error_type": type(e).__name__,
                "execution_time_ms": elapsed_ms,
                "timestamp": time.time(),
            })

            # Always raise the error after escalation
            if isinstance(e, NodeExecutionError):
                raise
            else:
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type=node_type,
                    original_error=e,
                    workflow_id=self._workflow_id,
                )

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
                )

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

    def _execute_task_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a task node using AgentComponent.

        Args:
            node: Task node definition
        Returns:
            NodeExecutionResult with LLM output
        """
        node_id = node.get("node_id", "unknown")
        agent_config = node.get("agent_component", {}).copy()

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

        # Resolve schemas and prompts
        resolved_config = self._schema_resolver.resolve_agent_component_config(
            agent_config, node_id
        )
        # Get input data from router
        input_mapping = node.get("input_mapping", {})
        input_data = self._data_router.route_input(input_mapping, node_id)
        # Create AgentComponent
        max_retries = resolved_config.get("max_retries", 3)
        component = AgentComponent(
            input_schema=resolved_config["input_schema"],
            output_schema=resolved_config["output_schema"],
            system_prompt=resolved_config["system_prompt"],
            llm_client=self._llm_client,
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
        execution_strategy = node.get("group_execution_strategy", "sequential")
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

        Supports simple expressions like:
        - "node_id.output.field == value"
        - "workflow_input.field > 10"
        - "node_id.output.success"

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
            # Simple pattern matching for common conditions
            # Pattern: path operator value
            match = re.match(r"^\s*(\S+)\s*(==|!=|>|>=|<|<=)\s*(.+?)\s*$", condition)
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
            )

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
            return left == right
        elif operator == "!=":
            return left != right
        elif operator == ">":
            return left > right
        elif operator == ">=":
            return left >= right
        elif operator == "<":
            return left < right
        elif operator == "<=":
            return left <= right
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
                items = self._resolve_condition_path(
                    iterate_over, self._build_condition_context()
                )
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
                        results = self._group_executor(loop_body, "sequential")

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
                    condition = loop_config.get("condition", "")
                    if self._evaluate_condition(condition, node_id):
                        break
                # Execute loop body
                results = self._group_executor(loop_body, "sequential")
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
        aggregated = self._result_aggregator.aggregate(
            results, strategy, aggregation_config
        )
        return NodeExecutionResult(
            node_id=node_id,
            node_type="aggregator",
            output=aggregated,
            success=True,
            metadata={"strategy": strategy, "source_count": len(results)},
        )
