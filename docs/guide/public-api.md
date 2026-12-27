# Public API

What library users import comes from `agent_framework.core`, and this page lists it: these names stay, or are deprecated before they go. Everything else in `agent_framework/core` is internal. It can be imported from its module, but may change with any version.

```python
from agent_framework.core import EscalationStore, WorkflowEngine, WorkflowStatusLogger, open_store
```

| For | Names |
|---|---|
| [Running workflows](running-workflows.md) | `WorkflowEngine`, `RunLimits`, `WorkflowExecutionResult`, `NodeExecutionResult`, `WorkflowValidator`, `execution_plan`, `NodeMemory`, `LessonConflict`, `CheckpointStore` |
| [Functions as nodes](../../agent_framework/docs/workflow_definition_schema.md#function-node) | `FunctionContext`, `FunctionError` |
| Workflow errors | `WorkflowError` and its subclasses `WorkflowValidationError`, `WorkflowSchemaResolutionError`, `DependencyCycleError`, `NodeNotFoundError`, `DataRoutingError`, `NodeExecutionError`, `AggregationError`, `ConditionEvaluationError`, `LoopExecutionError`, `WorkflowTimeoutError`, `TokenBudgetExhaustedError`, `WorkflowCancelledError` |
| [Bundled workflows](building-workflows.md) | `get_workflow_builder_definition`, `PREBUILT_WORKFLOWS_DIR` |
| [Status log](status-logging.md) | `WorkflowStatusLogger`, `StoreLogHandler`, `log_records` |
| [Analytics](analytics.md) | `workflow_analytics`, `analytics_overview`, `workflow_history`, `node_analysis` |
| [Questions to people](human-in-the-loop.md) | `EscalationStore`, `EscalationError` and its subclasses `EscalationNotFound`, `EscalationConflict`, `EscalationValidationError` |
| [Stores](stores.md) | `open_store`, `NoSQLEngine`, `SQLiteEngine`, `TinyDBEngine`, `copy_store`, `StoreNotEmpty` |
| [Project assets](project-assets.md) | `AssetCatalog`, `Asset`, `StoreAssets`, `DirectoryAssets`, `bundled_assets`, `copy_assets`, `AssetError`, `AssetNotFound`, `AssetReferenceError` |
| [Models](model-registry.md) | `ModelRegistry`, `discover_models`, `ModelDiscoveryError` |
| [MCP tools](mcp.md) | `MCPToolManager`, `load_mcp_config`, `MCPConfigError`, `ToolConnectionError` |
| [BPMN import](building-workflows.md#from-a-bpmn-file) | `read_bpmn`, `BpmnProcess`, `BpmnError` |
| [LLM components](../../agent_framework/docs/README_LLM_COMPONENTS.md) | `AgentComponent`, `PrebuiltAgentComponent`, `join_contracts`, `ExecutionMetadata`, `ChatCompletionsClient`, `PromptLoader`, `InputValidationError`, `OutputValidationError`, `LLMError` |
| [Schemas](../../agent_framework/docs/SCHEMA_MANAGEMENT.md) | `SchemaLoader`, `SchemaReferenceError`, `SchemaValidator`, `SchemaComparator`, `SchemaGuidance`, `build_field_path`, `extract_field_paths`, `get_field_schema_by_path`, `normalize_type`, `traverse_schema_properties` |

Three modules are public under their own path, because they contain names that `agent_framework.core` already uses otherwise. Supported in them is what the linked page describes:

- `agent_framework.core.records`: the [records of the stores](status-logging.md) as Pydantic models
- `agent_framework.core.recommendations`: [recommendations](analytics.md#recommendations)
- `agent_framework.core.decisions`: the [decision log](analytics.md#recommendations)

The [bundled components](../../agent_framework/docs/README_LLM_COMPONENTS.md#available-prebuilt-components) (`agent_framework.components`) and the [visualization](visualization.md) (`agent_framework.visualization`) have pages of their own.

## Stable and experimental

The [README](../../README.md#stable-and-experimental) gives each feature a level:

- **Stable.** The names on this page, the workflow definition, the commands with their options and exit codes, and stores: they change only after a deprecation. That means a `DeprecationWarning` and an entry in the [changelog](../../CHANGELOG.md) for at least one minor version. A newer version opens the stores of an older one.
- **Experimental.** It may change or go in any version, with an entry in the changelog. Its data stays readable as part of the store.

A new feature starts as experimental. Its issue says what would make it stable, for example two versions without a change of its interface.
