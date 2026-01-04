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
  - [Node Types](#node-types)
  - [Using the Workflow Builder](#using-the-workflow-builder)
- [Workflow Execution](#workflow-execution)
- [Recommendations](#recommendations)
  - [Storing Workflow Definitions with NoSQLEngine](#storing-workflow-definitions-with-nosqlengine)
  - [Orchestrating Workflows with Prefect](#orchestrating-workflows-with-prefect)
- [Future Implementations](#future-implementations)
- [Documentation](#documentation)

## Overview

Agent Framework provides a complete solution for orchestrating LLM-powered workflows on-premise. It emphasizes:

- **Validation-First Design**: All inputs/outputs validated against JSON schemas with automatic correction
- **Token Efficiency**: Optimized for local LLM deployments with schema-guided generation
- **Human-in-the-Loop**: Low confidence outputs automatically flagged for review
- **Modular Architecture**: Components can be used independently or composed into workflows

## Key Features

- **4 Execution Strategies**: Sequential, parallel, DAG, and single-task workflows
- **5 Node Types**: Task, group, aggregator, conditional, and loop nodes
- **Intelligent Model Selection**: Capability-based model matching with fallback strategies
- **Progressive Error Recovery**: Retry loops with escalating schema guidance
- **Multi-Engine Support**: vLLM, SGlang, LM Studio, TGI, and OpenAI-compatible APIs

## Installation

### Prerequisites

Install [uv](https://docs.astral.sh/uv/), the fast Python package manager:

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
git clone <repository-url>
cd agent-framework

# Create virtual environment and install dependencies
uv venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install the package in development mode
uv pip install -e .

# Or install with development dependencies
uv pip install -e ".[dev]"
```

### Dependencies

- `jsonschema>=4.17.0` - JSON Schema validation
- `openai>=1.0.0` - LLM client (OpenAI-compatible)
- `tinydb>=4.8.0` - NoSQL database for model registry
- `jsonpath-ng>=1.5.3` - JSONPath expression evaluation

## Quick Start

```python
import json
from openai import OpenAI
from agent_framework.core import WorkflowEngine, SchemaLoader, PromptLoader

# Initialize LLM client (OpenAI-compatible endpoint)
llm_client = OpenAI(
    base_url="http://localhost:8000/v1",  # Your vLLM/SGlang endpoint
    api_key="not-needed"  # Local deployments typically don't need API keys
)

# Initialize the workflow engine
engine = WorkflowEngine(
    schema_directory="./agent_framework/schemas",
    prompt_directory="./agent_framework/prompts",
    llm_client=llm_client,
    model_registry_path="./data/model_registry.db"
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

## Model Registry

The model registry stores metadata about available models, enabling intelligent model selection based on task requirements.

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

Use the population script to process model cards and deployment configs:

```bash
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --api-key $OPENAI_API_KEY

# Dry run to preview without writing
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --dry-run
```

**Programmatic population:**

```python
from pathlib import Path
from openai import OpenAI
from agent_framework.core import ModelRegistry
from agent_framework.components import ModelMetadataCurator

# Initialize components
llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
curator = ModelMetadataCurator(llm_client=llm_client)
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
print(f"Added model: {curated['basic_info']['model_id']}")
```

## Task Clarification

The `TaskClarifier` component transforms vague user requests into well-specified task definitions through an interactive conversation:

```python
from openai import OpenAI
from agent_framework.components import TaskClarifier

llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
clarifier = TaskClarifier(llm_client=llm_client)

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
    "schema": { "source_type": "inline", "inline": {...} },
    "source_nodes": ["final_node"]
  },

  "nodes": [...],

  "global_config": {
    "default_model_requirements": {...},
    "default_execution_config": {...}
  }
}
```

### Execution Strategies

| Strategy | Description | Use Case |
|----------|-------------|----------|
| `sequential` | Nodes execute one at a time in dependency order | Simple pipelines, ordered processing |
| `parallel` | Independent nodes execute concurrently | Fan-out processing, multi-perspective analysis |
| `dag` | Respects full dependency graph | Complex workflows with mixed dependencies |
| `single_task` | Executes a single node | Testing, simple transformations |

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
    "input_schema": { "source_type": "file", "file_path": "schemas/analysis_input.json" },
    "output_schema": { "source_type": "file", "file_path": "schemas/analysis_output.json" },
    "system_prompt": { "source_type": "component", "component": "data_analyzer" },
    "model_requirements": {
      "required_capabilities": ["reasoning", "json_output"],
      "reasoning_depth": "advanced"
    },
    "execution_config": { "temperature": 0.3, "max_tokens": 4000 }
  }
}
```

**Loop Node** - Iterates over collections with loop context support:

```json
{
  "node_id": "process_items",
  "node_type": "loop",
  "loop_config": {
    "condition_type": "for_each",
    "iterate_over": "input.items",
    "loop_body": ["extract_item", "classify_item"],
    "max_iterations": 100,
    "accumulate_results": true
  }
}
```

Nodes in `loop_body` can reference:
- `{loop_node_id}_current_item` - The current iteration's item
- Sibling nodes in the same loop - Without explicit dependencies

**Conditional Node** - Branches based on conditions:

```json
{
  "node_id": "route_by_type",
  "node_type": "conditional",
  "condition": {
    "expression": "$.input.type == 'urgent'",
    "true_branch": "urgent_handler",
    "false_branch": "normal_handler"
  }
}
```

**Group Node** - Organizes related nodes:

```json
{
  "node_id": "analysis_group",
  "node_type": "group",
  "group_nodes": ["sentiment_analysis", "topic_extraction"],
  "group_execution": "parallel"
}
```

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

### Using the Workflow Builder

The framework includes a workflow builder pipeline that automatically generates complete workflow definitions from task descriptions:

```
Workflow Builder Pipeline:
┌─────────────────────────────────────────────────────────────────────┐
│ workflow_input → TaskClarifier → TaskDecomposer →                   │
│ DataContractDesigner → [Loop over subtasks:                         │
│     MethodRecommender → PromptBuilder (switch) → ModelRecommender]  │
│ → WorkflowAssembler → workflow_definition                           │
└─────────────────────────────────────────────────────────────────────┘
```

**Pipeline Components:**

| Component | Purpose |
|-----------|---------|
| `TaskClarifier` | Clarifies vague user requests into well-specified tasks |
| `TaskDecomposer` | Breaks complex tasks into subtasks with dependencies |
| `DataContractDesigner` | Designs input/output schemas for data flow |
| `MethodRecommender` | Selects optimal prompt method for each subtask |
| `PromptBuilder` (switch) | Builds prompts based on recommended method (RICE, CoT, etc.) |
| `ModelRecommender` | Selects optimal LLM model for each subtask |
| `WorkflowAssembler` | Assembles all outputs into executable workflow definition |

**Example usage:**

```python
import json
from openai import OpenAI
from agent_framework.core import WorkflowEngine
from agent_framework.components import TaskClarifier, WorkflowAssembler

llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")

# Step 1: Clarify the vague task
clarifier = TaskClarifier(llm_client=llm_client)
clarified_task = clarifier.execute_conversation(
    conversation_starter="Build a pipeline that processes documents, extracts key information, and generates summaries",
    accuracy_requirements="high"
)

# Step 2: Use the workflow builder meta-workflow
engine = WorkflowEngine(
    schema_directory="./agent_framework/schemas",
    prompt_directory="./agent_framework/prompts",
    llm_client=llm_client
)

with open("./agent_framework/examples/workflows/workflow_builder_template.json") as f:
    builder_workflow = json.load(f)

# Pass the clarified task to the builder
builder_input = {
    "task_description": json.dumps(clarified_task["task_specification"]),
    "constraints": ["Must handle PDF and DOCX formats", "Output must be JSON"],
    "target_environment": "production",
    "preferred_models": ["llama-3.1-70b-instruct"]
}

result = engine.execute(builder_workflow, builder_input)

# The WorkflowAssembler produces the final workflow
workflow_output = result.output
generated_workflow = workflow_output["workflow_definition"]
assembly_report = workflow_output["assembly_report"]

print(f"Generated workflow: {generated_workflow['workflow_name']}")
print(f"Nodes: {len(generated_workflow['nodes'])}")
print(f"Assembly confidence: {workflow_output['metadata']['confidence']}")

# Save for later use
with open("./workflows/document_pipeline.json", "w") as f:
    json.dump(generated_workflow, f, indent=2)
```

## Workflow Execution

Execute workflows with full control over validation and error handling:

```python
import json
from openai import OpenAI
from agent_framework.core import WorkflowEngine

# Initialize
llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
engine = WorkflowEngine(
    schema_directory="./agent_framework/schemas",
    prompt_directory="./agent_framework/prompts",
    llm_client=llm_client,
    model_registry_path="./data/model_registry.db",
    max_parallel=10,  # Max concurrent node executions
    default_timeout_seconds=300.0
)

# Load workflow
with open("./workflows/customer_feedback_pipeline.json") as f:
    workflow = json.load(f)

# Validate before execution
is_valid, errors = engine.validate(workflow)
if not is_valid:
    print(f"Validation errors: {errors}")
    exit(1)

# Execute with timeout
result = engine.execute(
    workflow_definition=workflow,
    workflow_input={
        "feedback_items": [...],
        "analysis_focus": ["quality", "support"]
    },
    timeout_seconds=600.0
)

# Check results
print(f"Success: {result.success}")
print(f"Execution time: {result.execution_time_ms:.2f}ms")
print(f"Nodes executed: {result.nodes_executed}")
print(f"Nodes failed: {result.nodes_failed}")

# Access individual node results
for node_id, node_result in result.node_results.items():
    print(f"  {node_id}: {'OK' if node_result.success else 'FAILED'}")
    if node_result.metadata.requires_human_review:
        print(f"    -> Flagged for review (confidence: {node_result.metadata.confidence:.2f})")

# Get the final output
if result.success:
    print(json.dumps(result.output, indent=2))
```

## Recommendations

### Storing Workflow Definitions with NoSQLEngine

For production deployments, store workflow definitions in a NoSQL database for versioning, querying, and management:

```python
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
        "created_at": datetime.utcnow().isoformat(),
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

# Initialize engine once
engine = WorkflowEngine(
    schema_directory="./agent_framework/schemas",
    prompt_directory="./agent_framework/prompts",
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

### Workflow Status Logging

Real-time workflow execution status tracking with structured logging:

```python
# Planned API
from agent_framework.logging import WorkflowLogger

logger = WorkflowLogger(
    backend="elasticsearch",  # or "postgresql", "mongodb"
    index="workflow_executions"
)

# Automatic logging during execution
engine = WorkflowEngine(..., logger=logger)

# Query execution history
executions = logger.query(
    workflow_id="feedback_pipeline",
    status="failed",
    time_range=("2024-01-01", "2024-01-31")
)
```

### Workflow Visualization

Interactive workflow visualization and debugging tools:

```python
# Planned API
from agent_framework.visualization import WorkflowVisualizer

viz = WorkflowVisualizer()

# Generate static diagram
viz.render_dag(workflow, output="workflow_diagram.png")

# Interactive web viewer
viz.serve(workflow, port=8080)  # Opens browser with interactive DAG
```

### Data Retrieval Nodes

Native SQL and NoSQL data retrieval nodes for workflow integration:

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

Secure Python execution in disposable Docker sandboxes:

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

- [Infrastructure Guide](./docs/INFRASTRUCTURE_GUIDE.md) - Architecture and deployment
- [Schema Design Guide](./docs/SCHEMA_DESIGN_GUIDE.md) - JSON Schema best practices
- [Prompt Design Guide](./docs/PROMPT_DESIGN_GUIDE.md) - Prompt engineering patterns
- [Workflow Definition Schema](./agent_framework/docs/workflow_definition_schema.md) - Complete schema reference
- [LLM Components Guide](./agent_framework/docs/README_LLM_COMPONENTS.md) - Component documentation
- [Schema Architecture](./agent_framework/schemas/common/README.md) - Schema composition patterns

## License

[Add license information]
