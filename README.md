# Agent Framework

A production-ready framework for building, validating, and executing LLM-powered agent workflows with built-in validation, intelligent model selection, and automatic error recovery.

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Serving LLMs with vLLM and SGlang](#serving-llms-with-vllm-and-sglang)
- [Model Registry](#model-registry)
  - [Model Cards](#model-cards)
  - [Deployment Configurations](#deployment-configurations)
  - [Populating the Registry](#populating-the-registry)
- [Task Clarification](#task-clarification)
- [Workflow Building](#workflow-building)
  - [Workflow Structure](#workflow-structure)
  - [Execution Strategies](#execution-strategies)
  - [Error Handling](#error-handling)
  - [Node Types](#node-types)
  - [Using the Workflow Builder](#using-the-workflow-builder)
- [Workflow Execution](#workflow-execution)
  - [Failure Semantics](#failure-semantics)
  - [Intermediate Outputs](#intermediate-outputs)
  - [Human-in-the-Loop](#human-in-the-loop)
  - [Workflow Status Logging](#workflow-status-logging)
  - [Workflow Visualization](#workflow-visualization)
  - [Workflow Studio](#workflow-studio)
  - [Agent Memory](#agent-memory)
  - [MCP Tools](#mcp-tools)
  - [MCP Server](#mcp-server)
  - [Command Line](#command-line)
- [Architecture](#architecture)
- [Development](#development)
- [Recommendations](#recommendations)
  - [Choosing a store](#choosing-a-store)
  - [Project assets](#project-assets)
  - [Storing Workflow Definitions with NoSQLEngine](#storing-workflow-definitions-with-nosqlengine)
  - [Orchestrating Workflows with Prefect](#orchestrating-workflows-with-prefect)
- [Future Implementations](#future-implementations)
- [Documentation](#documentation)
- [License](#license)

## Overview

Agent Framework provides a complete solution for orchestrating LLM-powered workflows on-premise. It emphasizes:

- **Validation-First Design**: All inputs/outputs validated against JSON schemas with automatic correction
- **Token Efficiency**: Optimized for local LLM deployments with schema-guided generation
- **Human-in-the-Loop**: Low confidence outputs automatically flagged for review
- **Modular Architecture**: Components can be used independently or composed into workflows

## Key Features

- **4 Execution Strategies**: Sequential, parallel, DAG, and single-task workflows
- **7 Node Types**: Task, group, aggregator, conditional, switch, loop, and human nodes
- **Intelligent Model Selection**: Capability-based model matching with fallback strategies, plus model recommender nodes whose choice is injected into (or templated into) downstream tasks
- **Graceful Degradation**: Nodes marked `can_fail_gracefully` (and not `critical_for_success`) may fail without failing the workflow
- **Progressive Error Recovery**: Retry loops with escalating schema guidance
- **MCP Tools**: Task nodes can call allowlisted tools from MCP servers (stdio or HTTP), with approval of side-effecting calls
- **MCP Server**: `agent-framework mcp` lets MCP clients such as Claude Code list, build, save, validate and run your workflows
- **Workflow Builder**: `engine.build()` turns a clarified task into a validated workflow definition
- **Human-in-the-Loop**: Human nodes suspend a run until a person approves, edits or rejects, through an escalation store any application can answer
- **Run History**: Optional status logging of every run, node execution and tool call
- **Visualization**: Workflows and runs as Mermaid flowcharts, and the Workflow Studio, a local web view of workflows and their runs that can also start runs
- **Multi-Engine Support**: vLLM, SGlang, LM Studio, TGI, and OpenAI-compatible APIs

## Installation

### Prerequisites

Python 3.11–3.14. Install [uv](https://docs.astral.sh/uv/), the fast Python package manager:

```bash
# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"

# Or with pip
pip install uv
```

### Install Agent Framework

```bash
# Clone the repository
git clone https://github.com/mn567250/agent-framework.git
cd agent-framework

# Create virtual environment and install dependencies
uv venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install the package in development mode
uv pip install -e .

# Or install with development dependencies
uv pip install -e ".[dev]"

# Optional: MCP tools for workflow nodes
uv pip install -e ".[mcp]"

# Optional: the Workflow Studio web view of workflows and their runs
uv pip install -e ".[studio]"
```

### Dependencies

- `jsonschema>=4.18.0` and `referencing>=0.28.4` - JSON Schema validation and `$ref` resolution
- `openai>=1.0.0,<2.0.0` - LLM client (OpenAI-compatible)
- `tinydb>=4.8.0` - NoSQL database for the model registry and status logging (the default; SQLite stores use Python's built-in `sqlite3`, see [Choosing a store](#choosing-a-store))
- `jsonpath-ng>=1.5.3` - JSONPath expression evaluation
- `mcp>=2.3.0` (optional, `[mcp]` extra) - MCP SDK for [tools in workflow nodes](#mcp-tools)
- `fastapi` (on `starlette`) and `uvicorn` (optional, `[studio]` extra) - web server and REST API (OpenAPI description at `/openapi.json`) for the [Workflow Studio](#workflow-studio)

## Quick Start

```python
import json
from openai import OpenAI
from agent_framework.core import WorkflowEngine

# Initialize LLM client (OpenAI-compatible endpoint). Any client with an
# OpenAI SDK-compatible chat.completions.create works: OpenAI, AzureOpenAI, wrappers.
llm_client = OpenAI(
    base_url="http://localhost:8000/v1",  # Your vLLM/SGlang endpoint
    api_key="not-needed"  # Local deployments typically don't need API keys
)

# Initialize the workflow engine. Schemas and prompts are loaded from the
# directories bundled with the package, whatever the working directory.
engine = WorkflowEngine(
    llm_client=llm_client,
    default_model="Qwen/Qwen2.5-7B-Instruct",  # the model your server serves
    model_registry_path="./data/model_registry.db"  # optional
)

# Load and execute a workflow
with open("./agent_framework/examples/workflows/simple_sequential_workflow.json") as f:
    workflow_def = json.load(f)

workflow_input = {
    "feedback_items": [
        {"id": "fb_001", "text": "Great product but shipping was slow", "source": "review"},
        {"id": "fb_002", "text": "Customer support resolved my issue quickly", "source": "survey"}
    ],
    "analysis_focus": ["shipping", "customer_service"],
    "report_format": "executive"
}

result = engine.execute(workflow_def, workflow_input)
print(f"Workflow completed: {result.success}")
print(f"Output: {json.dumps(result.output, indent=2)}")
```

**Choosing the model.** A task node calls the model named in `agent_component.model_requirements.selected_model` (or injected by an upstream [model recommender](./docs/model_recommender_integration_guide.md)). Without one, the engine picks a model from the model registry when `model_registry_path` is set; without a registry it uses the node's `suggested_model` (else `global_config.default_model_requirements.suggested_model`) unvalidated, and otherwise the engine's `default_model` (also used by the builder's own nodes in `engine.build()`). With none of these the node fails with an error naming the node and these options; there is no implicit default model. The bundled example workflows set no model, so pass `default_model` (the model your server serves) to run them.

**Your own schemas and prompts.** Keep them in your project, e.g. next to your workflow files, and pass their directories:

```python
engine = WorkflowEngine(llm_client, schema_dirs=["./my_schemas"], prompt_dirs=["./my_prompts"])
```

File sources in a workflow (`"file_path": "answer.json"`, `"file_path": "support/system.md"`) are looked up in your directories in order, then in the schemas and prompts bundled with the package (in `site-packages/agent_framework/` after `pip install`; don't put your files there, an upgrade replaces them). So the framework's own schemas and the bundled components keep working, and a file of yours with the same name as a bundled one (e.g. `task_decomposer/system.md`) takes its place. `SchemaLoader([...])` and `PromptLoader([...])` take the same list if you build the loaders yourself. A relative `$ref` resolves next to the file containing it. Every lookup must stay inside the directory it is made in: a path that leaves it (`..`, an absolute path or a symlink out of it), including a schema `$ref`, is refused, so a workflow cannot load other files on the machine into a prompt. The studio takes the same directories: `agent-framework studio --schemas ./my_schemas --prompts ./my_prompts`. To keep them in the store instead, with versions, pass `assets=` (see [Project assets](#project-assets)).

**Example workflows** in [`agent_framework/examples/workflows/`](./agent_framework/examples/workflows/):

| Example | Shows |
|---------|-------|
| `single_task_summary.json` | Smallest workflow (`single_task` strategy) |
| `simple_sequential_workflow.json` | Three-step `sequential` pipeline with inline schemas |
| `parallel_analysis_workflow.json` | `dag` fan-out into four analyses plus an aggregator |
| `support_ticket_triage.json` | Every node type: switch, conditional, group, loop, aggregator |
| `model_recommender_with_auto_injection.json` | Recommended model and parameters injected into a task |
| `model_recommender_with_template_strings.json` | The same, mapped explicitly with `${...}` templates |
| `workflow_builder_template.json` | Example of an LLM-assembled builder layout (the `WorkflowAssembler` approach); not the real builder (that is `agent_framework/workflows/workflow_builder.json`, run by `engine.build()`) |

All examples are validated in CI, and the runnable ones are executed against a mock LLM (`agent_framework/tests/test_example_workflows.py`).

**Example scripts** in [`examples/`](./examples/README.md) run end to end without an LLM server, using a scripted stand-in for the model. Start with `python examples/mcp_offline_agent.py`, a node that calls MCP tools.

## Serving LLMs with vLLM and SGlang

The framework integrates with LLM serving engines through OpenAI-compatible APIs. Here's how to set up your models:

### vLLM Deployment

```bash
# Install vLLM
uv pip install vllm

# Serve Llama 3.1 70B with tensor parallelism
python -m vllm.entrypoints.openai.api_server \
    --model meta-llama/Meta-Llama-3.1-70B-Instruct \
    --tensor-parallel-size 8 \
    --gpu-memory-utilization 0.95 \
    --max-model-len 128000 \
    --max-num-seqs 512 \
    --port 8000

# Serve quantized Qwen 2.5 72B (reduced memory footprint)
python -m vllm.entrypoints.openai.api_server \
    --model Qwen/Qwen2.5-72B-Instruct \
    --quantization awq \
    --tensor-parallel-size 4 \
    --gpu-memory-utilization 0.9 \
    --max-model-len 32768 \
    --port 8001
```

### SGlang Deployment

```bash
# Install SGlang
uv pip install "sglang[all]"

# Serve with SGlang runtime
python -m sglang.launch_server \
    --model-path meta-llama/Meta-Llama-3.1-70B-Instruct \
    --tp 8 \
    --port 8000

# With quantization
python -m sglang.launch_server \
    --model-path Qwen/Qwen2.5-72B-Instruct \
    --quantization awq \
    --tp 4 \
    --port 8001
```

### Connecting to Served Models

```python
from openai import OpenAI

# Connect to vLLM or SGlang endpoint
llm_client = OpenAI(
    base_url="http://gpu-cluster-1:8000/v1",
    api_key="not-needed"
)

# Test the connection
response = llm_client.chat.completions.create(
    model="meta-llama/Meta-Llama-3.1-70B-Instruct",
    messages=[{"role": "user", "content": "Hello!"}],
    max_tokens=100
)
print(response.choices[0].message.content)
```

The engine sends every task node to this client unless the node's model is served elsewhere. With a [model registry](#model-registry), a node whose model's entry has a `deployment_config.endpoint_url` (with `api_type` `"openai"` or none) goes to that URL instead, through a client derived from `llm_client` with `llm_client.with_options(base_url=...)` (same API key, timeout and retry settings). These clients are created on first use and reused for the rest of the run, one per URL. Deriving needs `llm_client` to be an `openai.OpenAI`; with any other client, nodes stay on `llm_client` (logged at INFO). To choose a model's client yourself, pass `model_endpoints`, which takes precedence over the registry:

```python
engine = WorkflowEngine(
    llm_client=llm_client,  # every other model
    model_registry_path="./data/model_registry.db",
    model_endpoints={
        "Qwen/Qwen2.5-72B-Instruct": OpenAI(base_url="http://gpu-node-1:8000/v1", api_key="not-needed"),
    },
)
```

The endpoint's host (`host:port`, without credentials or path) is recorded as `endpoint_host` in each task node's result metadata and status-logger node document.

## Model Registry

The model registry stores metadata about available models, enabling intelligent model selection based on task requirements. An entry's `deployment_config.endpoint_url` is where the engine sends the nodes that use the model (see [Connecting to Served Models](#connecting-to-served-models)).

### Model Cards

Create markdown files describing model capabilities. Store in `examples/model_registry/model_cards/`:

```markdown
# Llama 3.1 70B Instruct

## Model Details

**Model Name:** Llama 3.1 70B Instruct
**Model Architecture:** Llama 3.1
**Model Size:** 70B parameters
**License:** Llama 3.1 Community License
**Developer:** Meta

## Capabilities

### Advanced Reasoning
- Multi-step reasoning and planning
- Complex problem-solving
- Chain-of-thought reasoning

### Code Generation
- Proficient in 20+ programming languages
- Code review and debugging
- Test generation

## Benchmarks

- **MMLU:** 86.0%
- **HumanEval:** 72.9%
- **GSM8K:** 91.2%

## Limitations

- Knowledge cutoff: December 2023
- Requires significant computational resources
```

### Deployment Configurations

Create JSON files with serving parameters. Store in `examples/model_registry/deployment_configs/`:

**`llama-3.1-70b-instruct.json`** (vLLM, FP16, 8-GPU):

```json
{
  "huggingface_id": "meta-llama/Meta-Llama-3.1-70B-Instruct",
  "engine": "vllm",
  "quantization": "FP16",
  "tensor_parallel_size": 8,
  "gpu_memory_utilization": 0.95,
  "max_model_len": 128000,
  "max_num_seqs": 512,
  "memory_requirement_gb": 160,
  "max_concurrent_requests": 256,
  "max_batch_size": 128,
  "avg_tokens_per_second": 120,
  "time_to_first_token_ms": 80,
  "endpoint_url": "http://gpu-cluster-1:8000/v1",
  "api_format": "openai"
}
```

**`qwen-2.5-72b-instruct-q4.json`** (vLLM, Quantized, 4-GPU):

```json
{
  "huggingface_id": "Qwen/Qwen2.5-72B-Instruct",
  "engine": "vllm",
  "quantization": "Q4_K_M",
  "tensor_parallel_size": 4,
  "gpu_memory_utilization": 0.9,
  "max_model_len": 32768,
  "max_num_seqs": 256,
  "memory_requirement_gb": 48,
  "max_concurrent_requests": 128,
  "max_batch_size": 64,
  "avg_tokens_per_second": 85,
  "time_to_first_token_ms": 120,
  "endpoint_url": "http://gpu-node-1:8000/v1",
  "api_format": "openai"
}
```

### Populating the Registry

Use the population script to process model cards and deployment configs. It curates each model with an LLM through the `openai` client: `--model` names the curating model (default: `OPENAI_MODEL`; without either the script exits with an error) and `--base-url` points it at a local OpenAI-compatible server (default: `OPENAI_BASE_URL`, else the OpenAI API):

```bash
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --model gpt-4o-mini \
    --api-key $OPENAI_API_KEY

# Local OpenAI-compatible server (vLLM, SGLang, ...)
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --base-url http://localhost:8000/v1 \
    --model Qwen/Qwen2.5-7B-Instruct \
    --api-key not-needed

# Dry run to preview without writing
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --model gpt-4o-mini \
    --dry-run
```

**Programmatic population:**

```python
import json
from pathlib import Path
from openai import OpenAI
from agent_framework.core import ModelRegistry
from agent_framework.components import ModelMetadataCurator

# Initialize components
llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
curator = ModelMetadataCurator(llm_client=llm_client, llm_parameters={"model": "my-served-model"})
registry = ModelRegistry(db_path="./data/model_registry.db")

# Load model card and deployment config
model_card = Path("./examples/model_registry/model_cards/llama-3.1-70b-instruct.md").read_text()
deployment_config = json.loads(
    Path("./examples/model_registry/deployment_configs/llama-3.1-70b-instruct.json").read_text()
)

# Curate metadata using LLM
curated = curator.execute({
    "model_id": "llama-3.1-70b-instruct",
    "raw_model_card": model_card,
    "deployment_config": deployment_config,
    "huggingface_id": deployment_config["huggingface_id"]
})

# Add deployment endpoint info
curated["deployment_config"] = {
    "endpoint_url": deployment_config["endpoint_url"],
    "api_type": deployment_config["api_format"],
    "health_check": True
}

# Store in registry
registry.add_model(curated)
print(f"Added model: {curated['model_id']}")
```

## Task Clarification

The `TaskClarifier` component transforms vague user requests into well-specified task definitions through an interactive conversation in the terminal:

```python
from openai import OpenAI
from agent_framework.components import TaskClarifier

llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
clarifier = TaskClarifier(llm_client=llm_client, llm_parameters={"model": "my-served-model"})

# Start interactive clarification session
result = clarifier.execute_conversation(
    conversation_starter="I want to analyze customer feedback and generate reports",
    accuracy_requirements="high",  # standard | high | critical
    target_directory="./clarified_tasks"  # Optional: saves JSON output
)

# The clarifier will interactively ask questions until completeness >= 75/100
# Example interaction:
# > What specific aspects of customer feedback should be analyzed?
# > What format should the reports be in?
# > Are there any specific metrics you want to track?

# Access the clarified task
print(f"Task: {result['task_specification']['task_name']}")
print(f"Completeness: {result['readiness_assessment']['completeness_score']}/100")
print(f"Clarification rounds: {result['metadata']['conversation_turns']}")
```

**Output structure:**

```python
{
    "task_specification": {
        "task_name": "Customer Feedback Analysis Pipeline",
        "end_to_end_flow": {
            "input": {...},
            "processing_steps": [...],
            "output": {...}
        }
    },
    "readiness_assessment": {
        "is_complete": True,
        "completeness_score": 82,
        "confidence": 0.89
    },
    "metadata": {
        "conversation_turns": 4,
        "clarification_timestamp": "2024-01-15T10:30:00Z",
        "total_clarification_time": {"value": 245.3, "unit": "seconds"}
    }
}
```

## Workflow Building

### Workflow Structure

Workflows are defined as JSON documents with the following structure:

```json
{
  "workflow_id": "my_workflow",
  "workflow_name": "My Workflow",
  "description": "What this workflow does",
  "version": "1.0.0",
  "execution_strategy": "sequential",

  "workflow_input": {
    "schema": { "source_type": "inline", "inline": {...} },
    "description": "Input requirements"
  },

  "workflow_output": {
    "schema": { "source_type": "inline", "inline": {...} }
  },

  "nodes": [...],

  "global_config": {
    "default_model_requirements": {...},
    "default_execution_config": {...},
    "default_error_handling": {"strategy": "retry", "max_retries": 2},
    "workflow_timeout": {"value": 10, "unit": "minutes"},
    "preserve_intermediate_outputs": true
  }
}
```

The workflow output is built from the nodes whose `output_mapping.is_workflow_output` is `true`; if none is marked, the top-level leaf nodes are used: nodes that no other node depends on, where a dependency on a node inside a group, loop, conditional or switch counts as a dependency on that container.

### Execution Strategies

| Strategy | Description | Use Case |
|----------|-------------|----------|
| `sequential` | Nodes execute one at a time in dependency order | Simple pipelines, ordered processing |
| `parallel` | Independent nodes execute concurrently (up to `max_parallel`) | Fan-out processing, multi-perspective analysis |
| `dag` | Respects full dependency graph | Complex workflows with mixed dependencies |
| `single_task` | Executes the only top-level node (validation rejects more) | Testing, simple transformations |

Nodes listed as children of a container (`group_nodes`, `loop_config.loop_body`, conditional branches, switch cases) are executed by that container only, never on their own, so only the selected branch of a conditional or switch runs.

### Error Handling

A node's `error_handling` (or `global_config.default_error_handling` for nodes without one) decides what happens when it fails:

```json
"error_handling": {
  "strategy": "fallback",
  "max_retries": 2,
  "fallback_node": "summarize_simple"
}
```

`max_retries` (0-5, default 2) counts the retries after the first attempt, so the default is three attempts. Every strategy except `fail` retries first and only then acts:

| Strategy | After the retries are used up |
|----------|-------------------------------|
| `retry` (default) | The node fails |
| `skip` | The node succeeds with an empty output; `metadata.skipped_due_to_error` holds the error |
| `fallback` | `fallback_node` runs in its place (required; it must be another node in the workflow and only runs as a fallback) |
| `escalate` | `escalation_handler` (a registered name, see below) is called with the error context, then the node fails; with `"wait_for_human": true` a person decides instead ([Human-in-the-Loop](#human-in-the-loop)) |
| `fail` | Never retries: the first error fails the node |

Unknown keys, unknown strategies and fallback references to missing nodes are rejected when the workflow is validated.

Escalation handlers and [lifecycle hooks](agent_framework/docs/workflow_definition_schema.md#lifecycle-hooks) name functions registered on the engine, as custom aggregators do:

```python
engine.register_escalation_handler("page_on_call", page_on_call)  # called with the error context
engine.register_hook("audit_node", audit_node)                    # "hooks": {"on_node_complete": "audit_node"}
```

Handlers, hooks and tool approval handlers may be `async def` functions: the engine awaits them on the run's event loop. Synchronous ones run in a thread, so they never block other nodes.

A definition cannot import code: a name that isn't registered is not called (a hook is skipped with a warning; an escalation handler is logged as failed and the node fails as usual), and `engine.validate()` reports it. To also accept `module.function` import paths for unregistered names, create the engine with `WorkflowEngine(..., allow_import_hooks=True)`; only do this for definitions you trust, never for ones from users or `build()`. Validation then accepts any dotted path without importing it.

### Node Types

**Task Node** - Executes an LLM-powered agent component:

```json
{
  "node_id": "analyze_data",
  "node_type": "task",
  "name": "Data Analysis",
  "dependencies": ["extract_data"],
  "input_mapping": {
    "data": { "from": "extract_data.output.extracted" }
  },
  "agent_component": {
    "input_schema": { "source_type": "file", "file_path": "analysis_input.json" },
    "output_schema": { "source_type": "file", "file_path": "analysis_output.json" },
    "system_prompt": { "source_type": "component", "component": "data_analyzer" },
    "model_requirements": {
      "required_capabilities": ["reasoning", "json_output"],
      "reasoning_depth": "advanced"
    },
    "execution_config": { "temperature": 0.3, "max_tokens": 4000 }
  },
  "orchestration_hints": {
    "can_fail_gracefully": true,
    "critical_for_success": false,
    "parallel_candidate": true
  }
}
```

`execution_config` values and `model_requirements.selected_model` may be `${node_id.output.path}` templates, e.g. to use a model recommender's choice; see the [Model Recommender Integration Guide](./docs/model_recommender_integration_guide.md).

**Loop Node** - Iterates over collections with loop context support:

```json
{
  "node_id": "process_items",
  "node_type": "loop",
  "loop_config": {
    "condition_type": "for_each",
    "iterate_over": "workflow_input.items",
    "loop_body": ["extract_item", "classify_item"],
    "max_iterations": 100,
    "accumulate_results": true
  }
}
```

Nodes in `loop_body` run sequentially in each iteration and can reference:
- `{loop_node_id}_current_item` - The current iteration's item (e.g. `{"from": "process_items_current_item.output"}`)
- Sibling nodes in the same loop - Without explicit dependencies

A `for_each` loop can skip items with a `filter_condition`, evaluated for each item with the item available as `item`. It uses the same expressions as conditional nodes:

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

Other condition types: `count` (with `count`), `until_success`, and `until_condition` (with `success_condition`).

**Conditional Node** - Runs one of two branches:

```json
{
  "node_id": "route_by_urgency",
  "node_type": "conditional",
  "dependencies": ["classify"],
  "conditional_config": {
    "condition": "classify.output.urgency >= 8",
    "if_true": "urgent_handler",
    "if_false": "normal_handler"
  }
}
```

Conditions are either simple paths (`node_id.output.field`, `workflow_input.field`) or JSONPath (`$.workflow_input.items[0].price > 100`), optionally compared with `==`, `!=`, `>`, `>=`, `<`, `<=`.

**Switch Node** - Runs the node for the matching case:

```json
{
  "node_id": "route_by_category",
  "node_type": "switch",
  "dependencies": ["classify"],
  "switch_config": {
    "switch_field": "classify.output.category",
    "cases": {"billing": "billing_handler", "technical": "technical_handler"},
    "default": "general_handler"
  }
}
```

**Group Node** - Runs related nodes together:

```json
{
  "node_id": "analysis_group",
  "node_type": "group",
  "group_nodes": ["sentiment_analysis", "topic_extraction"],
  "group_execution": "parallel"
}
```

`group_execution` is `sequential` or `parallel`; the group's output maps each child node ID to its output.

**Aggregator Node** - Combines results:

```json
{
  "node_id": "combine_results",
  "node_type": "aggregator",
  "aggregation_config": {
    "strategy": "merge",
    "source_nodes": ["analysis_a", "analysis_b"]
  }
}
```

Strategies: `merge` (deep merge; lists are concatenated, so give sources distinct keys), `concat`, `first_success`, `all_required`, `best_score` (with `score_field`), and `custom` with `"custom_aggregator": "<name>"` (a function registered with `engine.register_custom_aggregator(name, fn)`, which receives the list of source outputs).

**Human Node** - Waits for a person's decision; see [Human-in-the-Loop](#human-in-the-loop).

### Using the Workflow Builder

The framework includes a workflow builder pipeline that automatically generates complete workflow definitions from task descriptions:

```
Workflow Builder Pipeline:
┌─────────────────────────────────────────────────────────────────────┐
│ TaskClarifier output → TaskDecomposer → DataContractDesigner →      │
│ [Loop over subtasks: MethodRecommender → ToolSelector (with MCP) →  │
│     PromptBuilder (switch) → ModelRecommender]                      │
│ → assembly in Python (workflow_assembly.py) → workflow_definition   │
└─────────────────────────────────────────────────────────────────────┘
```

**Pipeline Components:**

| Component | Purpose |
|-----------|---------|
| `TaskClarifier` | Clarifies vague user requests into well-specified tasks (run before `build()`, interactively) |
| `TaskDecomposer` | Breaks complex tasks into subtasks with dependencies |
| `DataContractDesigner` | Designs input/output schemas for data flow |
| `MethodRecommender` | Selects optimal prompt method for each subtask |
| `ToolSelector` | Chooses each subtask's MCP tools (only when the engine has MCP servers) |
| `PromptBuilder` (switch) | Builds prompts based on recommended method (RICE, CoT, etc.) |
| `ModelRecommender` | Selects optimal LLM model for each subtask |
| `assemble_workflow` (Python, no LLM) | Assembles all outputs into an executable workflow definition and validates it |

`build()` is the supported, deterministic path. The LLM-based `WorkflowAssembler` component is not part of it; use it standalone for experiments or custom builders, and check its output with `engine.validate()` (see [WorkflowAssembler](./agent_framework/docs/README_LLM_COMPONENTS.md#workflowassembler)).

**Example usage:**

```python
import json
from openai import OpenAI
from agent_framework.core import WorkflowEngine
from agent_framework.components import TaskClarifier

llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")

# Step 1: Clarify the vague task
clarifier = TaskClarifier(llm_client=llm_client, llm_parameters={"model": "my-served-model"})
clarified_task = clarifier.execute_conversation(
    conversation_starter="Build a pipeline that processes documents, extracts key information, and generates summaries",
    accuracy_requirements="high"
)

# Step 2: Run the workflow builder meta-workflow on the clarified task.
# The model recommender chooses only from the models in the registry
# (or from build(..., available_models=[...]))
engine = WorkflowEngine(llm_client=llm_client, model_registry_path="./data/model_registry.db")
result = engine.build(clarified_task)

if result.success:
    generated_workflow = result.output["workflow_definition"]
    with open("./workflows/document_pipeline.json", "w") as f:
        json.dump(generated_workflow, f, indent=2)
```

`engine.build()` runs the bundled builder definition (`agent_framework/workflows/workflow_builder.json`, generated by `agent_framework/scripts/rebuild_workflow_builder.py`); see also [`examples/build_workflow.py`](./examples/build_workflow.py).

The builder runs one `subtask_processing` loop over the subtasks enriched by the data contract designer. Each iteration runs, in order:

1. the method recommender;
2. the tool selector (only when the engine has [MCP servers](#mcp-tools));
3. a switch that runs only the selected prompt builder;
4. the model recommender.

Each step consumes exactly what the previous one emits. For example, the method recommender and the prompt builders receive the designer's `enriched_subtask`, and the model recommender receives the prompt builder's `orchestration` block.

The model recommender only chooses from real, available models: the `available_models` passed to `build()` or, without them, every model in the engine's model registry (`ModelRegistry.list_models_for_recommender()`). They are part of the builder's input, and the recommender's output schema is restricted to their ids, so an invented model fails validation and is retried with a correction. With no models at all, `build()` raises `WorkflowError` before calling the LLM.

**Tools for the built workflow.** With MCP servers on the engine, `build()` connects to them and lists their tools (at most 100). The tool selector then chooses each subtask's tools from that list, possibly none:

- **Input.** The selector gets the subtask, the method recommendation (including the tool needs the method recommender describes in prose) and every tool's id (`server/tool`), description, parameters and whether it has side effects.
- **Only real tools.** The selector's output schema is restricted to the discovered tool ids, so an invented tool is rejected and corrected on retry.
- **Later steps.** The chosen tools go to the prompt builder, which writes the prompt around them, and to the model recommender, which must pick a model with `function_calling`.
- **Built workflow.** The node gets `agent_component.tools`, the selector's `max_tool_calls` and the `function_calling` requirement.
- **Checks.** The build is invalid if a node with tools got a model without `function_calling`, or a side-effecting tool while the engine has no `tool_approval_handler`. If a server can't be reached, `build()` raises `WorkflowError`.
- **Without MCP servers** the tool selector is skipped, and the built workflow uses no tools.

`build()` then assembles the workflow deterministically (`agent_framework/core/workflow_assembly.py`) instead of with another LLM call:

- one task node per subtask, with `node_id` = `subtask_id` and the subtask's `dependencies`
- `input_mapping` from the subtask's input contract sources, inline input/output schemas from its contracts
- the system prompt rendered from the prompt builder's structured `system_message`
- `model_requirements` from the prompt builder, with `selected_model` set to the model recommender's choice; `execution_config` from the recommender's parameters (the prompt builder's values where a parameter is missing or out of range)
- the nodes whose output contract is final (else the unconsumed ones) as workflow output

`result.output` holds `workflow_definition` and `validation` (`is_valid`, `errors`); `result.success` is false when the meta-workflow fails, the outputs cannot be assembled or the definition is invalid. The meta-workflow's own output (decomposition, contracts, per-subtask results) is in `result.metadata["builder_output"]`.

## Workflow Execution

Execute workflows with full control over validation and error handling:

```python
import json
from openai import OpenAI
from agent_framework.core import WorkflowEngine

# Initialize
llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
engine = WorkflowEngine(
    llm_client=llm_client,
    model_registry_path="./data/model_registry.db",
    max_parallel=10,  # Max concurrent node executions
    default_timeout_seconds=300
)

# Load workflow
with open("./workflows/customer_feedback_pipeline.json") as f:
    workflow = json.load(f)

# Validate before execution
is_valid, errors = engine.validate(workflow)
if not is_valid:
    print(f"Validation errors: {errors}")
    exit(1)
# Or check everything execute() checks before the first node runs, the input included
problems = engine.preflight(workflow, {"feedback_items": [...]})  # [] if the run can start

# Execute with timeout
result = engine.execute(
    workflow_definition=workflow,
    workflow_input={
        "feedback_items": [...],
        "analysis_focus": ["quality", "support"]
    },
    timeout_seconds=600.0
)
# In async code: result = await engine.execute_async(workflow, workflow_input)
# (cancelling the task cancels the run; nodes run as tasks on its loop). llm_client
# may also be an async client such as openai.AsyncOpenAI: its requests then share
# one event loop thread (and connection pool), awaited from the run's loop.

# Check results
print(f"Success: {result.success}")
print(f"Execution time: {result.execution_time_ms:.2f}ms")
print(f"Nodes executed: {result.nodes_executed}")
print(f"Nodes failed: {result.nodes_failed}")

# Access individual node results
for node_id, node_result in result.node_results.items():
    print(f"  {node_id}: {'OK' if node_result.success else 'FAILED: ' + str(node_result.error)}")
    if node_result.metadata.get("requires_human_review"):
        print(f"    -> Flagged for review (confidence: {node_result.confidence:.2f})")

# Get the final output
if result.success:
    print(json.dumps(result.output, indent=2))
```

`engine.get_execution_plan(workflow)` returns the execution order, parallel groups and critical path without running anything. Like the scheduler, it covers only top-level nodes: the children of group, loop, conditional and switch nodes and fallback nodes run inside their container, so they are listed under `contained_nodes` (`{container_id: [direct child ids]}`, in definition order) instead, and a dependency on such a child counts as one on its top-level container. The plan's keys are `valid`, `workflow_id`, `execution_strategy`, `execution_order`, `parallel_groups`, `root_nodes`, `leaf_nodes`, `output_nodes`, `critical_path`, `contained_nodes` and `total_nodes` (all nodes, contained ones included); an invalid workflow returns `{"valid": false, "errors": [...]}`. Without an engine, `execution_plan(workflow)` from `agent_framework.core.dependency_graph` returns the same plan (without `valid`) for a valid definition.

### Failure Semantics

- A node failure is recorded in `result.node_results[node_id]` (with `error`), never raised out of `execute()`.
- If a failed node has `orchestration_hints.can_fail_gracefully: true` (and not `critical_for_success: true`, which overrides it; validation rejects setting both), the workflow continues and `result.success` stays `true` as long as no other node failed. Its dependents still run but get no output from it, so map such inputs with `"optional": true` (and a `default`) or the dependent fails as well.
- Any other failure stops scheduling new nodes and sets `result.success` to `false`; results of nodes that already ran are kept.
- An integer `inherited_constraints.token_budget` caps each task node's `max_tokens` at the tokens left. Once it is used up, no further node starts (no retry or error handling applies) and the run ends like a failure: results of nodes that already ran are kept, `result.success` is `false`, `result.error` says the token budget was exhausted (also in the status log) and `result.metadata["token_budget_exhausted"]` is `true`. See [Inherited Constraints](agent_framework/docs/workflow_definition_schema.md#inherited-constraints).
- A `group` with `group_execution: "sequential"` stops at its first failed member, so later members don't run, and fails with that member's error. Only a member that is itself a group marked `can_fail_gracefully` (and not `critical_for_success`) lets the next members run after it fails; the outer group still fails.
- Timeouts bound running nodes:
  - The workflow timeout (`timeout_seconds`, `global_config.workflow_timeout` or `default_timeout_seconds`) is checked before every node attempt, including each group member and loop iteration; once it is used up, the workflow fails with a timeout error and no error handling applies.
  - A node's `timeout` (`{"value": 30, "unit": "seconds"}`) and `inherited_constraints.max_node_execution_time_seconds` limit each attempt of a node (the smaller one applies). An attempt that runs past it fails with an error naming the node and goes through the node's `error_handling` like any other failure; a retry gets the full limit again. The free-text form `"max_node_execution_time_seconds: 30"` in `other_constraints` still works but logs a deprecation warning.
  - Every LLM request gets the time left (the earliest of the workflow deadline and the limits of the node and the nodes around it) as its `timeout`, so a hanging call is cut off. A task node with tools passes the time left to each request of its tool-calling loop; MCP tool calls keep their own `timeout_seconds`. Other work (e.g. a slow hook or tool call) is not interrupted: it is caught by the next check. The OpenAI client retries a timed-out request (`max_retries`, default 2), so for a hard bound create it with `OpenAI(max_retries=0)`.

### Intermediate Outputs

With `global_config.preserve_intermediate_outputs` (default `true`), `result.metadata["intermediate_outputs"]` holds the output of every node that ran, including nodes inside groups, loops and branches. With `false`, only nodes that feed the workflow output keep their output in `node_results`, which keeps large results small. Outputs are always kept in memory while the workflow runs, because conditions, templates and parameter injection may read them.

### Human-in-the-Loop

A `human` node asks a person and the run waits, `suspended`, until they answer. Example: a task drafts a reply, then a person approves, edits or rejects it before it is sent (the bundled [`reply_approval`](./agent_framework/examples/workflows/reply_approval.json) workflow):

```json
{
  "node_id": "review_reply",
  "node_type": "human",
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
      { "id": "edit", "label": "Edit and approve", "outcome": "continue",
        "response_schema": { "source_type": "inline", "inline": {
          "type": "object", "required": ["reply"], "properties": { "reply": { "type": "string" } } } } },
      { "id": "reject", "label": "Reject", "outcome": "fail" }
    ]
  }
}
```

The engine needs an **escalation store**, where the question waits and anyone sharing the store can answer it:

```python
from agent_framework.core import TinyDBEngine, WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.escalations import EscalationStore

store = TinyDBEngine("./data/workflow_status.json")
escalations = EscalationStore(store)
engine = WorkflowEngine(llm_client=llm_client, default_model="...",
                        status_logger=WorkflowStatusLogger(store=store), escalations=escalations)
result = engine.execute(workflow, workflow_input)   # blocks while the person decides

# Elsewhere (another thread, process or application sharing the store):
for escalation in escalations.query(status="open"):
    escalations.claim(escalation.escalation_id, "alex")         # optional: nobody else answers meanwhile
    escalations.resolve(escalation.escalation_id, "edit", {"reply": "..."}, responder="alex")
```

[`examples/approval_offline.py`](./examples/approval_offline.py) runs this end to end without a model.

- **What the person sees.** An escalation has a `title`, `message`, `severity`, the `context` (the node's mapped input, redacted like captured payloads), the workflow, run and node, and the `actions`.
- **Actions and outcomes.** Each action has an `id`, a `label`, an `outcome` and an optional `response_schema` (a schema source, as for task nodes). `resolve` checks the response against it.
  - `continue`: the node outputs `{"action", "response", "responder"}`, so later nodes can use the answer (`review_reply.output.response.reply`) or branch on it (a conditional on `review_reply.output.action == 'approve'`).
  - `skip`: the node is skipped.
  - `fail`: the node fails, and its `error_handling` applies (e.g. a `fallback_node`). A person's decision is never retried.
- **Lifecycle.** An escalation is `open`, then optionally `claimed` (by one responder; `release` gives it back), then `resolved`, `expired` (its `timeout_seconds` passed and `on_timeout` was taken, with responder `"timeout"`) or `cancelled`. Every change is appended to an event history (`escalations.events(id)`) that is never modified. Resolving is idempotent with an `idempotency_key`; any other second resolution raises `EscalationConflict`.
- **Statuses.** While a node waits, the run is `suspended` and the node `waiting`; both go back to `running` once it is answered.
- **Timeouts.** Waiting doesn't count against the workflow's or a node's timeout: the run's clock stops while it waits for a person. Without `timeout_seconds`, the node waits until it is answered or the run is cancelled.
- **Cancelling.** `escalations.cancel_run(run_id, by)` cancels the run's open escalations, and the run stops at once if it is waiting, or before its next node starts. Within about a second (`workflow_engine.CANCEL_POLL_SECONDS`) a running engine also cancels the tasks running its nodes: in-flight LLM requests (async clients such as `openai.AsyncOpenAI`), MCP tool calls, hooks, waits and retry backoffs end, so a running node stops too (requests of synchronous LLM clients and synchronous hooks run in threads that can't be aborted: they finish on their own, and their result is discarded). The run ends `cancelled`, with `result.metadata["cancelled"]`.
- **Runs live in their process.** The run waits in the process that executes it, refreshing its `heartbeat_at`. If that process stops, `escalations.mark_abandoned()` turns suspended runs without a recent heartbeat into `abandoned` ones and cancels their escalations, unless a worker will resume them (`resumable`; the Studio passes "the run's job is not done"). A run a worker resumes from its checkpoints takes over the escalations its lost attempt asked, so an answer given meanwhile is used.
- **Without a store.** A workflow with human nodes (or `wait_for_human`) is still valid, but `engine.preflight()` and `execute()` refuse to run it. A dry run (`DryRunClient`) needs no store: each human node takes its first action, with a placeholder response, and failures escalate without waiting.
- **Several processes.** Claims and resolutions are atomic within one process, and across processes on a SQLite store (`open_store("./data/status.sqlite")`, see [Choosing a store](#choosing-a-store)). Processes sharing a TinyDB file check separately, so with TinyDB let one process answer if two people might answer at the same instant.

**When a node fails.** With the error handling strategy `escalate` and `"wait_for_human": true`, a node whose retries are used up waits for a person instead of failing (the `escalation_handler`, if any, is still called first, e.g. to notify someone):

```json
"error_handling": {
  "strategy": "escalate",
  "max_retries": 1,
  "wait_for_human": true,
  "escalation": {"title": "Ticket classification failed", "severity": "high",
                 "actions": ["retry", "provide_output", "fail"], "timeout_seconds": 3600, "on_timeout": "fail"}
}
```

The escalation (kind `node_failure`) shows the error, the error type and the attempts so far. The person chooses one of these actions (`escalation.actions` offers a subset; the default is all four):

- `retry`: the node runs once more. An optional `{"note": "..."}` is added to a task node's system prompt as "Reviewer Note". If the node fails again, the person is asked again.
- `provide_output`: the response, checked against the node's output schema, becomes the node's output.
- `skip`: the node is skipped.
- `fail`: the node fails.

The node's metadata records the `action`, the `responder` and `human_retries`.

**Approving tool calls.** An engine with an escalation store and no `tool_approval_handler` asks a person before every call to a side-effecting [MCP tool](#mcp-tools). The escalation (kind `tool_approval`, severity `high`) shows the server, the tool and the arguments, and offers `approve` and `reject` (with an optional `{"reason": "..."}`). A rejection, with its reason, goes back to the model as the tool's result. The run's clock stops while the call waits, including the model's request deadline.

### Workflow Status Logging

Pass a `WorkflowStatusLogger` to record the status of every run and every node execution, including nodes run inside groups, loops, switches and conditionals:

```python
from agent_framework.core import TinyDBEngine, WorkflowEngine, WorkflowStatusLogger

status = WorkflowStatusLogger(store=TinyDBEngine("./data/workflow_status.json"))
engine = WorkflowEngine(llm_client=llm_client, status_logger=status)

result = engine.execute(workflow, workflow_input)
run = status.get_run(result.metadata["run_id"])   # the run plus its node executions
for node in run.nodes:
    print(node.node_id, node.status, node.duration_ms, node.model)

# Run history, most recent first
failed = status.query(workflow_id="feedback_pipeline", status="failed", since="2026-01-01")
```

- **Two outputs per event.** Each event is stored as a document through a `NoSQLEngine`. The default store is in-memory TinyDB; pass a file-backed store (`open_store(path)`, see [Choosing a store](#choosing-a-store), or another `NoSQLEngine` implementation) to keep the history. Each event is also emitted as a Python `logging` record on the `agent_framework.status` logger, with the stored document in `record.status_event`.
- **Log levels.** Run start and success are `INFO`, node start is `DEBUG`, a skipped node is `WARNING`, and failures are `ERROR`.
- **Run documents** (`workflow_runs`) hold: `run_id`, `workflow_id`, `workflow_name`, `version`, `tags`, `status` (`running`, `succeeded` or `failed`; with [human nodes](#human-in-the-loop) also `suspended`, `cancelled` or `abandoned`), `started_at`, `finished_at`, `duration_ms`, `nodes_executed`, `nodes_failed` and `error`.
- **Node documents** (`workflow_node_runs`) hold: `run_id`, `node_id`, `node_type`, `status` (also `skipped`, and `waiting` while a human node waits), `parent_node_id` (the container that ran the node), `loop_iteration` (0-based, for the nearest enclosing loop), timings, `attempts`, `error`/`error_type`, `error_cause` (the error a node failure started with, e.g. `InputValidationError` when the node's input failed its schema or `DataRoutingError` when its input mapping could not be resolved; `error_type` is then `NodeExecutionError`), `model`, `endpoint_host`, `total_tokens`, `tool_calls` and, for a task node that produced an output, its `confidence` and `requires_human_review`.
- **Tool call documents** (`workflow_tool_calls`, via `status.get_tool_calls(run_id)`) hold one record per [MCP tool](#mcp-tools) call: `node_run_id`, `node_id`, `server`, `tool`, `status` (`succeeded`, `failed` or `denied`), `error_type`, `duration_ms`, `argument_chars` and `result_chars`. They never hold the arguments or results.
- **Metadata only, unless you capture payloads.** By default records never contain workflow input, node inputs or node outputs. With `WorkflowStatusLogger(capture_payloads=True)` the logger also records the workflow input and output and each node execution's input (a task node's, after `input_mapping`) and output, per loop iteration, in a separate `workflow_payloads` collection (`status.get_payloads(run_id, node_run_id=None)`):
  - **Redaction.** Values of keys named in `redact_keys` are stored as `"[redacted]"`, case-insensitively and at any depth (default: `password`, `secret`, `token`, `api_key`, `apikey`, `authorization`, `access_token`, `refresh_token`, `private_key`, `credential`, `credentials`).
  - **Size.** A payload over `max_payload_bytes` of JSON (default 1 MB) is stored truncated: `truncated` is true, `preview` holds its start and `size_bytes` its full size.
  - **Retention.** Payloads stay until `status.purge_payloads(before=..., run_id=...)` deletes them; run, node and tool call records stay.

```python
status = WorkflowStatusLogger(store=TinyDBEngine("./data/workflow_status.json"), capture_payloads=True)
status.purge_payloads(before="2026-12-01")   # or run_id=...
```
- **Asset versions (provenance).** Each run document also holds `assets`: the `kind`, `path`, `hash`, `revision` and `source` of the workflow definition and of every schema and prompt it references (transitively, through `$ref`), as resolved when the run starts. Their content is kept in the `asset_snapshots` collection, once per hash, so `status.snapshot(hash)` returns exactly what a run used even after the files or [stored assets](#project-assets) change. Turn it off with `WorkflowStatusLogger(record_assets=False)`.
- **Last LLM request (analytics).** Each task node execution's record also says what its last LLM request was built from, failed ones included: `llm_parameters` as sent (model, temperature, `max_tokens` after the token budget, ...), `max_tokens_configured` when the integer `token_budget` lowered `max_tokens` (the value before, `null` if none was set; absent when not capped), `llm_attempts` (attempts 1–3 use simple, enhanced and full schema guidance, 4+ a correction prompt), `correction_errors` (the validation errors that correction prompt quoted), `validation_errors` (those of the last response; empty when it was valid), `system_prompt_hash` (the node's resolved system prompt, before constraints, lessons and reviewer note) and `tools` (`server`, `tool` and `hash` of each MCP tool definition the model was offered, never call arguments or results). Tool definitions are kept in `asset_snapshots` once per hash (with `record_assets`); the prompt's content only with `capture_payloads=True`, since resolved `${...}` references can put upstream data in it. A retried node keeps the request of its last attempt. Group node executions by these fields to see, for example, whether a node degrades as its lessons grow or `max_tokens` is capped, or whether a model swap with otherwise equal parameters changes attempts and failures.
- **Log records in the store.** To keep the log with the runs, add a `StoreLogHandler` to any logger. Each record is stored in `log_records` with `logged_at`, `level`, `logger`, `message`, `module`, `line`, `exception` (the traceback), and the `run_id` and `node_run_id` it was logged in (set while `engine.execute` runs, including in parallel nodes). The Studio shows a run's records on its page, with a level filter (**DEBUG and above** … **CRITICAL**, remembered in the browser). Runs started in the Studio store their records when the `log_level` project setting is set.

```python
from agent_framework.core import StoreLogHandler

handler = StoreLogHandler(store, level=logging.INFO)    # the status store: one database for everything
logging.getLogger("agent_framework").addHandler(handler)  # and/or your own loggers
handler.records(run_id=result.metadata["run_id"], level="warning")
```
- **Records are models.** The stores read and write the Pydantic models of `agent_framework.core.records` (`RunRecord`, `RunNode`, `Payload`, `ToolCall`, `Escalation`, `Schedule`, `Event`, ...). There is no ORM: a document validates into its model when read (keys the model doesn't list included), and `dump(model)` gives back the stored document.
- **Never breaks a workflow.** A failing store or logger is reported as a warning; the workflow still runs. `result.metadata["run_id"]` is set for every run, with or without a status logger.

### Workflow Analytics

`workflow_analytics` turns the status records into KPIs of a workflow and its nodes over its last finished runs, all versions, to see whether executions degrade and why:

```python
from agent_framework.core import workflow_analytics

kpis = workflow_analytics(status, "feedback_pipeline", last=50)
kpis["workflow"]["success_rate"], kpis["workflow"]["duration_ms"]["p95"]
node = kpis["nodes"]["classify"]
node["first_pass_rate"], node["trend"]   # e.g. [{"metric": "first_pass_rate", "recent": 0.7, "earlier": 0.95, "direction": "worse"}]
kpis = workflow_analytics(status, "feedback_pipeline", run_id=run_id)   # kpis["run"]: what of this run is above p95
```

- **Runs counted.** Succeeded and failed runs, the last `last` of them (default 50); dry runs (tagged `dry-run`), cancelled, suspended and running runs are not counted, abandoned ones are counted apart (`abandoned`), and a run given as `run_id` is left out of its own baseline. `versions` lists the versions of the runs counted, newest first, with their `runs` and since when (`since`).
- **Workflow.** `success_rate`, `duration_ms` and `tokens` per run (summed over its node executions), each as `p50` and `p95`.
- **Nodes.** Every node execution counts, each loop iteration too (a retried node once): `executions`, `failure_rate`, `skip_rate`, `escalation_rate`, `first_pass_rate` (succeeded with one LLM attempt in one node attempt), `mean_llm_attempts` and `llm_attempts` (p50, p95), `correction_rate` (4+ LLM attempts: correction prompts), `cap_rate` (`max_tokens` lowered by the token budget), `human_review_rate`, `mean_confidence`, `duration_ms` and `tokens` (p50, p95), `tool_calls` and `tool_error_rate`. LLM KPIs need the [last LLM request](#workflow-status-logging) fields, so records from before they were recorded don't count for them.
- **Small samples.** Below `min_sample` executions (default 5) a rate, mean or percentile is `None` rather than, say, 50% from one failure in two.
- **Trends.** The newest `recent` runs (default 10) against the older ones: a node's failure or first-pass rate, or the workflow's success rate, that moved by `delta` (default 0.10, i.e. 10 percentage points) or more, with `min_executions` (default 10) in both parts, is listed in `trend` as `better` or `worse`.
- **A run.** With `run_id`, `run` lists its `marks` (`duration_ms`, `tokens` above the workflow's p95) and, in `nodes`, those of its node executions (`duration_ms`, `tokens`, `llm_attempts` above the node's p95).

Over a longer history, and for one node in depth:

```python
from agent_framework.core.analytics import analytics_overview, node_analysis, workflow_history

analytics_overview(status)                     # one row per workflow, degrading ones first
history = workflow_history(status, "feedback_pipeline", last=200)   # last=None: all runs
history["nodes"][0]["points"][-1]["first_pass_rate"]
node = node_analysis(status, "feedback_pipeline", "classify")
node["segments"]["model"]["comparisons"]       # models compared, the other settings equal
node["errors"][0]                              # {"source": "response", "field": "answer", "rule": "required", ...}
```

- **History.** Over the last `last` counted runs (default 200), one point per run from the `window`-th (default 10) on, over that window: the workflow's `success_rate`, `first_pass_rate` (runs whose task nodes all passed first time), `duration_p95` and `tokens` per run, and each node's `failure_rate`, `first_pass_rate`, `mean_llm_attempts` and `mean_lessons_used`. `versions` gives the run `index` where each version starts.
- **Segments.** A node's executions compared by `model` and `system_prompt` among those whose other recorded settings (model, system prompt, LLM parameters but `max_tokens`, tool definitions) are equal, and by `capped` (`max_tokens` lowered by the token budget) and `lessons` (lessons in the prompt: `off`, `0`, `1–2`, `3–5`, `6+`) among those whose settings are all equal. Each comparison lists what it `held` equal and its segments' executions, failure and first-pass rate, mean LLM attempts, duration and tokens; `not_comparable` counts executions without another value to be compared with.
- **Top errors.** Grouped by `source` (`response`: the last response's validation errors, `correction`: those a correction prompt quoted, `failure`: the error type a failed execution ended with), `field` and `rule` (`error_group`: array indices become `*`, quoted values are left out), most executions first, with `share`, `last_seen` and an `example`. Errors of attempts that a later attempt (2 or 3) fixed are not recorded.

The [Workflow Studio](#workflow-studio) shows them on each run's page (`GET /api/analytics/workflows/{workflow_id}?last=&run_id=`), with the project settings `analytics_last_runs`, `degradation_delta` (percentage points) and `degradation_min_executions`, and in its **Analytics** section.

#### Recommendations

`recommendations` turns the analytics into what to change, each with its `evidence`, the `value` it rests on and, where the change is clear, an `action` (changes to a copy of the workflow definition):

```python
from agent_framework.core.recommendations import recommendations

for found in recommendations(status, "feedback_pipeline"):   # over the last 200 runs
    print(found["kind"], found["title"])   # e.g. model  Switch classify from gpt-4 to gpt-4o
```

| Kind | When | Recommends | Action |
|---|---|---|---|
| `error` | The same validation error (field and rule) in ≥ 20% (`error_share`) and ≥ 10 of a node's executions | Tighten the system prompt or schema for that field | – |
| `model` | Under otherwise equal settings, another model's first-pass or failure rate is better than the model in use | Switch | `selected_model` set |
| `capping` | Executions whose `max_tokens` the token budget lowered do worse than the others | Raise the budget | `token_budget` × 1.5 |
| `lessons` | Executions with more lessons in their prompt do worse than with fewer | Fewer lessons, or none for the node | `max_injected` lowered, or the node's `memory` off |
| `change` | The node's newest system prompt, workflow version or tool definitions do worse than the ones before | Review or revert the change | – |

A comparison needs `min_executions` (default 10) on both sides and a difference of `delta` (default 10 percentage points) in first-pass or failure rate: the [trend thresholds](#workflow-analytics).

- **Inbox item.** With a status logger and an escalation store (`escalations`), the engine refreshes the workflow's recommendations after each run (`WorkflowEngine(recommendations=...)`: `False` to switch it off, or a mapping of options; dry runs never). They are one item per workflow in the store's `workflow_recommendations` collection (`refresh_recommendations`, `recommendation_items`): `open` while it holds a recommendation not yet acknowledged, `acknowledged` after `acknowledge_recommendations(status, workflow_id, responder)`, `closed` when none are left; no item while there is nothing to recommend. `dismiss_recommendation(status, workflow_id, id, responder)` hides one until its value moves by `delta` from the dismissed one.
- **Command line.** `agent-framework analytics` (on the project of `--settings`/`--store`, as every command) prints every workflow's KPIs and recommendation count as JSON; with a `WORKFLOW_ID`, its KPIs, history and recommendations; with `--node NODE` too, the node's segments, top errors, trend and recommendations. `--last N` or `all` sets the runs of history, node analysis and recommendations (default 200). The numbers are the Studio API's: the overview counts each workflow's Inbox item, and the project's analytics settings apply (`--settings FILE`, default: the `studio.json` next to `--store`, as for the other commands). With `--server URL` the numbers come from a running Studio instead. The exit code is 1 when a workflow (or the node) degrades or has recommendations, for a cron job or CI step; an error prints `error: ...` and exits with the other commands' error codes:

```bash
agent-framework analytics feedback_pipeline --store sqlite:///data/status.sqlite > analytics.json \
  || echo "feedback_pipeline needs attention"
```

### Workflow Visualization

`to_mermaid` renders a workflow definition as a [Mermaid](https://mermaid.js.org) flowchart, which GitHub, many editors and the browser render without extra dependencies. Pass the statuses of a recorded run to colour its nodes:

```python
from agent_framework.visualization import input_rejected, node_status, to_mermaid

print(to_mermaid(workflow))  # the definition

result = engine.execute(workflow, workflow_input)  # engine with a status_logger
runs = status.get_node_runs(result.metadata["run_id"])
print(to_mermaid(workflow, node_status(runs), input_rejected(runs)))  # the run
```

- **BPMN style**: a start event (thin circle) before every top-level node without dependencies and an end event (thick circle) after each workflow output node; tasks as rounded rectangles (an aggregator marked `Σ`); conditional and switch nodes as exclusive gateways (diamonds marked `×`); a parallel group as a `+` split gateway before its members and a `+` join gateway after them; a sequential group as a light dashed box with its members chained in order, and a loop as such a box marked `↻`.
- **Edges**: `dependencies` are solid arrows; conditional branches (`true`/`false`) and switch cases (and `default`) are labelled; `fallback_node` is a dotted `fallback` edge.
- **Run status**: `node_status` takes the status logger's node runs (nested nodes and loop iterations included) and gives one status per node: a node that ran several times takes the first of `failed`, `running`, `skipped`, `succeeded` that any run has. Nodes without a status are shown as not run (e.g. branches not taken). An end event takes its output node's colour, a parallel group's split and join gateways the group's, and a sequential group or loop box shows its status in its border only.
- **Edge status**: with a run's statuses, an edge whose two ends succeeded is green (data passed) and an edge whose source succeeded but whose target failed or was skipped because it rejected its input is red (input rejected); both are drawn thicker. `input_rejected` takes the node runs and returns those nodes: their `error_cause` is `InputValidationError` or `DataRoutingError`. Other edges keep the default colour. The start event counts as succeeded.

`python examples/run_workflow_offline.py --mermaid` prints the diagram of an offline run.

`to_graph` returns the same graph as plain data, for tools that draw it themselves (the Workflow Studio's API returns it as `graph`); `to_mermaid` is built on it. It takes the same arguments and returns `{"nodes": [...], "edges": [...]}`, in the format of the JSON Schema [`workflow_graph_schema.json`](agent_framework/schemas/workflow_graph_schema.json):

```python
from agent_framework.visualization import to_graph

graph = to_graph(workflow, node_status(runs), input_rejected(runs))
# {"id": "JOIN_gather_context", "kind": "parallel_join", "label": "", "marker": "+",
#  "node_id": "gather_context", "parent": None, "status": "succeeded"}, ...
# {"source": "route_by_category", "target": "handle_billing", "kind": "branch",
#  "label": "billing", "status": "succeeded"}, ...
```

- **Elements** (`nodes`), in drawing order with each box before its contents: `start` and `end` events, `task`, `exclusive_gateway`, `parallel_split` and `parallel_join`, and `box` (a sequential group or loop with members). Their IDs are those of the diagram (`START`, `END_<node>`, `JOIN_<group>`, otherwise the node ID); `node_id` is the workflow node an element belongs to, `parent` the box it is drawn in, `marker` one of `Σ`, `↻`, `×`, `+`.
- **Edges**: `sequence`, `branch` (labelled with the case) and `fallback`.
- **Status**: `null` without `node_status`; otherwise the node's status or `not_run`, the same colours the diagram shows. Each edge's `status` is `succeeded`, `rejected` (see *Edge status* above; pass `input_rejected(runs)` as the third argument) or `null`. The graph has no layout and no colours.

### Workflow Studio

The Workflow Studio is a local web view of the runs a [status logger](#workflow-status-logging) recorded in a file and of the workflow definitions in a directory, from which you can also start runs. It needs the `studio` extra (`pip install "agent-framework[studio]"`):

```bash
agent-framework studio
# Workflow Studio on http://127.0.0.1:8765
# first run: creates ~/.agent-framework/ with studio.json and workflow_status.sqlite,
# which keeps your workflows, schemas and prompts too (see Project assets)

# or a project of your own: a TinyDB store and a workflows directory
agent-framework studio --store ./data/workflow_status.json --workflows ./workflows
# or a SQLite store (either is created if missing)
agent-framework studio --store sqlite:///data/workflow_status.sqlite --workflows ./workflows
# Workflow Studio on http://127.0.0.1:8765

# to start runs with a model too (the API key, if any, from OPENAI_API_KEY)
agent-framework studio --store ./data/workflow_status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct

# and to let "Build a workflow" choose from your registered models
agent-framework studio --store ./data/workflow_status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct \
    --model-registry ./data/models.db
```

**Workers.** Starting a run records it as `queued` together with a durable job in the store; a worker claims the job with a lease (renewed while it works), executes the run and marks the job done. The studio runs one worker in its own process (so do the CLI and the MCP server when they work in-process), and a run starts as soon as it is queued. To execute runs in separate processes instead, start the studio with `--no-worker` and run any number of workers on the same store, which must then be SQLite (WAL mode shares it between processes):

```bash
agent-framework studio --store sqlite:///data/status.sqlite --no-worker
agent-framework worker --store sqlite:///data/status.sqlite --base-url http://localhost:8000/v1 --model m
```

A worker takes the studio's options (settings, store, model, MCP servers). If a worker dies, its runs are claimed again by another worker once their lease expires (`--lease-seconds`, default 30) and **start over** from the beginning under the same run ID (the lost attempt's node executions are marked failed and its open escalations cancelled). Ctrl-C hands a worker's runs back to the queue at once. Cancelling a run sets a flag on it that the worker checks before each node, so it works from any process; a queued run that is cancelled never starts.

- **Run list**: workflow, version, status, start, duration and node counts, most recent first, filtered by workflow and status.
- **Analytics** (*Analytics* in the header): every workflow with its runs, success rate and trend, duration and tokens per run (p50 / p95), last run and degrading nodes, over its last `analytics_last_runs` runs, degrading workflows first (`GET /api/analytics/workflows`). A workflow's analytics page (`#/analytics/<workflow_id>`, also the *Analytics* tab of its workflow page and linked from a run's Baseline) charts, over the last 50, 200 (default), 1000 or all runs, a rolling window of 10 runs: the workflow's success rate, first-pass rate, duration p95 and tokens per run, and each node's failure rate, first-pass rate, LLM attempts and lessons used, with a dashed line where a version starts (`GET /api/analytics/workflows/{workflow_id}/history?last=`). *Segments and errors ▸* opens a node's comparisons by model, system prompt, capped `max_tokens` and lessons used, the other settings held equal, and its top errors (`GET /api/analytics/workflows/{workflow_id}/nodes/{node_id}?last=`); see [Workflow Analytics](#workflow-analytics). **Recommendations** at the top of the page list the [recommendations](#recommendations) over the page's runs, each with its evidence, **Dismiss** and, where the change is clear, a button (e.g. *Try gpt-4o*) that opens an Edit copy of the workflow (next version) with the change made on the Create page, to review and save; **Acknowledge** closes the workflow's Inbox item (`GET /api/analytics/workflows/{workflow_id}/recommendations?last=`, `POST /api/recommendations/{workflow_id}/acknowledge` and `.../dismiss`). The overview counts each workflow's recommendations, and the **Inbox** lists workflows with new ones (`GET /api/recommendations?status=`); its count includes them. Runs started in the Studio refresh them with the trend settings.
- **Run detail**: the run summary and error; the workflow graph coloured by node status (see **Graphs** below); the node executions as a tree under the container that ran them, with loop iterations, duration, attempts, model, tokens and errors; the run's MCP tool calls; and, for runs recorded with `capture_payloads=True`, the workflow input and output and each node execution's input and output (*Input / output ▸* loads them from the node execution's endpoint, `GET /api/runs/{run_id}/nodes/{node_run_id}`, when its row opens). With agent memory, a *Memory* column shows each node execution's lessons, *used* (in its prompt) and *learned* (recorded by it), and the run summary totals them; see **Memory** below. A **Baseline** sets the run against the workflow's [analytics](#workflow-analytics) over its last finished runs: their success rate, duration and tokens per run (p50 / p95), and the versions they ran; a *Baseline* column gives each node's failure and first-pass rate (hover it for all its KPIs). ↑ / ↓ marks a rate that moved in the newest 10 runs (red: worse), and a duration, token count or number of LLM attempts of this run above the baseline's p95 is highlighted. The graph can be coloured by a node's failure or first-pass rate instead of this run's statuses.
  - **Answer here.** While the run waits for a person, its question is shown at the top of the run page and answered there in one step (as the name in the header, without claiming it first). The next question appears by itself. The Inbox lists the same escalations.
  - **Chat.** A human node with `"presentation": "chat"` is shown as a conversation: its questions (the last open question in the context's `history`, or else the node's `message`), your answers, *Thinking…* while the next step runs, a message box for its action whose response is one string, and its other actions as buttons once the conversation has started. A context `progress` (0–100) shows as a meter; `ready` with a `proposal` (`task_name`, `task_description`) shows the proposal.
- **Workflow list** (*Workflows* in the header): every `*.json` file in `--workflows` (searched recursively) with its workflow ID, name, version, node count and whether it is valid. Files that aren't valid JSON, aren't objects or have no `workflow_id` are listed too, with the reason. After them come the package's **prebuilt workflows** (`agent_framework/workflows/`, such as the workflow builder), listed as `prebuilt:<file>` even without `--workflows`: you can view and run them like your own, but they are read-only, so use Edit or Duplicate to save a copy into your folder.
- **Build a workflow** (the prebuilt `build_a_workflow.json`): describe a task in a conversation and get a validated workflow.
  - Start it and its run page opens as a chat. Each of your messages answers the [task clarifier](agent_framework/docs/README_LLM_COMPONENTS.md), which asks until the task is clear and then proposes the task: choose *Build*, or tell it what to change. After 20 messages the workflow is built from the task specification so far.
  - When the run succeeds, the studio builds the workflow with `engine.build()` as a run of its own, using the model registry from `--model-registry` or else `--model` alone, assumed to call no tools. The run's `build` (API) has the `status` (`waiting`, `building`, `succeeded`, `failed`, or `skipped` if the conversation failed or was cancelled), the `build_run_id`, the `workflow_definition` with its `graph`, and its `validation`. The run page shows the build's progress, then the built workflow's graph and **Create as new workflow**, which opens it on the Create page as a draft to review and save.
  - Only prebuilt workflows tagged `builds-workflow` are followed by a build. A dry run goes through one placeholder conversation and a dry-run build.
- **Workflow page**: the summary; every validation error (`WorkflowValidator`); the graph; the execution plan for a valid workflow (stages of nodes that can run in parallel, the nodes each container runs, the critical path and the output nodes, as `execution_plan()` computes them); the nodes with their dependencies and model requirements; the definition itself; and a link to the workflow's runs. Model requirements and the definition use the same collapsible JSON tree as captured inputs and outputs (the definition opens at its top level). Hook and escalation handler names are listed as *checked by your engine*: they name functions your application registers, which the studio can't see. The schema files the workflow uses are listed with where each is used, linked to their Schemas page.
- **Schemas**: every JSON Schema the studio's schema loader can load: those in your `--schemas` directories first, then the package's, in that order (the first with a name wins, as in the engine; one of yours that replaces a bundled one says so). Each has a page with its file, title and description, **Used by** (the workflows in `--workflows` and the prebuilt ones that refer to it by file or `reference`, and where: e.g. `classify.agent_component.output_schema`), its properties (including those of `allOf` parts), its examples, and the schema resolved (every `$ref` replaced, as the engine validates against it) and as written. A file the engine can't use shows why. Schema file fields in the Create page's node forms link to it too. Read-only.
- **Theme**: light or dark, following your system setting; the button beside *Your name* switches between system, light and dark, and the browser remembers the choice. Everything works offline: no fonts, icons or scripts are loaded from elsewhere.
- **Graphs**: the studio draws the API's `graph` ([`to_graph`](#workflow-visualization)) itself as SVG (`static/graph.js`, no dependencies), in the same BPMN style as the Mermaid diagram. It fits the page width (between 60% and 100% of its full size; a wider graph scrolls sideways); drag it to pan, zoom with Ctrl + scroll (or pinch) or the **+** / **−** buttons, and **Fit** shows all of it again. **Click** a node (or focus it and press Enter) to select it: its rows in the node table below are highlighted and scrolled to; click it again or the background to clear. **Hover** over (or focus) a node to trace it: what it depends on and what depends on it stay, the rest fades. Its tooltip shows its kind and status and, on a run, its executions, duration, attempts and error. While a run is live, the graph keeps its zoom, position and selection and only its colours change. **Copy as Mermaid** copies the graph as a [Mermaid](https://mermaid.js.org) flowchart (`diagram` in the API, see [Workflow Visualization](#workflow-visualization)), e.g. to paste into a README or a GitHub issue. A run's edges are coloured as in [Workflow Visualization](#workflow-visualization): green where data passed, red where the next node rejected its input.
- **Create** (in the header): write or edit a workflow definition, checked with the engine's validation as you type; the result shows the same sections as a workflow page.
  - **Start from**: **New** (a minimal valid workflow with one task node), a pasted definition, or a `.json` file you open or drop on the box. On a workflow page, **Edit** opens a copy with the next patch version, suggested as `<file>_v<version>.json`, and **Duplicate** opens a copy with a new `workflow_id`.
  - **Canvas** under the JSON box, beside the node forms: the workflow graph, laid out automatically, edited directly. Every edit is written into the JSON and checked again.
    - **Add** a node of any type from the palette; it follows the selected node (depends on it), if one is selected.
    - **Copy a node from** a saved or prebuilt workflow: pick the workflow, then the node. The copy keeps its ID (or gets `<id>_2`, ...), follows the selected node, and drops references to nodes this workflow doesn't have (members, branch targets, `consumed_by`, fallback). Schema and prompt files stay shared; inline ones are copied. Its input mapping is copied as it was and listed after the copy, to check against this workflow's input. Later changes to the original don't follow.
    - **Connect**: drag from one node onto another to make the second depend on the first.
    - **Containers**: drag a node onto a group or loop and choose **Move into** (it becomes the last member, leaves any other container, and no longer depends on the container or the container on it) or **depends on**; drag a member onto the empty canvas to take it out.
    - **Disconnect or remove**: click a dependency line or a node and press Delete.
    - **Select**: click a node to open its form.
    - Validation errors are marked on the nodes they name, and on the lines of a dependency cycle.
    - **Undo** and **Redo** (Ctrl+Z, Ctrl+Shift+Z) step through the JSON's changes from typing, the forms and the canvas.
  - **Node forms** edit the common fields and write them back into the JSON:
    - add, duplicate, remove and reorder nodes
    - the node ID (renaming updates dependencies, member lists, branch targets, fallbacks and paths such as `classify.output.category` in input mappings and conditions)
    - the name and dependencies
    - "workflow output"
    - for task nodes, the system prompt and the input and output schemas, inline or as a file in your directories
    - the members of groups, loops and aggregators

    Branch conditions, switch cases and input mappings are edited in the JSON.
  - **Saving**: a valid workflow can be **saved** into `--workflows` under a name you choose (default `<workflow_id>.json`, subfolders allowed). It is saved only as a new file, never overwriting one, and only inside the folder. To change a saved workflow, save an edited copy as a new version.
  - **Drafts**: the draft is kept in the browser (localStorage), so it survives reloads.
- **Starting runs.** A valid workflow's page has a **Run** form. The input is a JSON box prefilled with the workflow's first example input, or else every input property with placeholder values. *Run* uses the model from `--base-url` (an OpenAI-compatible endpoint; the API key comes from `OPENAI_API_KEY` and never reaches the browser) and `--model` (the engine's `default_model`). Without `--base-url` the button is disabled. **Dry run** needs no model: each task node answers with the smallest valid output for its schema (`agent_framework.dry_run.DryRunClient`), so you see which nodes run, in which order, and where data routing fails. Dry runs are tagged `dry-run` and marked *dry run*, since their outputs are placeholders that also decide branches.
  - Nothing starts if `engine.preflight()` finds a problem (the definition, hooks, tool servers or the input schema); the problems are listed instead.
  - A run started here gets no imported `module.function` hooks, so workflows that need them are refused. It gets MCP servers only from `--mcp mcp.json`; calls to side-effecting tools then wait for approval in the Inbox.
  - The run is recorded in `--store` with its inputs and outputs (`capture_payloads=True`), in the background, and the browser opens its live run page.
  - It has an escalation store on `--store`, so [human nodes](#human-in-the-loop) and `wait_for_human` ask in the Inbox.
- **Schedules** (*Schedules* in the header): run a workflow file on a cron schedule while the studio runs. Each schedule has a standard 5-field cron expression (`minute hour day-of-month month day-of-week`, e.g. `0 9 * * 1-5`; `*`, ranges, lists, steps and `jan`/`mon` names), an IANA time zone (default: the server's), a fixed JSON input (checked like a run's input when saved), an overlap policy and an *Enabled* switch. Runs use the studio's model and are tagged `scheduled`; the list shows each schedule's next run and its last run (`started`, `skipped` or `failed`, with why). Runs missed while the studio was stopped are skipped, not made up. Several studio processes (or workers) can share one store: only the one holding the store's `scheduler` lease starts runs; when it stops (or dies, after the lease's three scheduling intervals, at least 30 s) another takes over and starts the runs that came due meanwhile once. When a schedule comes due while its last run is still running or waiting, `skip` (default) skips that run and `allow` starts another. A schedule that would run more often than the p95 duration of its workflow's recent runs is refused unless overlap is `allow`; the form shows both as you type. Schedules live in the store's `schedules` collection (`GET`/`POST /api/schedules`, `GET`/`PUT`/`DELETE /api/schedules/{id}`, `GET /api/schedules/check?file=&cron=&timezone=`; in Python, `agent_framework.core.schedules`).
- **Inbox** (in the header, with the number of open escalations): what runs are waiting for. That includes a human node's question, a failed node to decide on (`wait_for_human`), and a tool call to approve, from runs started here or by any process sharing `--store`.
  - **Your name.** Enter it in the header (kept in the browser). It is recorded with every claim, answer and cancel; there is no login.
  - **List.** Filters: *Open*, *Mine* (claimed by you), *Unassigned* and *Resolved*. Each escalation shows its title, kind, severity, workflow and node, status, how long it has waited, and who claimed or answered it.
  - **Escalation page.** The message, the context as a JSON tree, the run's graph with the node selected, and the history of events.
    - **Claim** keeps others from answering meanwhile; **Release** gives it back.
    - One button per action. An action with a response schema opens a form generated from it: text, numbers, yes/no, choices for enums, lists one per line, nested objects, and raw JSON for anything else. The server checks the response against the schema and shows what is wrong.
    - A half-filled form survives the page's live refreshes.
  - **Abandoned runs.** Listing the Inbox marks suspended runs whose process stopped (no heartbeat for a minute) as `abandoned` and cancels their escalations; a run whose job a worker will claim again stays suspended and resumes on the same escalation.
- **Cancelling a run.** A running or suspended run's page has **Cancel run**: its open escalations are cancelled, and the run stops at once if it waits, or before its next node; in-flight LLM requests and tool calls are aborted. It ends `cancelled`. A suspended run's page also links to what it waits for.
- **Prompt templates.** In a workflow's Nodes table (and on the Create page), *Prompt ▸* opens what a task node's first attempt sends: its resolved system prompt, the workflow's inherited constraints and the output schema guidance, with a placeholder for its input. It is built by the engine's own code (`task_prompt_template`), so it matches what a run sends; at run time memory may add "Lessons from previous runs", and retries send fuller schema guidance. A prompt that can't be built shows why.
- **Memory.** Real runs started in the Studio use [agent memory](#agent-memory): lessons are kept in the store's `agent_memories` collection, beside the runs. Dry runs record none. On the Create page, the *Memory* card above the node forms (collapsed; its summary shows the settings, e.g. *on · 5 lessons per node*) switches it on or off for the workflow and sets `max_injected` and `workflow_scope` (written into `global_config.memory`; on unless the workflow says otherwise). On a run's page, *2 used · 1 learned ▸* opens the lessons a node execution's prompt got, exactly as sent and with how many runs had seen each then (a lesson of another node, with `workflow_scope`, is marked `[node_id]`), and the lessons it learned. A retried node builds its prompt anew, so its later attempts may get the lessons its first attempt learned: each lesson names the attempt that first got it.
- **Settings** (*Settings* in the header) has three parts:
  - **You**, kept in this browser: your name (the same as the header field), theme, how often lists refresh, runs per page, which Inbox tab opens first, whether workflow pages offer a dry run first, and browser notifications of new Inbox items.
  - **Project**, kept in `studio.json` beside `--store` (without `--store`, in the current directory if there is one there, else in `~/.agent-framework/`, created on first use with `{"store": "sqlite:///workflow_status.sqlite", "assets": "store"}`, so the one database keeps your runs and your [assets](#project-assets); or the file given with `--settings FILE`): `store`, `workflows`, `prompts`, `schemas`, `mcp`, `model_registry`, `base_url`, `model`, `api_key_env` (the name of the environment variable holding the API key, `OPENAI_API_KEY` by default; the key itself is never stored) `log_level` (`DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`: runs started in the studio store the log records of any logger from that level up, shown on the run's page; unset, none are stored) and the [analytics](#workflow-analytics) settings `analytics_last_runs` (default 50), `degradation_delta` (percentage points, default 10) and `degradation_min_executions` (default 10), and `event_retention_days` (how long the event log keeps events of finished runs, default 30). Relative paths are relative to the file, so you can commit it with your workflows. **Browse…** (**Add…** for the lists) next to each path opens a folder browser of the machine the studio runs on, anywhere on its disk (`GET /api/browse?path=&files=1`, names only, never contents; a browser's own file dialog can't give the page a real path). A path inside the settings file's folder is filled in relative to it. Each field but `log_level`, the analytics settings and `event_retention_days` has the command-line flag of the same name; a flag overrides the file until you save on this page. **Save** checks the values (directories and files must exist, a model needs a base URL), writes the file and applies it to the next request, with no restart. The API is `GET /api/settings` and `PUT /api/settings` (the whole object).
    `store` is the status store, as for `--store`: a TinyDB `.json` file, or SQLite (a `.sqlite` file or `sqlite:///path`), either created if missing (see [Choosing a store](#choosing-a-store)). With it set, `--store` can be left out. Unlike the other fields it is read only when the studio starts: a new store saved here applies after a restart, and *Server* shows which one until then. Saving copies no data: **Copy all data to the new store**, shown when you change the field, copies everything into the new store first (it must be empty or new; see [Moving to another store](#moving-to-another-store)).
  - **Server**, read-only: the status store, the settings file and the address, set when the studio starts.

  For example, a `studio.json` that replaces the flags of the example above:

  ```json
  {"workflows": "workflows", "prompts": ["prompts"], "base_url": "http://localhost:8000/v1", "model": "Qwen/Qwen2.5-7B-Instruct"}
  ```

- **Your schemas and prompts.** `--schemas DIR` and `--prompts DIR` (each repeatable) add your directories before the bundled ones, as `schema_dirs` and `prompt_dirs` do for the engine, so the studio validates against, and builds prompts from, the same files as your engine. They are read fresh on each request, so edits show up.
- **Graphs need the definition.** Runs store `workflow_id` and `version`, not the definition: the studio draws a run's graph from the file in `--workflows` (searched recursively), or else the prebuilt workflow, with the same `workflow_id` and `version`. Without one, it shows the node executions only.
- **Live updates.** The store and the workflows directory are read on every request, so runs that another process is recording and files you add or change show up by themselves: the run list and the workflow pages refresh every 5 seconds, and a running run's page every 2 seconds, with running nodes in blue, until the run finishes. Pages redraw only when their data changed, polling pauses while the browser tab is hidden, and the header shows "Live" (or "Reconnecting…" while the server can't be reached).
- **Local, and writes only new files, runs and answers.** It binds to `127.0.0.1` by default (`--host`, `--port` to change) and has no login: anyone who can reach it can start and cancel runs on your model and answer escalations. The only changes it makes are saving a valid workflow as a new file from the Create page, recording the runs it starts, the claims, answers and cancels made in it, and the schedules created, changed or deleted on the Schedules page; it never overwrites or deletes anything else. It shows the inputs and outputs of runs recorded with `capture_payloads=True`: the workflow's input and output side by side, and per node execution a full-width row with its input on the left and output on the right, as collapsible JSON trees (nested objects and arrays fold, long strings are clipped until "show all", `"[redacted]"` values are marked). Other runs show metadata only.
- **Self-contained.** The UI is plain HTML and JavaScript without third-party code, served by the package: no Node.js and no internet access needed.

`create_app(store_path, workflows_dir, schema_dirs, prompt_dirs, llm_client, default_model, mcp_servers, model_registry_path)` in `agent_framework.studio` returns the studio as an ASGI app for other servers. Its JSON API: `GET /api/runs?workflow_id=&status=&limit=`, `GET /api/runs/{run_id}` (with `nodes`, `tool_calls`, `build` (for *Build a workflow*, else `null`), the Mermaid `diagram`, the same as data in `graph` ([`to_graph`](#workflow-visualization)) and its `workflow_file`), `GET /api/workflows` (your files, then the prebuilt ones, each with `prebuilt`), `GET /api/workflows/{file}` (with `prebuilt`, `definition`, `valid`, `errors`, `unchecked_references`, `schemas` (the schema files it uses: `{where, name}`), `diagram`, `graph`, `plan` and, for a valid definition, its `input_schema` and `output_schema` with `$ref` resolved) and `POST /api/validate`, which returns the same for a workflow definition sent as the request body (`application/json`, at most 2 MiB) and stores nothing. `GET /api/schemas` lists the schemas (`name`, `source` `yours` or `bundled`, `path`, `shadows`, `title`, `description`, `error`, `used_by` count) and the schema `directories` in search order; `GET /api/schemas/{name}` (e.g. `common/workflow`) returns one with its `raw` and `resolved` forms and `used_by` (`file`, `prebuilt`, `workflow_id`, `workflow_name`, `where`), or 404 for a name that isn't listed. `POST /api/workflows/{file}` saves a workflow definition sent the same way into the workflows directory, byte-for-byte: only a valid one (else 422), only as a new file (409 if it exists), only under a relative `*.json` name inside the directory that doesn't start with `prebuilt:` (else 400). `POST /api/runs` starts a run, `{"file": ..., "input": {...}, "dry_run": false}` (same content type and limit), and returns its `run_id` (202). It returns 409 for a real run without an `llm_client`, 404 for a file that isn't listed, and 422 with the `errors` from `preflight()`. `POST /api/builds` builds a workflow from a clarified task (task clarifier output), `{"task": {...}, "dry_run": false}`, as a run of the prebuilt workflow builder in the background, and returns its `run_id` (202). Its `GET /api/runs/{run_id}` has the result under `build` (with `build_run_id` its own `run_id`). It returns 422 for a task that isn't task clarifier output, and 409 without an `llm_client` or without a model (`default_model` or a model registry) to build with. `GET /api/runs/{run_id}` also lists the run's `escalations`, and `POST /api/runs/{run_id}/cancel` (`{"responder": ...}`) cancels a running or suspended run (202; 409 once it has finished). `GET /api/runs/{run_id}/events` streams the run's changes (run, node, escalation and build status, and cancel requests) as Server-Sent Events until it has finished (for *Build a workflow* runs, also its build), and `GET /api/events` those of all runs from now on; both resume after the `Last-Event-ID` header (or `?after=<id>`). The same events as JSON pages: `GET /api/runs/{run_id}/event-log?after=` (`{"run_id", "events", "next_after", "finished"}`; pass `next_after` as `after` until `finished`) and `GET /api/event-log?after=&limit=` (all runs from the start, at most `limit` (100), `{"events", "next_after"}`). The log keeps events for `event_retention_days` (project setting, default 30): workers and the Studio's scheduler leader drop older ones hourly (one process at a time), except those of runs not finished yet; numbering goes on, so cursors stay valid. `GET /api/escalations?status=open,claimed&claimed_by=&unclaimed=1&run_id=&limit=` lists escalations with the `open_count`. `GET /api/escalations/{id}` returns one with its `events`, its `run` and the run's `graph`. `POST /api/escalations/{id}/claim`, `/release` and `/resolve` take `{"responder", "action", "response", "idempotency_key"}` and answer 409 on a conflict and 422 with the `errors` of an invalid response. It serves only listed files: those in the workflows directory and the prebuilt ones. Its validation is the engine's: `WorkflowValidator.validate()`, which `engine.validate()` and `execute()` use too; only hook and escalation handler names are left to the engine that runs the workflow.

### Agent Memory

Pass a `NodeMemory` so task nodes learn from their earlier runs. After each run of a task node, lessons about the execution process are recorded, for example an output rejected by validation (even when a retry fixed it) or an output flagged for human review. On the node's next run, its most relevant lessons are appended to its system prompt under "Lessons from previous runs".

```python
from agent_framework.core import NodeMemory, TinyDBEngine, WorkflowEngine

memory = NodeMemory(store=TinyDBEngine("./data/agent_memory.json"))
engine = WorkflowEngine(llm_client=llm_client, memory=memory)

memory.recall("feedback_pipeline", "1.0.0", "summarize")   # a node's top lessons
memory.clear("feedback_pipeline", node_id="summarize")     # forget them
```

```json
"global_config": {"memory": {"enabled": true, "max_injected": 5, "workflow_scope": false}}
```

- **Process only.** Lessons come from execution metadata, never from workflow input, node inputs or node outputs.
- **Isolated.** Lessons are kept per `workflow_id`, `version` and `node_id`: a node never sees another node's or workflow's lessons, and a new `version` starts with none. With `workflow_scope: true` a node also gets the lessons of the other nodes of the same workflow version, marked `[node_id]`.
- **Relevance.** A lesson counts at most once per workflow run (`run_id`), so a loop repeating an error does not inflate it. A node gets up to `max_injected` lessons, most frequent first, then most recent.
- **Traceable.** Each lesson keeps `count`, `first_seen`, `last_seen`, `last_run_id` and, with a status logger, `node_run_id`. With a status logger, each node execution also keeps the lessons its prompt got (`used`, as they were then, with the `attempt` that first got each) and those it learned, in the `workflow_node_memory` collection (`status.get_node_memory(run_id, node_run_id)`), and its record has the counts (`"memory": {"used": 1, "learned": 0}`; no `memory` when memory was off for the node).
- **Opt out** per node with `"agent_component": {"memory": false}`, or for the workflow with `"enabled": false`.
- **Storage.** In-memory TinyDB by default; pass any `NoSQLEngine` (`open_store(path)` or your own backend). Recording is thread-safe within a process. A file-backed TinyDB is rewritten on every write, so for large histories or several processes use a SQLite store (see [Choosing a store](#choosing-a-store)).
- **Never breaks a workflow.** A failing memory store is logged as a warning; the node still runs.

### MCP Tools

Task nodes can call tools from [MCP](https://modelcontextprotocol.io) servers before they answer. This is how a node can retrieve data or run code. It needs the optional MCP SDK (`pip install agent-framework[mcp]`).

**1. Configure the servers on the engine**, as a mapping or an `mcp.json`-style file:

```python
engine = WorkflowEngine(
    llm_client=llm_client,
    mcp_servers={
        "mcpServers": {
            "files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"]},
            "crm": {"url": "https://tools.example.com/mcp",
                    "headers": {"Authorization": "Bearer ${CRM_TOKEN}"}},
            "python": {"command": "my-python-sandbox-mcp", "side_effects": True},
        }
    },
    tool_approval_handler="my_app.approvals.approve_tool_call",  # or a callable
)
```

- **Transports.** `command` (with `args`, `env` and `cwd`) starts a local server over stdio; `url` (with `headers`) connects over streamable HTTP. In Python, an entry can also be an in-process `MCPServer`, alone or as `{"server": obj, "side_effects": [...]}`.
- **Secrets.** `${NAME}` in `env` and `headers` is replaced with the environment variable when the server is connected, so secrets stay out of the configuration. A stdio server gets only basic variables (`PATH`, `HOME`, ...) plus those listed in its `env`; other variables of the engine's environment are not inherited, so list each one the server needs (e.g. `"API_TOKEN": "${API_TOKEN}"`).
- **Timeouts.** `timeout_seconds` (default 60) limits each tool call.
- **Side effects.** `side_effects` (`true`, or a list of tool names) marks tools that change something. Every call to them goes to the approval handler first, which gets `{workflow_id, node_id, server, tool, arguments}` and returns whether the call may run, or `(approved, reason)` to tell the model why a call was rejected. Without a handler, an engine with an escalation store asks a person ([Human-in-the-Loop](#human-in-the-loop)). A node with such tools fails if the engine has neither.

**2. List the tools a node may call** in its `agent_component`, or let `build()` choose them (see [Using the Workflow Builder](#using-the-workflow-builder)). Workflows name servers only, never commands or URLs:

```json
"agent_component": {
  "input_schema": {...}, "output_schema": {...}, "system_prompt": {...},
  "model_requirements": {"required_capabilities": ["json_output"], "reasoning_depth": "intermediate"},
  "tools": [
    {"server": "crm", "tool": "lookup_customer"},
    {"server": "python", "tool": "run_python"}
  ],
  "max_tool_calls": 10
}
```

**How a node with tools runs:**

- **Allowlist.** A node can only call the tools listed for it. Tool calls use the native OpenAI-compatible `tools` API, which vLLM and SGLang support, so the node gets `function_calling` added to its required capabilities for model selection.
- **The loop.** The model may call tools, and see their results, until it answers. While it can still call tools, no structured output format is enforced, because that would block tool calls. Its final JSON answer is validated and corrected like any other answer.
- **Errors go back to the model.** A failing call (a tool error, invalid arguments, an unknown tool, a call that was not approved or that timed out) is returned to the model as the tool result. This works like the correction of an invalid answer: the model can fix the arguments or try another way. Only a lost or failed server connection fails the node, and then its `error_handling` applies.
- **Tool authors: raise `ToolError` for errors the model should read.** MCP servers built with the Python SDK send the model only the message of a `ToolError` (`from mcp.server.mcpserver.exceptions import ToolError`). Any other exception is treated as a crash: its text stays in the server's log and the model sees only `Error executing tool <name>`, which gives it nothing to correct. Say what was wrong and what would work, e.g. `raise ToolError(f"no order '{order_id}'; order ids look like A-100")`.
- **Budget.** `max_tool_calls` (1–100, default 10) limits a node execution. When the budget is used up, the model is asked once more for its final answer, with tools disabled and the output schema enforced.
- **Connections per run.** A server is started or connected when a node of the run first uses it, and closed when the run ends. A workflow that names a server the engine doesn't have fails validation before any LLM call.
- **Logging.** With a status logger, every call is recorded as metadata only (see [Workflow Status Logging](#workflow-status-logging)).

### MCP Server

`agent-framework mcp` serves the framework itself to MCP clients (`pip install agent-framework[mcp]`). It works on the same workflows, store, model and settings as the [Workflow Studio](#workflow-studio) and takes the same flags (`--settings`, `--store`, `--workflows`, `--assets`, `--base-url`, `--model`, `--model-registry`, `--mcp`, ...). Runs it starts are recorded like runs started in the Studio, so the Studio shows them, and human nodes wait in the Studio's Inbox. Schedules are left to the Studio.

```bash
agent-framework mcp --settings ./studio.json                    # stdio
agent-framework mcp --store ./data/status.json --http --port 8766  # streamable HTTP at http://127.0.0.1:8766/mcp
claude mcp add agent-framework -- agent-framework mcp --settings /path/to/studio.json
agent-framework mcp --server http://127.0.0.1:8765              # call a running Studio instead
```

| Tool | Does |
|------|------|
| `get_workflows()` | Lists the stored workflows, then the prebuilt ones, each with its `file`, `workflow_id`, `version`, `valid`, ... |
| `get_workflow_definition(file, type)` | Returns the `full` definition (with `valid`, `errors` and `plan`), or its `input` or `output` JSON Schema with `$ref` resolved. `input` also gives an `example` |
| `validate_workflow(workflow)` | Returns `valid`, `errors`, `unchecked_references` and the execution `plan` of a definition, without storing it |
| `save_workflow(file, workflow)` | Stores a valid definition as `file`. A file is never overwritten; with `--assets store`, saving an existing file adds a revision |
| `build_workflow(task_name, task_description, clarifications)` | Starts building a workflow for the task with the [workflow builder](#using-the-workflow-builder) (`engine.build()`) and returns a `run_id` |
| `execute_workflow(file, workflow_input)` | Checks the input against the input schema (with `preflight()`), starts the run in the background and returns its `run_id` |
| `get_execution_status(run_id)` | Returns `status` (`running`, `suspended`, `succeeded`, `failed` or `cancelled`), `error`, `output`, `nodes`, open `escalations` and, for a build, `build` with the built `workflow_definition` and its `validation` |
| `get_execution_events(run_id, after)` | Returns the run's `events` (status changes of the run, its nodes, escalations and build; cancel requests) after the `seq` `after`, `next_after` (the next call's `after`) and `finished` |
| `cancel_execution(run_id)` | Cancels a running or suspended run and its open escalations |

A typical flow is `get_workflows` > `get_workflow_definition(file, type="input")` > `execute_workflow(file, workflow_input)` > `get_execution_status(run_id)`, and for a new workflow `build_workflow` > `get_execution_status` > `save_workflow`. A real run or build needs a model (`--base-url` and `--model`, or the settings); without one the tool fails with *No model configured*. `execute_workflow` and `build_workflow` take `dry_run: true`, which answers every task node with the smallest valid output for its schema: no LLM, placeholder results. Over HTTP the server listens on localhost (`--host` to change) and has no authentication. By default the tools run in-process; with `--server URL` they call a running Studio's REST API instead (the other flags are then ignored). In Python, `build_server(client)` from `agent_framework.mcp_server` returns the server for an `AsyncClient` from `agent_framework.interfaces.client`: `AsyncLocalClient(AppContext.from_settings(...))` or `AsyncHttpClient(url)`; you close the client (`await client.close()`, or `async with`). The sync `Client` (`LocalClient`, `HttpClient`) has the same operations for scripts and the CLI. Operations return the Pydantic models of `agent_framework.application.models` (the REST API's response bodies; `models.dump(result)` gives the JSON data). [`examples/agent_framework_mcp_server.py`](examples/agent_framework_mcp_server.py) serves the bundled example workflows; `--demo` calls the tools in-process.

### Command Line

Every operation of the Studio API and the MCP server is an `agent-framework` command. By default a command works in-process on the project the [Workflow Studio](#workflow-studio) flags choose (`--settings`, `--store`, `--workflows`, `--base-url`, ...); with `--server URL` it calls a running Studio instead. Results print as text (lists as tables); `--json` prints the API's JSON body.

| Command | Does |
|---------|------|
| `workflows list`, `workflows get FILE` | The workflow catalog, one workflow |
| `workflows validate JSON`, `workflows save FILE DEFINITION` | Validate a definition; save a valid one (the file's text, verbatim) |
| `workflows history KIND PATH` | Every stored version of an asset (`--assets store`) |
| `schemas list`, `schemas get NAME` | Schemas and where they're used |
| `runs list [--workflow-id ID] [--status S] [--limit N]`, `runs get RUN_ID`, `runs node RUN_ID NODE_RUN_ID` | Runs, one run, one node execution |
| `runs start FILE [--input JSON] [--dry-run] [--wait]`, `build TASK [--dry-run] [--wait]` | Start a run, or a build from a clarified task |
| `runs cancel RUN_ID --responder NAME` | Cancel a running or suspended run |
| `runs events RUN_ID [--after SEQ] [--follow]`, `events [--after SEQ] [--limit N]` | A run's event log (`--follow`: print events as they come, one per line, until the run has finished), every run's |
| `escalations list [--status S]... [--run-id ID] [--claimed-by NAME] [--unclaimed]`, `escalations get ID` | Inbox escalations |
| `escalations claim\|release ID --responder NAME`, `escalations resolve ID --responder NAME --action A [--response JSON]` | Act on an escalation |
| `schedules list\|get\|create\|update\|delete\|check` | Schedules (`create JSON`, `update ID JSON`, `check FILE CRON`) |
| `settings get`, `settings set JSON` | Read, or check and save, the settings |
| `recommendations list\|acknowledge\|dismiss` | Analytics recommendations in the Inbox |
| `browse [PATH] [--files]` | Folder and file names, as the Settings page shows them |
| `analytics`, `assets`, `store copy`, `studio`, `mcp` | See [Workflow Analytics](#workflow-analytics), [Project assets](#project-assets), [Moving to another store](#moving-to-another-store), above |

`JSON` arguments take a file, `-` for stdin, or JSON text. A run started in-process lives in the command's process, so `runs start` and `build` wait for it to finish (or be suspended) and print it; with `--server` they print the `run_id` unless `--wait` is given. The exit code is 0 on success, 1 for a waited run that failed, and otherwise depends on the error: 2 bad request (also for wrong arguments), 3 not found, 4 conflict or unavailable (e.g. no model configured), 5 forbidden, 6 invalid.

```bash
agent-framework workflows list --settings ./studio.json
agent-framework runs start single_task_summary.json --input input.json --dry-run --json
agent-framework escalations claim ESC_ID --responder ann --server http://127.0.0.1:8765
```

## Architecture

See [Architecture](./docs/ARCHITECTURE.md) for component and sequence diagrams. In short: `WorkflowEngine` validates the definition (`WorkflowValidator`), builds a `DependencyGraph`, and schedules nodes per strategy; `NodeExecutor` runs each node, resolving data through the `DataRouter` and schemas/prompts through the `SchemaResolver`, and task nodes call the LLM through an `AgentComponent` that validates input and output and retries with correction prompts.

## Development

```bash
uv pip install -e ".[dev]"

pytest                                   # tests (with coverage)
ruff check . && ruff format --check .    # lint and formatting
mypy agent_framework                     # strict type checking (targets Python 3.11)
```

CI (`.github/workflows/ci.yml`) runs the lint job and the tests on Python 3.11–3.14 for every push and pull request. Bulk-formatting commits are listed in `.git-blame-ignore-revs`; run `git config blame.ignoreRevsFile .git-blame-ignore-revs` to skip them in `git blame`.

## Recommendations

### Choosing a store

Everything that keeps documents (the status logger, escalations, node memory, the model registry, the studio) does so through a `NoSQLEngine`. Where the framework opens a store from a location (`--store`, the studio's `store` and `model_registry` settings, `model_registry_path`, `ModelRegistry(db_path=...)`), `open_store()` chooses the engine:

| Location | Engine |
|---|---|
| `sqlite:///path` (`sqlite:////abs/path`, `sqlite:///:memory:`) | `SQLiteEngine` |
| an existing file | by its content: SQLite's header means `SQLiteEngine`, anything else `TinyDBEngine` |
| a new or empty file ending in `.sqlite` or `.sqlite3` | `SQLiteEngine` |
| anything else, and `":memory:"` | `TinyDBEngine` |

So existing `.json` and `.db` TinyDB files keep working, and a `.db` file made by SQLite opens as SQLite.

#### Moving to another store

`copy_store(source, target)` copies every document of every collection (runs and node executions, payloads, Inbox items and their events, log records, assets with all their revisions, node memory, ...) to another store, for example from TinyDB to SQLite. Documents keep all their fields, `_created_at` and `_updated_at` included; the source is left as it is. The target must hold no documents, so two histories never mix: else `StoreNotEmpty` names the collections that do.

```bash
agent-framework store copy ./data/status.json sqlite:///data/status.sqlite
# Copied 238 documents to sqlite:///data/status.sqlite: 48 asset_snapshots, 69 workflow_node_runs, ...
```

`--dry-run` counts the documents and checks the target without copying. With `--server URL` instead of the source, a running Studio copies its own store: `agent-framework store copy sqlite:///data/new.sqlite --server http://127.0.0.1:8765` (the target is a path on the server, relative to its project). Without a source store, it copies the store of the project selected by `--settings`/`--store`, as the other commands: `agent-framework store copy sqlite:///data/new.sqlite --settings ./studio.json`.

In the studio, change the status store in Settings and click **Copy all data to the new store** (`POST /api/store/copy`, with `dry_run` to count first), then save and restart.

```python
from agent_framework.core import WorkflowStatusLogger, open_store

store = open_store("./data/status.sqlite")  # or "sqlite:///data/status.db"
status = WorkflowStatusLogger(store=store)
```

- **`TinyDBEngine`** (the default): one JSON file, readable by hand. Each write rewrites the whole file and each query reads every document, so it slows down as the history grows. Atomic within one process only.
- **`SQLiteEngine`**: SQLite from Python's standard library, in WAL mode. Documents are stored as JSON, and a field you look up by equality (or `$in`), such as `run_id`, gets an index with the next write. Several processes can share the file: readers never wait, and `store.transaction()` (which escalation claims use) is atomic across processes. Keep the file on a local disk, as WAL doesn't work on network file systems. Queries return what TinyDB returns, except that comparing values of different types (a string with a number) matches nothing instead of raising, and `$contains` matches array elements only.

For example, recording 2,000 runs with five status updates each took 36 s with a TinyDB file and 0.5 s with SQLite. Changing engines doesn't move existing data.

### Project assets

Your workflows, schemas, prompts and MCP configurations are *assets*: `(kind, path)` with text content, kept byte for byte. The path is the one workflows already use to name them (`"common/fields.json"`, `"triage/system.md"`). A project keeps its assets in one place, its choice:

- **`StoreAssets(store)`**: in a `NoSQLEngine`, best the same store as the project's runs, so one database holds everything. Every change is a new, immutable revision (1, 2, ...) with its content hash, time (`created_at`) and author (`created_by`); saving unchanged content adds none. Revision numbers are unique across processes on a SQLite store.
- **`DirectoryAssets({kind: directories})`**: files in directories, searched in order, as today; versions are git's job.

`AssetCatalog` reads the project's assets first, then the read-only ones bundled with the package (`bundled_assets()`), so a file of yours hides a bundled one at the same path. Saving checks the path, the suffix (`.json`; prompts `.md` or `.txt`) and JSON content, and refuses an asset that references what doesn't exist: a workflow's schema and prompt sources (`file`, `reference`, `component`), and a schema's relative `$ref`s, resolved as the loaders resolve them. Nothing is ever deleted, so a reference stays valid.

```python
from agent_framework.core import AssetCatalog, StoreAssets, bundled_assets, open_store

catalog = AssetCatalog(StoreAssets(open_store("./data/project.sqlite")), [bundled_assets()])
catalog.save("schema", "ticket.json", '{"type": "object"}', author="ana")
catalog.save("prompt", "triage/system.md", "Triage the support ticket ...", author="ana")
catalog.save("workflow", "triage.json", workflow_json, author="ana")  # refused if a reference is missing

catalog.get("schema", "ticket.json").revision  # 1
catalog.history("schema", "ticket.json")       # every version, oldest first
catalog.resolve("prompt", "triage/system")     # as a workflow names it
```

`SchemaLoader` and `PromptLoader` read every schema and prompt through a catalog: from directories as before, or from the store with `assets=`. So does the engine: pass the catalog in place of `schema_dirs` and `prompt_dirs`, and workflows whose schemas and prompts are kept in the store run as they do from files. `$ref`s resolve through the catalog too, next to the schema that contains them, and never outside the assets.

```python
engine = WorkflowEngine(llm_client=client, assets=catalog)
result = engine.execute(catalog.get("workflow", "triage.json").json(), {"ticket": "..."})
```

Each run records the asset versions it used (see [Workflow Status Logging](#workflow-status-logging)).

**In the studio**, choose where the project's assets live with the *Project assets* setting (Settings → Storage) or `--assets`:

- `files` (default): the `--workflows`, `--schemas` and `--prompts` directories. A save on the Create page writes a new file and never overwrites one. Switching from `store` to `files` on the Settings page fills those left empty with `workflows`, `schemas` and `prompts` beside `studio.json` (created if missing), the layout `agent-framework assets export STORE DIR` writes, so exporting into the settings file's folder brings the stored assets along; you can choose other folders there.
- `store`: the status store, through `StoreAssets`, with the bundled assets as a fallback. The Workflows and Schemas pages list the stored assets, runs read them, and a save adds a revision (shown on the Workflows page). Every version stays readable at `GET /api/assets/<kind>/history/<path>`. The setting applies from the next request. The Settings page follows the choice: in `store` mode it greys out the workflow, schema and prompt directories (not used, kept for switching back); switching between the two offers a button that copies the assets across (store to folders: the latest version of each, after a confirmation that lists the files it would overwrite; folders to store: a revision only where the content changed), `POST /api/assets/copy` in the API; and a changed status store offers to copy all data to it.

Move files into a store, or back out, with the command line. Import adds a revision only where the content changed. Export writes the latest version of each asset and replaces files at the same path.

```bash
agent-framework assets import sqlite:///data/project.sqlite --workflows ./workflows --schemas ./schemas --prompts ./prompts
agent-framework studio --store sqlite:///data/project.sqlite --assets store
agent-framework assets export sqlite:///data/project.sqlite ./exported   # ./exported/workflows, schemas, prompts
```

`--dry-run` only counts (an export also lists the files it would replace); `--author` records who imported. With `--server URL` instead of the store, a running Studio copies with its own store, and the directories are paths on the server (relative to its project): `agent-framework assets export ./exported --server http://127.0.0.1:8765`. Without a store either, they work on the store of the project selected by `--settings`/`--store` (as the other commands; the directories stay relative to the working directory): `agent-framework assets import --workflows ./workflows --settings ./studio.json`.

In Python, `copy_assets(source, target)` copies between any two backends.

### Storing Workflow Definitions with NoSQLEngine

For versioned workflow definitions in a store, prefer [project assets](#project-assets).

To store whole definitions with your own fields (tags, status) for querying:

```python
from datetime import datetime, timezone

from agent_framework.core import TinyDBEngine

# Initialize NoSQL engine
engine = TinyDBEngine(db_path="./data/workflows.db")

# Store workflow definition
workflow_id = engine.insert("workflows", {
    "workflow_id": workflow["workflow_id"],
    "version": workflow["version"],
    "definition": workflow,
    "created_at": "2024-01-15T10:00:00Z",
    "tags": workflow.get("tags", []),
    "status": "active"
})

# Query workflows by tag
feedback_workflows = engine.find("workflows", {
    "tags": {"$contains": "feedback-analysis"}
})

# Query by version
latest = engine.find("workflows", {
    "workflow_id": "customer_feedback_pipeline",
    "status": "active"
})

# Update workflow status
engine.update(
    "workflows",
    {"workflow_id": "old_workflow", "version": "1.0.0"},
    {"status": "deprecated"}
)

# Versioning pattern
def save_workflow_version(engine, workflow):
    """Save a new version, deprecating the old one."""
    # Deprecate previous versions
    engine.update(
        "workflows",
        {"workflow_id": workflow["workflow_id"], "status": "active"},
        {"status": "superseded"}
    )
    # Insert new version
    return engine.insert("workflows", {
        "workflow_id": workflow["workflow_id"],
        "version": workflow["version"],
        "definition": workflow,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "active"
    })
```

**Recommended schema for workflow storage:**

```python
workflow_document = {
    "workflow_id": str,           # Unique identifier
    "version": str,               # Semantic version
    "definition": dict,           # Full workflow JSON
    "created_at": str,            # ISO timestamp
    "updated_at": str,            # ISO timestamp
    "created_by": str,            # User/system identifier
    "status": str,                # active | deprecated | draft | superseded
    "tags": list[str],            # Searchable tags
    "execution_count": int,       # Usage tracking
    "last_executed": str,         # Last execution timestamp
    "avg_execution_time_ms": float  # Performance tracking
}
```

### Orchestrating Workflows with Prefect

For production workflow orchestration with scheduling, monitoring, and distributed execution, integrate with Prefect:

```python
from prefect import flow, task
from prefect.task_runners import ConcurrentTaskRunner
from agent_framework.core import WorkflowEngine

# Initialize engine once (bundled schemas and prompts are used by default)
engine = WorkflowEngine(
    llm_client=get_llm_client(),  # Your LLM client factory
    model_registry_path="./data/model_registry.db"
)

@task(retries=2, retry_delay_seconds=30)
def execute_agent_workflow(workflow_path: str, workflow_input: dict) -> dict:
    """Execute an agent workflow as a Prefect task."""
    import json

    with open(workflow_path) as f:
        workflow = json.load(f)

    result = engine.execute(workflow, workflow_input)

    if not result.success:
        raise RuntimeError(f"Workflow failed: {result.error}")

    return {
        "output": result.output,
        "execution_time_ms": result.execution_time_ms,
        "nodes_executed": result.nodes_executed
    }

@flow(name="feedback-analysis-pipeline", task_runner=ConcurrentTaskRunner())
def feedback_pipeline(feedback_batch: list[dict]):
    """Orchestrate feedback analysis with Prefect."""
    from datetime import datetime

    # Execute the agent workflow
    result = execute_agent_workflow(
        workflow_path="./workflows/customer_feedback_pipeline.json",
        workflow_input={
            "feedback_items": feedback_batch,
            "analysis_focus": ["product", "support", "pricing"],
            "report_format": "detailed"
        }
    )

    # Log results to Prefect
    print(f"Analyzed {len(feedback_batch)} items in {result['execution_time_ms']:.0f}ms")

    return result

# Schedule with Prefect
if __name__ == "__main__":
    from prefect.deployments import Deployment
    from prefect.server.schemas.schedules import CronSchedule

    deployment = Deployment.build_from_flow(
        flow=feedback_pipeline,
        name="daily-feedback-analysis",
        schedule=CronSchedule(cron="0 6 * * *"),  # Daily at 6 AM
        parameters={"feedback_batch": []}  # Override at runtime
    )
    deployment.apply()
```

**Prefect integration benefits:**

- **Scheduling**: Cron-based or interval scheduling for recurring workflows
- **Monitoring**: Real-time visibility into workflow execution status
- **Retries**: Automatic retry with exponential backoff on failures
- **Concurrency**: Parallel execution of independent workflow instances
- **Logging**: Centralized logging and artifact storage
- **Notifications**: Alerts on workflow success/failure

## Future Implementations

The following features are planned for future releases:

### Workflow Studio: Next Steps

The [Workflow Studio](#workflow-studio) is a run inspector (with captured inputs and outputs), a workflow viewer, a Schemas section and a Create page to create, edit, check and save workflows (JSON with a canvas and node forms, saved as new files), with live updates, today; it can also start runs of saved workflows, with a model or as a dry run. The engine side of [human-in-the-loop](#human-in-the-loop) is in place (human nodes, escalation on failure, tool-call approval), answered in the studio's Inbox ([#173](https://github.com/mn567250/agent-framework/issues/173)). Possible next steps: resuming waiting runs after a restart, logins and roles, and Server-Sent Events instead of polling. See [#144](https://github.com/mn567250/agent-framework/issues/144).

### Data Retrieval Nodes

Data can already be retrieved through [MCP tools](#mcp-tools) (for example a database or filesystem MCP server). Native SQL and NoSQL data retrieval nodes for workflow integration:

```python
# Planned node types
{
  "node_id": "fetch_customer_data",
  "node_type": "sql_query",
  "sql_config": {
    "connection": "postgresql://...",
    "query": "SELECT * FROM customers WHERE segment = :segment",
    "parameters": { "segment": { "from": "workflow_input.segment" } }
  }
}

{
  "node_id": "fetch_documents",
  "node_type": "nosql_query",
  "nosql_config": {
    "engine": "mongodb",
    "collection": "documents",
    "query": { "status": "pending" },
    "limit": 100
  }
}
```

### Python Code Execution Nodes

Code can already be run through an [MCP tool](#mcp-tools) backed by a sandboxed Python MCP server, with calls approved through `tool_approval_handler`. Secure Python execution in disposable Docker sandboxes:

```python
# Planned node type
{
  "node_id": "run_analysis",
  "node_type": "python_sandbox",
  "sandbox_config": {
    "image": "python:3.11-slim",
    "timeout_seconds": 60,
    "memory_limit_mb": 512,
    "allowed_packages": ["pandas", "numpy", "scipy"],
    "network_access": false
  },
  "code": {
    "source_type": "inline",
    "inline": "import pandas as pd\nresult = pd.DataFrame(input_data).describe().to_dict()"
  },
  "input_mapping": {
    "input_data": { "from": "previous_node.output.data" }
  }
}
```

**Security features:**

- Disposable containers destroyed after execution
- Network isolation by default
- Resource limits (CPU, memory, disk)
- Allowlisted packages only
- No access to host filesystem

## Documentation

For detailed technical documentation, see:

- [Architecture](./docs/ARCHITECTURE.md) - Component and sequence diagrams
- [Workflow Definition Schema](./agent_framework/docs/workflow_definition_schema.md) - Workflow JSON reference
- [Model Recommender Integration Guide](./docs/model_recommender_integration_guide.md) - Auto-injection, templates and parameter precedence
- [Infrastructure Guide](./docs/INFRASTRUCTURE_GUIDE.md) - Schemas, prompts, components, NoSQL storage and the model registry
- [LLM Components Guide](./agent_framework/docs/README_LLM_COMPONENTS.md) - `AgentComponent`, `PrebuiltAgentComponent` and the bundled components
- [Schema Management](./agent_framework/docs/SCHEMA_MANAGEMENT.md) - `SchemaLoader`, `SchemaValidator`, `SchemaComparator` and schema utilities
- [Schema Design Guide](./docs/SCHEMA_DESIGN_GUIDE.md) - Schema dependency rules and composition patterns
- [Schema Architecture](./agent_framework/schemas/common/README.md) - The common schemas
- [Prompt Design Guide](./docs/PROMPT_DESIGN_GUIDE.md) - Prompt engineering patterns
- [Examples](./examples/README.md) - Runnable scripts, most of them offline

Known gaps and planned work:

- [Workflow Engine: Remaining Work](./docs/WORKFLOW_ENGINE_GAP_ANALYSIS.md)
- [LLM Parameters and Model Selection: Remaining Work](./docs/llm_parameters_gap_analysis.md)

## License

Apache License 2.0; see [LICENSE](./LICENSE).
