"""Core infrastructure for agent-builder framework.

This package provides the foundational components for building LLM-based agents:
- SchemaLoader: Load JSON schemas from directory and resolve references
- SchemaValidator: Validate data and extract schema constraints
- SchemaComparator: Compare schemas to find shared elements
- SchemaGuidance: Generate human-readable schema guidance
- Prompt loading utilities: Load and render prompt templates
- BaseLLMComponent: Abstract base class for all agent components
- LLMComponent: Runtime-configurable LLM component
- PrebuiltLLMComponent: File-based LLM component with schema/prompt loading
- NoSQLEngine: Generic NoSQL database interface
- TinyDBEngine: TinyDB implementation of NoSQL engine
- ModelRegistry: Registry for storing and querying model metadata
- WorkflowEngine: Workflow orchestration engine for agent workflows

"""



from .schema_loader import SchemaLoader

from .schema_validator import SchemaValidator

from .schema_comparator import SchemaComparator

from .schema_guidance import SchemaGuidance

from .core_exceptions import (

    InputValidationError,

    OutputValidationError,

    LLMError

)

from .agent_component import AgentComponent

from .prebuilt_agent_component import PrebuiltAgentComponent

from .nosql_engine import NoSQLEngine, TinyDBEngine

from .model_registry import ModelRegistry

from .prompt_loader import PromptLoader



# Workflow engine components

from .workflow_exceptions import (

    WorkflowError,

    WorkflowValidationError,

    WorkflowSchemaResolutionError,

    DependencyCycleError,

    NodeNotFoundError,

    DataRoutingError,

    NodeExecutionError,

    AggregationError,

    WorkflowTimeoutError,

    ConditionEvaluationError,

    LoopExecutionError

)

from .workflow_validator import WorkflowValidator

from .dependency_graph import DependencyGraph

from .schema_resolver import SchemaResolver

from .data_router import DataRouter

from .result_aggregator import ResultAggregator

from .node_executor import NodeExecutor, NodeExecutionResult

from .workflow_engine import WorkflowEngine, WorkflowExecutionResult



__all__ = [

    # Schema management

    'SchemaLoader',

    'SchemaValidator',

    'SchemaComparator',

    'SchemaGuidance',

    # Agent components

    'AgentComponent',

    'PrebuiltAgentComponent',

    # Core exceptions

    'InputValidationError',

    'OutputValidationError',

    'LLMError',

    # Storage

    'NoSQLEngine',

    'TinyDBEngine',

    'ModelRegistry',

    # Prompts

    'PromptLoader',

    # Workflow engine

    'WorkflowEngine',

    'WorkflowExecutionResult',

    'WorkflowValidator',

    'DependencyGraph',

    'SchemaResolver',

    'DataRouter',

    'ResultAggregator',

    'NodeExecutor',

    'NodeExecutionResult',

    # Workflow exceptions

    'WorkflowError',

    'WorkflowValidationError',

    'WorkflowSchemaResolutionError',

    'DependencyCycleError',

    'NodeNotFoundError',

    'DataRoutingError',

    'NodeExecutionError',

    'AggregationError',

    'WorkflowTimeoutError',

    'ConditionEvaluationError',

    'LoopExecutionError'
]
