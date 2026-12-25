"""Core: the workflow engine, LLM components, schema and prompt loaders, stores and run records.

This package provides the foundational components for building LLM-based agents:
- SchemaLoader: Load JSON schemas from directory and resolve references
- SchemaValidator: Validate data and extract schema constraints
- SchemaComparator: Compare schemas to find shared elements
- SchemaGuidance: Generate human-readable schema guidance
- Prompt loading utilities: Load and render prompt templates
- AgentComponent: Runtime-configurable, validated LLM component
- PrebuiltAgentComponent: File-based AgentComponent with schema/prompt loading
- NoSQLEngine: Generic NoSQL database interface
- TinyDBEngine: TinyDB implementation of NoSQL engine
- SQLiteEngine: SQLite implementation (JSON documents, indexes, WAL)
- open_store: Open a store by location with the engine it calls for
- AssetCatalog: Workflows, schemas, prompts and MCP configs, in a store or directories
- ModelRegistry: Registry for storing and querying model metadata
- WorkflowEngine: Workflow orchestration engine for agent workflows
  (e.g. ``WorkflowEngine(llm_client=client, default_model="my-served-model")``)
- NodeMemory: Agent memory, lessons from earlier node runs injected into the next run
- workflow_analytics: KPIs per workflow and node over the last runs, trends, marks of a run
- get_workflow_builder_definition: Meta-workflow for building agent workflows from task_clarifier output

``__all__`` is the public API, described in ``docs/guide/public-api.md``.
"""

import json
import warnings
from typing import TYPE_CHECKING, Any, Optional, cast

from .agent_component import AgentComponent, ChatCompletionsClient, ExecutionMetadata
from .agent_memory import LessonConflict, NodeMemory
from .assets import (
    Asset,
    AssetCatalog,
    AssetError,
    AssetNotFound,
    AssetReferenceError,
    DirectoryAssets,
    StoreAssets,
    bundled_assets,
    copy_assets,
)
from .bpmn import BpmnError, BpmnProcess, read_bpmn
from .checkpoints import CheckpointStore
from .contract_batches import join_contracts
from .core_exceptions import InputValidationError, LLMError, OutputValidationError
from .dependency_graph import execution_plan
from .escalations import (
    EscalationConflict,
    EscalationError,
    EscalationNotFound,
    EscalationStore,
    EscalationValidationError,
)
from .functions import FunctionContext, FunctionError
from .log_handler import StoreLogHandler, log_records
from .mcp_tools import MCPConfigError, MCPToolManager, ToolConnectionError, load_mcp_config
from .model_discovery import ModelDiscoveryError, discover_models
from .model_registry import ModelRegistry
from .node_executor import NodeExecutionResult
from .nosql_engine import (
    NoSQLEngine,
    SQLiteEngine,
    StoreNotEmpty,
    TinyDBEngine,
    copy_store,
    open_store,
)
from .prebuilt_agent_component import PrebuiltAgentComponent
from .prompt_loader import PromptLoader
from .schema_comparator import SchemaComparator
from .schema_guidance import SchemaGuidance
from .schema_loader import SchemaLoader, SchemaReferenceError
from .schema_utils import (
    build_field_path,
    extract_field_paths,
    get_field_schema_by_path,
    normalize_type,
    traverse_schema_properties,
)
from .schema_validator import SchemaValidator
from .status_logger import WorkflowStatusLogger
from .subworkflows import PREBUILT_WORKFLOWS_DIR
from .workflow_engine import WorkflowEngine, WorkflowExecutionResult

# Workflow engine components
from .workflow_exceptions import (
    AggregationError,
    ConditionEvaluationError,
    DataRoutingError,
    DependencyCycleError,
    LoopExecutionError,
    NodeExecutionError,
    NodeNotFoundError,
    TokenBudgetExhaustedError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowSchemaResolutionError,
    WorkflowTimeoutError,
    WorkflowValidationError,
)
from .workflow_validator import WorkflowValidator


def _load_workflow_builder_definition() -> dict:
    """Load the workflow builder definition from JSON file.

    Returns:
        dict: The workflow builder workflow definition ready for use with WorkflowEngine.
    """
    definition_path = PREBUILT_WORKFLOWS_DIR / "workflow_builder.json"
    with open(definition_path, encoding="utf-8") as f:
        return cast(dict, json.load(f))


# Lazy-loaded workflow builder definition
_workflow_builder_definition_cache: Optional[dict] = None


def get_workflow_builder_definition() -> dict:
    """Get the workflow builder workflow definition.

    This function returns the meta-workflow definition that transforms task_clarifier
    output into complete, executable agent workflows. The definition is cached after
    first load for efficiency.

    Returns:
        dict: The workflow builder workflow definition.

    Example:
        >>> from agent_framework.core import get_workflow_builder_definition, WorkflowEngine
        >>> definition = get_workflow_builder_definition()
        >>> engine = WorkflowEngine(llm_client=client)
        >>> result = engine.execute(definition, task_clarifier_output)
    """
    global _workflow_builder_definition_cache
    if _workflow_builder_definition_cache is None:
        _workflow_builder_definition_cache = _load_workflow_builder_definition()
    return _workflow_builder_definition_cache


if TYPE_CHECKING:
    from .analytics import analytics_overview, node_analysis, workflow_analytics, workflow_history

    WORKFLOW_BUILDER_DEFINITION: dict
else:  # hidden from type checkers, which would accept any name of a module with __getattr__

    def __getattr__(name: str) -> Any:
        """The analytics functions, loaded on first use, and the deprecated
        ``WORKFLOW_BUILDER_DEFINITION``."""
        if name in {
            "analytics_overview",
            "node_analysis",
            "workflow_analytics",
            "workflow_history",
        }:
            from . import analytics

            return getattr(analytics, name)
        if name == "WORKFLOW_BUILDER_DEFINITION":
            warnings.warn(
                "WORKFLOW_BUILDER_DEFINITION is deprecated; use get_workflow_builder_definition()",
                DeprecationWarning,
                stacklevel=2,
            )
            return get_workflow_builder_definition()
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BpmnError",
    "BpmnProcess",
    "read_bpmn",
    # Schema management
    "SchemaLoader",
    "SchemaReferenceError",
    "SchemaValidator",
    "SchemaComparator",
    "SchemaGuidance",
    "build_field_path",
    "extract_field_paths",
    "get_field_schema_by_path",
    "normalize_type",
    "traverse_schema_properties",
    # Agent components
    "AgentComponent",
    "ChatCompletionsClient",
    "PrebuiltAgentComponent",
    "join_contracts",
    "ExecutionMetadata",
    # Core exceptions
    "InputValidationError",
    "OutputValidationError",
    "LLMError",
    # Storage
    "Asset",
    "AssetCatalog",
    "AssetError",
    "AssetNotFound",
    "AssetReferenceError",
    "DirectoryAssets",
    "StoreAssets",
    "bundled_assets",
    "copy_assets",
    "NoSQLEngine",
    "SQLiteEngine",
    "TinyDBEngine",
    "open_store",
    "copy_store",
    "StoreNotEmpty",
    "MCPConfigError",
    "MCPToolManager",
    "ModelRegistry",
    "ModelDiscoveryError",
    "discover_models",
    "ToolConnectionError",
    "load_mcp_config",
    # Prompts
    "PromptLoader",
    # Workflow engine
    "WorkflowEngine",
    "WorkflowExecutionResult",
    "WorkflowStatusLogger",
    "StoreLogHandler",
    "log_records",
    "NodeMemory",
    "LessonConflict",
    "CheckpointStore",
    "EscalationStore",
    "EscalationError",
    "EscalationNotFound",
    "EscalationConflict",
    "EscalationValidationError",
    "FunctionContext",
    "FunctionError",
    "analytics_overview",
    "node_analysis",
    "workflow_analytics",
    "workflow_history",
    "WorkflowValidator",
    "execution_plan",
    "NodeExecutionResult",
    # Workflow exceptions
    "WorkflowError",
    "WorkflowValidationError",
    "WorkflowSchemaResolutionError",
    "DependencyCycleError",
    "NodeNotFoundError",
    "DataRoutingError",
    "NodeExecutionError",
    "AggregationError",
    "WorkflowTimeoutError",
    "TokenBudgetExhaustedError",
    "WorkflowCancelledError",
    "ConditionEvaluationError",
    "LoopExecutionError",
    # Workflow builder definition
    "get_workflow_builder_definition",
    "PREBUILT_WORKFLOWS_DIR",
]
