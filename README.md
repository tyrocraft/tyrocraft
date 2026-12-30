# Tyrocraft

**Workflows for AI, tools and people. They learn from experience, you stay in control.**

A Python framework (beta) for workflows that learn from their mistakes and from people's decisions. They suggest what to change, you decide, and the numbers show whether it helped: [how that works](docs/guide/learning.md).

## Overview

Tyrocraft runs workflows of language models, tools, rules and people on-premise, also [without a model](docs/guide/running-workflows.md#without-a-model). It emphasizes:

- **Learning Under Human Control**: Runs lead to suggestions, people decide on them, and the results are checked ([how workflows learn](docs/guide/learning.md))
- **Validation-First Design**: All inputs/outputs validated against JSON schemas with automatic correction
- **Token Efficiency**: Optimized for local LLM deployments with schema-guided generation
- **Modular Architecture**: Components can be used independently or composed into workflows

## Key Features

- **Learning from Experience**: With [agent memory](docs/guide/running-workflows.md#agent-memory), steps that call a model learn from their validation errors. If a workflow opts in, people's reasons and corrections are proposed as lessons too, and used once approved. A control group shows whether lessons help. People's decisions teach workflows without a model too: they [suggest new limits](docs/guide/analytics.md#decision-limits) for the conditions that ask a person
- **Scheduled Improvement**: Reviews your workflows once a week and suggests better lessons, prompts and output schemas, for a person to decide on
<!-- BEGIN GENERATED: schema-enums -->
- **4 Execution Strategies**: `sequential`, `parallel`, `dag`, `single_task`
- **10 Node Types**: `task`, `group`, `aggregator`, `conditional`, `loop`, `switch`, `human`, `function`, `tool`, `workflow`
<!-- END GENERATED: schema-enums -->
- **Intelligent Model Selection**: Capability-based model matching with fallback strategies, plus model recommender nodes whose choice is injected into (or templated into) downstream tasks
- **Graceful Degradation**: Nodes marked `can_fail_gracefully` (and not `critical_for_success`) may fail without failing the workflow
- **Progressive Error Recovery**: Retry loops with escalating schema guidance
- **MCP Tools**: Task nodes can call allowlisted tools from MCP servers (stdio or HTTP), with approval of side-effecting calls
- **MCP Server**: The Studio, or `tyrocraft mcp`, lets MCP clients such as Claude Code list, build, save, validate and run your workflows
- **Workflow Builder**: `engine.build()` turns a clarified task into a validated workflow definition
- **Human-in-the-Loop**: Human nodes suspend a run until a person approves, edits or rejects, through an escalation store any application can answer
- **Run History**: Optional status logging of every run, node execution and tool call
- **Visualization**: Workflows and runs as Mermaid flowcharts, and the Workflow Studio, a local web view of workflows and their runs that can also start runs
- **Multi-Engine Support**: vLLM, SGlang, LM Studio, TGI, and OpenAI-compatible APIs

### Stable and experimental

The project is in beta. What is **stable** changes only after a deprecation; what is **experimental** may change or go in any version ([what that covers](docs/guide/public-api.md#stable-and-experimental)).

| Level | Features |
|---|---|
| Stable | Engine, node types, schemas, stores, status log, human-in-the-loop, MCP tools, command line |
| Experimental | Workflow builder, workflows as steps of the builder, BPMN import and export, agent memory, recommendations, scheduled improvement, MCP server, Studio pages and its API, logins, roles and groups, encrypted and PostgreSQL stores |

## Installation

### Prerequisites

Python 3.11–3.14, on Linux or macOS. The tests don't run on Windows: use [WSL](https://learn.microsoft.com/windows/wsl/) there. Install [uv](https://docs.astral.sh/uv/), the fast Python package manager:

```bash
# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Or with pip
pip install uv
```

### Install Tyrocraft

```bash
uv venv
source .venv/bin/activate
uv pip install tyrocraft

# Optional: the Workflow Studio web view of workflows and their runs
uv pip install "tyrocraft[studio]"

# Optional: REST APIs with an OpenAPI spec as MCP servers
uv pip install "tyrocraft[openapi]"
```

To run the examples or work on Tyrocraft itself, install from a clone:

```bash
git clone https://github.com/tyrocraft/tyrocraft.git
cd tyrocraft
uv venv
source .venv/bin/activate
uv pip install -e ".[dev]"
```

Dependencies and extras are declared in [`pyproject.toml`](./pyproject.toml).

## Quick Start

```python
import json
from importlib.resources import files

from openai import OpenAI
from tyrocraft.core import WorkflowEngine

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
)

# Load and execute one of the example workflows that come with the package
templates = files("tyrocraft") / "workflows" / "templates"
workflow_def = json.loads((templates / "simple_sequential_workflow.json").read_text())

workflow_input = {
    "feedback_items": [
        {"id": "fb_001", "text": "Great product but shipping was slow", "source": "review"},
        {"id": "fb_002", "text": "Customer support resolved my issue quickly", "source": "survey"}
    ],
    "analysis_focus": ["shipping", "customer_service"],
    "report_format": "executive"
}

result = engine.execute(workflow_def, workflow_input)
if result.success:
    print(json.dumps(result.output, indent=2))
else:
    print(f"Failed: {result.error}")
```

**From the command line**, `tyrocraft init` starts a project with a workflow to try, and a workflow file runs without any Python. Either way its runs are recorded for the [Workflow Studio](docs/guide/studio.md):

```bash
tyrocraft run ./flow.json --input input.json --base-url http://localhost:8000/v1 --model NAME
```

**Imports.** What you need comes from `tyrocraft.core`; the [public API](./docs/guide/public-api.md) lists the supported names.

**Choosing the model.** The bundled example workflows set no model, so pass `default_model` (the model your server serves) to run them. How a task node's model is chosen otherwise (`selected_model`, the model registry, `suggested_model`) is in the [AgentComponent Configuration](./tyrocraft/docs/workflow_definition_schema.md#agentcomponent-configuration) reference.

**Your own schemas and prompts.** Keep them in your project, e.g. next to your workflow files, and pass their directories:

```python
engine = WorkflowEngine(llm_client, schema_dirs=["./my_schemas"], prompt_dirs=["./my_prompts"])
```

File sources in a workflow (`"file_path": "answer.json"`, `"file_path": "support/system.md"`) are looked up in your directories in order, then in the schemas and prompts bundled with the package (in `site-packages/tyrocraft/` after `pip install`; don't put your files there, an upgrade replaces them). So the framework's own schemas and the bundled components keep working, and a file of yours with the same name as a bundled one (e.g. `task_decomposer/system.md`) takes its place. `SchemaLoader([...])` and `PromptLoader([...])` take the same list if you build the loaders yourself. A relative `$ref` resolves next to the file containing it. Every lookup must stay inside the directory it is made in: a path that leaves it (`..`, an absolute path or a symlink out of it), including a schema `$ref`, is refused, so a workflow cannot load other files on the machine into a prompt. The studio takes the same directories: `tyrocraft studio --schemas ./my_schemas --prompts ./my_prompts`, and downloads a workflow [self-contained](docs/guide/studio.md), with these files inlined, to run it elsewhere. To keep them in the store instead, with versions, pass `assets=` (see [Project assets](docs/guide/project-assets.md)).

**Example workflows**: the first six, in [`tyrocraft/workflows/templates/`](./tyrocraft/workflows/templates/), are also the Studio's templates for a new workflow; the others, in [`tyrocraft/examples/workflows/`](./tyrocraft/examples/workflows/), each show one feature:

| Example | Shows |
|---------|-------|
| `single_task_summary.json` | Smallest workflow (`single_task` strategy) |
| `reply_approval.json` | A human node: a person approves, edits or rejects a drafted reply ([Human-in-the-Loop](docs/guide/human-in-the-loop.md)) |
| `expense_approval.json` | No model: basic tools convert, add up and calculate, and a person approves larger amounts ([Without a model](docs/guide/running-workflows.md#without-a-model)) |
| `simple_sequential_workflow.json` | Three-step `sequential` pipeline with inline schemas |
| `parallel_analysis_workflow.json` | `dag` fan-out into four analyses plus an aggregator |
| `support_ticket_triage.json` | Branches, groups and loops on the `dag` strategy: switch, conditional, group, loop, aggregator |
| `model_recommender_with_auto_injection.json` | Recommended model and parameters injected into a task |
| `model_recommender_with_template_strings.json` | The same, mapped explicitly with `${...}` templates |
| `workflow_builder_template.json` | Example of an LLM-assembled builder layout (the `WorkflowAssembler` approach); not the real builder (that is `tyrocraft/workflows/workflow_builder.json`, run by `engine.build()`) |

All examples are validated in CI, and the runnable ones are executed, with a mock LLM where they need a model (`tyrocraft/tests/test_example_workflows.py`).

**Example scripts** in [`examples/`](./examples/README.md) run end to end without an LLM server, using a scripted stand-in for the model. Start with `python examples/mcp_offline_agent.py`, a node that calls MCP tools.

## Documentation

Each topic has one page; this index is generated from the pages' titles and first sentences.

<!-- BEGIN GENERATED: docs-index -->
**Studio user guide**

| Document | About |
|---|---|
| [Answer Requests](tyrocraft/studio/static/guide/answer-requests.md) | How to answer what runs ask people in the Inbox: approve, edit, reject, or decide what happens after a problem. |
| [Create a Workflow](tyrocraft/studio/static/guide/create-workflows.md) | How to make a workflow of your own: describe it in a chat or start from an existing one, adapt it, try it and save it. |
| [When a Run Fails](tyrocraft/studio/static/guide/failed-runs.md) | How to find out why a run stopped, and whether to resume it, start it again or ask for help. |
| [Getting Started with the Studio](tyrocraft/studio/static/guide/getting-started.md) | What the Workflow Studio is for, the words it uses and your first steps in it. |
| [Roles, Tokens and Groups](tyrocraft/studio/static/guide/roles-and-groups.md) | Who may do what in the Studio, how you work in several groups, and how you let commands and AI assistants in with a token. |
| [Run a Workflow](tyrocraft/studio/static/guide/run-workflows.md) | How to start a workflow with your own input, follow it, read its result, and run it on a schedule. |
| [Track Quality](tyrocraft/studio/static/guide/track-quality.md) | How to see whether your workflows do well, notice when one gets worse, and use the Studio's recommendations. |

**Guides**

| Document | About |
|---|---|
| [Users, Roles and Tokens](docs/guide/access.md) | Who may use a Studio and what they may do there: users have a role, and log in with personal tokens. |
| [Workflow Analytics](docs/guide/analytics.md) | `workflow_analytics` turns the status records into KPIs of a workflow and its nodes over its last finished runs, all versions, to see whether executions degrade and why |
| [Building Workflows](docs/guide/building-workflows.md) | From a vague request to a validated workflow definition: the task clarifier pins the task down, then `engine.build()` turns it into a workflow. |
| [Command Line](docs/guide/cli.md) | Every operation of the Studio API and the MCP server is a `tyrocraft` command. |
| [Running it as a service](docs/guide/deployment.md) | How to run the Studio and its workers for a team or all the time, who can reach them, and how to back up, upgrade and go back. |
| [Evaluating Lessons](docs/guide/evaluation.md) | An evaluation shows for a model whether lessons or suggested improvements help, on test cases and under equal conditions. |
| [Glossary](docs/guide/glossary.md) | What the framework calls the improvements that it, a person or an AI assistant thinks of, and that a person decides on. |
| [Human-in-the-Loop](docs/guide/human-in-the-loop.md) | A `human` node asks a person and the run waits, `suspended`, until they answer. |
| [Scheduled Improvement](docs/guide/improvement.md) | The framework reviews your workflows on a schedule and suggests better lessons, prompts and output schemas, which people decide on. |
| [How Workflows Learn](docs/guide/learning.md) | Workflows learn from their own runs and from the people who work with them, and people decide what changes. |
| [MCP](docs/guide/mcp.md) | The framework uses the Model Context Protocol both ways: task nodes call tools of MCP servers, and the Studio (or `tyrocraft mcp`) serves the framework to MCP clients. |
| [Model Registry](docs/guide/model-registry.md) | The model registry stores metadata about available models, enabling intelligent model selection based on task requirements. |
| [Orchestrating Workflows with Prefect](docs/guide/prefect.md) | Prefect adds scheduling, monitoring and distributed execution around workflow runs: run `engine.execute()` inside a Prefect task. |
| [Project assets](docs/guide/project-assets.md) | Your workflows, schemas, prompts and MCP configurations are *assets*: `(kind, path)` with text content, kept byte for byte. |
| [Public API](docs/guide/public-api.md) | What library users import comes from `tyrocraft.core`, and this page lists it: these names stay, or are deprecated before they go. |
| [Running Workflows](docs/guide/running-workflows.md) | `engine.execute()` validates a workflow definition, runs it and returns its result; this page covers the run itself, its execution plan, failures, intermediate outputs and agent memory. |
| [Serving LLMs with vLLM and SGlang](docs/guide/serving-models.md) | The framework integrates with LLM serving engines through OpenAI-compatible APIs. |
| [Workflow Status Logging](docs/guide/status-logging.md) | A `WorkflowStatusLogger` records the status of every run and every node execution, including nodes run inside groups, loops, switches and conditionals. |
| [Stores](docs/guide/stores.md) | Everything that keeps documents (the status logger, escalations, node memory, the model registry, the studio) does so through a `NoSQLEngine`. |
| [Workflow Studio](docs/guide/studio.md) | The Workflow Studio is a local web view of the runs a status logger recorded in a file and of the workflow definitions in a directory, from which you can also start runs. |
| [Workflow Visualization](docs/guide/visualization.md) | `to_mermaid` renders a workflow definition as a Mermaid flowchart, which GitHub, many editors and the browser render without extra dependencies. |

**Reference**

| Document | About |
|---|---|
| [Examples](examples/README.md) | Runnable scripts. |
| [LLM Components Guide](tyrocraft/docs/README_LLM_COMPONENTS.md) | Guide to `AgentComponent` and `PrebuiltAgentComponent`, the classes that make validated LLM calls, to the `PromptLoader` they read prompts with, and to the bundled components built on them. |
| [Schema Management Components](tyrocraft/docs/SCHEMA_MANAGEMENT.md) | The schema management classes in `tyrocraft/core` load, validate, compare and describe JSON schemas. |
| [Workflow Definition Schema](tyrocraft/docs/workflow_definition_schema.md) | The Workflow Definition Schema provides a comprehensive specification for defining agent workflows in Tyrocraft. |
| [Common Schema Architecture](tyrocraft/schemas/common/README.md) | This directory contains reusable schema building blocks that eliminate duplication across Tyrocraft's schemas. |

**Project**

| Document | About |
|---|---|
| [Contributing](CONTRIBUTING.md) | How to ask, report a problem, propose a change and get it merged. |
| [Security Policy](SECURITY.md) | How to report a vulnerability, and which versions get fixes. |
| [Development](docs/DEVELOPMENT.md) | How to set up a development environment, run the checks, add a component and keep the documentation current. |
| [Roadmap](docs/ROADMAP.md) | Planned work and smaller ideas, each with its GitHub issue; what is implemented is documented in the guides, not here. |

**Design**

| Document | About |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | This page shows how the core classes in `tyrocraft/core` fit together and what happens when a workflow runs. |
| [Tyrocraft Prompt Design Guide](docs/PROMPT_DESIGN_GUIDE.md) | This document establishes authoritative principles for designing system prompts for AgentComponents. |
| [Tyrocraft Schema Design Guide](docs/SCHEMA_DESIGN_GUIDE.md) | This document establishes the authoritative schema architecture for Tyrocraft. |
| [ADR 0001: One application core behind CLI, API and MCP](docs/adr/0001-layered-architecture.md) | The framework has four entry points: the Workflow Studio UI, its JSON API, the MCP server and the CLI. |
| [ADR 0002: PostgreSQL as an optional store](docs/adr/0002-postgresql.md) | SQLite keeps a Studio and its workers on one machine: its file has to be on a local disk. |
| [Model Recommender Integration Guide](docs/model_recommender_integration_guide.md) | This guide explains how to integrate model recommender nodes with task execution nodes in Tyrocraft. |
<!-- END GENERATED: docs-index -->

## License

Apache License 2.0; see [LICENSE](./LICENSE).
