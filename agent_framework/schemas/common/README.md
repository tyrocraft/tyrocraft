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
**Contents**:
- `identifier`: Unique and descriptive identifier pattern `^[a-z][a-z0-9_]*$` for workflow_id, node_id, task_id, and subtask_id
- `description`: Standard description field (10-2000 chars)
- `short_description`: Compact description (10-1000 chars)
- `operation_type`: Reference to operation type enum
- `estimated_complexity`: Reference to complexity enum
- `inputs_description`: Input format description
- `outputs_description`: Output format description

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
**Contents**: All enum types (complexity, priority, operation types, etc.)
**Usage**: Reference from fields.json or directly in schemas

#### `metadata.json`
**Purpose**: Metadata field definitions (timestamps, versions, etc.)
**Usage**: Standard metadata blocks across all schemas

### Shared Primitives (Decomposition Context)

#### `decomposition_context.json`
**Purpose**: Shared structures used by both subtask and workflow schemas to eliminate bidirectional references
**Contents**:
- `execution_dependencies`: Array of subtask IDs defining execution order
- `position_in_workflow`: Step number, total steps, is_final_step metadata
- `data_flow_dependencies`: Input/output data flow specification between subtasks
- `orchestration_hints`: Failure handling, criticality, parallelization hints
- `inherited_constraints`: Domain, tone, audience, token budget constraints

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
**Contents**:
- `execution_dependencies`: Array of subtask IDs for execution order
- `position_in_workflow`: Step number, total steps, is_final_step
- `data_flow_dependencies`: Input/output data flow specification
- `orchestration_hints`: Failure handling, criticality, parallelization
- `inherited_constraints`: Domain, tone, audience, budgets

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
**Contents**:
- `subtask_core`: Basic subtask (description + operation_type)
- `subtask_specification`: For planning/recommendation phase
- `subtask_decomposition`: For decomposition phase (with ID)
- `subtask_designer_input`: For data contract designer input
- `subtask_package`: Detailed execution specification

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
**Contents**: Model requirements, execution config, quality requirements

#### `data_contract.json`
**Purpose**: Data contract definitions for workflow data flow

### Supporting Schemas

#### `confidence.json`
**Purpose**: Confidence scoring definitions

#### `method_recommendation.json`
**Purpose**: Prompt method recommendation structures

#### `tools.json`
**Purpose**: MCP tool descriptions shared by the workflow builder: `tool_id` (`server/tool`), `available_tool(s)` (what the engine's MCP servers offer: description, parameters, side effects) and `selected_tool(s)` (what the tool selector chose for a subtask)

**Used by**: `workflow_builder_input_schema.json`, `tool_selector_*`, `universal_prompt_builder_input_schema.json`, `model_recommender_input_schema.json`

## Key Design Principles

### 1. **No Duplication**
Each field, pattern, or structure is defined **exactly once** in the most atomic file possible.

❌ **Before**: Same ID pattern defined in multiple files
```json
// In subtask.json
"id_field": { "pattern": "^[a-z][a-z0-9_]*$" }
"subtask_id_field": { "pattern": "^[a-z][a-z0-9_]*$" }

// In data_contract_designer_output_schema.json
"subtask_id": { "pattern": "^[a-z][a-z0-9_]*$" }
```

✅ **After**: Single definition, multiple references
```json
// In fields.json (once)
"identifier": { "pattern": "^[a-z][a-z0-9_]*$" }

// Referenced everywhere
{ "$ref": "common/fields.json#/$defs/identifier" }
```

### 2. **Composition Over Inheritance**
Build complex schemas by composing simpler ones using `$ref` and `allOf`.

```json
{
  "subtask_decomposition": {
    "allOf": [
      { "$ref": "#/$defs/subtask_core" },
      { "properties": { "id": { "$ref": "fields.json#/$defs/identifier" } } }
    ]
  }
}
```

### 3. **Separation of Concerns**
- **fields.json**: Atomic fields only
- **workflow.json**: Workflow orchestration structures
- **subtask.json**: Subtask composition
- **Parent schemas**: Domain-specific usage

### 4. **Single Source of Truth**
Each concept has exactly one canonical definition:
- Subtask identifiers → `fields.json#/$defs/identifier`
- Position in workflow → `decomposition_context.json#/$defs/position_in_workflow`
- Execution dependencies → `decomposition_context.json#/$defs/execution_dependencies`
- Orchestration hints → `decomposition_context.json#/$defs/orchestration_hints`

## Migration Guide

### How to Use Common Schemas

#### 1. **Reference an Atomic Field**
```json
{
  "properties": {
    "subtask_id": {
      "$ref": "common/fields.json#/$defs/identifier"
    }
  }
}
```

#### 2. **Reference a Composite Structure**
```json
{
  "properties": {
    "position": {
      "$ref": "common/workflow.json#/$defs/position_in_workflow"
    }
  }
}
```

#### 3. **Compose Multiple References**
```json
{
  "allOf": [
    { "$ref": "common/subtask.json#/$defs/subtask_core" },
    {
      "properties": {
        "extra_field": { "type": "string" }
      }
    }
  ]
}
```

#### 4. **Override Descriptions (But Not Definitions)**
You can add context-specific descriptions while reusing the base definition:
```json
{
  "subtask_id": {
    "$ref": "common/fields.json#/$defs/identifier",
    "description": "Reference to the parent subtask in this workflow"
  }
}
```

## Schema Reference Map

| Concept | Definition Location | Used By |
|---------|-------------------|---------|
| Subtask ID pattern | `fields.json#/$defs/identifier` | subtask.json, task_decomposer_output_schema.json, data_contract_designer_*.json |
| Description | `fields.json#/$defs/description` | subtask.json, all builders |
| Operation Type | `fields.json#/$defs/operation_type` → `enums.json#/$defs/operation_type` | subtask.json, task_decomposer_output_schema.json |
| Complexity | `fields.json#/$defs/estimated_complexity` → `enums.json#/$defs/task_complexity` | subtask.json |
| Position in Workflow | `decomposition_context.json#/$defs/position_in_workflow` | subtask.json, workflow.json |
| Execution Dependencies | `decomposition_context.json#/$defs/execution_dependencies` | subtask.json, workflow.json |
| Data Flow Dependencies | `decomposition_context.json#/$defs/data_flow_dependencies` | workflow.json |
| Orchestration Hints | `decomposition_context.json#/$defs/orchestration_hints` | workflow.json |
| Inherited Constraints | `decomposition_context.json#/$defs/inherited_constraints` | workflow.json |

## Benefits of This Architecture

### 1. **Maintainability**
- Change a field definition once, effect everywhere
- No risk of inconsistent definitions
- Clear dependency chain

### 2. **Reduced Token Count**
- Smaller schema files through references
- Less duplication in schema documentation

### 3. **Type Safety**
- Consistent patterns across all schemas
- Validation rules defined once, applied everywhere

### 4. **Developer Experience**
- Clear structure and organization
- Easy to find canonical definitions
- Self-documenting through composition

### 5. **Extensibility**
- Add new atomic fields to fields.json
- Compose new subtask types from existing pieces
- Extend without breaking existing schemas

## Examples

### Example 1: Creating a New Subtask Type

```json
{
  "my_custom_subtask": {
    "allOf": [
      { "$ref": "common/subtask.json#/$defs/subtask_core" },
      {
        "type": "object",
        "required": ["custom_field"],
        "properties": {
          "custom_field": { "type": "string" }
        }
      }
    ]
  }
}
```

### Example 2: Reusing Workflow Structures

```json
{
  "task_execution_plan": {
    "type": "object",
    "properties": {
      "position": {
        "$ref": "common/workflow.json#/$defs/position_in_workflow"
      },
      "dependencies": {
        "$ref": "common/workflow.json#/$defs/execution_dependencies"
      }
    }
  }
}
```

## Validation

All schemas follow JSON Schema Draft-07 specification. Validate using:
```bash
# Using ajv-cli
ajv validate -s schema.json -d data.json

# Using Python jsonschema
python -m jsonschema -i data.json schema.json
```

## Version History

- **v2.1.0** (Current): Resolved bidirectional schema references
  - Created decomposition_context.json for shared primitives
  - Extracted execution_dependencies, position_in_workflow, data_flow_dependencies, orchestration_hints, and inherited_constraints
  - Updated subtask.json to reference decomposition_context.json (no longer references workflow.json)
  - Updated workflow.json to reference decomposition_context.json for extracted primitives
  - Eliminated bidirectional references: subtask.json ↔ workflow.json → both reference decomposition_context.json

- **v2.0.0**: Composition-based architecture with atomic fields
  - Created fields.json for atomic field definitions
  - Created workflow.json for workflow structures
  - Refactored subtask.json to use composition
  - Updated all parent schemas to use references
  - Eliminated all duplicate definitions

- **v1.0.0**: Original architecture with inline definitions (deprecated)

## Contributing

When adding new fields or structures:

1. **Check if it exists**: Search common schemas first
2. **Add to the right place**:
   - Atomic field? → `fields.json`
   - Enum? → `enums.json`
   - Shared by subtask AND workflow? → `decomposition_context.json`
   - Workflow-only structure? → `workflow.json`
   - Composite subtask? → `subtask.json`
3. **Use references**: Never duplicate, always reference
4. **Avoid bidirectional references**: If adding to workflow.json or subtask.json, ensure no circular dependencies
5. **Document**: Update this README with the new definition location
6. **Test**: Validate all dependent schemas still work

## Questions?

See the main agent_framework documentation or raise an issue in the repository.
