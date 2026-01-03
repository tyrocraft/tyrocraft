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
- ✅ Supports default values and optional fields
- ✅ Can be used in both `model_requirements` and `execution_config`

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
          "file": "model_recommender_output_schema.json"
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

### Template String Features

#### Default Values

If a template path doesn't exist, you can provide a default:

```json
{
  "model_requirements": {
    "selected_model": "${recommend_model.output.recommendation.selected_model.model_id}",
    "default": "gpt-4"
  }
}
```

#### Optional Fields

Mark fields as optional if they might not be present:

```json
{
  "execution_config": {
    "temperature": "${recommend_model.output.recommendation.execution_parameters.temperature}",
    "optional": true
  }
}
```

## Approach 2: Automatic Parameter Injection

### Overview

The framework can automatically detect model recommender output and inject parameters into downstream task nodes without explicit configuration. This reduces boilerplate and makes workflows more concise.

### How It Works

1. When a task node is executed, the framework searches for upstream nodes with model recommender output
2. If found, the framework automatically injects:
   - `model_requirements.selected_model` from `recommendation.selected_model.model_id`
   - `execution_config` from `recommendation.execution_parameters`
3. Explicit configuration takes precedence over injected parameters

### Features

- ✅ Automatic and seamless - no configuration needed
- ✅ Reduces boilerplate in workflow definitions
- ✅ Respects explicit configuration (explicit > injected)
- ✅ Works for all downstream nodes after a model recommender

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
          "file": "model_recommender_output_schema.json"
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
        // No execution_config or model_requirements needed!
        // They will be automatically injected from recommend_model
      }
    }
  ]
}
```

### Detection Logic

The framework identifies model recommender output by checking for:
- A `recommendation` object at the top level
- `recommendation.selected_model` field
- `recommendation.execution_parameters` field

If all three are present, the output is treated as model recommender output.

### Injection Behavior

| Scenario | Behavior |
|----------|----------|
| No explicit config | Parameters fully injected from recommender |
| Explicit model only | Execution config injected, explicit model used |
| Explicit execution config only | Model injected, explicit config used |
| Both explicit | No injection, explicit values used |

## Parameter Precedence Rules

When multiple sources provide LLM parameters, they are applied in this order (last wins):

1. **Global defaults** (`global_config.default_execution_config`)
2. **Model registry selection** (`_select_best_model()` sets `selected_model`)
3. **Auto-injection** (from upstream model recommender)
4. **Node-level configuration** (`agent_component.execution_config`)
5. **Template string injection** (`${...}` syntax)

### Example

```json
{
  "global_config": {
    "default_execution_config": {
      "temperature": 0.5,     // 1. Global default
      "max_tokens": 2000
    }
  },
  "nodes": [{
    "node_id": "recommend_model",
    "agent_component": {
      "output_schema": {"source_type": "file", "file": "model_recommender_output_schema.json"}
    }
  }, {
    "node_id": "execute_task",
    "dependencies": ["recommend_model"],
    "agent_component": {
      // 2. Auto-injection happens here (if recommender output exists)
      "execution_config": {
        "temperature": 0.7   // 3. Explicit override (final value)
      }
    }
  }]
}
```

**Result**: `{"temperature": 0.7, "max_tokens": 2000}` (from global default, overridden by explicit)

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

You can combine both approaches in the same workflow:

```json
{
  "nodes": [
    {
      "node_id": "recommend_model",
      "node_type": "task",
      "agent_component": {
        "output_schema": {"source_type": "file", "file": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "task_with_auto_injection",
      "dependencies": ["recommend_model"],
      "agent_component": {
        // Uses auto-injection
      }
    },
    {
      "node_id": "task_with_override",
      "dependencies": ["recommend_model"],
      "agent_component": {
        // Auto-injection for execution_config
        "model_requirements": {
          // But explicit model selection
          "selected_model": "claude-3-opus"
        }
      }
    }
  ]
}
```

### Debugging Tips

1. **Check injection**: Enable debug logging to see when parameters are injected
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
        "output_schema": {"source_type": "file", "file": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "execute",
      "dependencies": ["recommend"],
      "agent_component": {
        "input_schema": {...},
        "output_schema": {...},
        "system_prompt": {...}
        // Auto-injection will populate model and execution params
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
        "output_schema": {"source_type": "file", "file": "model_recommender_output_schema.json"}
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

```json
{
  "workflow_id": "override_with_fallback",
  "nodes": [
    {
      "node_id": "recommend",
      "node_type": "task",
      "agent_component": {
        "output_schema": {"source_type": "file", "file": "model_recommender_output_schema.json"}
      }
    },
    {
      "node_id": "critical_task",
      "dependencies": ["recommend"],
      "agent_component": {
        "model_requirements": {
          "selected_model": "gpt-4"  // Force specific model
        },
        "execution_config": {
          "temperature": 0.1  // Force low temperature for consistency
          // max_tokens will be auto-injected from recommender
        }
      }
    }
  ]
}
```

## See Also

- [Model Recommender Output Schema](../agent_framework/schemas/model_recommender_output_schema.json)
- [Workflow Definition Schema](../agent_framework/schemas/workflow_definition_schema.json)
- [LLM Parameters Gap Analysis](llm_parameters_gap_analysis.md)
- [Example Workflows](../agent_framework/examples/workflows/)
  - [model_recommender_with_template_strings.json](../agent_framework/examples/workflows/model_recommender_with_template_strings.json)
  - [model_recommender_with_auto_injection.json](../agent_framework/examples/workflows/model_recommender_with_auto_injection.json)
