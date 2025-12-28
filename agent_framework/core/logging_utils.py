"""Structured logging utilities for Universal Workflow Executor.

This module provides:
- Structured logging with context propagation
- Decorator-based execution tracing
- Performance timing utilities
- Log formatters for workflow execution
"""

import functools
import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, TypeVar, Union

# Type variable for generic decorators
F = TypeVar("F", bound=Callable[..., Any])


@dataclass
class LogContext:
    """Context for structured logging with automatic propagation."""

    execution_id: str = ""
    workflow_id: str = ""
    subtask_id: str = ""
    component_name: str = ""
    recursion_depth: int = 0
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert context to dictionary for log records."""
        result = {
            "execution_id": self.execution_id,
            "workflow_id": self.workflow_id,
        }
        if self.subtask_id:
            result["subtask_id"] = self.subtask_id
        if self.component_name:
            result["component_name"] = self.component_name
        if self.recursion_depth > 0:
            result["recursion_depth"] = self.recursion_depth
        result.update(self.extra)
        return result

    def with_subtask(self, subtask_id: str) -> "LogContext":
        """Create new context with subtask ID."""
        return LogContext(
            execution_id=self.execution_id,
            workflow_id=self.workflow_id,
            subtask_id=subtask_id,
            component_name=self.component_name,
            recursion_depth=self.recursion_depth,
            extra=self.extra.copy()
        )

    def with_component(self, component_name: str) -> "LogContext":
        """Create new context with component name."""
        return LogContext(
            execution_id=self.execution_id,
            workflow_id=self.workflow_id,
            subtask_id=self.subtask_id,
            component_name=component_name,
            recursion_depth=self.recursion_depth,
            extra=self.extra.copy()
        )


class StructuredLogger:
    """Logger with structured output and context propagation."""

    def __init__(
        self,
        name: str = "workflow_executor",
        level: int = logging.INFO,
        json_output: bool = False
    ):
        """Initialize structured logger.

        Args:
            name: Logger name
            level: Logging level
            json_output: If True, output JSON formatted logs
        """
        self.logger = logging.getLogger(name)
        self.logger.setLevel(level)
        self.json_output = json_output
        self._context: Optional[LogContext] = None

        # Add handler if none exists
        if not self.logger.handlers:
            handler = logging.StreamHandler()
            handler.setLevel(level)
            if json_output:
                handler.setFormatter(JsonLogFormatter())
            else:
                handler.setFormatter(WorkflowLogFormatter())
            self.logger.addHandler(handler)

    def set_context(self, context: LogContext) -> None:
        """Set the current logging context."""
        self._context = context

    def get_context(self) -> Optional[LogContext]:
        """Get the current logging context."""
        return self._context

    def _make_extra(self, **kwargs: Any) -> Dict[str, Any]:
        """Combine context with additional fields."""
        extra: Dict[str, Any] = {}
        if self._context:
            extra.update(self._context.to_dict())
        extra.update(kwargs)
        return {"structured": extra}

    def debug(self, msg: str, **kwargs: Any) -> None:
        """Log debug message with structured context."""
        self.logger.debug(msg, extra=self._make_extra(**kwargs))

    def info(self, msg: str, **kwargs: Any) -> None:
        """Log info message with structured context."""
        self.logger.info(msg, extra=self._make_extra(**kwargs))

    def warning(self, msg: str, **kwargs: Any) -> None:
        """Log warning message with structured context."""
        self.logger.warning(msg, extra=self._make_extra(**kwargs))

    def error(self, msg: str, **kwargs: Any) -> None:
        """Log error message with structured context."""
        self.logger.error(msg, extra=self._make_extra(**kwargs))

    def exception(self, msg: str, **kwargs: Any) -> None:
        """Log exception with traceback and structured context."""
        self.logger.exception(msg, extra=self._make_extra(**kwargs))

    # Event-specific logging methods
    def workflow_started(
        self,
        workflow_id: str,
        execution_id: str,
        subtask_count: int
    ) -> None:
        """Log workflow start event."""
        self.info(
            f"Workflow started: {workflow_id}",
            event="workflow_started",
            execution_id=execution_id,
            subtask_count=subtask_count
        )

    def workflow_completed(
        self,
        workflow_id: str,
        execution_id: str,
        status: str,
        execution_time_ms: int,
        tokens_used: int
    ) -> None:
        """Log workflow completion event."""
        level = self.info if status == "success" else self.error
        level(
            f"Workflow completed: {workflow_id} ({status})",
            event="workflow_completed",
            execution_id=execution_id,
            status=status,
            execution_time_ms=execution_time_ms,
            tokens_used=tokens_used
        )

    def subtask_started(
        self,
        subtask_id: str,
        component_name: str,
        attempt: int = 1
    ) -> None:
        """Log subtask start event."""
        self.info(
            f"Subtask started: {subtask_id}",
            event="subtask_started",
            subtask_id=subtask_id,
            component_name=component_name,
            attempt=attempt
        )

    def subtask_completed(
        self,
        subtask_id: str,
        status: str,
        execution_time_ms: int,
        tokens_used: int,
        confidence: float
    ) -> None:
        """Log subtask completion event."""
        level = self.info if status == "success" else self.error
        level(
            f"Subtask completed: {subtask_id} ({status})",
            event="subtask_completed",
            subtask_id=subtask_id,
            status=status,
            execution_time_ms=execution_time_ms,
            tokens_used=tokens_used,
            confidence=confidence
        )

    def subtask_retry(
        self,
        subtask_id: str,
        attempt: int,
        max_attempts: int,
        error: str
    ) -> None:
        """Log subtask retry event."""
        self.warning(
            f"Subtask retry: {subtask_id} (attempt {attempt}/{max_attempts})",
            event="subtask_retry",
            subtask_id=subtask_id,
            attempt=attempt,
            max_attempts=max_attempts,
            error=error
        )

    def dependency_resolved(
        self,
        subtask_id: str,
        dependency_id: str,
        data_size: int
    ) -> None:
        """Log dependency resolution event."""
        self.debug(
            f"Dependency resolved: {dependency_id} -> {subtask_id}",
            event="dependency_resolved",
            subtask_id=subtask_id,
            dependency_id=dependency_id,
            data_size=data_size
        )

    def parallel_group_started(
        self,
        group_id: str,
        subtask_ids: List[str]
    ) -> None:
        """Log parallel group start event."""
        self.info(
            f"Parallel group started: {group_id}",
            event="parallel_group_started",
            group_id=group_id,
            subtask_ids=subtask_ids,
            subtask_count=len(subtask_ids)
        )

    def recursion_started(
        self,
        subtask_id: str,
        item_count: int,
        depth: int
    ) -> None:
        """Log recursion start event."""
        self.info(
            f"Recursion started: {subtask_id} ({item_count} items at depth {depth})",
            event="recursion_started",
            subtask_id=subtask_id,
            item_count=item_count,
            depth=depth
        )

    def token_budget_warning(
        self,
        used: int,
        budget: int,
        percentage: float
    ) -> None:
        """Log token budget warning."""
        self.warning(
            f"Token budget at {percentage:.1f}%: {used}/{budget}",
            event="token_budget_warning",
            tokens_used=used,
            token_budget=budget,
            percentage=percentage
        )


class WorkflowLogFormatter(logging.Formatter):
    """Human-readable formatter for workflow logs."""

    def format(self, record: logging.LogRecord) -> str:
        """Format log record with workflow context."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        level = record.levelname

        # Build prefix with context
        prefix = f"{timestamp} [{level:8}]"

        structured = getattr(record, "structured", {})
        if structured:
            ctx_parts = []
            if structured.get("execution_id"):
                ctx_parts.append(f"exec={structured['execution_id'][:8]}")
            if structured.get("subtask_id"):
                ctx_parts.append(f"task={structured['subtask_id']}")
            if structured.get("component_name"):
                ctx_parts.append(f"comp={structured['component_name']}")
            if structured.get("recursion_depth", 0) > 0:
                ctx_parts.append(f"depth={structured['recursion_depth']}")

            if ctx_parts:
                prefix += f" [{' '.join(ctx_parts)}]"

        return f"{prefix} {record.getMessage()}"


class JsonLogFormatter(logging.Formatter):
    """JSON formatter for structured log output."""

    def format(self, record: logging.LogRecord) -> str:
        """Format log record as JSON."""
        log_data = {
            "timestamp": datetime.now().isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Add structured context
        structured = getattr(record, "structured", {})
        if structured:
            log_data.update(structured)

        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_data)


@contextmanager
def timed_operation(logger: StructuredLogger, operation_name: str, **context: Any):
    """Context manager for timing operations.

    Args:
        logger: Logger instance
        operation_name: Name of the operation being timed
        **context: Additional context fields

    Yields:
        TimingResult object that will be populated with duration

    Example:
        with timed_operation(logger, "llm_call", model="gpt-4") as timing:
            result = call_llm()
        print(f"LLM call took {timing.duration_ms}ms")
    """
    result = TimingResult()
    result.start()

    logger.debug(f"Starting: {operation_name}", operation=operation_name, **context)

    try:
        yield result
    except Exception as e:
        result.stop()
        logger.error(
            f"Failed: {operation_name} after {result.duration_ms}ms",
            operation=operation_name,
            duration_ms=result.duration_ms,
            error=str(e),
            **context
        )
        raise
    else:
        result.stop()
        logger.debug(
            f"Completed: {operation_name} in {result.duration_ms}ms",
            operation=operation_name,
            duration_ms=result.duration_ms,
            **context
        )


@dataclass
class TimingResult:
    """Result of a timed operation."""

    start_time: Optional[float] = None
    end_time: Optional[float] = None

    def start(self) -> None:
        """Record start time."""
        self.start_time = time.perf_counter()

    def stop(self) -> None:
        """Record end time."""
        self.end_time = time.perf_counter()

    @property
    def duration_ms(self) -> int:
        """Get duration in milliseconds."""
        if self.start_time is None or self.end_time is None:
            return 0
        return int((self.end_time - self.start_time) * 1000)


def log_execution(
    logger: Optional[StructuredLogger] = None,
    log_args: bool = False,
    log_result: bool = False,
    log_timing: bool = True
) -> Callable[[F], F]:
    """Decorator for logging function execution.

    Args:
        logger: Logger instance (uses default if None)
        log_args: Whether to log function arguments
        log_result: Whether to log function result
        log_timing: Whether to log execution timing

    Returns:
        Decorated function

    Example:
        @log_execution(log_timing=True)
        def process_data(data):
            ...
    """
    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            nonlocal logger
            if logger is None:
                logger = StructuredLogger()

            func_name = func.__qualname__
            log_context: Dict[str, Any] = {"function": func_name}

            if log_args:
                # Safely stringify args (avoid large objects)
                try:
                    log_context["args_count"] = len(args)
                    log_context["kwargs_keys"] = list(kwargs.keys())
                except Exception:
                    pass

            start_time = time.perf_counter() if log_timing else 0

            logger.debug(f"Calling {func_name}", **log_context)

            try:
                result = func(*args, **kwargs)

                if log_timing:
                    duration_ms = int((time.perf_counter() - start_time) * 1000)
                    log_context["duration_ms"] = duration_ms

                if log_result:
                    try:
                        log_context["result_type"] = type(result).__name__
                    except Exception:
                        pass

                logger.debug(f"Completed {func_name}", **log_context)
                return result

            except Exception as e:
                if log_timing:
                    duration_ms = int((time.perf_counter() - start_time) * 1000)
                    log_context["duration_ms"] = duration_ms

                log_context["error"] = str(e)
                logger.error(f"Failed {func_name}", **log_context)
                raise

        return wrapper  # type: ignore

    return decorator


def create_execution_logger(
    execution_id: str,
    workflow_id: str,
    level: int = logging.INFO,
    json_output: bool = False
) -> StructuredLogger:
    """Create a configured logger for workflow execution.

    Args:
        execution_id: Unique execution ID
        workflow_id: Workflow being executed
        level: Logging level
        json_output: Whether to output JSON

    Returns:
        Configured StructuredLogger instance
    """
    logger = StructuredLogger(
        name=f"workflow.{execution_id[:8]}",
        level=level,
        json_output=json_output
    )
    logger.set_context(LogContext(
        execution_id=execution_id,
        workflow_id=workflow_id
    ))
    return logger


# Default logger instance
_default_logger: Optional[StructuredLogger] = None


def get_default_logger() -> StructuredLogger:
    """Get or create the default logger instance."""
    global _default_logger
    if _default_logger is None:
        _default_logger = StructuredLogger()
    return _default_logger


def set_default_logger(logger: StructuredLogger) -> None:
    """Set the default logger instance."""
    global _default_logger
    _default_logger = logger
