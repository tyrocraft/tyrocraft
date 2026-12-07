# Workflow Definition Schema

## Overview

The Workflow Definition Schema provides a comprehensive specification for defining agent workflows in the agent-framework. It supports sequential, parallel, DAG (Directed Acyclic Graph), and recursive execution patterns, enabling complex multi-step task orchestration with well-defined data contracts between AgentComponents.

**Schema Location:** `agent_framework/schemas/workflow_definition_schema.json`

**Version:** 1.0.0

## Key Features

- **Multiple Execution Strategies**: Sequential, parallel, DAG, and single-task modes
- **Rich Node Types**: Task, group, aggregator, conditional, loop, and switch nodes
- **Dependency Resolution**: Explicit execution dependencies between nodes
- **Data Flow Management**: Input/output mappings with transformation support
- **Result Aggregation**: Multiple strategies for combining parallel outputs
- **AgentComponent Integration**: Full configuration for runtime component instantiation
- **Schema Reuse**: Extensive use of `$ref` to existing common definitions

## Schema Structure

### Root Properties

| Property | Type | Required | Description |
|----------|------|----------|-------------|
| `workflow_id` | string | Yes | Unique identifier (pattern: `^[a-z][a-z0-9_]*$`) |
| `workflow_name` | string | Yes | Human-readable name |
| `description` | string | No | Detailed description |
| `version` | string | Yes | Semantic version (e.g., "1.0.0") |
| `execution_strategy` | enum | Yes | `sequential`, `parallel`, `dag`, or `single_task` |
| `workflow_input` | object | Yes | Input schema specification |
| `workflow_output` | object | Yes | Output schema specification |
| `nodes` | array | Yes | Array of workflow nodes |
| `global_config` | object | No | Default configuration for all nodes |
| `inherited_constraints` | object | No | Constraints applied to all nodes |
| `validation` | object | No | Workflow validation configuration |
| `hooks` | object | No | Lifecycle event hooks |
| `metadata` | object | No | Workflow tracking metadata |
| `tags` | array | No | Categorization tags |

### Workflow Input/Output

Both `workflow_input` and `workflow_output` follow the same pattern with a `schema_source` reference:

```json
{
  "workflow_input": {
    "schema": {
      "source_type": "inline",
      "inline": {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["input_field"],
        "properties": {
          "input_field": { "type": "string" }
        }
      }
    },
    "description": "Description of expected input"
  }
}
```

**Schema Source Types:**
- `inline`: Embed JSON Schema directly
- `file`: Reference external schema file (path relative to the schema directory, e.g. `"file_path": "my_schema.json"`)
- `reference`: Use JSON Schema `$ref` (e.g., `"reference": "common/subtask.json#/$defs/subtask_package"`)

## Node Types

### Task Node

Represents a single AgentComponent execution.

```json
{
  "node_id": "analyze_data",
  "node_type": "task",
  "name": "Data Analysis",
  "description": "Analyze input data and extract insights",
  "dependencies": ["preprocess"],
  "input_mapping": {
    "data": { "from": "preprocess.output.cleaned_data" }
  },
  "output_mapping": {
    "consumed_by": ["generate_report"],
    "is_workflow_output": false
  },
  "agent_component": {
    "input_schema": { "source_type": "inline", "inline": {...} },
    "output_schema": { "source_type": "inline", "inline": {...} },
    "system_prompt": { "source_type": "inline", "inline": "..." },
    "model_requirements": {
      "required_capabilities": ["reasoning", "json_output"],
      "reasoning_depth": "intermediate"
    },
    "execution_config": {
      "temperature": 0.3,
      "max_tokens": 4000
    }
  },
  "orchestration_hints": {
    "can_fail_gracefully": false,
    "critical_for_success": true,
    "parallel_candidate": false
  }
}
```

### Group Node

Groups multiple nodes with a shared execution strategy.

```json
{
  "node_id": "parallel_analyses",
  "node_type": "group",
  "name": "Parallel Analysis Group",
  "description": "Run multiple analyses in parallel",
  "dependencies": ["preprocess"],
  "group_nodes": ["analysis_a", "analysis_b", "analysis_c"],
  "group_execution": "parallel"
}
```

### Aggregator Node

Combines outputs from multiple source nodes.

```json
{
  "node_id": "combine_results",
  "node_type": "aggregator",
  "name": "Results Aggregation",
  "dependencies": ["analysis_a", "analysis_b", "analysis_c"],
  "aggregation_config": {
    "strategy": "merge",
    "source_nodes": ["analysis_a", "analysis_b", "analysis_c"],
    "merge_fields": ["findings", "recommendations"]
  }
}
```

**Aggregation Strategies:**
- `merge`: Combine all outputs into a single object
- `first_success`: Use the first successful result
- `all_required`: Require all sources to succeed
- `best_score`: Select result with highest score
- `concat`: Concatenate array outputs

### Loop Node

Iterates over items or repeats until a condition is met.

```json
{
  "node_id": "process_items",
  "node_type": "loop",
  "name": "Process Each Item",
  "dependencies": ["extract_items"],
  "loop_config": {
    "condition_type": "for_each",
    "iterate_over": "extract_items.output.items",
    "loop_body": ["process_item", "classify_item"],
    "max_iterations": 50,
    "accumulate_results": true
  }
}
```

**Loop Condition Types:**
- `count`: Fixed number of iterations
- `until_success`: Repeat until success condition met
- `until_condition`: Repeat until JSONPath condition is true
- `for_each`: Iterate over each item in an array

**Loop Context and Data Flow:**

When using `for_each` loops, nodes within the `loop_body` can access special loop context:

1. **Current Item Reference**: `{loop_node_id}_current_item`
   - Available to all nodes in the loop body
   - Provides access to the current iteration's item
   - Example: `"from": "process_items_current_item.output.data"`

2. **Sibling Node References**: Nodes in the same `loop_body`
   - Can reference each other without explicit dependencies
   - Data flows within the iteration context
   - Example: Node `classify_item` can reference `process_item.output.result`

**Example Loop with Context:**
```json
{
  "nodes": [
    {
      "node_id": "extract_subtask",
      "node_type": "task",
      "dependencies": [],
      "input_mapping": {
        "subtask": {"from": "subtask_processing_current_item.output.data"}
      }
    },
    {
      "node_id": "process_subtask",
      "node_type": "task",
      "dependencies": [],
      "input_mapping": {
        "extracted": {"from": "extract_subtask.output.result"},
        "original": {"from": "subtask_processing_current_item.output.data"}
      }
    },
    {
      "node_id": "subtask_processing",
      "node_type": "loop",
      "dependencies": [],
      "loop_config": {
        "condition_type": "for_each",
        "iterate_over": "workflow_input.subtasks",
        "loop_body": ["extract_subtask", "process_subtask"],
        "max_iterations": 20
      }
    }
  ]
}
```

In this example:
- Both `extract_subtask` and `process_subtask` can reference `subtask_processing_current_item`
- `process_subtask` can reference `extract_subtask` as a sibling in the same loop
- These references are validated correctly even though nodes aren't in explicit dependencies

### Conditional Node

Branches execution based on a condition.

```json
{
  "node_id": "check_type",
  "node_type": "conditional",
  "name": "Type Check",
  "conditional_config": {
    "condition": "$.input.document_type == 'contract'",
    "if_true": "contract_analysis",
    "if_false": "general_analysis"
  }
}
```

### Switch Node

Routes execution to one of multiple branches based on a string value. This is ideal for multi-way routing scenarios like selecting prompt builders based on method recommendations.

```json
{
  "node_id": "method_router",
  "node_type": "switch",
  "name": "Prompt Method Router",
  "dependencies": ["method_recommender"],
  "switch_config": {
    "switch_field": "method_recommender.output.recommended_method",
    "cases": {
      "RICE": "rice_prompt_builder",
      "CREATE": "create_prompt_builder",
      "Chain-of-Thought": "cot_prompt_builder",
      "Few-Shot": "few_shot_prompt_builder",
      "RTF": "rtf_prompt_builder",
      "Zero-Shot": "zero_shot_prompt_builder",
      "ReAct": "react_prompt_builder"
    },
    "default": "zero_shot_prompt_builder"
  }
}
```

**Switch Configuration:**
- `switch_field`: JSONPath or dot-notation path to the field containing the switch value
- `cases`: Object mapping case values (strings) to node IDs to execute
- `default`: Optional node ID to execute when no case matches

**Switch Field Patterns:**
- Simple path: `workflow_input.method`
- Node output: `node_id.output.field`
- JSONPath: `$.workflow_input.recommended_method`

**Example Use Cases:**
- Route to different prompt builders based on method recommendation
- Direct workflow to different processors based on document type
- Select analysis strategy based on complexity level

## Data Flow

### Input Mapping

Maps data sources to node inputs:

```json
{
  "input_mapping": {
    "text": {
      "from": "workflow_input.document.content"
    },
    "context": {
      "from": "preprocess.output.metadata",
      "optional": true,
      "default": {}
    },
    "settings": {
      "from": "workflow_input.settings",
      "transform": "$.analysis_level"
    }
  }
}
```

**Source Path Patterns:**
- `workflow_input` - Direct workflow input
- `workflow_input.field` - Specific field from workflow input
- `{node_id}.output` - Complete output from a node
- `{node_id}.output.field` - Specific field from node output
- `{node_id}.output.field.nested` - Nested field access

### Output Mapping

Defines how node outputs are consumed:

```json
{
  "output_mapping": {
    "consumed_by": ["next_node", "parallel_node"],
    "is_workflow_output": true,
    "workflow_output_field": "analysis_result"
  }
}
```

## AgentComponent Configuration

Each task node contains an `agent_component` configuration:

```json
{
  "agent_component": {
    "input_schema": {
      "source_type": "file",
      "file_path": "my_component_input_schema.json"
    },
    "output_schema": {
      "source_type": "file",
      "file_path": "my_component_output_schema.json"
    },
    "system_prompt": {
      "source_type": "component",
      "component": "task_decomposer"
    },
    "model_requirements": {
      "suggested_model": "gpt-4",
      "required_capabilities": ["reasoning", "json_output"],
      "optional_capabilities": ["code_generation"],
      "reasoning_depth": "advanced",
      "min_context_window": 32000,
      "structured_output": "json_schema",
      "domain_tags": ["reasoning", "instruction"]
    },
    "execution_config": {
      "temperature": 0.3,
      "max_tokens": 8000,
      "stop_sequences": []
    },
    "max_retries": 3,
    "correction_prompt": {
      "source_type": "file",
      "file_path": "prompts/my_component/correction.md"
    }
  }
}
```

### Prompt Source Types

- **inline**: Direct text in the schema
- **file**: External markdown/text file
- **component**: Reference to a PrebuiltAgentComponent (auto-loads from `prompts/{component}/system.md`)

## Global Configuration

Set defaults for all nodes:

```json
{
  "global_config": {
    "default_model_requirements": {
      "required_capabilities": ["reasoning", "json_output"],
      "reasoning_depth": "intermediate"
    },
    "default_execution_config": {
      "temperature": 0.3,
      "max_tokens": 4000
    },
    "default_error_handling": {
      "strategy": "retry",
      "max_retries": 3
    },
    "max_parallel_nodes": 10,
    "workflow_timeout": {
      "value": 15,
      "unit": "minutes"
    },
    "preserve_intermediate_outputs": true
  }
}
```

## Execution Strategies

### Sequential

Nodes execute in dependency order, one at a time:

```
[preprocess] → [analyze] → [generate_report]
```

### Parallel

Independent nodes execute concurrently:

```
                ┌─→ [analysis_a] ─┐
[preprocess] ─→├─→ [analysis_b] ─├→ [aggregate]
                └─→ [analysis_c] ─┘
```

### DAG (Directed Acyclic Graph)

Complex dependency patterns:

```
[input] ─→ [preprocess] ─→ [extract] ─→ [analyze] ─┐
              │                                      ├→ [report]
              └─→ [validate] ────────────────────────┘
```

## Schema References

The workflow schema extensively references existing common definitions:

| Reference | Location | Purpose |
|-----------|----------|---------|
| `workflow_node` | `common/workflow.json#/$defs/workflow_node` | Node structure |
| `agent_component_config` | `common/workflow.json#/$defs/agent_component_config` | Component config |
| `input_mapping` | `common/workflow.json#/$defs/input_mapping` | Data source mapping |
| `output_mapping` | `common/workflow.json#/$defs/output_mapping` | Output routing |
| `aggregation_config` | `common/workflow.json#/$defs/aggregation_config` | Result aggregation |
| `loop_config` | `common/workflow.json#/$defs/loop_config` | Loop configuration |
| `conditional_config` | `common/workflow.json#/$defs/conditional_config` | Branching logic |
| `switch_config` | `common/workflow.json#/$defs/switch_config` | Multi-way routing |
| `execution_strategy` | `common/enums.json#/$defs/execution_strategy` | Strategy enum |
| `node_type` | `common/enums.json#/$defs/node_type` | Node type enum |
| `model_requirements` | `common/orchestration.json#/$defs/model_requirements` | Model config |
| `execution_config` | `common/orchestration.json#/$defs/execution_config` | LLM parameters |
| `error_handling_config` | `common/orchestration.json#/$defs/error_handling_config` | Error handling |
| `orchestration_hints` | `common/workflow.json#/$defs/orchestration_hints` | Execution hints |
| `inherited_constraints` | `common/workflow.json#/$defs/inherited_constraints` | Task constraints |
| `workflow_metadata` | `common/metadata.json#/$defs/workflow_metadata` | Metadata |

## Example Workflows

### 1. Sequential Pipeline (Inline Mode)

**File:** `examples/workflows/simple_sequential_workflow.json`

A 3-step customer feedback analysis pipeline demonstrating:
- Sequential execution strategy
- Inline schema definitions
- Simple data flow between nodes
- Progressive analysis (extract → analyze → report)

### 2. Parallel Analysis (DAG Mode)

**File:** `examples/workflows/parallel_analysis_workflow.json`

A multi-perspective document analysis demonstrating:
- DAG execution with parallel branches
- Multiple independent analysis nodes
- Result aggregation from parallel sources
- Complex input/output mappings

### 3. Meta-Workflow Builder (File-Based Mode)

**File:** `examples/workflows/workflow_builder_template.json`

A meta-workflow that builds other workflows, demonstrating:
- File-based schema references
- PrebuiltAgentComponent prompt sources
- Group nodes with parallel execution
- Loop nodes for iteration
- Complex dependency graphs

## Validation

The schema supports built-in validation:

```json
{
  "validation": {
    "validate_data_flow": true,
    "validate_dependencies": true,
    "validate_schemas": true
  }
}
```

**Validation Checks:**
- **Data Flow**: All input sources exist and are valid
  - Validates standard node references in `input_mapping`
  - Validates `workflow_input` references
  - **Loop Context Validation**: Automatically validates loop-specific references:
    - `{loop_node_id}_current_item` references for nodes in `loop_body`
    - Sibling node references within the same `loop_body`
    - Ensures loop context references are only used by nodes inside the loop
- **Dependencies**: No circular dependencies
- **Schemas**: Output schemas match downstream input requirements

**Loop Context Validation:**

The validator understands loop execution context and allows:
1. Nodes in `loop_body` to reference `{loop_node_id}_current_item` without it being a real node
2. Nodes in `loop_body` to reference sibling nodes without explicit dependencies
3. Prevents nodes outside loops from referencing loop-specific virtual nodes

This enables workflows with `for_each` loops to work correctly without false validation errors.

**Note**: Custom validators are not supported. The workflow engine provides comprehensive built-in validation, and additional validation or conditional execution logic can be implemented using conditional nodes, orchestration hints, and error handling strategies.

## Lifecycle Hooks

Hook into workflow execution events:

```json
{
  "hooks": {
    "on_start": "hooks.workflow.on_start",
    "on_node_start": "hooks.workflow.on_node_start",
    "on_node_complete": "hooks.workflow.on_node_complete",
    "on_node_error": "hooks.workflow.on_node_error",
    "on_complete": "hooks.workflow.on_complete",
    "on_error": "hooks.workflow.on_error"
  }
}
```

## Best Practices

### 1. Schema Reuse

Prefer `$ref` to common definitions over duplicating schemas:

```json
// Good - reuse existing definition
"model_requirements": {
  "$ref": "common/orchestration.json#/$defs/model_requirements"
}

// Avoid - duplicating schema structure
"model_requirements": {
  "type": "object",
  "properties": { ... }  // Duplicated
}
```

### 2. Clear Node Dependencies

Explicitly declare all dependencies:

```json
{
  "node_id": "generate_report",
  "dependencies": ["analyze_data", "validate_results"],
  ...
}
```

### 3. Appropriate Execution Strategy

- **Sequential**: When order matters and tasks are dependent
- **Parallel**: When tasks are independent and can run concurrently
- **DAG**: For complex workflows with mixed dependencies

### 4. Error Handling

Define error handling at both node and global levels:

```json
{
  "global_config": {
    "default_error_handling": {
      "strategy": "retry",
      "max_retries": 3
    }
  },
  "nodes": [
    {
      "node_id": "critical_task",
      "error_handling": {
        "strategy": "escalate",
        "max_retries": 5
      }
    }
  ]
}
```

### 5. Orchestration Hints

Provide hints for runtime optimization:

```json
{
  "orchestration_hints": {
    "can_fail_gracefully": true,
    "critical_for_success": false,
    "parallel_candidate": true
  }
}
```

## Migration from Task Decomposer Output

The workflow definition schema is designed to consume outputs from the existing `task_decomposer` component. The mapping is:

| Task Decomposer Output | Workflow Definition |
|------------------------|---------------------|
| `execution_plan.type` | `execution_strategy` |
| `execution_plan.subtasks[].subtask` | `nodes[].subtask` |
| `execution_plan.subtasks[].context.dependencies` | `nodes[].dependencies` |
| `execution_plan.subtasks[].orchestration_hints` | `nodes[].orchestration_hints` |

## Runtime Execution

At runtime, the workflow engine:

1. **Validates** the workflow definition against this schema
2. **Resolves** all schema references and file paths
3. **Builds** a dependency graph from node dependencies
4. **Schedules** nodes based on execution strategy and dependencies
5. **Instantiates** AgentComponents for each task node
6. **Routes** data according to input/output mappings
7. **Aggregates** results from parallel/group nodes
8. **Produces** final workflow output

## Related Schemas

- `common/workflow.json` - Reusable workflow definitions
- `common/orchestration.json` - Model and execution configuration
- `common/subtask.json` - Subtask specifications
- `common/data_contract.json` - Data contract definitions
- `common/enums.json` - Enumeration types
- `common/metadata.json` - Metadata patterns
- `task_decomposer_output_schema.json` - Decomposition output format
- `universal_prompt_builder_input_schema.json` - Prompt builder contract
