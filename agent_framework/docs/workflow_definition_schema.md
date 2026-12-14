# Workflow Definition Schema

## Overview

The Workflow Definition Schema provides a comprehensive specification for defining agent workflows in the agent-framework. It supports sequential, parallel, DAG (Directed Acyclic Graph) and single-task execution, enabling complex multi-step task orchestration with well-defined data contracts between AgentComponents.

**Schema Location:** `agent_framework/schemas/workflow_definition_schema.json`

**Version:** 1.0.0

## Key Features

- **Multiple Execution Strategies**: Sequential, parallel, DAG, and single-task modes
- **Rich Node Types**: Task, group, aggregator, conditional, loop, switch, and human nodes
- **Dependency Resolution**: Explicit execution dependencies between nodes
- **Data Flow Management**: Input/output mappings with transformation support
- **Result Aggregation**: Multiple strategies for combining parallel outputs
- **AgentComponent Integration**: Full configuration for runtime component instantiation
- **Schema Reuse**: Extensive use of `$ref` to existing common definitions
- **MCP Tools**: Task nodes can list tools from MCP servers configured on the engine

The [README](../../README.md#workflow-building) describes how the engine runs these definitions (error handling, failure semantics, intermediate outputs, MCP tools); this page is the field reference.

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
| `inherited_constraints` | object | No | Constraints applied to all nodes (see [Inherited Constraints](#inherited-constraints)) |
| `validation` | object | No | Flags that switch groups of checks off; a missing flag means `true` (see [Validation](#validation)) |
| `hooks` | object | No | Lifecycle event hooks (see [Lifecycle Hooks](#lifecycle-hooks)) |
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
- `file`: Reference external schema file (path relative to the engine's schema directories: your `schema_dirs` in order, then the bundled schemas; e.g. `"file_path": "my_schema.json"`). Schema and prompt files, and the `$ref`s in schema files, must stay inside the schema or prompt directory: `..`, absolute paths and symlinks out of it are refused.
- `reference`: Use JSON Schema `$ref` (e.g., `"reference": "common/subtask.json#/$defs/subtask_package"`)

## Node Types

### Task Node

Represents a single AgentComponent execution. Every node type also accepts `dependencies`, `error_handling` (see [Error Handling](#4-error-handling)) and `orchestration_hints`, and a `timeout` (`{"value": 30, "unit": "seconds"}`; units `milliseconds`, `seconds`, `minutes`, `hours`) that limits each attempt of the node: LLM requests get the time left as their request timeout, and an attempt that runs past it fails and goes through `error_handling` (see [Failure Semantics](../../README.md#failure-semantics)).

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

Any failed member fails the group. With `"group_execution": "sequential"` (the default), the group stops at its first failed member and later members don't run, unless that member is a group marked `orchestration_hints.can_fail_gracefully` (and not `critical_for_success`).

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
- `merge`: Deep merge of all outputs (lists are concatenated); `merge_fields` limits it to those top-level fields
- `first_success`: Use the first successful result
- `all_required`: Require all sources to succeed
- `best_score`: Select result with highest `score_field`
- `concat`: Concatenate array outputs
- `custom`: Call the function registered as `custom_aggregator` with `engine.register_custom_aggregator(name, fn)`; it receives the list of source outputs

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
- `count`: Run the body `count` times (at most `max_iterations`)
- `until_success`: Repeat until every body node succeeds in an iteration
- `until_condition`: Repeat until `success_condition` is true (checked before each iteration)
- `for_each`: Iterate over each item of the array at `iterate_over`; `filter_condition` skips items (see the [README](../../README.md#node-types))

`max_iterations` (1-100, default 10) caps every loop. The loop's output is `{"iterations": n, "results": [...]}`, one entry per iteration mapping each body node to its output.

**Loop Context and Data Flow:**

When using `for_each` loops, nodes within the `loop_body` can access special loop context:

1. **Current Item Reference**: `{loop_node_id}_current_item`
   - Available to all nodes in the loop body
   - Provides access to the current iteration's item
   - Example: `"from": "process_items_current_item.output"` (the item itself) or `"process_items_current_item.output.data"` (its `data` field)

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
    "condition": "$.workflow_input.document_type == 'contract'",
    "if_true": "contract_analysis",
    "if_false": "general_analysis"
  }
}
```

The output is `{condition_result, branch_executed, branch_output}`. The branch's output can also be mapped by its own ID, e.g. `contract_analysis.output`, which keeps the last output of a branch inside a loop when a later iteration doesn't take it. The same holds for a switch's cases.

### Switch Node

Routes execution to one of multiple branches based on a string value. This is ideal for multi-way routing scenarios like selecting prompt builders based on method recommendations (as the bundled workflow builder does).

```json
{
  "node_id": "method_router",
  "node_type": "switch",
  "name": "Prompt Method Router",
  "dependencies": ["method_recommender"],
  "switch_config": {
    "switch_field": "method_recommender.output.recommendation.primary_method",
    "cases": {
      "RICE": "rice_prompt_builder",
      "CREATE": "create_prompt_builder",
      "Chain-of-Thought": "chain_of_thought_prompt_builder",
      "Few-Shot": "few_shot_prompt_builder",
      "RTF": "rtf_prompt_builder",
      "Zero-Shot Direct": "zero_shot_prompt_builder",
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

### Human Node

Asks a person and waits for the answer (human-in-the-loop). The run is `suspended` until someone takes one of the node's actions through the engine's escalation store (`WorkflowEngine(..., escalations=EscalationStore(store))`; see the README's *Human-in-the-Loop* section).

```json
{
  "node_id": "review_reply",
  "node_type": "human",
  "name": "Review Reply",
  "dependencies": ["draft_reply"],
  "input_mapping": { "reply": { "from": "draft_reply.output.reply" } },
  "human_config": {
    "title": "Approve the reply to the customer",
    "message": "Check the drafted reply before it is sent.",
    "severity": "medium",
    "timeout_seconds": 86400,
    "on_timeout": "reject",
    "actions": [
      { "id": "approve", "label": "Approve", "outcome": "continue" },
      {
        "id": "edit",
        "label": "Edit and approve",
        "outcome": "continue",
        "response_schema": {
          "source_type": "inline",
          "inline": { "type": "object", "required": ["reply"], "properties": { "reply": { "type": "string" } } }
        }
      },
      { "id": "reject", "label": "Reject", "outcome": "fail" }
    ]
  }
}
```

**Human Configuration (`human_config`):**
- `title` (required): One line for the person's inbox
- `message`: What to check or decide
- `severity`: `low`, `medium` (default), `high` or `critical`
- `presentation`: how the studio's run page asks, `form` (default: the action buttons and response forms) or `chat` (a conversation). For a chat, map these into the context: `history` (a list of `{question, answer}`; the last unanswered question is shown), and optionally `progress` (0–100), `ready` (true once there is a proposal) and `proposal` (`task_name`, `task_description`). The action whose response schema requires one string is answered with the message box; the others are buttons. See the prebuilt `agent_framework/workflows/build_a_workflow.json`.
- `timeout_seconds` and `on_timeout` (together): after this long, the action `on_timeout` is taken (responder `"timeout"`). Waiting doesn't count against workflow or node timeouts.
- `actions` (required, at least one, unique `id`s): each with `id`, `label`, optional `description`, `outcome` and optional `response_schema`, a schema source (`inline`, `file`, `reference`) that the person's response must satisfy

**Outcomes:**
- `continue`: the node's output is `{"action": "<id>", "response": <response or null>, "responder": "<name>"}`, so later nodes map `review_reply.output.response.reply` or branch on `review_reply.output.action`
- `skip`: the node is skipped (status `skipped`)
- `fail`: the node fails; its `error_handling` applies (e.g. a fallback), without retries

To let a person decide when a node of any type *fails*, use the error handling strategy `escalate` with `"wait_for_human": true` and an optional `escalation` (`title`, `message`, `severity`, `timeout_seconds` with `on_timeout`, and `actions`, a subset of `retry`, `provide_output`, `skip`, `fail`). `retry` runs the node once more, with an optional note added to a task node's prompt; `provide_output` takes a response checked against the node's output schema as its output.

The node's mapped input (`input_mapping`) is shown to the person as the escalation's context. Validation checks that only human nodes have a `human_config`, that action IDs are unique, that `on_timeout` names an action and comes with `timeout_seconds`, and that inline response schemas are valid JSON Schemas. A dry run takes the first action with a placeholder response.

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
      "transform": "analysis_level"
    }
  }
}
```

`transform` is applied to the resolved value: a dot path into it (`analysis_level`, `items.0`), or `length`, `keys` or `values`. An unresolvable source fails the node unless the mapping is `optional` (then `default` is used).

**Source Path Patterns:**
- `workflow_input` - Direct workflow input
- `workflow_input.field` - Specific field from workflow input
- `{node_id}.output` - Complete output from a node
- `{node_id}.output.field` - Specific field from node output
- `{node_id}.output.field.nested` - Nested field access
- `{loop_node_id}_current_item.output` - The current item of a `for_each` loop (inside its `loop_body`)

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

The workflow output is built from the nodes with `is_workflow_output: true` (or, if none is marked, the top-level leaf nodes, where a dependency on a node inside a container counts as one on the container): each output goes under its `workflow_output_field`, or is merged in when the field isn't set.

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
      "selected_model": "qwen-2.5-72b-instruct-q4",
      "suggested_model": "llama-3.1-70b-instruct",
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
      "file_path": "my_component/correction.md"
    },
    "tools": [{"server": "crm", "tool": "lookup_customer"}],
    "max_tool_calls": 10
  }
}
```

- `model_requirements.selected_model`: the model to call (a model id or a `${...}` template). Without it, the engine selects one from the model registry if it has one: `suggested_model` when that model meets the requirements, else the best-scoring registry model. Without a registry, the node's `suggested_model` (else the global one) is used as is, unchecked against the requirements. Otherwise the engine's `default_model` is used; with none of these the node fails with an error naming it. See the [Model Recommender Integration Guide](../../docs/model_recommender_integration_guide.md) for injection, templates and precedence.
- `execution_config`: `temperature`, `max_tokens`, `top_p`, `frequency_penalty`, `presence_penalty`, `stop_sequences` (sent as `stop`), `seed` (integer, for best-effort reproducible sampling); each may be a `${...}` template. Server-specific parameters such as vLLM's `top_k`, `repetition_penalty` and `min_p` are not supported yet.
- `inject_recommendation`: whether the model and execution parameters of an upstream model recommender are injected for keys the node doesn't set (default `true`, or `global_config.default_inject_recommendation`). With `false`, nothing is injected; `${...}` templates still resolve.
- `max_retries`: total LLM attempts per execution, with escalating schema guidance and correction (default 3). Separate from `error_handling.max_retries`, which re-runs the whole node.
- `tools` / `max_tool_calls`: MCP tools the node may call and its call budget; see [MCP Tools](../../README.md#mcp-tools).

### Prompt Source Types

- **inline**: Direct text in the schema
- **file**: External markdown/text file (path relative to the engine's prompt directory)
- **component**: The system prompt of a component directory (loads `prompts/{component}/system.md`)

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
    "default_inject_recommendation": true,
    "max_parallel_nodes": 10,
    "workflow_timeout": {
      "value": 15,
      "unit": "minutes"
    },
    "preserve_intermediate_outputs": true
  }
}
```

- Node values take precedence over these defaults, key by key.
- `max_parallel_nodes` overrides the engine's `max_parallel` for this workflow.
- `workflow_timeout` applies unless `execute(..., timeout_seconds=...)` is given; it is checked before every node attempt (also inside groups and loops), and each LLM request gets the time left as its timeout.
- `default_model_requirements.suggested_model` is used when a node has no `suggested_model` of its own: with a model registry only if it meets the requirements, without one as is (it takes precedence over the engine's `default_model`).
- `default_inject_recommendation`: default for `agent_component.inject_recommendation` (default `true`); a node's own value overrides it.
- `preserve_intermediate_outputs`: see [Intermediate Outputs](../../README.md#intermediate-outputs).

## Inherited Constraints

`inherited_constraints` (set by the workflow builder from the decomposed task) apply to every node of the workflow; there are no node-level constraints.

```json
{
  "inherited_constraints": {
    "domain": "legal",
    "tone": "formal",
    "audience": null,
    "token_budget": 20000,
    "other_constraints": [],
    "max_node_execution_time_seconds": 60
  }
}
```

- `domain`, `tone`, `audience`: the ones that are set are appended to the system prompt of every task node as a `## Constraints` section (`- Domain: legal`, `- Tone: formal`); unset (`null`) ones are left out.
- `token_budget`: an integer is the number of tokens (prompt and completion, as reported by the LLM in `usage.total_tokens`) all task nodes of one run may use together, including nodes in groups, loops and branches and failed attempts. Each task node's `max_tokens` is capped at the tokens left when it starts. Once none are left, no further node starts (not retried and no `error_handling` applies): the run returns the results of the nodes that ran, `result.success` is `false`, `result.error` says the budget was exhausted and `result.metadata["token_budget_exhausted"]` is `true`. A container node that was cut off has a failed result with `metadata.token_budget_exhausted`. With an integer budget, `result.metadata["tokens_used"]` holds the total. The budget is approximate: prompt tokens are not capped, and nodes that run in parallel each get the tokens left when they start. A label (`"tight"`, `"moderate"`, `"generous"`) is descriptive only.
- `max_node_execution_time_seconds`: limits each attempt of every node like a node `timeout` (the smaller one applies).
- `other_constraints`: descriptive only.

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

### Single Task

For one-step workflows and testing: runs the workflow's only top-level node (one that no group, loop, conditional, switch or fallback runs; its children run as usual). Validation rejects a `single_task` workflow with more than one top-level node and names the extra nodes; use `sequential`, `parallel` or `dag` for those.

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

All in [`agent_framework/examples/workflows/`](../examples/workflows/); the README has the [full list](../../README.md#quick-start).

### 1. Sequential Pipeline (Inline Mode)

**File:** `simple_sequential_workflow.json`

A 3-step customer feedback analysis pipeline demonstrating:
- Sequential execution strategy
- Inline schema definitions
- Simple data flow between nodes
- Progressive analysis (extract → analyze → report)

### 2. Parallel Analysis (DAG Mode)

**File:** `parallel_analysis_workflow.json`

A multi-perspective document analysis demonstrating:
- DAG execution with parallel branches
- Multiple independent analysis nodes
- Result aggregation from parallel sources
- Complex input/output mappings

### 3. Every Node Type

**File:** `support_ticket_triage.json`

Switch, conditional, group, loop and aggregator nodes in one workflow.

### 4. Meta-Workflow Builder (File-Based Mode)

**File:** `workflow_builder_template.json`

An example of an LLM-assembled builder layout, ending in an LLM `assemble_workflow` node (the role of the standalone `WorkflowAssembler` component), demonstrating:
- File-based schema references
- Component prompt sources
- Group and loop nodes
- Complex dependency graphs

It validates but is not the builder that `engine.build()` runs; that one is `agent_framework/workflows/workflow_builder.json`.

### 5. Human-in-the-Loop

**File**: `examples/workflows/reply_approval.json`

A task drafts a reply; a human node asks a person to approve, edit or reject it, and the run waits until they answer.

## Validation

`engine.validate(definition)` (also run by `execute()`) returns `(is_valid, errors)`. The definition checks are `WorkflowValidator.validate()`, the single place `validate()`, `execute()`, `get_execution_plan()` and the [Workflow Studio](../../README.md#workflow-studio) all use; the engine adds only the hook and escalation handler names it has registered. It checks:

- **Schema**: the definition against `workflow_definition_schema.json` (unknown keys, types, ranges, `error_handling` and template syntax)
- **References**: dependencies, `consumed_by`, group members, conditional and switch branches and fallback nodes name existing nodes
- **Cycles**: no circular dependencies
- **Run cycles**: nodes don't run each other in a cycle through `group_nodes`, `loop_body`, conditional or switch branches or fallbacks. A node's fallback is its effective one: its `error_handling` over `global_config.default_error_handling`, so a default fallback node needs its own `error_handling` if it would otherwise fall back to itself. Such a cycle never runs (each of its nodes counts as contained) or recurses, calling the model each time, e.g. `Nodes run each other in a cycle: first_step -> second_step -> first_step (...); it cannot execute`
- **Data flow**: every `input_mapping` source is `workflow_input...`, a dependency's output, or a loop context reference
  - Nodes in a `loop_body` may reference `{loop_node_id}_current_item` and sibling body nodes without listing them as dependencies
  - Nodes outside the loop may not use these loop-only references
- **Config templates**: every `${...}` template in `execution_config` or `model_requirements.selected_model` references `workflow_input...` or `<node_id>.output...` of an existing upstream node (a dependency, directly or transitively, an `input_mapping` source or a container that runs the node) or is a loop context reference, e.g. `Node 'summarize' execution_config.temperature template '${ghost.output.t}' references non-existent node 'ghost'`
- **Component schemas**: agent component `input_schema`/`output_schema` sources are complete and inline schemas are valid JSON Schemas
- **Aggregators, switches and loops**: their sources, cases and configuration are valid
- **`single_task`**: the workflow has at most one top-level node
- **Orchestration hints**: no node sets both `can_fail_gracefully` and `critical_for_success` to `true`, e.g. `Node 'fetch' sets both orchestration_hints can_fail_gracefully and critical_for_success to true; a critical node cannot fail gracefully, so set at most one of them`
- **MCP tools**: nodes only name servers the engine has (checked by the engine)

Not checked before running: whether the path inside an upstream node's output exists (a missing path fails the node at run time unless a default applies).

The `validation` block switches groups of these checks off; a missing flag (or block) means `true`:

```json
{
  "validation": {
    "validate_data_flow": true,
    "validate_dependencies": true,
    "validate_schemas": true
  }
}
```

| Flag | When `false`, skips |
|------|---------------------|
| `validate_dependencies` | nothing any more: **References** and **Cycles** are still checked, since the engine can't run a node before or without what it depends on, and their errors say they were checked anyway |
| `validate_data_flow` | **Data flow** and **Config templates** |
| `validate_schemas` | **Component schemas**: each agent component `input_schema`/`output_schema` has the field its `source_type` needs (`inline`, `file_path` or `reference`) and an inline schema is a valid draft-07 JSON Schema |

The other checks always run: **Schema** (the definition itself; the other checks rely on it), **References**, **Cycles**, **Run cycles**, **Aggregators, switches and loops**, **`single_task`**, **Orchestration hints**, hook and escalation handler names (`engine.validate()`) and **MCP tools**. A data flow or component schema error that was not checked fails the node when it runs.

Custom validators are not supported; validate data with a task or conditional node, or in an `on_node_complete` hook.

## Lifecycle Hooks

Hook into workflow execution events. Each value names a function registered with `engine.register_hook(name, fn)`, called with one context dict:

```python
engine.register_hook("log_start", log_start)
engine.register_hook("audit_node", audit_node)
```

```json
{
  "hooks": {
    "on_start": "log_start",
    "on_node_complete": "audit_node"
  }
}
```

The hooks are `on_start`, `on_node_start`, `on_node_complete`, `on_node_error`, `on_complete` and `on_error`.

| Hook | Context |
|------|---------|
| `on_start` | `workflow_id`, `workflow_input`, `timestamp` |
| `on_complete` | `workflow_id`, `result`, `execution_time_ms`, `nodes_executed`, `nodes_failed`, `timestamp` |
| `on_error` | `workflow_id`, `error`, `error_type`, `execution_time_ms`, `timestamp` |
| `on_node_start` | `node_id`, `node_type`, `workflow_id`, `timestamp` |
| `on_node_complete` | `node_id`, `node_type`, `workflow_id`, `output`, `execution_time_ms`, `success`, `timestamp` |
| `on_node_error` | `node_id`, `node_type`, `workflow_id`, `error`, `error_type`, `execution_time_ms`, `timestamp` |

A hook that fails doesn't fail the workflow; a warning is logged. A hook (or `escalation_handler`) name that isn't registered is not called: it is skipped with a warning, and `engine.validate()` reports it. Only an engine created with `allow_import_hooks=True` imports unregistered names as `module.function` paths (validation then accepts any dotted path without importing it); use it only for definitions you trust, never for ones from users or `build()`. For run history without code, use a [`WorkflowStatusLogger`](../../README.md#workflow-status-logging).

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
        "max_retries": 5,
        "escalation_handler": "page_on_call"
      }
    }
  ]
}
```

Strategies: `retry` (default), `skip`, `fallback` (with `fallback_node`), `escalate` (with `escalation_handler`, a function registered with `engine.register_escalation_handler(name, fn)`; see [Lifecycle Hooks](#lifecycle-hooks) for unregistered names; with `wait_for_human` a person decides instead of failing the node, see [Human Node](#human-node)) and `fail`. `max_retries` (0-5, default 2) counts re-runs after the first attempt; every strategy except `fail` retries first. See [Error Handling](../../README.md#error-handling).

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

- `can_fail_gracefully: true`: the node may fail without failing the workflow (see [Failure Semantics](../../README.md#failure-semantics)).
- `critical_for_success: true`: a failure of the node always fails the workflow. It overrides `can_fail_gracefully`, so validation rejects a node that sets both to `true`. With neither set, a failure fails the workflow as well.
- `parallel_candidate: true`: with the `parallel` strategy, such nodes are started first.

## Generating Workflows from a Task

`WorkflowEngine.build()` turns task clarifier output into a workflow definition: one task node per decomposed subtask (`node_id` = `subtask_id`, with its dependencies, data contracts, generated prompt, model and tools). See [Using the Workflow Builder](../../README.md#using-the-workflow-builder).

## Runtime Execution

At runtime, the workflow engine:

1. **Validates** the workflow definition (see [Validation](#validation))
2. **Resolves** schema and prompt sources when each node runs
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
