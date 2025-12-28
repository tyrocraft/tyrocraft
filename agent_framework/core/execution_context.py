"""Execution context for Universal Workflow Executor.

This module provides dataclasses for managing workflow execution state,
including context passing between subtasks, result storage, and execution metadata.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Set
from uuid import uuid4


class ExecutionStatus(Enum):
    """Status of a subtask or workflow execution."""
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class ExecutionMode(Enum):
    """Execution mode for workflow subtasks."""
    SEQUENTIAL = "sequential"
    PARALLEL = "parallel"
    DAG = "dag"


@dataclass
class SubtaskResult:
    """Result of a single subtask execution."""
    subtask_id: str
    status: ExecutionStatus
    output: Optional[Dict[str, Any]] = None
    error: Optional[Dict[str, Any]] = None
    attempts: int = 1
    execution_time_ms: int = 0
    tokens_used: int = 0
    confidence: float = 1.0
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert result to dictionary for JSON serialization."""
        return {
            "subtask_id": self.subtask_id,
            "status": self.status.value,
            "output": self.output,
            "error": self.error,
            "metadata": {
                "attempts": self.attempts,
                "execution_time_ms": self.execution_time_ms,
                "tokens_used": self.tokens_used,
                "confidence": self.confidence,
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            }
        }


@dataclass
class ExecutionContext:
    """Context for workflow execution, passed between subtasks.

    This context maintains the state of a workflow execution including:
    - Workflow input data
    - Results from completed subtasks
    - Execution metadata and configuration
    - Current recursion state
    """

    # Workflow identification
    execution_id: str = field(default_factory=lambda: str(uuid4()))
    workflow_id: str = ""
    workflow_name: str = ""

    # Input and results storage
    workflow_input: Dict[str, Any] = field(default_factory=dict)
    results: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    subtask_results: Dict[str, SubtaskResult] = field(default_factory=dict)

    # Execution state
    current_subtask_id: Optional[str] = None
    completed_subtasks: Set[str] = field(default_factory=set)
    failed_subtasks: Set[str] = field(default_factory=set)
    skipped_subtasks: Set[str] = field(default_factory=set)

    # Recursion state
    recursion_depth: int = 0
    max_recursion_depth: int = 5
    iteration_count: int = 0
    max_iterations: int = 50
    current_item: Optional[Any] = None
    current_item_index: int = 0

    # Token tracking
    total_tokens_used: int = 0
    token_budget: int = 20000

    # Timing
    started_at: Optional[datetime] = None
    timeout_at: Optional[datetime] = None

    # Parent context for recursive calls
    parent_context: Optional["ExecutionContext"] = None

    def get_data_at_path(self, jsonpath: str) -> Any:
        """Resolve a JSONPath expression against context data.

        Supports patterns:
        - $.workflow_input.field
        - $.results.subtask_id.field
        - $.current.field (for recursion)

        Args:
            jsonpath: JSONPath expression to resolve

        Returns:
            The value at the path, or None if not found
        """
        if not jsonpath.startswith("$."):
            return None

        path = jsonpath[2:]  # Remove "$."
        parts = path.split(".")

        if not parts:
            return None

        root = parts[0]
        remaining = parts[1:] if len(parts) > 1 else []

        # Get root object
        if root == "workflow_input":
            current = self.workflow_input
        elif root == "results":
            current = self.results
        elif root == "current":
            current = {"item": self.current_item, "index": self.current_item_index}
        else:
            return None

        # Navigate path
        for part in remaining:
            if current is None:
                return None

            # Handle array indexing like [0] or [*]
            if "[" in part and part.endswith("]"):
                key = part[:part.index("[")]
                index_str = part[part.index("[")+1:-1]

                if key:
                    current = current.get(key) if isinstance(current, dict) else None

                if current is None:
                    return None

                if index_str == "*":
                    # Return all items
                    current = list(current) if hasattr(current, "__iter__") else None
                else:
                    try:
                        index = int(index_str)
                        current = current[index] if hasattr(current, "__getitem__") else None
                    except (ValueError, IndexError):
                        return None
            else:
                # Regular key access
                if isinstance(current, dict):
                    current = current.get(part)
                else:
                    return None

        return current

    def set_result(self, subtask_id: str, output: Dict[str, Any]) -> None:
        """Store subtask result in context.

        Args:
            subtask_id: ID of the completed subtask
            output: Output data from the subtask
        """
        self.results[subtask_id] = output
        self.completed_subtasks.add(subtask_id)

    def mark_failed(self, subtask_id: str, error: Dict[str, Any]) -> None:
        """Mark a subtask as failed.

        Args:
            subtask_id: ID of the failed subtask
            error: Error information
        """
        self.failed_subtasks.add(subtask_id)
        self.results[subtask_id] = {"_error": error}

    def mark_skipped(self, subtask_id: str, reason: str) -> None:
        """Mark a subtask as skipped.

        Args:
            subtask_id: ID of the skipped subtask
            reason: Reason for skipping
        """
        self.skipped_subtasks.add(subtask_id)
        self.results[subtask_id] = {"_skipped": True, "_reason": reason}

    def is_complete(self, subtask_id: str) -> bool:
        """Check if a subtask has completed (success, failure, or skip).

        Args:
            subtask_id: ID of the subtask to check

        Returns:
            True if subtask has completed
        """
        return (
            subtask_id in self.completed_subtasks or
            subtask_id in self.failed_subtasks or
            subtask_id in self.skipped_subtasks
        )

    def can_execute(self, subtask_id: str, dependencies: List[str]) -> bool:
        """Check if a subtask's dependencies are satisfied.

        Args:
            subtask_id: ID of the subtask to check
            dependencies: List of subtask IDs this depends on

        Returns:
            True if all dependencies are satisfied
        """
        if self.is_complete(subtask_id):
            return False

        return all(self.is_complete(dep) for dep in dependencies)

    def has_budget(self, estimated_tokens: int = 0) -> bool:
        """Check if token budget allows more execution.

        Args:
            estimated_tokens: Additional tokens to be used

        Returns:
            True if within budget
        """
        return (self.total_tokens_used + estimated_tokens) <= self.token_budget

    def add_tokens(self, tokens: int) -> None:
        """Add tokens to the usage counter.

        Args:
            tokens: Number of tokens used
        """
        self.total_tokens_used += tokens

    def create_child_context(self, item: Any, index: int) -> "ExecutionContext":
        """Create a child context for recursive execution.

        Args:
            item: Current item being processed
            index: Index of the item

        Returns:
            New ExecutionContext for recursive call
        """
        return ExecutionContext(
            execution_id=f"{self.execution_id}-{index}",
            workflow_id=self.workflow_id,
            workflow_name=self.workflow_name,
            workflow_input=self.workflow_input,
            results=self.results.copy(),
            recursion_depth=self.recursion_depth + 1,
            max_recursion_depth=self.max_recursion_depth,
            iteration_count=self.iteration_count,
            max_iterations=self.max_iterations,
            current_item=item,
            current_item_index=index,
            total_tokens_used=self.total_tokens_used,
            token_budget=self.token_budget,
            started_at=self.started_at,
            timeout_at=self.timeout_at,
            parent_context=self
        )

    def merge_child_results(self, child: "ExecutionContext") -> None:
        """Merge results from a child context.

        Args:
            child: Child context to merge from
        """
        self.total_tokens_used = child.total_tokens_used
        self.iteration_count = child.iteration_count
        # Results are merged by reference, so no need to copy

    def to_dict(self) -> Dict[str, Any]:
        """Convert context to dictionary for serialization."""
        return {
            "execution_id": self.execution_id,
            "workflow_id": self.workflow_id,
            "workflow_name": self.workflow_name,
            "workflow_input": self.workflow_input,
            "results": self.results,
            "completed_subtasks": list(self.completed_subtasks),
            "failed_subtasks": list(self.failed_subtasks),
            "skipped_subtasks": list(self.skipped_subtasks),
            "recursion_depth": self.recursion_depth,
            "iteration_count": self.iteration_count,
            "total_tokens_used": self.total_tokens_used,
            "started_at": self.started_at.isoformat() if self.started_at else None,
        }


@dataclass
class WorkflowResult:
    """Final result of a complete workflow execution."""

    execution_id: str
    workflow_id: str
    status: ExecutionStatus
    output: Optional[Dict[str, Any]] = None
    subtask_results: Dict[str, SubtaskResult] = field(default_factory=dict)
    total_tokens_used: int = 0
    execution_time_ms: int = 0
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert result to dictionary for JSON serialization."""
        return {
            "execution_id": self.execution_id,
            "workflow_id": self.workflow_id,
            "status": self.status.value,
            "output": self.output,
            "subtask_results": {
                k: v.to_dict() for k, v in self.subtask_results.items()
            },
            "metadata": {
                "total_tokens_used": self.total_tokens_used,
                "execution_time_ms": self.execution_time_ms,
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            },
            "error": self.error
        }


@dataclass
class DependencyGraph:
    """Represents the dependency graph of subtasks for DAG execution."""

    nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    edges: Dict[str, List[str]] = field(default_factory=dict)
    reverse_edges: Dict[str, List[str]] = field(default_factory=dict)

    def add_node(self, subtask_id: str, subtask_def: Dict[str, Any]) -> None:
        """Add a subtask node to the graph."""
        self.nodes[subtask_id] = subtask_def
        if subtask_id not in self.edges:
            self.edges[subtask_id] = []
        if subtask_id not in self.reverse_edges:
            self.reverse_edges[subtask_id] = []

    def add_edge(self, from_id: str, to_id: str) -> None:
        """Add a dependency edge (from depends on to)."""
        if from_id not in self.edges:
            self.edges[from_id] = []
        if to_id not in self.reverse_edges:
            self.reverse_edges[to_id] = []

        if to_id not in self.edges[from_id]:
            self.edges[from_id].append(to_id)
        if from_id not in self.reverse_edges[to_id]:
            self.reverse_edges[to_id].append(from_id)

    def get_dependencies(self, subtask_id: str) -> List[str]:
        """Get subtasks that this subtask depends on."""
        return self.edges.get(subtask_id, [])

    def get_dependents(self, subtask_id: str) -> List[str]:
        """Get subtasks that depend on this subtask."""
        return self.reverse_edges.get(subtask_id, [])

    def get_roots(self) -> List[str]:
        """Get subtasks with no dependencies."""
        return [
            node_id for node_id, deps in self.edges.items()
            if not deps
        ]

    def topological_sort(self) -> List[str]:
        """Return subtask IDs in topological order.

        Raises:
            ValueError: If graph contains a cycle
        """
        in_degree = {node: len(self.edges.get(node, [])) for node in self.nodes}
        queue = [node for node, degree in in_degree.items() if degree == 0]
        result = []

        while queue:
            node = queue.pop(0)
            result.append(node)

            for dependent in self.reverse_edges.get(node, []):
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    queue.append(dependent)

        if len(result) != len(self.nodes):
            raise ValueError("Workflow contains circular dependencies")

        return result

    def get_parallel_groups(self) -> List[List[str]]:
        """Get groups of subtasks that can execute in parallel.

        Returns:
            List of lists, where each inner list contains subtask IDs
            that can run concurrently.
        """
        sorted_nodes = self.topological_sort()
        completed: Set[str] = set()
        groups: List[List[str]] = []

        while len(completed) < len(sorted_nodes):
            # Find all nodes whose dependencies are complete
            ready = []
            for node in sorted_nodes:
                if node in completed:
                    continue
                deps = self.edges.get(node, [])
                if all(d in completed for d in deps):
                    ready.append(node)

            if not ready:
                break  # Should not happen if topological sort is correct

            groups.append(ready)
            completed.update(ready)

        return groups
