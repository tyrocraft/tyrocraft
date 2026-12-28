# Workflow Definition Schema

## Overview

The Workflow Definition Schema provides a comprehensive specification for defining agent workflows in Tyrocraft. It supports sequential, parallel, DAG (Directed Acyclic Graph) and single-task execution, enabling complex multi-step task orchestration with well-defined data contracts between AgentComponents.

**Schema Location:** `tyrocraft/schemas/workflow_definition_schema.json`

**Version:** 1.0.0

This page is the field reference, and says how the engine treats each field. How to run a definition and read its result is in [Running Workflows](../../docs/guide/running-workflows.md).

<!-- BEGIN GENERATED: toc -->
- [Overview](#overview)
- [Schema Structure](#schema-structure)
  - [Root Properties](#root-properties)
  - [Workflow Input/Output](#workflow-inputoutput)
- [Node Types](#node-types)
  - [Task Node](#task-node)
  - [Group Node](#group-node)
  - [Aggregator Node](#aggregator-node)
  - [Loop Node](#loop-node)
  - [Conditional Node](#conditional-node)
  - [Switch Node](#switch-node)
  - [Human Node](#human-node)
  - [Function Node](#function-node)
  - [Tool Node](#tool-node)
  - [Workflow Node](#workflow-node)
- [Data Flow](#data-flow)
  - [Input Mapping](#input-mapping)
  - [Fixed Values and Templates](#fixed-values-and-templates)
  - [One Field of Every Item](#one-field-of-every-item)
  - [Available Models and Tools](#available-models-and-tools)
  - [Output Mapping](#output-mapping)
- [AgentComponent Configuration](#agentcomponent-configuration)
  - [Prompt Source Types](#prompt-source-types)
- [Global Configuration](#global-configuration)
- [Error Handling](#error-handling)
- [Inherited Constraints](#inherited-constraints)
- [Execution Strategies](#execution-strategies)
  - [Sequential](#sequential)
  - [Parallel](#parallel)
  - [DAG (Directed Acyclic Graph)](#dag-directed-acyclic-graph)
  - [Single Task](#single-task)
- [Schema References](#schema-references)
- [Example Workflows](#example-workflows)
- [Validation](#validation)
- [Lifecycle Hooks](#lifecycle-hooks)
- [Best Practices](#best-practices)
  - [1. Schema Reuse](#1-schema-reuse)
  - [2. Clear Node Dependencies](#2-clear-node-dependencies)
  - [3. Orchestration Hints](#3-orchestration-hints)
- [Generating Workflows from a Task](#generating-workflows-from-a-task)
- [Runtime Execution](#runtime-execution)
- [Related Schemas](#related-schemas)
<!-- END GENERATED: toc -->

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
- `file`: Reference external schema file, e.g. `"file_path": "my_schema.json"` (looked up as described in [Your own schemas and prompts](../../README.md#quick-start))
- `reference`: Use JSON Schema `$ref` (e.g., `"reference": "common/subtask.json#/$defs/subtask_package"`)

**Input given as strings.** `"validation": { "coerce_types": true }` in `workflow_input` (default `false`) is for inputs from forms, CSV rows or environment variables. Before the input is validated, a string becomes the integer, number or boolean its schema asks for:

- Only strings in JSON notation are converted: `"5"`, `"0.5"`, `"true"`, but not `"5.0"` for an integer, `"007"` or `"True"`.
- It applies in nested objects and arrays too, and to the first alternative of `anyOf` and `oneOf` that then fits. A value the schema already allows never changes: `"5"` stays a string for `["integer", "string"]`.
- What can't be converted stays as it is and fails validation as usual.
- The nodes and the `on_start` hook get the converted input. The dict you pass is not modified, and the recorded run shows the input as given.
- A workflow run by a [workflow node](#workflow-node) follows its own setting.

## Node Types

### Task Node

Represents a single AgentComponent execution. Every node type also accepts `dependencies`, `error_handling` (see [Error Handling](#error-handling)) and `orchestration_hints`, and a `timeout` (`{"value": 30, "unit": "seconds"}`; units `milliseconds`, `seconds`, `minutes`, `hours`) that limits each attempt of the node: LLM requests get the time left as their request timeout, and an attempt that runs past it fails and goes through `error_handling` (see [Failure Semantics](../../docs/guide/running-workflows.md#failure-semantics)).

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

The group's output maps each member's node ID to its output. A failed member fails the group, whose [`error_handling`](#error-handling) then applies, unless the member is marked `orchestration_hints.can_fail_gracefully` (and not `critical_for_success`): the group goes on without it and leaves it out of its output.

- `"group_execution": "sequential"` (the default) stops at the first member that fails the group; later members don't run.
- `"group_execution": "parallel"` lets all members finish; the error names every one that failed.

A retry of the group [keeps what worked](#error-handling).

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
- `merge`: Deep merge of all outputs (lists are concatenated, so give sources distinct keys); `merge_fields` limits it to those top-level fields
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
    "max_iterations": 50
  }
}
```

**Loop Condition Types:**
- `count`: Run the body `count` times (at most `max_iterations`)
- `until_success`: Repeat until an iteration doesn't fail; the loop fails if none of `max_iterations` succeeds. A failed iteration has an empty entry in `results`. A person's decision that fails a node ends the loop at once (see [Error Handling](#error-handling))
- `until_condition`: Repeat until `success_condition` is true (checked before each iteration)
- `for_each`: Iterate over each item of the list at `iterate_over`, a path or JSONPath (its first match) as in a [condition](#conditional-node); `filter_condition` skips items (see [Filtering items](#filtering-items)), and `max_parallel_iterations` runs several at the same time (see [Parallel iterations](#parallel-iterations))

`max_iterations` (1-100, default 10) caps every loop. The loop's output is `{"iterations": n, "results": [...]}`, one entry per iteration mapping each body node to its output. With `accumulate_results: false` (default `true`), `results` holds only the last iteration's entry and `iterations` is still the full count: for long loops, or if only the last attempt matters.

`loop_body` is required; a loop with an empty list does nothing. A body node that fails ends its iteration and, except with `until_success`, the loop. One marked `orchestration_hints.can_fail_gracefully` (and not `critical_for_success`) doesn't: the iteration goes on without it, and its entry leaves the node out.

#### Filtering items

A `for_each` loop can skip items with a `filter_condition`, evaluated for each item with the item available as `item`. It uses the same expressions as [conditional nodes](#conditional-node):

```json
"loop_config": {
  "condition_type": "for_each",
  "iterate_over": "method_recommendations.output.items",
  "filter_condition": "item.method == 'RICE'",
  "loop_body": ["build_rice_prompt"]
}
```

- **Forms.** Comparisons such as `item.score >= workflow_input.min_score`, JSONPath such as `$.item.tags[0] == 'urgent'`, and truthy checks such as `item.method`. A missing field counts as `null`.
- **Limit.** `max_iterations` counts the processed items, not the skipped ones. The loop's metadata reports `items_total` and `items_filtered_out`.
- **Errors.** A condition that can't be evaluated for an item fails the loop.
- **Scope.** `filter_condition` is only valid with `for_each`.

#### Parallel iterations

A `for_each` loop runs its iterations one after another. With `max_parallel_iterations` (default 1), up to that many run at the same time, each with the body's nodes in sequence:

```json
"loop_config": {
  "condition_type": "for_each",
  "iterate_over": "workflow_input.messages",
  "loop_body": ["summarize_message"],
  "max_parallel_iterations": 3
}
```

- **Each iteration has its own data.** Its nodes read the current item, the outputs of their own iteration and those from before the loop, not the outputs of other iterations. Leave the default if an iteration builds on the one before; `filter_condition` can't read outputs of the loop's body either. The other loop types always run in sequence, and validation refuses the setting for them.
- **Results.** `results` is in item order, whatever finishes first, and nodes after the loop that read a body node's output get the last item's.
- **The limit is per loop** and separate from `max_parallel`: nested parallel loops, and loops that run in parallel, multiply. Mind what a local model server can take.
- **Failure and limits.** Once an iteration fails, or the token budget or time is used up, no other starts. Those running finish, then the loop fails; its retry [keeps what worked](#error-handling) and goes on with the others. A cancelled run stops them all.
- **Side effects** happen side by side: tools that change something run in any order, and a person may get several questions of the loop at once.
- **[Agent memory](../../docs/guide/running-workflows.md#agent-memory).** What one iteration learns no longer reaches those that already run.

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

Conditions are either simple paths (`node_id.output.field`, `workflow_input.field`) or JSONPath (`$.workflow_input.items[0].price > 100`), optionally compared with `==`, `!=`, `>`, `>=`, `<`, `<=`. A simple path reads the same value as in an [input mapping](#input-mapping), list positions included: `cost.output.results.0.value > 100`. A missing field or a position outside the list counts as `null`.

The output is `{condition_result, branch_executed, branch_output}`. The branch's output can also be mapped by its own ID, e.g. `contract_analysis.output`, which keeps the last output of a branch inside a loop when a later iteration doesn't take it. The same holds for a switch's cases.

If one branch is a human node, `control` still sends it some cases after its limit was changed, to check the new one ([decision limits](../../docs/guide/analytics.md#decision-limits)):

```json
"conditional_config": {
  "condition": "cost.output.total > 150",
  "if_true": "approve",
  "control": { "condition": "cost.output.total > 100", "share": 0.2 }
}
```

A random `share` (0 to 1) of the cases that only the condition in `control` sends to the human node go there too. Then `condition_result` is that of the branch taken, and the output has `control: true`. It is ignored if the other branch asks a person too, also inside a group for example, and in a dry run. A project can also have the cases checked that no condition sends to a person ([stricter limits](../../docs/guide/analytics.md#stricter-limits)); their output is the same.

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
- `control`: Optional random checks after cases were changed so that they no longer go to a person ([categories](../../docs/guide/analytics.md#categories)), e.g. `{"cases": {"travel": "approve"}, "share": 0.2}`. A random `share` (0 to 1) of these cases goes to the human node named there instead of its own route, and the output has `control: true`. It is ignored if the case's own route has a human node, also inside a group for example, and in a dry run. If you remove `control` later and nothing else leads to the human node, remove that too: it would run every time.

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
- `suggest_changes`: whether recommendations may learn from the decisions at this node: [limits](../../docs/guide/analytics.md#decision-limits), [categories](../../docs/guide/analytics.md#categories) and [reasons for rejection](../../docs/guide/analytics.md#reasons-for-rejection); unset, yes unless an action has `approves`
- `auto_reject`: cases that are [rejected without asking](../../docs/guide/human-in-the-loop.md#rejecting-without-asking) because a field is empty; each entry has `if_empty`, `action`, `response` and `check_share`
- `presentation`: how the studio's run page asks, `form` (default: the action buttons and response forms) or `chat` (a conversation). For a chat, map these into the context: `history` (a list of `{question, answer}`; the last unanswered question is shown), and optionally `progress` (0–100), `ready` (true once there is a proposal) and `proposal` (`task_name`, `task_description`). The action whose response schema requires one string is answered with the message box; the others are buttons. See the prebuilt `tyrocraft/workflows/clarify_task.json`.
- `timeout_seconds` and `on_timeout` (together): after this long, the action `on_timeout` is taken (responder `"timeout"`), without a response even if its `response_schema` needs one. Waiting doesn't count against workflow or node timeouts.
- `actions` (required, at least one, unique `id`s): each with `id`, `label`, optional `description`, `outcome` and optional `response_schema`, a schema source (`inline`, `file`, `reference`) that the person's response must satisfy
  - `approves` (with `outcome` `continue`): the IDs of [tool nodes](#tool-node) after this one whose calls the action [approves too](../../docs/guide/human-in-the-loop.md#approving-a-decision-and-its-calls-at-once), so that they don't ask again. Validation reports a node that is no tool node, or that doesn't run after the human node in the same iteration of the loops around it.

**Outcomes:**
- `continue`: the node's output is `{"action": "<id>", "response": <response or null>, "responder": "<name>"}`, so later nodes map `review_reply.output.response.reply` or branch on `review_reply.output.action`
- `skip`: the node is skipped (status `skipped`)
- `fail`: the node fails; its [`error_handling`](#error-handling) applies (e.g. a fallback), without retries

To let a person decide when a node of any type *fails*, use the error handling strategy `escalate` with `"wait_for_human": true` and an optional `escalation` (`title`, `message`, `severity`, `timeout_seconds` with `on_timeout`, and `actions`, a subset of `retry`, `provide_output`, `skip`, `fail`). What each action does is in [Human-in-the-Loop](../../docs/guide/human-in-the-loop.md#when-a-node-fails).

The node's mapped input (`input_mapping`) is shown to the person as the escalation's context. Validation checks that only human nodes have a `human_config`, that action IDs are unique, that `on_timeout` names an action and comes with `timeout_seconds`, that inline response schemas are valid JSON Schemas, and that `auto_reject` only rejects, with a valid response and for one of the node's inputs. Its field is also compared with the schema of its source, as those of an input mapping are. A dry run takes the first action with a placeholder response.

### Function Node

Calls a Python function instead of a model: deterministic work such as assembling, converting or checking data. The function is a built-in or one registered with `engine.register_function(name, fn)` (a registered name overrides a built-in):

```json
{
  "node_id": "assemble",
  "node_type": "function",
  "name": "Assemble Workflow",
  "dependencies": ["decompose_task"],
  "input_mapping": { "decomposition": { "from": "decompose_task.output" } },
  "function_config": {
    "function": "assemble_workflow",
    "output_schema": { "source_type": "reference", "reference": "common/workflow.json" }
  }
}
```

The function is called as `fn(input_data, context)` (sync or async) with the node's mapped input and a `FunctionContext` (`node_id`, `workflow_id`, `run_id`, the run's `available` models, tools and workflows, the `schema_loader` and the run's `tool_approval`), and returns a dict, the node's output, which is validated against `output_schema` when one is set. Raising `FunctionError(message, output=...)` fails the node and keeps `output` as its result. Validation rejects a function the engine doesn't know: `Node 'x' references unknown function 'y' (register it with register_function)`.

Built-in functions (`tyrocraft/core/functions.py`):

- `assemble_workflow`: assembles a workflow definition from the [workflow builder's](../../docs/guide/building-workflows.md) outputs (`task_clarifier_output`, `decomposition`, `contracts`, `subtask_results`), validates it and checks its tools; with `without_model`, a step that needs a model is an error; returns `workflow_definition` and `validation` (`is_valid`, `errors`). An invalid definition fails the node with both kept.
- `plan_batches` and `join_contracts`: the workflow builder's batches of a large plan's steps for the data contract designer, and its joined answers with each step's `position_in_workflow` and `data_flow` filled in
- `first_given`: the first of its inputs, in their order, that isn't empty (else `{}`); fails without any input
- `choose_plan`: the workflow builder's plan: `given`, else `decomposed`. To a given plan it adds `step_details` (`step_id`, `details`), and `gaps` (`step_id`, `question`) without details are reported as warnings; `assigned_tools` (`subtask_id`, `tool` or `reason`) are the tools of its steps. It fails for a plan without steps, and `without_model` for one with subtasks if the run has no tools. Its `agent_tools` says whether the run has tools and a model with `function_calling`
- `steps_without_tool`: the subtasks of a `given` plan that still need a tool for a workflow `without_model`
- `subtasks_for_models`: the subtasks that the workflow builder makes a prompt for, i.e. not those that become tool nodes; none `without_model`
- `check_items`: takes the `results` of a loop whose body nodes have the error handling `skip`, and fails if an item failed (one of its nodes has no output), e.g. `2 of 20 items failed`. The loop then still runs every item, but the workflow doesn't hide a failure.

### Tool Node

Calls one tool of an [MCP server](../../docs/guide/mcp.md) without a model, for data a later node needs or for an action whose arguments are already known. The mapped input is the tool's arguments:

```json
{
  "node_id": "load_customer",
  "node_type": "tool",
  "name": "Load Customer",
  "dependencies": [],
  "input_mapping": { "customer_id": { "from": "workflow_input.customer_id" } },
  "tool_config": {
    "server": "crm",
    "tool": "lookup_customer",
    "output_schema": { "source_type": "inline", "inline": { "type": "object", "required": ["plan"] } }
  }
}
```

- **Output.** The JSON object the tool returns, or `{"result": ...}` with any other value or text. It is validated against `output_schema` when one is set.
- **Errors.** A failed tool call fails the node, and its `error_handling` applies.
- **Approval.** Tools with [side effects](../../docs/guide/mcp.md#mcp-tools) wait for approval as in a task node, unless a [human node's action](../../docs/guide/human-in-the-loop.md#approving-a-decision-and-its-calls-at-once) approved this call before, or the project lets the tool run [unattended](../../docs/guide/mcp.md#mcp-tools). A call that is not approved fails the node, without retries.
- **Dry run.** The output is the smallest valid value of `output_schema`, or `{}` without one. Only the tools of servers that [allow it](../../docs/guide/mcp.md#mcp-tools), such as the basic tools, are called.
- **Validation.** The engine must have the server; tool nodes and only they have a `tool_config`.

### Workflow Node

Runs another workflow, e.g. one prebuilt workflow after another:

```json
{
  "node_id": "clarify",
  "node_type": "workflow",
  "dependencies": [],
  "input_mapping": { "message": { "from": "workflow_input.message" } },
  "workflow_config": { "workflow": "prebuilt:clarify_task.json", "version": "2.2.0" }
}
```

`workflow_config.workflow` names the workflow file: `prebuilt:<file>` for a prebuilt workflow, else a file of the engine's workflows (`WorkflowEngine(workflows_dir=...)`, or its asset catalog's; the studio and CLI pass their `--workflows`). The node's mapped input is the workflow's input, and the workflow's output the node's.

**Pinning.** A node can say which state of the workflow it was made for:

| `workflow_config` | If the workflow is different |
|---|---|
| `version` alone | the run fails before its first node |
| `input_schema_hash`, `output_schema_hash` | the run fails before its first node if that schema changed, whatever the version |
| `version` with a hash | another version only gives a warning (in the log and on the workflow's page in the Studio) as long as the pinned schemas are the same |

So with the hashes, a workflow can be improved without touching those that call it. `WorkflowEngine.pin_workflow(file)` returns the `workflow_config` with the workflow's current version and hashes. The hashes are of the schemas with their references resolved. Texts (`title`, `description`, `examples`) and the order of keys and of `required` don't count; every other change does, also a new optional field. The error names the new hash.

The workflow runs as its own run (`tyrocraft/core/subworkflows.py`):

- Its run record has `parent_run_id` and `parent_node_id`, and the node's execution record its `child_run_id`. Its run ID derives from the parent run's ID and the node's path, so a parent run that a worker resumes from its checkpoints ([Human-in-the-Loop](../../docs/guide/human-in-the-loop.md)) resumes the child run too, as does a new run that [resumes](../../docs/guide/studio.md) a failed one; a node run again (a retry) starts a new child run, which goes on where the failed one stopped if it gets the same input (`resumed_from`). The outputs it restores went through JSON, as in every resumed run: a function that returned a `date` finds a string.
- It uses the engine's settings (models, MCP servers, registered functions and hooks, escalation store) and its own timeout; the parent run's clock stops while it runs.
- While a human node of the child waits for a person, the parent run is `suspended` too; the answer resumes both.
- A failed child run fails the node (`Workflow '<file>' (run <id>) failed: ...`), keeping the child's output; cancelling the parent run cancels the child run.

Validation loads each referenced workflow and reports one that can't be loaded or isn't what the node pins, one that calls the workflow itself (directly or through others: `... calls a -> b: a workflow must not call itself`) and, from `engine.validate()`, the referenced workflow's own problems. A run with such a reference fails before its first node.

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
    },
    "language": {
      "value": "en"
    }
  }
}
```

Each entry has exactly one of `from`, the path of a value to copy, and `value`, a [fixed value or template](#fixed-values-and-templates). A source without a value (missing or `null`) fails the node, unless the entry has a `default`, which is used then, or is `optional`: then the field is left out.

`transform` is applied to the value: a dot path into it (`analysis_level`, `items.0`), `length`, `keys` or `values`, or `*` for [every item of a list](#one-field-of-every-item).

**Source Path Patterns:**
- `workflow_input` - Direct workflow input
- `workflow_input.field` - Specific field from workflow input
- `{node_id}.output` - Complete output from a node
- `{node_id}.output.field` - Specific field from node output
- `{node_id}.output.field.nested` - Nested field access
- `{node_id}.output.list.0.field` - An item of a list by its position, counted from 0
- `{loop_node_id}_current_item.output` - The current item of a `for_each` loop (inside its `loop_body`)
- `available.models`, `available.tools`, `available.workflows` - The run's [available models, tools and workflows](#available-models-and-tools)

### Fixed Values and Templates

`value` is any JSON value. Strings in it, also inside lists and objects (not their keys), can contain `${...}` with a source path:

```json
"input_mapping": {
  "from_unit": { "value": "km" },
  "expressions": { "value": ["(${load.output.amount}) * 1.19"] }
}
```

- **Only one `${...}`** in a string: the string becomes what the path reads, with its type.
- **In a text**, strings are inserted as they are and anything else as JSON: `5`, `1.5`, `true`, `[1, "a"]`, `{"a": 1}`. What is inserted is not searched for templates.
- **A path without a value** (missing or `null`) fails the node with an error that names the path, unless `default` or `optional` applies, to the whole entry. The fixed value `null` is passed on as `null`.
- **A literal `${`** is written `\${`, in JSON `"\\${"`. A `$` alone needs nothing: `$${load.output.amount}` is `$5`.
- **Formulas**: put parentheses around a value, as it may be negative. Templates calculate nothing: that is what the `calculate` tool and [`conditional`](#conditional-node) nodes are for.

### One Field of Every Item

`*` in a `transform` applies the rest of it to every item of a list and collects the results, e.g. the results of a loop whose body has the node `convert`:

```json
"numbers": { "from": "each.output.results", "transform": "*.convert.value" }
```

Items without the field, or with `null` there, are left out, e.g. those whose branch with `convert` didn't run. So the list can be shorter than the source, and a misspelled field gives an empty list. A second `*` gives a list per item. `*` on anything but a list fails the node.

### Available Models and Tools

A schema field marked with `"x-available"` only accepts the IDs of models, tools or workflows the run can use:

```json
{ "type": "string", "x-available": { "source": "models", "capabilities": ["function_calling"] } }
```

The marker is `"models"`, `"tools"`, `"workflows"` or an object with `source` and filters on the entries' fields (`capabilities`, `provider`, `server`, ...; a list value must be contained, any other value equal). When a run starts, the engine turns each marker in the schemas it resolves into an `enum` of the matching `model_id`s, `tool_id`s or workflow files, so an invented ID fails validation and an agent component is asked to correct it. A string field takes one ID; an array of marked items takes several, within its `minItems`, `maxItems` and `uniqueItems`. In the [Workflow Studio](../../docs/guide/studio.md) a marked field is a picker.

The available lists are the same ones `available.models`, `available.tools` and `available.workflows` give to an `input_mapping`, `condition` or `switch_field`: the registry's models (or the default model) the engine's MCP tools and the workflows [offered to the workflow builder](../../docs/guide/building-workflows.md#existing-workflows-as-steps). A run that uses neither markers nor these sources skips discovery; one that does determines the lists once at its start (or takes them from `execute(..., available=...)`) and keeps them with its checkpoints, so a resumed run reuses them. A run that uses models fails at its start when there are none.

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

- `model_requirements` (optional): a node without them gets the engine's `default_model`, or without one the registry's first model: nothing says which of them fits better.
- `model_requirements.selected_model`: the model to call (a model id or a `${...}` template). Without it, the engine selects one from the model registry if it has one: `suggested_model` when that model meets the requirements, else the best-scoring registry model. Without a registry, or with an empty one, the node's `suggested_model` (else the global one) is used as is, unchecked against the requirements. Otherwise the engine's `default_model` is used (also by the builder's own nodes in `engine.build()`); with none of these the node fails with an error naming it: there is no implicit default model. See the [Model Recommender Integration Guide](../../docs/model_recommender_integration_guide.md) for injection, templates and precedence.
- `execution_config`: `temperature`, `max_tokens`, `top_p`, `frequency_penalty`, `presence_penalty`, `stop_sequences` (sent as `stop`), `seed` (integer, for best-effort reproducible sampling); each may be a `${...}` template. Server-specific parameters such as vLLM's `top_k`, `repetition_penalty` and `min_p` are not supported yet.
- `inject_recommendation`: whether the model and execution parameters of an upstream model recommender are injected for keys the node doesn't set (default `true`, or `global_config.default_inject_recommendation`). With `false`, nothing is injected; `${...}` templates still resolve.
- `max_retries`: total LLM attempts per execution, with escalating schema guidance and correction (default 3). Separate from `error_handling.max_retries`, which re-runs the whole node.
- `tools` / `max_tool_calls`: MCP tools the node may call and its call budget; see [MCP Tools](../../docs/guide/mcp.md#mcp-tools).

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
- `workflow_timeout` applies unless `execute(..., timeout_seconds=...)` or the engine's `timeout_override_seconds` is given; it is checked before every node attempt (also inside groups and loops), and each LLM request gets the time left as its timeout.
- `default_model_requirements.suggested_model` is used when a node has no `suggested_model` of its own: with a model registry only if it meets the requirements, without one as is (it takes precedence over the engine's `default_model`).
- `default_inject_recommendation`: default for `agent_component.inject_recommendation` (default `true`); a node's own value overrides it.
- `preserve_intermediate_outputs`: see [Intermediate Outputs](../../docs/guide/running-workflows.md#intermediate-outputs).

## Error Handling

A node's `error_handling` (or `global_config.default_error_handling` for nodes without one) decides what happens when it fails:

```json
"error_handling": {
  "strategy": "fallback",
  "max_retries": 2,
  "fallback_node": "summarize_simple"
}
```

`max_retries` (0-5, default 2) counts the retries after the first attempt, so the default is three attempts. For an `until_success` loop the default is 0, because its iterations are its attempts.

**A retry keeps what worked.** If a group, a loop, a branch or a [workflow node](#workflow-node) is retried, it goes on at the node that failed: nodes that finished keep their output, so a booking isn't made twice because the mail after it failed. It doesn't matter how far out the retry is, or whether a person chose it. The node that failed itself runs again, with all it does. A `for_each` loop keeps its items and what its filter chose.

To run all steps again, for example so that a model writes a new draft when the check after it fails, put them into an [`until_success`](#loop-node) loop. Each of its iterations runs its whole body, also what worked; if the loop itself is retried, or a node around it, it starts over. So a tool that changes something is better placed after such a loop than in it.

Every strategy except `fail` retries first and only then acts:

| Strategy | After the retries are used up |
|----------|-------------------------------|
| `retry` (default) | The node fails |
| `skip` | The node succeeds with an empty output; `metadata.skipped_due_to_error` holds the error |
| `fallback` | `fallback_node` runs in its place (required; it must be another node in the workflow and only runs as a fallback) |
| `escalate` | `escalation_handler` (a registered name, see [Lifecycle Hooks](#lifecycle-hooks)) is called with the error context, then the node fails; with `"wait_for_human": true` a person decides instead ([Human-in-the-Loop](../../docs/guide/human-in-the-loop.md)) |
| `fail` | Never retries: the first error fails the node |

A person's decision that fails a node is final: a human node's `fail` action, *Fail the node* on a failed node (`wait_for_human`) or a tool node's call that was not approved. Neither the node nor a node around it, at any depth and also across [workflow nodes](#workflow-node), is retried because of it; their strategies still act (e.g. a `fallback`).

Unknown keys, unknown strategies and fallback references to missing nodes are rejected when the workflow is validated.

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
- `token_budget`: an integer is the number of tokens (prompt and completion, as reported by the LLM in `usage.total_tokens`) all task nodes of one run may use together, including nodes in groups, loops and branches and failed attempts. Each task node's `max_tokens` is capped at the tokens left when it starts. Once none are left, no further node starts (not retried and no `error_handling` applies): the run returns the results of the nodes that ran, `result.success` is `false`, `result.error` says the budget was exhausted and `result.metadata["token_budget_exhausted"]` is `true`. A container node that was cut off has a failed result with `metadata.token_budget_exhausted`. With an integer budget, `result.metadata["tokens_used"]` holds the total. The budget is approximate: prompt tokens are not capped, and nodes that run in parallel each get the tokens left when they start. A label (`"tight"`, `"moderate"`, `"generous"`) is descriptive only and counts as no budget. The engine can set a [default and an override](../../docs/guide/running-workflows.md#failure-semantics), also for `max_tokens`.
- `max_node_execution_time_seconds`: limits each attempt of every node like a node `timeout` (the smaller one applies).
- `other_constraints`: descriptive only.

## Execution Strategies

| Strategy | Description | Use Case |
|----------|-------------|----------|
| `sequential` | Nodes execute one at a time in dependency order | Simple pipelines, ordered processing |
| `parallel` | Independent nodes execute concurrently (up to `max_parallel`) | Fan-out processing, multi-perspective analysis |
| `dag` | Respects full dependency graph | Complex workflows with mixed dependencies |
| `single_task` | Executes the only top-level node (validation rejects more) | Testing, simple transformations |

Nodes listed as children of a container (`group_nodes`, `loop_config.loop_body`, conditional branches, switch cases) are executed by that container only, never on their own, so only the selected branch of a conditional or switch runs.

When more nodes are ready than `max_parallel` allows (`parallel` and `dag`), the node with the most nodes left in its chain, itself included, starts first, whatever they take; equal ones start in the order of the definition.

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

With `parallel` and `dag`, a node starts as soon as its own dependencies are done, whatever else is still running: `analyze` above doesn't wait for `validate`. Declare every node whose output a node reads in its `dependencies`. As a safeguard, a node whose condition, mapping or template names the output of a node that is fewer dependencies away from the start waits for that one too. After a failure that may not be tolerated, running nodes finish and no other starts.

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

The example workflows, one per feature, are listed in the [Quick Start](../../README.md#quick-start).

## Validation

`engine.validate(definition)` (also run by `execute()`) returns `(is_valid, errors)`. The definition checks are `WorkflowValidator.validate()`, the single place `validate()`, `execute()`, `get_execution_plan()` and the [Workflow Studio](../../docs/guide/studio.md) all use; the engine adds only the hook and escalation handler names it has registered. It checks:

- **Schema**: the definition against `workflow_definition_schema.json` (unknown keys, types, ranges, `error_handling` and template syntax)
- **References**: dependencies, `consumed_by`, group members, conditional and switch branches and fallback nodes name existing nodes
- **Cycles**: no circular dependencies
- **Run cycles**: nodes don't run each other in a cycle through `group_nodes`, `loop_body`, conditional or switch branches or fallbacks. A node's fallback is its effective one: its `error_handling` over `global_config.default_error_handling`, so a default fallback node needs its own `error_handling` if it would otherwise fall back to itself. Such a cycle never runs (each of its nodes counts as contained) or recurses, calling the model each time, e.g. `Nodes run each other in a cycle: first_step -> second_step -> first_step (...); it cannot execute`
- **Data flow**: every `input_mapping` entry has exactly one of `from` and `value`, and every source, also in a `${...}` of a `value`, is `workflow_input...`, a dependency's output, `available.models`/`available.tools`, or a loop context reference
  - Nodes in a `loop_body` may reference `{loop_node_id}_current_item` and sibling body nodes without listing them as dependencies
  - Nodes outside the loop may not use these loop-only references
- **Config templates**: every `${...}` template in `execution_config` or `model_requirements.selected_model` references `workflow_input...` or `<node_id>.output...` of an existing upstream node (a dependency, directly or transitively, an `input_mapping` source or a container that runs the node) or is a loop context reference, e.g. `Node 'summarize' execution_config.temperature template '${ghost.output.t}' references non-existent node 'ghost'`
- **Component schemas**: agent component `input_schema`/`output_schema` sources are complete and inline schemas are valid JSON Schemas
- **Node configs**: every task, group, conditional, aggregator and loop node has its `agent_component`, `group_nodes`, `conditional_config`, `aggregation_config` or `loop_config`, e.g. `Task node 'summarize' is missing agent_component`
- **Aggregators, switches and loops**: their sources, cases and configuration are valid
- **Tool nodes**: tool nodes and only they have a `tool_config`
- **Function nodes**: function nodes and only they have a `function_config`; that it names a function the engine knows is checked by the engine
- **Workflow nodes**: workflow nodes and only they have a `workflow_config`; the engine checks the workflows they name (see [Workflow Node](#workflow-node))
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

The other checks always run: **Schema** (the definition itself; the other checks rely on it), **References**, **Cycles**, **Run cycles**, **Node configs**, **Aggregators, switches and loops**, **Function nodes**, **Tool nodes**, **Workflow nodes**, **`single_task`**, **Orchestration hints**, hook and escalation handler names (`engine.validate()`) and **MCP tools**. A data flow or component schema error that was not checked fails the node when it runs.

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

Escalation handlers are registered the same way (`engine.register_escalation_handler("page_on_call", page_on_call)`, called with the error context). Handlers, hooks and tool approval handlers may be `async def` functions: the engine awaits them on the run's event loop. Synchronous ones run in a thread, so they never block other nodes.

A hook that fails doesn't fail the workflow; a warning is logged. A definition cannot import code: a name that isn't registered is not called (a hook is skipped with a warning; an escalation handler is logged as failed and the node fails as usual), and `engine.validate()` reports it. Only an engine created with `allow_import_hooks=True` imports unregistered names as `module.function` paths (validation then accepts any dotted path without importing it); use it only for definitions you trust, never for ones from users or `build()`. For run history without code, use a [`WorkflowStatusLogger`](../../docs/guide/status-logging.md).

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

### 3. Orchestration Hints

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

- `can_fail_gracefully: true`: the node may fail without failing the workflow, or the group or loop it is in (see [Failure Semantics](../../docs/guide/running-workflows.md#failure-semantics)).
- `critical_for_success: true`: a failure of the node always fails the workflow. It overrides `can_fail_gracefully`, so validation rejects a node that sets both to `true`. With neither set, a failure fails the workflow as well.
- `parallel_candidate: true`: of nodes that would start [in the order of the definition](#execution-strategies), such nodes start first.

## Generating Workflows from a Task

`WorkflowEngine.build()` turns task clarifier output into a workflow definition: one task node per decomposed subtask (`node_id` = `subtask_id`, with its dependencies, data contracts, generated prompt, model and tools; a tool node for one that is a [direct tool call](../../docs/guide/building-workflows.md#direct-tool-calls)), and nodes for the [control flow](../../docs/guide/building-workflows.md#control-flow) of the task. See [Using the Workflow Builder](../../docs/guide/building-workflows.md#using-the-workflow-builder).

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
