# Common Schema Architecture

This directory contains reusable schema building blocks that eliminate duplication across the agent framework schemas.

## Architecture Overview

The common schemas follow a **composition-based architecture** where complex schemas are built from atomic, reusable definitions:

```
┌─────────────────────────────────────────────────────┐
│              Complex Schemas (Parent)               │
│   (task_decomposer_output_schema.json, etc.)        │
└────────────────────┬────────────────────────────────┘
                     │ References ($ref)
                     ▼
┌─────────────────────────────────────────────────────┐
│           Composite Schemas (Common)                │
│   subtask.json, workflow.json, orchestration.json   │
└────────────────────┬────────────────────────────────┘
                     │ References ($ref)
                     ▼
┌─────────────────────────────────────────────────────┐
│          Shared Primitives (Common)                 │
│            decomposition_context.json               │
└────────────────────┬────────────────────────────────┘
                     │ References ($ref)
                     ▼
┌─────────────────────────────────────────────────────┐
│            Atomic Definitions (Common)              │
│     fields.json, enums.json, metadata.json          │
└─────────────────────────────────────────────────────┘
```

## File Structure and Purpose

### Atomic Definitions (Single Responsibility)

#### `fields.json`
**Purpose**: Single source of truth for atomic field definitions
**Usage**: Reference individual fields when building schemas
```json
{
  "subtask_id": {
    "$ref": "common/fields.json#/$defs/identifier"
  }
}
```

#### `enums.json`
**Purpose**: All enumeration definitions
**Usage**: Reference from fields.json or directly in schemas

#### `metadata.json`
**Purpose**: Metadata field definitions (timestamps, versions, etc.)
**Usage**: Standard metadata blocks across all schemas

### Shared Primitives (Decomposition Context)

#### `decomposition_context.json`
**Purpose**: Shared structures used by both subtask and workflow schemas to eliminate bidirectional references
**Usage**: Reference these structures from both subtask.json and workflow.json
```json
{
  "dependencies": {
    "$ref": "common/decomposition_context.json#/$defs/execution_dependencies"
  }
}
```

**Design Rationale**: This file exists to break circular dependencies between subtask.json and workflow.json. Both schemas need these structures, but having workflow.json reference subtask.json while subtask.json references workflow.json creates bidirectional coupling. By extracting shared primitives to this neutral file, we achieve:
- subtask.json → decomposition_context.json (unidirectional)
- workflow.json → decomposition_context.json (unidirectional)
- No circular references

### Composite Structures (Composition)

#### `workflow.json`
**Purpose**: Workflow-specific reusable structures
**Usage**: Reference complete structures for workflow orchestration
```json
{
  "position_in_workflow": {
    "$ref": "common/workflow.json#/$defs/position_in_workflow"
  }
}
```

#### `subtask.json`
**Purpose**: Compose subtask schemas from atomic fields
**Composition Pattern**: Uses `allOf` to compose from smaller pieces
```json
{
  "subtask_decomposition": {
    "allOf": [
      { "$ref": "#/$defs/subtask_core" },
      {
        "type": "object",
        "required": ["id", "estimated_complexity"],
        "properties": {
          "id": { "$ref": "fields.json#/$defs/identifier" }
        }
      }
    ]
  }
}
```

> **How `allOf` composition is resolved.** In plain JSON Schema every `allOf`
> part is checked on its own, so parts that each set `"additionalProperties": false`
> reject each other's fields and nothing validates. `SchemaLoader.get_resolved_schema()`
> therefore merges `allOf` parts that are plain object schemas into a single object:
> properties and `required` are combined, the result is closed if any part was closed,
> and a property declared in several parts must satisfy every declaration. Parts with
> other keywords (`if`/`then`, `oneOf`, ...) stay in `allOf`. Always validate against
> the resolved schema, not the raw file.

#### `orchestration.json`
**Purpose**: Runtime orchestration configuration

#### `data_contract.json`
**Purpose**: Data contract definitions for workflow data flow

### Supporting Schemas

#### `method_recommendation.json`
**Purpose**: Prompt method recommendation structures

#### `tools.json`
**Purpose**: MCP tool descriptions shared by the workflow builder: `tool_id` (`server/tool`), `available_tool(s)` (what the engine's MCP servers offer: description, parameters, side effects) and `selected_tool(s)` (what the tool selector chose for a subtask)

**Used by**: `workflow_builder_input_schema.json`, `tool_selector_*`, `universal_prompt_builder_input_schema.json`, `model_recommender_input_schema.json`

## Definitions

Every definition of the common schemas, with its `description`:

<!-- BEGIN GENERATED: common-schemas -->
| File | Definition | Description | Used by |
|---|---|---|---|
| `available_workflows.json` | `workflow_file` | The workflow's file, e.g. 'clarify.json' or 'prebuilt:clarify_task.json' | `common/available_workflows.json`, `common/subtask.json`, `workflow_recommender_input_schema.json`, `workflow_recommender_output_schema.json` |
| `available_workflows.json` | `relevant_workflows` | The existing workflows that fit the task, with their schemas | `data_contract_designer_input_schema.json`, `task_decomposer_input_schema.json` |
| `data_contract.json` | `data_source` | Source of data in the workflow: a value to copy ('from') or a fixed one ('value') | `common/data_contract.json` |
| `data_contract.json` | `data_source_description` | Human-readable description of what this source provides | `common/data_contract.json` |
| `data_contract.json` | `data_source_optional` | Whether this source is optional | `common/data_contract.json` |
| `data_contract.json` | `input_contract` | Contract defining the inputs for a subtask | `common/data_contract.json`, `common/subtask.json` |
| `data_contract.json` | `output_contract` | Contract defining the outputs from a subtask | `common/data_contract.json`, `common/subtask.json` |
| `data_contract.json` | `data_contract` | Formal data contract specifying input/output schemas and data sources | `universal_prompt_builder_input_schema.json` |
| `decomposition_context.json` | `execution_dependencies` | IDs of tasks, subtasks, or nodes this depends on (empty for first task or parallel starts) | `common/subtask.json`, `common/workflow.json` |
| `decomposition_context.json` | `position_in_workflow` | Position metadata within the workflow | `common/subtask.json`, `common/workflow.json` |
| `decomposition_context.json` | `data_flow_dependencies` | Data flow dependencies and format requirements | `common/subtask.json`, `common/workflow.json` |
| `decomposition_context.json` | `orchestration_hints` | Hints for workflow orchestration | `common/subtask.json`, `common/workflow.json` |
| `decomposition_context.json` | `inherited_constraints` | Constraints inherited from the original task. domain, tone and audience are added to the system prompt of every task node (a 'Constraints' section, only the fields that are set); an integer token_budget and max_node_execution_time_seconds are enforced; other_constraints is descriptive | `common/subtask.json`, `common/workflow.json` |
| `enums.json` | `complexity_level` | Task complexity level | `common/metadata.json`, `common/method_recommendation.json`, `common/orchestration.json`, `method_recommender_output_schema.json` |
| `enums.json` | `task_complexity` | Task-specific complexity level for subtask estimation | `common/fields.json`, `task_clarifier_output_schema.json` |
| `enums.json` | `priority_level` | Task priority level | `common/subtask.json` |
| `enums.json` | `task_category` | Primary category of the task | `method_recommender_output_schema.json` |
| `enums.json` | `operation_type` | Type of operation for subtask execution | `common/fields.json`, `task_decomposer_output_schema.json` |
| `enums.json` | `prompt_method` | Prompt engineering method | `common/method_recommendation.json`, `method_recommender_input_schema.json`, `method_recommender_output_schema.json`, `workflow_assembler_input_schema.json` |
| `enums.json` | `prompt_method_extended` | Extended prompt engineering methods | `common/method_recommendation.json` |
| `enums.json` | `capability_dimension` | Model capability dimensions that can be scored (0-1 scale) | `model_metadata_curator_output_schema.json`, `model_recommender_input_schema.json` |
| `enums.json` | `model_capability` | AI model capabilities for requirements and filtering | `common/orchestration.json`, `model_recommender_input_schema.json` |
| `enums.json` | `domain_tag` | Domain expertise tags for model filtering and matching | `common/orchestration.json`, `model_metadata_curator_output_schema.json` |
| `enums.json` | `reasoning_depth` | Required reasoning capability level | `common/orchestration.json` |
| `enums.json` | `confidence_level` | Confidence level in a recommendation or result | `method_recommender_output_schema.json`, `task_clarifier_output_schema.json` |
| `enums.json` | `confidence_score` | Numerical confidence score (0.0 to 1.0) | `common/method_recommendation.json`, `model_metadata_curator_output_schema.json`, `model_recommender_output_schema.json`, `workflow_assembler_input_schema.json`, `workflow_assembler_output_schema.json` |
| `enums.json` | `error_handling_strategy` | What to do when a node still fails after its retries: retry (fail the node), skip (continue with an empty output), fallback (run fallback_node instead), escalate (call escalation_handler, then fail the node); fail fails the node on the first error, without retries | `common/orchestration.json`, `workflow_assembler_input_schema.json` |
| `enums.json` | `environment` | Deployment environment | `common/metadata.json` |
| `enums.json` | `data_sensitivity` | Data classification level | `universal_prompt_builder_input_schema.json` |
| `enums.json` | `formality_level` | Communication formality level | `universal_prompt_builder_input_schema.json` |
| `enums.json` | `expertise_level` | User expertise level | `task_clarifier_input_schema.json`, `universal_prompt_builder_input_schema.json` |
| `enums.json` | `structured_output_type` | Type of structured output support | `common/orchestration.json` |
| `enums.json` | `performance_speed` | Performance speed classification | `model_recommender_input_schema.json` |
| `enums.json` | `quality_level` | Quality level classification | `model_recommender_input_schema.json` |
| `enums.json` | `time_unit` | Time measurement unit | `common/subtask.json`, `common/workflow.json`, `task_clarifier_output_schema.json`, `universal_prompt_builder_input_schema.json` |
| `enums.json` | `organization_size` | Organization size category | `universal_prompt_builder_input_schema.json` |
| `enums.json` | `execution_strategy` | Workflow execution strategy determining how subtasks are orchestrated | `common/workflow.json`, `task_decomposer_output_schema.json`, `workflow_assembler_input_schema.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `enums.json` | `aggregation_strategy` | Strategy for combining results from parallel subtasks | `common/workflow.json` |
| `enums.json` | `node_type` | Type of node in a workflow graph | `common/workflow.json` |
| `enums.json` | `prompt_source_type` | Source type for system prompts: inline text, file path, or prebuilt component reference | `common/workflow.json` |
| `enums.json` | `schema_source_type` | Source type for JSON schemas: inline definition, file path, or $ref to existing schema | `common/workflow.json` |
| `enums.json` | `loop_condition_type` | Type of loop termination condition | `common/workflow.json` |
| `fields.json` | `identifier` | Unique and descriptive identifier for workflow_id, node_id, task_id, or subtask_id. Must start with a lowercase letter, followed by lowercase letters, digits, or underscores. Examples: 'extract_topics', 'task_1', 'sentiment_analysis', 'subtask_2' | `common/decomposition_context.json`, `common/orchestration.json`, `common/subtask.json`, `common/workflow.json`, `data_contract_designer_output_schema.json`, `task_decomposer_output_schema.json`, `workflow_assembler_input_schema.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `fields.json` | `description` | Detailed description of what should be accomplished | `common/subtask.json`, `common/workflow.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `fields.json` | `short_description` | Self-contained description |  |
| `fields.json` | `operation_type` | Primary type of operation performed | `common/subtask.json` |
| `fields.json` | `estimated_complexity` | Estimated complexity level | `common/subtask.json` |
| `fields.json` | `inputs_description` | Human-readable description of expected input data format and structure | `common/subtask.json` |
| `fields.json` | `outputs_description` | Human-readable description of expected output data format and structure | `common/subtask.json` |
| `metadata.json` | `timestamp` | ISO 8601 timestamp | `common/metadata.json`, `method_recommender_input_schema.json`, `model_recommender_output_schema.json`, `task_clarifier_output_schema.json`, `task_decomposer_output_schema.json`, `workflow_assembler_output_schema.json` |
| `metadata.json` | `semantic_version` | Semantic version (e.g., 1.0.0 or 1.0) | `common/metadata.json`, `task_clarifier_output_schema.json`, `task_decomposer_output_schema.json` |
| `metadata.json` | `semantic_version_strict` | Strict semantic version (e.g., 1.0.0) | `common/metadata.json`, `workflow_assembler_input_schema.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `metadata.json` | `tags` | Categorization tags | `common/metadata.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `metadata.json` | `analysis_metadata` | Metadata about analysis or recommendation process | `method_recommender_output_schema.json` |
| `metadata.json` | `prompt_metadata` | Metadata for generated prompts | `common/orchestration.json` |
| `metadata.json` | `workflow_metadata` | Workflow tracking metadata | `universal_prompt_builder_input_schema.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `method_recommendation.json` | `alternative_method` | Alternative method recommendation | `method_recommender_output_schema.json` |
| `method_recommendation.json` | `alternative_method_extended` | Extended alternative method with confidence | `common/method_recommendation.json` |
| `method_recommendation.json` | `tool_requirement` | Tool or capability required for task execution | `common/method_recommendation.json` |
| `method_recommendation.json` | `reasoning_requirements` | Specific reasoning characteristics needed for a task | `common/method_recommendation.json` |
| `method_recommendation.json` | `model_requirements` | See `orchestration.json#/$defs/model_requirements` | `common/method_recommendation.json` |
| `method_recommendation.json` | `execution_parameters` | Recommended execution parameters for model invocation | `common/method_recommendation.json` |
| `method_recommendation.json` | `method_recommendation` | Complete method recommendation with reasoning and configuration |  |
| `orchestration.json` | `model_requirements` | Unified requirements for model selection and execution | `common/method_recommendation.json`, `common/orchestration.json`, `common/workflow.json` |
| `orchestration.json` | `execution_config` | Execution parameters for model invocation | `common/orchestration.json`, `common/workflow.json` |
| `orchestration.json` | `validation_rule` | Runtime validation rule | `common/orchestration.json` |
| `orchestration.json` | `error_handling_config` | Error handling strategy configuration | `common/orchestration.json`, `common/workflow.json` |
| `orchestration.json` | `quality_requirements` | Quality and error handling configuration | `common/orchestration.json` |
| `orchestration.json` | `orchestration` | Complete runtime orchestration configuration | `chain_of_thought_prompt_builder_output_schema.json`, `create_prompt_builder_output_schema.json`, `few_shot_prompt_builder_output_schema.json`, `model_recommender_input_schema.json`, `react_prompt_builder_output_schema.json`, `rice_prompt_builder_output_schema.json`, `rtf_prompt_builder_output_schema.json`, `zero_shot_prompt_builder_output_schema.json` |
| `subtask.json` | `subtask_core` | Core subtask fields: description and operation type | `common/subtask.json` |
| `subtask.json` | `subtask_specification` | Lightweight subtask specification for planning and recommendation phase | `common/workflow.json` |
| `subtask.json` | `subtask_decomposition` | Subtask as emitted by the task decomposer: core fields plus subtask_id, complexity and dependencies | `common/subtask.json`, `task_decomposer_output_schema.json` |
| `subtask.json` | `control_flow` | Control flow around the subtasks: what the task says about conditions, a person's approval or input, repetition and combining results. Empty or absent for a plan of plain subtasks | `data_contract_designer_input_schema.json`, `task_decomposer_output_schema.json` |
| `subtask.json` | `control_flow_step` | A step that decides, asks a person, repeats other steps or combines their outputs. A step is a subtask (subtask_id) or another control flow step (control_id) | `common/subtask.json` |
| `subtask.json` | `control_flow_members` | IDs of the steps to run | `common/subtask.json` |
| `subtask.json` | `subtask_designer_input` | Subtask as received by the data contract designer: exactly what the task decomposer emits | `data_contract_designer_input_schema.json` |
| `subtask.json` | `error_condition` | Error scenario and handling specification | `common/subtask.json` |
| `subtask.json` | `expected_duration` | Estimated time for task completion | `common/subtask.json` |
| `subtask.json` | `subtask_package` | Detailed specification of a subtask to be executed by an agent |  |
| `subtask.json` | `designed_subtask` | Subtask as emitted by the data contract designer: decomposer subtask plus orchestration hints and data contracts | `common/subtask.json`, `data_contract_designer_output_schema.json` |
| `subtask.json` | `enriched_subtask` | Designed subtask with its place in the workflow, which join_contracts fills in; consumed per subtask by the method recommender and the prompt builders | `method_recommender_input_schema.json`, `tool_selector_input_schema.json`, `universal_prompt_builder_input_schema.json` |
| `tools.json` | `tool_id` | Tool identifier: '<server>/<tool>' (the engine's server name, then the tool's name on that server) | `common/subtask.json`, `common/tools.json`, `tool_assigner_output_schema.json` |
| `tools.json` | `available_tool` | A tool discovered on one of the engine's MCP servers | `common/tools.json`, `tool_assigner_input_schema.json`, `tool_selector_input_schema.json` |
| `tools.json` | `available_tools` | The tools discovered on the engine's MCP servers (empty without MCP servers) | `data_contract_designer_input_schema.json`, `task_clarifier_input_schema.json`, `task_decomposer_input_schema.json` |
| `tools.json` | `selected_tool` | A tool chosen for a subtask | `common/tools.json` |
| `tools.json` | `selected_tools` | Tools chosen for a subtask (empty when it needs none) | `model_recommender_input_schema.json`, `tool_selector_output_schema.json`, `universal_prompt_builder_input_schema.json` |
| `workflow.json` | `execution_dependencies` | See `decomposition_context.json#/$defs/execution_dependencies` | `common/workflow.json` |
| `workflow.json` | `position_in_workflow` | See `decomposition_context.json#/$defs/position_in_workflow` |  |
| `workflow.json` | `data_flow_dependencies` | See `decomposition_context.json#/$defs/data_flow_dependencies` |  |
| `workflow.json` | `orchestration_hints` | See `decomposition_context.json#/$defs/orchestration_hints` | `common/workflow.json` |
| `workflow.json` | `inherited_constraints` | See `decomposition_context.json#/$defs/inherited_constraints` | `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `workflow.json` | `schema_source` | Reference to a JSON schema, supporting inline, file, or $ref patterns | `common/workflow.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `workflow.json` | `prompt_source` | Reference to a system prompt, supporting inline text, file, or prebuilt component | `common/workflow.json` |
| `workflow.json` | `tool_reference` | An MCP tool: the configured server's name and the tool's name on that server | `common/workflow.json` |
| `workflow.json` | `agent_component_config` | Configuration for instantiating an AgentComponent at runtime | `common/workflow.json` |
| `workflow.json` | `template_string` | Reference resolved at run time, e.g. '${recommend_model.output.recommendation.execution_parameters.temperature}' | `common/workflow.json` |
| `workflow.json` | `node_model_requirements` | Model requirements of a workflow node: the shared requirements plus an optional fixed or templated model | `common/workflow.json` |
| `workflow.json` | `node_execution_config` | LLM execution parameters of a workflow node; every value may also be a ${...} template resolved before the node runs | `common/workflow.json` |
| `workflow.json` | `input_mapping` | Mapping of node input fields to data sources in the workflow | `common/workflow.json` |
| `workflow.json` | `output_mapping` | Mapping of node output fields to workflow outputs or downstream nodes | `common/workflow.json` |
| `workflow.json` | `loop_config` | Configuration for loop/iteration nodes | `common/workflow.json` |
| `workflow.json` | `conditional_config` | Configuration for conditional branching nodes | `common/workflow.json` |
| `workflow.json` | `switch_config` | Configuration for multi-way switch/case routing nodes | `common/workflow.json` |
| `workflow.json` | `aggregation_config` | Configuration for aggregating results from multiple nodes | `common/workflow.json`, `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `workflow.json` | `workflow_node` | A node in the workflow graph representing a task, group, or control flow element | `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
| `workflow.json` | `tool_config` | A tool call without a model: the node calls one tool of an MCP server with its mapped input (input_mapping) as arguments and the tool's result is the node's output | `common/workflow.json` |
| `workflow.json` | `function_config` | A deterministic step: the node calls a Python function on its mapped input (input_mapping) and its result is the node's output (see agent_framework.core.functions) | `common/workflow.json` |
| `workflow.json` | `workflow_config` | A workflow run as a node: its mapped input (input_mapping) is the workflow's input and the workflow's output the node's; it runs as its own run, linked to this one (see agent_framework.core.subworkflows) | `common/workflow.json` |
| `workflow.json` | `human_config` | A human task: the run waits until a person takes one of the actions (see agent_framework.core.escalations). The node's mapped input is shown to the person as context. | `common/workflow.json` |
| `workflow.json` | `human_action` | One choice of the person. outcome: continue (the node outputs {action, response, responder}), skip (the node is skipped), fail (the node fails; its error_handling applies, without retries). | `common/workflow.json` |
| `workflow.json` | `global_workflow_config` | Global configuration defaults for the entire workflow | `workflow_assembler_output_schema.json`, `workflow_definition_schema.json` |
<!-- END GENERATED: common-schemas -->

The rules for using and extending these schemas (reference direction, composition with `allOf`, where a new definition goes, naming and evolution) are in the [Schema Design Guide](../../../docs/SCHEMA_DESIGN_GUIDE.md). All schemas are JSON Schema draft-07.
