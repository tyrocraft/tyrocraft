"""Core infrastructure for agent-builder framework.

This package provides the foundational components for building LLM-based agents:
- SchemaManager: Load, resolve, and validate JSON schemas
- Prompt loading utilities: Load and render prompt templates
- BaseLLMComponent: Abstract base class for all agent components
- NoSQLEngine: Generic NoSQL database interface
- TinyDBEngine: TinyDB implementation of NoSQL engine
- ModelRegistry: Registry for storing and querying model metadata
- UniversalWorkflowExecutor: Execute workflow definitions
- ExecutionContext: Manage workflow execution state
"""

from .schema_manager import SchemaManager
from .base_component import (
    BaseLLMComponent,
    InputValidationError,
    OutputValidationError,
    LLMError
)
from .nosql_engine import NoSQLEngine, TinyDBEngine
from .model_registry import ModelRegistry
from .execution_context import (
    ExecutionContext,
    ExecutionStatus,
    ExecutionMode,
    SubtaskResult,
    WorkflowResult,
    DependencyGraph
)
from .universal_executor import (
    UniversalWorkflowExecutor,
    WorkflowExecutionError,
    DependencyResolutionError,
    ComponentInstantiationError,
    TokenBudgetExceededError,
    register_component
)
from .logging_utils import (
    StructuredLogger,
    LogContext,
    create_execution_logger,
    timed_operation,
    log_execution
)
from . import prompt_loader

__all__ = [
    # Schema Management
    'SchemaManager',
    # Base Component
    'BaseLLMComponent',
    'InputValidationError',
    'OutputValidationError',
    'LLMError',
    # NoSQL Engine
    'NoSQLEngine',
    'TinyDBEngine',
    # Model Registry
    'ModelRegistry',
    # Prompt Loader
    'prompt_loader',
    # Execution Context
    'ExecutionContext',
    'ExecutionStatus',
    'ExecutionMode',
    'SubtaskResult',
    'WorkflowResult',
    'DependencyGraph',
    # Universal Executor
    'UniversalWorkflowExecutor',
    'WorkflowExecutionError',
    'DependencyResolutionError',
    'ComponentInstantiationError',
    'TokenBudgetExceededError',
    'register_component',
    # Logging
    'StructuredLogger',
    'LogContext',
    'create_execution_logger',
    'timed_operation',
    'log_execution'
]
