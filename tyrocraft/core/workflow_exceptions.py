"""Exceptions of the workflow engine.

This module provides custom exceptions for workflow execution errors.
"""

from typing import Any, Dict, List, Optional


class WorkflowError(Exception):
    """Base exception for all workflow-related errors."""

    def __init__(self, message: str, workflow_id: Optional[str] = None):
        self.workflow_id = workflow_id

        super().__init__(message)


class WorkflowValidationError(WorkflowError):
    """Raised when workflow definition fails schema validation."""

    def __init__(
        self,
        errors: List[str],
        workflow_id: Optional[str] = None,
        workflow_definition: Optional[Dict[str, Any]] = None,
    ):
        self.errors = errors
        self.workflow_definition = workflow_definition

        message = (
            "Workflow validation failed"
            + (f" for '{workflow_id}'" if workflow_id else "")
            + ":\n"
            + "\n".join(f"  - {e}" for e in errors)
        )

        super().__init__(message, workflow_id)


class WorkflowSchemaResolutionError(WorkflowError):
    """Raised when schema or prompt source cannot be resolved."""

    def __init__(
        self,
        source_type: str,
        source_path: str,
        node_id: Optional[str] = None,
        original_error: Optional[Exception] = None,
    ):
        self.source_type = source_type
        self.source_path = source_path
        self.node_id = node_id
        self.original_error = original_error

        message = (
            f"Failed to resolve {source_type} source '{source_path}'"
            + (f" for node '{node_id}'" if node_id else "")
            + (f": {original_error}" if original_error else "")
        )

        super().__init__(message)


class DependencyCycleError(WorkflowError):
    """Raised when a circular dependency is detected in the workflow."""

    def __init__(self, cycle_nodes: List[str], workflow_id: Optional[str] = None):
        self.cycle_nodes = cycle_nodes
        cycle_path = " -> ".join(cycle_nodes)

        message = f"Circular dependency detected: {cycle_path}"

        super().__init__(message, workflow_id)


class NodeNotFoundError(WorkflowError):
    """Raised when a referenced node does not exist."""

    def __init__(
        self,
        node_id: str,
        referenced_by: Optional[str] = None,
        workflow_id: Optional[str] = None,
    ):
        self.node_id = node_id
        self.referenced_by = referenced_by

        message = f"Node '{node_id}' not found"

        if referenced_by:
            message += f" (referenced by '{referenced_by}')"

        super().__init__(message, workflow_id)


class DataRoutingError(WorkflowError):
    """Raised when data cannot be routed according to input/output mappings."""

    def __init__(
        self,
        field_name: str,
        source_path: str,
        node_id: str,
        reason: str,
        workflow_id: Optional[str] = None,
    ):
        self.field_name = field_name
        self.source_path = source_path
        self.node_id = node_id
        self.reason = reason

        message = (
            f"Failed to route data for field '{field_name}' in node '{node_id}': "
            f"source '{source_path}' - {reason}"
        )

        super().__init__(message, workflow_id)


class NodeExecutionError(WorkflowError):
    """Raised when a node fails to execute."""

    def __init__(
        self,
        node_id: str,
        node_type: str,
        original_error: Exception,
        workflow_id: Optional[str] = None,
        attempts: int = 0,
    ):
        self.node_id = node_id
        self.node_type = node_type
        self.original_error = original_error
        self.attempts = attempts
        self.rejected = False  # a person chose to fail the node (see is_rejection)

        message = (
            f"Node '{node_id}' ({node_type}) execution failed"
            + (f" after {attempts} attempts" if attempts > 0 else "")
            + f": {original_error}"
        )

        super().__init__(message, workflow_id)


def root_cause(error: BaseException) -> BaseException:
    """The error a node failure started with, unwrapping :class:`NodeExecutionError` (nested too)."""
    seen = set()
    while isinstance(error, NodeExecutionError) and id(error) not in seen:
        seen.add(id(error))
        error = error.original_error
    return error


class RejectedError(Exception):
    """A person rejected at a human node (an action with the outcome ``fail``)."""

    rejected = True


def is_rejection(error: Optional[BaseException]) -> bool:
    """Whether ``error`` comes from a person's decision, which no node around it retries.

    Looks for an error marked ``rejected`` in what ``error`` wraps: the original errors of
    :class:`NodeExecutionError` and the explicit causes (``raise ... from``).
    """
    seen = set()
    pending = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        if getattr(current, "rejected", False):
            return True
        seen.add(id(current))
        pending += [getattr(current, "original_error", None), current.__cause__]
    return False


class AggregationError(WorkflowError):
    """Raised when result aggregation fails."""

    def __init__(
        self,
        strategy: str,
        source_nodes: List[str],
        reason: str,
        workflow_id: Optional[str] = None,
    ):
        self.strategy = strategy
        self.source_nodes = source_nodes
        self.reason = reason

        message = (
            f"Aggregation with strategy '{strategy}' failed for nodes {source_nodes}: {reason}"
        )

        super().__init__(message, workflow_id)


class WorkflowTimeoutError(WorkflowError):
    """Raised when workflow execution exceeds timeout."""

    def __init__(
        self,
        timeout_seconds: float,
        workflow_id: Optional[str] = None,
        current_node: Optional[str] = None,
    ):
        self.timeout_seconds = timeout_seconds
        self.current_node = current_node

        message = f"Workflow execution timed out after {timeout_seconds}s"

        if current_node:
            message += f" (stuck on node '{current_node}')"

        super().__init__(message, workflow_id)


class WorkflowCancelledError(WorkflowError):
    """Raised when a run is cancelled (see ``EscalationStore.cancel_run``).

    Checked before each node starts and while a node waits for a person; the
    run's in-flight LLM requests and tool calls are aborted and raise it.
    """

    def __init__(self, workflow_id: Optional[str] = None, cancelled_by: Optional[str] = None):
        self.cancelled_by = cancelled_by
        super().__init__(f"Cancelled by {cancelled_by or 'unknown'}", workflow_id)


class TokenBudgetExhaustedError(WorkflowError):
    """Raised when the token budget (``inherited_constraints.token_budget``) is used up.

    The engine then starts no further nodes and returns the results so far.
    """

    def __init__(
        self,
        budget: int,
        tokens_used: int,
        node_id: str,
        workflow_id: Optional[str] = None,
    ):
        self.budget = budget
        self.tokens_used = tokens_used
        self.node_id = node_id

        message = (
            f"Token budget of {budget} tokens exhausted ({tokens_used} used) "
            f"before node '{node_id}' started; nodes not yet started were not run"
        )

        super().__init__(message, workflow_id)


class ConditionEvaluationError(WorkflowError):
    """Raised when a conditional expression cannot be evaluated."""

    def __init__(
        self,
        condition: str,
        node_id: str,
        reason: str,
        workflow_id: Optional[str] = None,
    ):
        self.condition = condition
        self.node_id = node_id
        self.reason = reason

        message = f"Failed to evaluate condition '{condition}' for node '{node_id}': {reason}"
        super().__init__(message, workflow_id)


class LoopExecutionError(WorkflowError):
    """Raised when loop execution fails or exceeds limits."""

    def __init__(
        self,
        node_id: str,
        iteration: int,
        max_iterations: int,
        reason: str,
        workflow_id: Optional[str] = None,
    ):
        self.node_id = node_id
        self.iteration = iteration
        self.max_iterations = max_iterations
        self.reason = reason

        message = (
            f"Loop node '{node_id}' failed at iteration {iteration}/{max_iterations}: {reason}"
        )
        super().__init__(message, workflow_id)
