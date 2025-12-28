# Workflow Definition Schema

This document describes the JSON Schema for defining executable workflows in the Agent Framework. The schema supports sequential, parallel, and DAG-based execution modes with recursive subtask support.

## Overview

The Workflow Definition Schema enables:
- **Sequential Execution**: Subtasks run one after another in order
- **Parallel Execution**: Independent subtasks run concurrently
- **DAG Execution**: Dependency-based directed acyclic graph execution
- **Recursive Subtasks**: Iterate over arrays or repeat until conditions met
- **Result Aggregation**: Combine outputs from multiple subtasks

## Schema Location

```
agent_framework/schemas/workflow_definition_schema.json
```

## Core Structure

```json
{
  "workflow_id": "my-workflow",
  "name": "My Workflow",
  "description": "Description of what this workflow does",
  "version": "1.0.0",
  "execution_mode": "dag",
  "input_schema": { ... },
  "output_schema": { ... },
  "subtasks": [ ... ],
  "result_aggregation": { ... },
  "global_config": { ... },
  "metadata": { ... }
}
```

### Required Fields

| Field | Type | Description |
|-------|------|-------------|
| `workflow_id` | string | Unique identifier (pattern: `^[a-z][a-z0-9_-]*$`) |
| `name` | string | Human-readable name (3-100 chars) |
| `version` | string | Semantic version (e.g., "1.0.0") |
| `subtasks` | array | Array of subtask definitions |

### Optional Fields

| Field | Type | Description |
|-------|------|-------------|
| `description` | string | Detailed description (10-2000 chars) |
| `execution_mode` | string | `sequential`, `parallel`, or `dag` (default: `dag`) |
| `input_schema` | object | JSON Schema for workflow inputs |
| `output_schema` | object | JSON Schema for workflow outputs |
| `result_aggregation` | object | How to combine subtask results |
| `global_config` | object | Default configuration for all subtasks |
| `metadata` | object | Workflow tracking metadata |

## Subtask Definition

Each subtask in the `subtasks` array defines a single execution unit:

```json
{
  "subtask_id": "extract_data",
  "name": "Data Extraction",
  "description": "Extract structured data from input",
  "component": { ... },
  "input_mapping": { ... },
  "output_mapping": { ... },
  "depends_on": ["previous_subtask"],
  "condition": { ... },
  "parallel_group": "group_a",
  "recursive": { ... },
  "retry_config": { ... },
  "timeout_config": { ... },
  "error_handling": { ... },
  "is_final": false
}
```

### Subtask Fields

| Field | Required | Description |
|-------|----------|-------------|
| `subtask_id` | Yes | Unique ID within workflow |
| `name` | Yes | Human-readable name |
| `component` | Yes | Component definition (see below) |
| `description` | No | What this subtask does |
| `input_mapping` | No | Map workflow data to subtask inputs |
| `output_mapping` | No | Map subtask outputs to result paths |
| `depends_on` | No | IDs of prerequisite subtasks |
| `condition` | No | Execution conditions |
| `parallel_group` | No | Group ID for parallel execution |
| `recursive` | No | Recursive execution config |
| `retry_config` | No | Retry settings |
| `timeout_config` | No | Timeout settings |
| `error_handling` | No | Error handling strategy |
| `is_final` | No | Whether this produces final output |

## Component Definition

Components can be defined in two ways:

### 1. Reference Mode (File-Based)

Reference a registered component type:

```json
{
  "component_type": "task_decomposer",
  "config": {
    "max_retries": 3,
    "temperature": 0.3
  }
}
```

Available component types:
- `task_decomposer`
- `data_contract_designer`
- `model_metadata_curator`
- `model_recommender`
- `method_recommender`
- `rice_prompt_builder`
- `create_prompt_builder`
- `chain_of_thought_prompt_builder`
- `few_shot_prompt_builder`
- `rtf_prompt_builder`
- `zero_shot_prompt_builder`
- `react_prompt_builder`

### 2. Inline Mode

Define component schemas and prompts inline:

```json
{
  "component_name": "my_custom_component",
  "component_type": "custom",
  "input_schema": {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["text"],
    "properties": {
      "text": { "type": "string" }
    }
  },
  "output_schema": {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["result"],
    "properties": {
      "result": { "type": "string" }
    }
  },
  "system_prompt": "You are an expert at...",
  "config": {
    "max_retries": 3
  }
}
```

## Input/Output Mapping

### JSONPath References

Map data using JSONPath expressions:

```json
{
  "input_mapping": {
    "text": "$.workflow_input.document",
    "entities": "$.results.extract_step.entities",
    "config": "$.workflow_input.options.config"
  }
}
```

Supported JSONPath patterns:
- `$.workflow_input.field` - Reference workflow input
- `$.results.subtask_id.field` - Reference subtask output
- `$.results.subtask_id.nested.path` - Nested field access

### Output Mapping

Map subtask outputs to result storage:

```json
{
  "output_mapping": {
    "extracted_data": "data.extracted",
    "summary": "analysis.summary"
  }
}
```

## Dependency Management

### Explicit Dependencies

```json
{
  "subtask_id": "analyze",
  "depends_on": ["extract", "transform"]
}
```

### Parallel Groups

Subtasks with the same `parallel_group` run concurrently:

```json
[
  {
    "subtask_id": "analyze_style",
    "parallel_group": "analysis",
    "depends_on": ["preprocess"]
  },
  {
    "subtask_id": "analyze_content",
    "parallel_group": "analysis",
    "depends_on": ["preprocess"]
  },
  {
    "subtask_id": "analyze_structure",
    "parallel_group": "analysis",
    "depends_on": ["preprocess"]
  }
]
```

## Conditional Execution

Execute subtasks based on conditions:

```json
{
  "condition": {
    "all": [
      {
        "field": "$.workflow_input.analysis_type",
        "operator": "eq",
        "value": "deep"
      },
      {
        "field": "$.results.precheck.score",
        "operator": "gte",
        "value": 0.5
      }
    ]
  }
}
```

### Operators

| Operator | Description |
|----------|-------------|
| `eq` | Equal |
| `ne` | Not equal |
| `gt` | Greater than |
| `gte` | Greater than or equal |
| `lt` | Less than |
| `lte` | Less than or equal |
| `in` | Value in array |
| `not_in` | Value not in array |
| `exists` | Field exists |
| `not_exists` | Field doesn't exist |
| `contains` | Array contains value |

## Recursive Execution

Iterate over arrays or repeat until conditions:

```json
{
  "recursive": {
    "enabled": true,
    "items_path": "$.results.decompose.subtasks",
    "item_variable": "subtask",
    "max_depth": 5,
    "max_iterations": 50,
    "termination_condition": {
      "field": "$.current.complete",
      "operator": "eq",
      "value": true
    },
    "result_aggregation": {
      "strategy": "concat"
    }
  }
}
```

## Result Aggregation

Combine results from multiple subtasks:

```json
{
  "result_aggregation": {
    "strategy": "merge",
    "merge_path": "$.combined"
  }
}
```

### Strategies

| Strategy | Description |
|----------|-------------|
| `merge` | Deep merge objects |
| `concat` | Concatenate arrays |
| `first` | Take first result |
| `last` | Take last result |
| `custom` | Custom expression |

## Error Handling

### Per-Subtask Configuration

```json
{
  "error_handling": {
    "strategy": "retry",
    "continue_on_failure": false,
    "escalate_after_retries": true,
    "fallback_value": { "default": true }
  }
}
```

### Retry Configuration

```json
{
  "retry_config": {
    "max_attempts": 3,
    "backoff_multiplier": 2.0,
    "initial_delay_ms": 1000
  }
}
```

### Timeout Configuration

```json
{
  "timeout_config": {
    "execution_timeout_ms": 60000,
    "llm_timeout_ms": 30000
  }
}
```

## Global Configuration

Apply defaults to all subtasks:

```json
{
  "global_config": {
    "default_retry_config": {
      "max_attempts": 3,
      "backoff_multiplier": 2.0,
      "initial_delay_ms": 1000
    },
    "default_timeout_config": {
      "execution_timeout_ms": 60000,
      "llm_timeout_ms": 30000
    },
    "default_error_handling": {
      "strategy": "retry",
      "continue_on_failure": false
    },
    "max_parallel_subtasks": 5,
    "total_timeout_ms": 300000,
    "token_budget": 20000,
    "inherited_constraints": {
      "domain": "technical",
      "tone": "formal",
      "audience": "developers",
      "token_budget": "moderate",
      "error_tolerance": "low",
      "other_constraints": []
    }
  }
}
```

## Example Workflows

### Sequential Workflow

See: `examples/workflows/simple_sequential_workflow.json`

A 3-step sequential workflow:
1. Extract entities from text
2. Classify sentiment
3. Generate summary report

### Parallel Workflow

See: `examples/workflows/parallel_analysis_workflow.json`

Parallel document analysis:
1. Preprocess document
2. Analyze content, style, and structure in parallel
3. Aggregate into unified report

### Meta-Workflow (Workflow Builder)

See: `examples/workflows/workflow_builder_template.json`

Generates new workflow definitions from task descriptions.

## Schema References

The workflow schema uses `$ref` to common definitions:

| Reference | Description |
|-----------|-------------|
| `common/metadata.json` | Timestamps, versions, tags |
| `common/execution.json` | Execution modes, aggregation |
| `common/component_definition.json` | Component specs |
| `common/workflow.json` | Dependencies, constraints |
| `common/enums.json` | Enumeration values |

## Validation

Validate workflows using SchemaManager:

```python
from agent_framework.core import SchemaManager

schema_manager = SchemaManager("./agent_framework/schemas")
is_valid, errors = schema_manager.validate(
    workflow_definition,
    "workflow_definition_schema"
)

if not is_valid:
    for error in errors:
        print(f"Validation error: {error}")
```

## Best Practices

1. **Use meaningful subtask IDs**: Use snake_case names that describe the action
2. **Keep prompts focused**: Each subtask should do one thing well
3. **Set appropriate timeouts**: Consider LLM response times
4. **Use parallel groups**: Maximize throughput for independent tasks
5. **Define clear contracts**: Specify input/output schemas precisely
6. **Handle errors gracefully**: Use fallback values for non-critical subtasks
7. **Stay within token budget**: Monitor total token usage
8. **Test incrementally**: Validate each subtask before combining
