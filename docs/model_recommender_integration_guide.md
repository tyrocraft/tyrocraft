# Model Recommender Integration Guide

## Overview

This guide explains how to integrate model recommender nodes with task execution nodes in the agent framework. Two approaches are supported:

1. **Template String Syntax** - Explicit parameter mapping using `${...}` syntax
2. **Automatic Parameter Injection** - Implicit parameter injection from upstream model recommender nodes

Both approaches enable seamless integration between model recommendation and task execution, reducing boilerplate and ensuring consistency.

## Table of Contents

- [Prerequisites](#prerequisites)
- [Approach 1: Template String Syntax](#approach-1-template-string-syntax)
- [Approach 2: Automatic Parameter Injection](#approach-2-automatic-parameter-injection)
- [Parameter Precedence Rules](#parameter-precedence-rules)
- [Best Practices](#best-practices)
- [Examples](#examples)

## Prerequisites

Your model recommender node must output data conforming to the `model_recommender_output_schema.json` schema:

```json
{
  "subtask_id": "task_123",
  "recommendation": {
    "selected_model": {
      "model_id": "gpt-4-turbo",
      "model_name": "GPT-4 Turbo",
      "provider": "OpenAI"
    },
    "execution_parameters": {
      "temperature": 0.7,
      "max_tokens": 2000,
      "top_p": 0.9,
      "frequency_penalty": 0.1
    },
    "selection_reasoning": {
      "primary_factors": ["reasoning_capability", "context_length"],
      "model_strengths": "Best for complex reasoning tasks",
      "parameter_rationale": "Balanced creativity and consistency"
    }
  },
  "metadata": {
    "models_evaluated": 5,
    "confidence": "high"
  }
}
```

## Approach 1: Template String Syntax

### Overview

Template strings allow you to explicitly reference upstream node outputs using the `${path}` syntax. This provides full transparency and control over parameter mapping.

### Syntax

```
${node_id.output.field.nested_field}
```

### Features

- ✅ Full transparency - you can see exactly where values come from
- ✅ Works with any node output, not just model recommenders
- ✅ Can be used for `model_requirements.selected_model` and for every `execution_config` value

### Example Workflow

```json
{
  "nodes": [
    {
      "node_id": "recommend_model",
      "node_type": "task",
      "agent_component": {
        "output_schema": {
          "source_type": "file",
          "file_path": "model_recommender_output_schema.json"
        }
      }
    },
    {
      "node_id": "execute_task",
      "node_type": "task",
      "dependencies": ["recommend_model"],
      "agent_component": {
        "model_requirements": {
          "selected_model": "${recommend_model.output.recommendation.selected_model.model_id}"
        },
        "execution_config": {
          "temperature": "${recommend_model.output.recommendation.execution_parameters.temperature}",
          "max_tokens": "${recommend_model.output.recommendation.execution_parameters.max_tokens}",
          "top_p": "${recommend_model.output.recommendation.execution_parameters.top_p}"
        }
      }
    }
  ]
}
```

### Where Templates Are Allowed

A template must be the whole value (`"${...}"`); it is not interpolated into longer strings.

| Field | Allowed values |
|-------|----------------|
| `model_requirements.selected_model` | model id string or template |
| `execution_config.temperature`, `max_tokens`, `top_p`, `frequency_penalty`, `presence_penalty`, `stop_sequences`, `seed` | typed value (range-checked by the schema) or template |

Other `model_requirements` fields (capabilities, reasoning depth, ...) are static and do not accept templates.

### Validation

`engine.validate()` (also run by `execute()`) rejects a template whose path does not start with `workflow_input` or `<node_id>.output`, names a node that does not exist, or names a node that is not upstream of the node using it (a dependency, directly or transitively, an `input_mapping` source or a container that runs the node; loop body nodes may also reference `{loop_id}_current_item` and sibling body nodes). For example:

```
Node 'execute_task' model_requirements.selected_model template '${recommend_model.output.recommendation.selected_model.model_id}' references node 'recommend_model' which is not upstream of it (not a dependency, directly or transitively)
```

Whether the path inside the upstream output exists is only known at run time.

### Resolution Rules

Templates are resolved when the node runs, after auto-injection and global defaults are applied:

1. The path is looked up in the stored outputs (`node_id.output...`) or the workflow input (`workflow_input...`).
2. If the path cannot be resolved, an `execution_config` value falls back to `global_config.default_execution_config[<key>]` when it exists.
3. Otherwise the node fails with a `DataRoutingError` naming the field (for example `execution_config.temperature`).
4. The resolved `execution_config` is validated against the schema (types and ranges); an out-of-range value from upstream fails the node with a clear error instead of reaching the LLM API.

`stop_sequences` is sent to the OpenAI API as `stop`; the other keys are sent as-is. Server-specific sampling parameters such as vLLM's `top_k`, `repetition_penalty` and `min_p` are not supported yet (the schema rejects them, and a recommender's `additional_params` are not injected).

> Sibling `"default"` / `"optional"` keys next to a template (as in earlier drafts of this guide) are **not** supported and are rejected by the schema. Use `global_config.default_execution_config` for fallbacks.

## Approach 2: Automatic Parameter Injection

### Overview

The framework can automatically detect model recommender output and inject parameters into downstream task nodes without explicit configuration. This reduces boilerplate and makes workflows more concise.

### How It Works

1. When a task node is executed (and injection is not switched off, see [Turning Injection Off](#turning-injection-off)), the framework searches its upstream nodes (see [Detection Logic](#detection-logic)) for model recommender output
2. If found, the framework automatically injects:
   - `model_requirements.selected_model` from `recommendation.selected_model.model_id`
   - `execution_config` from `recommendation.execution_parameters`, limited to the parameters a node's `execution_config` supports (others, such as `additional_params`, are skipped and logged at DEBUG)
3. Explicit configuration takes precedence over injected parameters

### Features

- ✅ Automatic and seamless - no configuration needed
- ✅ Reduces boilerplate in workflow definitions
- ✅ Respects explicit configuration (explicit > injected)
- ✅ Works for all nodes downstream of a model recommender, and only for those

### Example Workflow

```json
{
  "nodes": [
    {
      "node_id": "recommend_model",
      "node_type": "task",
      "agent_component": {
        "output_schema": {
          "source_type": "file",
          "file_path": "model_recommender_output_schema.json"
        }
      }
    },
    {
      "node_id": "execute_task",
      "node_type": "task",
      "dependencies": ["recommend_model"],
      "agent_component": {
        "input_schema": {...},
        "output_schema": {...},
        "system_prompt": {...}
      }
    }
  ]
}
```

### Detection Logic

The framework identifies model recommender output by checking for:
- A `recommendation` object at the top level
- `recommendation.selected_model`
- `recommendation.execution_parameters`

Only the outputs of the node's **upstream** nodes are checked, nearest first, and the nearest recommender wins. Upstream nodes are:

- the node's `dependencies`, and the nodes its `input_mapping` reads from (`<node_id>.output...`), followed transitively;
- the containers that run the node (group, loop, conditional and switch nodes; for a fallback node, the node it replaces), so a loop body node inherits what its loop depends on.

A recommender in a parallel branch, or later in the same loop body, is not upstream and is never used. For example, a recommender that chooses the model for a *generated* workflow doesn't change the models of the steps around it. With several recommenders upstream, use template strings to say which one a node should follow.

### Injection Behavior

Injection works per key, so explicit values always win:

| Scenario | Behavior |
|----------|----------|
| No explicit config | Model and all execution parameters injected |
| Explicit `selected_model` only | Execution parameters injected, explicit model kept |
| Some explicit `execution_config` keys | Missing keys injected, explicit keys kept |
| Everything explicit | Nothing injected |
| `inject_recommendation: false` | Nothing injected |

### Turning Injection Off

Injection is on by default. Set `agent_component.inject_recommendation: false` on a task node to keep it from receiving the recommended model and execution parameters, even when a model recommender is upstream; the node then gets its values from the remaining sources in [Parameter Precedence Rules](#parameter-precedence-rules). Template strings still resolve, so the node can take individual values from the recommender explicitly.

`global_config.default_inject_recommendation` sets the default for all task nodes; a node's own `inject_recommendation` overrides it. For example, to inject only into one node:

```json
{
  "global_config": {"default_inject_recommendation": false},
  "nodes": [
    {
      "node_id": "execute_task",
      "dependencies": ["recommend_model"],
      "agent_component": {
        "inject_recommendation": true
      }
    }
  ]
}
```

## Parameter Precedence Rules

For each `execution_config` key and for `selected_model`, the first source that provides a value wins:

1. **Node-level configuration** (`agent_component.execution_config` / `model_requirements.selected_model`), including template strings, which are resolved in place
2. **Auto-injection** from an upstream model recommender, unless `inject_recommendation` is `false`
3. **Global defaults** (`global_config.default_execution_config`)
4. **Model registry selection** or **suggested model**: only when no model has been chosen by 1–3. With a model registry: the node's `suggested_model`, else the global `suggested_model`, if it meets the requirements, else the best-fitting registry model. Without a registry: the node's `suggested_model`, else the global one, used unvalidated (logged at INFO)
5. **Engine default** (`WorkflowEngine(default_model=...)`): only for `selected_model`, when 1–4 chose no model. With no model at all the node fails with an error naming it; there is no implicit default

An unresolved template falls back to the global default for that key (see [Resolution Rules](#resolution-rules)).

### Example

```json
{
  "global_config": {
    "default_execution_config": {
      "temperature": 0.5,
      "max_tokens": 2000,
      "top_p": 0.95
    }
  },
  "nodes": [{
    "node_id": "recommend_model",
    "agent_component": {
      "output_schema": {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
    }
  }, {
    "node_id": "execute_task",
    "dependencies": ["recommend_model"],
    "agent_component": {
      "execution_config": {
        "temperature": 0.1
      }
    }
  }]
}
```

If the recommender returns `{"temperature": 0.7, "max_tokens": 1500}`, `execute_task` runs with `temperature` 0.1 (explicit), `max_tokens` 1500 (injected) and `top_p` 0.95 (global default), on the recommended model.

## Best Practices

### When to Use Template Strings

Use template strings when:
- You need full transparency of where values come from
- You're mapping from non-recommender nodes
- You need fine-grained control over which parameters to use
- You're working with partial recommender output
- You want to combine values from multiple sources

### When to Use Auto-Injection

Use auto-injection when:
- You have a standard model recommender node upstream
- You want minimal configuration overhead
- All downstream nodes should use the recommended parameters
- You're building a simple sequential workflow
- You trust the recommender's output completely

### Hybrid Approach

You can combine both approaches in the same workflow. Below, `task_with_auto_injection` takes everything from the recommender; `task_with_override` keeps its explicit model and takes the execution parameters from the recommender:

```json
{
  "nodes": [
    {
      "node_id": "recommend_model",
      "node_type": "task",
      "agent_component": {
        "output_schema": {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "task_with_auto_injection",
      "dependencies": ["recommend_model"],
      "agent_component": {
        "input_schema": {...},
        "output_schema": {...},
        "system_prompt": {...}
      }
    },
    {
      "node_id": "task_with_override",
      "dependencies": ["recommend_model"],
      "agent_component": {
        "model_requirements": {
          "selected_model": "claude-3-opus"
        }
      }
    }
  ]
}
```

### Debugging Tips

1. **Check injection**: Enable INFO logging (`agent_framework.core`) to see injected parameters and the selected model
2. **Verify schema**: Ensure recommender output matches `model_recommender_output_schema.json`
3. **Test template strings**: Use simple paths first, then add complexity
4. **Parameter precedence**: Remember explicit config always wins

## Examples

### Example 1: Simple Auto-Injection

```json
{
  "workflow_id": "simple_auto_injection",
  "nodes": [
    {
      "node_id": "recommend",
      "node_type": "task",
      "agent_component": {
        "output_schema": {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "execute",
      "dependencies": ["recommend"],
      "agent_component": {
        "input_schema": {...},
        "output_schema": {...},
        "system_prompt": {...}
      }
    }
  ]
}
```

### Example 2: Template Strings with Multiple Sources

```json
{
  "workflow_id": "template_multi_source",
  "nodes": [
    {
      "node_id": "recommend_model",
      "node_type": "task",
      "agent_component": {
        "output_schema": {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "analyze_config",
      "node_type": "task",
      "agent_component": {
        "output_schema": {
          "type": "object",
          "properties": {"custom_temperature": {"type": "number"}}
        }
      }
    },
    {
      "node_id": "execute_with_mixed_params",
      "dependencies": ["recommend_model", "analyze_config"],
      "agent_component": {
        "model_requirements": {
          "selected_model": "${recommend_model.output.recommendation.selected_model.model_id}"
        },
        "execution_config": {
          "temperature": "${analyze_config.output.custom_temperature}",
          "max_tokens": "${recommend_model.output.recommendation.execution_parameters.max_tokens}"
        }
      }
    }
  ]
}
```

### Example 3: Explicit Override with Auto-Injection Fallback

`critical_task` forces the model and a low temperature; `max_tokens` and the other parameters are injected from the recommender.

```json
{
  "workflow_id": "override_with_fallback",
  "nodes": [
    {
      "node_id": "recommend",
      "node_type": "task",
      "agent_component": {
        "output_schema": {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "critical_task",
      "dependencies": ["recommend"],
      "agent_component": {
        "model_requirements": {
          "selected_model": "gpt-4"
        },
        "execution_config": {
          "temperature": 0.1
        }
      }
    }
  ]
}
```

## See Also

- [Model Recommender Output Schema](../agent_framework/schemas/model_recommender_output_schema.json)
- [Workflow Definition Schema](../agent_framework/schemas/workflow_definition_schema.json)
- [LLM Parameters and Model Selection: Remaining Work](llm_parameters_gap_analysis.md)
- [Example Workflows](../agent_framework/examples/workflows/)
  - [model_recommender_with_template_strings.json](../agent_framework/examples/workflows/model_recommender_with_template_strings.json)
  - [model_recommender_with_auto_injection.json](../agent_framework/examples/workflows/model_recommender_with_auto_injection.json)
