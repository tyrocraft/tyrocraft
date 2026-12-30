# Architecture

This page shows how the core classes in `tyrocraft/core` fit together and what happens when a workflow runs. For the workflow JSON format see the [Workflow Definition Schema](../tyrocraft/docs/workflow_definition_schema.md); for model recommender wiring see the [Model Recommender Integration Guide](./model_recommender_integration_guide.md).

How the entry points (CLI, Studio API, MCP server) are layered over the core is decided in [ADR 0001](./adr/0001-layered-architecture.md).

## Layers

```mermaid
flowchart TB
    ui([Studio UI]) -->|"REST + SSE"| api
    cli([CLI]) --> client
    mcpc([MCP clients]) --> mcpserver[MCP server]
    mcpserver --> client
    client{{"Client protocol<br/>LocalClient / HttpClient"}} -->|"LocalClient"| app
    client -->|"HttpClient"| api
    api["interfaces/api<br/>FastAPI routers"] --> app["application/<br/>use cases, AppContext"]
    app -->|"launch: run + job"| store[("NoSQLEngine<br/>runs, jobs, events, leases")]
    worker["runtime/worker<br/>Worker"] -->|"claim job"| store
    worker --> engine["core<br/>WorkflowEngine (async)"]
    engine --> store
    scheduler["runtime/scheduler<br/>Scheduler (leader lease)"] --> app
```

- **`application/`**: every Studio operation as a plain function `op(ctx, ...)`
  over an `AppContext`; failures are typed (`application/errors.py`).
- **`interfaces/`**: thin adapters. `interfaces/api` (FastAPI routers, async,
  use cases in the threadpool; Pydantic request models; SSE streams of the
  event log), `interfaces/client` (the `Client` protocol with `LocalClient` and
  `HttpClient`, its async twin `AsyncClient` with `AsyncLocalClient` and
  `AsyncHttpClient`, one contract test suite for all four), the CLI on
  `Client` and the MCP server on `AsyncClient`, so all three expose the same
  operations.
- **Adding an operation** (#305): each operation is declared once, as an
  `@operation` in `interfaces/client/protocol.Operations` that returns its
  `Call`: the use case to run in-process (`local`) and the REST request that does
  the same (`method`, `path`, `params`, `body`). All four clients get it as a
  method (`Client.send` / `AsyncClient.send` perform the call; mypy types it as
  sync on a `Client` and as a coroutine on an `AsyncClient`). So a new operation
  takes three edits: (1) the use case in `application/`, (2) its `@operation`,
  (3) its route in `interfaces/api/` (with a request model if it takes a body),
  plus a `commands.COMMANDS` row to put it on the CLI. The client contract test
  `test_a_new_operation_is_declared_once` shows it.
- **`runtime/worker.py`**: runs are durable jobs in the store; workers (in the
  Studio process or `tyrocraft worker`) claim them under a lease
  (`runtime/leases.py`, the one lease implementation).
- **`runtime/scheduler.py`**: schedules and the scheduler (one leader per store
  via `runtime/leases.py`; each launch is fenced by the lease's token in the
  transaction that writes the job).
- **`core/`**: the async engine (`execute_async`), the status log, escalations
  and the event log (`core/events.py`: each run, node, escalation and build change and each
  cancel request is added in the transaction that makes it, streamed at
  `GET /api/events` and `GET /api/runs/{run_id}/events`, and on the `Client`
  as `events` / `run_events`, hence the CLI and MCP; workers and the scheduler leader
  prune it after `event_retention_days`). It imports none of the other layers,
  and they import none of its private names (`test_layers.py`).

## Package layout

The packages and modules of `tyrocraft/`, by the first line of their docstrings (the `core` modules indented). Data directories: `schemas/` (JSON schemas, [common ones](../tyrocraft/schemas/common/README.md)), `prompts/{component}/` (prompts of the bundled components), `workflows/` (prebuilt workflows, the builder's `workflow_builder.json` included; the Studio's templates in `templates/`), `examples/workflows/` and `tests/`.

<!-- BEGIN GENERATED: package-layout -->
- `application/`: Use cases shared by the Studio API, the MCP server and the CLI.
- `basic_tools_server.py`: Exact tools for what LLMs are commonly bad at, as an MCP server: arithmetic, dates, units, counting.
- `bpmn_export.py`: Write workflow definitions as BPMN 2.0 files, and read them back (#506).
- `cli.py`: The `tyrocraft` command.
- `components/`: The bundled components: PrebuiltAgentComponent subclasses the workflow builder chains.
- `core/`: Core: the workflow engine, LLM components, schema and prompt loaders, stores and run records.
  - `agent_component.py`: AgentComponent: one validated LLM call, with correction retries and optional tool calls.
  - `agent_memory.py`: Agent memory: lessons from earlier node runs, injected into the next run.
  - `analytics.py`: Workflow analytics: KPIs per workflow and node, their trends, and how a run compares.
  - `assets.py`: User assets: workflows, schemas, prompts and MCP configurations, by path.
  - `auto_reject.py`: Rejections without asking: what a human node answers itself (`human_config.auto_reject`).
  - `availability.py`: The models, tools and workflows a run may choose from, and the schemas and data that name them.
  - `bpmn.py`: BPMN 2.0 processes as plans of the workflow builder.
  - `builder_workflows.py`: The workflows that the workflow builder may use as steps (#499).
  - `building.py`: WorkflowBuilding: runs of the prebuilt workflow builder, and what the builder chooses from.
  - `checkpoints.py`: Per-node checkpoints: a re-claimed run, or a new run that resumes a failed one,
  - `contract_batches.py`: Data contracts of large plans, designed in batches (#504).
  - `control_flow.py`: Control flow of a generated workflow: branches, people, loops and combined results.
  - `core_exceptions.py`: Exceptions of AgentComponent: invalid input, invalid output and LLM errors.
  - `data_router.py`: DataRouter: node outputs, input mappings, `${...}` templates and model recommender injection.
  - `decision_categories.py`: Decisions on categories: when a switch asks a person who nearly always decides the same way.
  - `decision_limits.py`: Decision limits: when a condition asks a person who nearly always decides the same way.
  - `decisions.py`: The decision log: what people decided on suggestions to improve a workflow.
  - `dependency_graph.py`: DependencyGraph: execution order, parallel groups and critical path of a workflow.
  - `effects.py`: Logic written once, run synchronously or awaited.
  - `escalations.py`: Escalations: a workflow run waits for a person's decision (human-in-the-loop).
  - `events.py`: The event log: one document per run, node and escalation state change.
  - `functions.py`: Deterministic workflow steps: the functions `function` nodes call.
  - `lessons_effect.py`: Do lessons help? One answer from the executions with lessons and the control group without.
  - `limits.py`: RunLimits: the time and token limits of a `WorkflowEngine`'s runs.
  - `llm_client.py`: The async LLM port, the synchronous wrapper around it, and `create_async`.
  - `log_handler.py`: Log records in the store, linked to the workflow run that wrote them.
  - `mapping_fields.py`: Whether the fields that input mappings read exist, by the schemas of their sources.
  - `mappings.py`: What an `input_mapping` entry (and a data contract's source) reads.
  - `mcp_tools.py`: MCP tool support: server configuration, per-run connections and tool calls.
  - `model_discovery.py`: The models an OpenAI-compatible server serves, with what it says about them.
  - `model_registry.py`: ModelRegistry: model metadata and capability-based model selection.
  - `node_executor.py`: NodeExecutor: runs one node by its type and applies its error handling.
  - `nodes/`: The node types: one module each, with a class that `NodeExecutor` inherits.
  - `nosql_engine.py`: Document stores: the NoSQLEngine interface, TinyDBEngine, SQLiteEngine and open_store.
  - `postgres_engine.py`: Stores in PostgreSQL (`postgresql://user@host/database?schema=name`).
  - `prebuilt_agent_component.py`: PrebuiltAgentComponent: an AgentComponent that loads its schemas and prompts by name.
  - `prompt_loader.py`: PromptLoader: cached prompt files and template rendering.
  - `recommendations.py`: Recommendations: what to change in a workflow, from its recorded runs.
  - `records.py`: The store's records as Pydantic models (ADR 0001, decision 5).
  - `rejection_reasons.py`: Reasons for rejection: when people often reject at a human node for the same reason.
  - `result_aggregator.py`: ResultAggregator: the strategies of aggregator nodes.
  - `resume.py`: What a run that resumes another one reuses, also with a changed workflow (#355).
  - `run.py`: Run: one run of a workflow, from its start to its result.
  - `run_checkpoints.py`: RunCheckpoints: what finished in one run, for a retry in it, and its checkpoints.
  - `schema_comparator.py`: SchemaComparator: fields an input and an output schema share, and those to derive.
  - `schema_guidance.py`: SchemaGuidance: a schema as text guidance for LLM prompts, at three levels of detail.
  - `schema_loader.py`: SchemaLoader: cached schema files, with `$ref` resolved and object `allOf` merged.
  - `schema_resolver.py`: SchemaResolver: turns a workflow's schema and prompt sources into schemas and prompt text.
  - `schema_utils.py`: Shared helpers for field paths in schemas and data, schema types and traversal.
  - `schema_validator.py`: SchemaValidator: validation, and extraction of constraints, required fields and types.
  - `sqlcipher_engine.py`: Encrypted SQLite stores (`sqlcipher:///path`), on SQLCipher.
  - `status_logger.py`: Workflow status logging.
  - `subworkflows.py`: Workflow nodes: a node that runs another workflow (#256).
  - `tool_failures.py`: Unreliable tools: tool nodes whose calls often fail with the same kind of error.
  - `user_folder.py`: Files of this account: what belongs into no project (the key of its stores, its tokens), and
  - `workflow_assembly.py`: Deterministic assembly of a workflow definition from the workflow builder's outputs.
  - `workflow_engine.py`: WorkflowEngine: validates, builds and executes workflows.
  - `workflow_exceptions.py`: Exceptions of the workflow engine.
  - `workflow_validator.py`: WorkflowValidator: every check of a workflow definition before it runs.
- `dry_run.py`: Run a workflow without a model, to check its control flow.
- `interfaces/`: Interfaces: the ways in to the application layer (the client, the REST API and the CLI commands).
- `mcp_server.py`: Tyrocraft as an MCP server: build, store, run and follow workflows.
- `runtime/`: Runtime: what executes work in the background: workers, the scheduler and their leases.
- `scripts/`: Scripts for Tyrocraft utilities and maintenance.
- `studio/`: Workflow Studio: a local web view of workflow runs and definitions, and an Inbox.
- `visualization.py`: Describe workflow definitions as BPMN-style graphs and Mermaid flowcharts.
- `workflow_guide.py`: How to write a workflow definition, topic by topic, for agents that write one over MCP.
<!-- END GENERATED: package-layout -->

## Components

```mermaid
flowchart TB
    user([Caller]) -->|"execute(definition, input)"| engine[WorkflowEngine]

    subgraph setup [Per execution]
        run[Run]
        depgraph[DependencyGraph]
        router[DataRouter]
        executor[NodeExecutor]
    end

    engine --> validator[WorkflowValidator]
    engine --> run
    run --> depgraph
    run --> router
    run --> executor

    validator --> schemaLoader[SchemaLoader]
    executor --> resolver[SchemaResolver]
    resolver --> schemaLoader
    resolver --> promptLoader[PromptLoader]
    executor --> router
    executor --> aggregator[ResultAggregator]
    executor --> registry[(ModelRegistry<br/>NoSQLEngine)]
    executor --> agent[AgentComponent]
    run -.->|"optional"| status[(WorkflowStatusLogger<br/>NoSQLEngine + logging)]
    executor -.-> status
    engine -.->|"optional"| memory[(NodeMemory<br/>NoSQLEngine)]
    executor -.->|"lessons"| memory
    agent --> llm[[OpenAI-compatible LLM]]
    run -.->|"optional"| mcp[MCPToolManager]
    executor -.->|"NodeToolbox"| agent
    agent -.->|"tool calls"| mcp
    mcp -.-> servers[[MCP servers<br/>stdio / HTTP]]

    schemaLoader -.-> schemas[/"tyrocraft/schemas"/]
    promptLoader -.-> prompts[/"tyrocraft/prompts"/]
```

| Class | Responsibility |
|-------|----------------|
| `WorkflowEngine` | Entry point. Holds the configuration, which no run changes, validates workflows and starts a `Run` for each execution. |
| `Run` | One execution and all its state. Builds the graph, schedules top-level nodes for the chosen strategy, enforces the timeout, collects results and builds the workflow output. Its `RunCheckpoints` restore and save what finished. |
| `WorkflowValidator` | JSON Schema validation of the definition plus reference, cycle, data-flow, node-config, aggregation and switch checks. |
| `DependencyGraph` | Nodes and dependencies: execution order, ready nodes, parallel groups, output nodes, critical path. |
| `DataRouter` | Stores node outputs, resolves `input_mapping` (`workflow_input...`, `node_id.output...`, loop items), resolves `${...}` templates and injects model recommender parameters. |
| `NodeExecutor` | Executes one node by its [type](#node-types), with one module for each in `core/nodes/`; applies error handling (retry, then skip, fallback, escalate or fail). |
| `SchemaResolver` | Turns schema/prompt sources (`inline`, `file`, `reference`, `component`) into concrete schemas and prompt text. |
| `SchemaLoader` / `PromptLoader` | Load and cache schemas (resolving `$ref` and merging object `allOf`) and prompt files; default to the bundled directories. |
| `AgentComponent` | One LLM call with input validation, output validation and correction retries; reports confidence and whether human review is needed. With a toolbox, lets the model call tools (native `tools` API) within a budget before it answers. |
| `MCPToolManager` / `NodeToolbox` | The run's MCP server connections (opened lazily, closed when the run ends, on a background event loop); a task node's allowlisted tools, call budget and approval of side-effecting tools. |
| `ModelRegistry` | Model metadata and capability scores used to pick a model that meets a node's `model_requirements`. |
| `ResultAggregator` | Aggregation strategies for aggregator nodes (`merge`, `concat`, `best_score`, ...). |
| `WorkflowStatusLogger` | Optional. Records each run (`Run`), each node execution, nested ones included (executor), and each MCP tool call, as `NoSQLEngine` documents and `tyrocraft.status` log records; metadata only unless payloads are captured. Each run also records the asset versions it used, with content snapshots. `StoreLogHandler` keeps log records in the store, linked to their run. |
| `NodeMemory` | Optional agent memory. The executor records lessons from each task node's LLM run (the rules of the output schema that outputs broke) per `workflow_id` and node, and appends the most relevant ones to the node's next system prompt. |

## Studio UI

What the [Workflow Studio](guide/studio.md)'s pages are made of, in `tyrocraft/studio/static/`.

- **Look.** Every size, space, line width, corner, font weight, column and colour is a token in the block at the top of `static/style.css` (the colours once per theme); the rules below it only use tokens, which the tests check.
  Every icon is defined once in `static/icons.js` in the same way: scripts draw it with `icon("name")`, `index.html` with `<svg data-icon="name">`. The logo is the Workflows icon.
- **Graphs.** `graph.js` draws the API's `graph` as SVG, without dependencies.
- **Forms.** `schemaForm` in `app.js` is the one component behind the Studio's [forms](guide/studio.md#forms).
- **Tests.** Its helpers without the DOM (`lib.js`, `graph.js`, `edit.js`) are tested in Node.
- **Help.** The [user guide](guide/studio.md#help) is in `guide/`. `help.js` shows them: `HELP_PAGES` lists them in order, `HELP_FOR` says which page (and heading) **?** opens from each part of the Studio, and a run that failed, was cancelled or abandoned opens *When a Run Fails*.
  Its parser knows headings, paragraphs, flat lists, tables, bold, italics, code, links and images, each on one line; the tests check that the pages use nothing else.
  Links to pages outside the guide show as plain text there.

## Executing a workflow

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller
    participant E as WorkflowEngine
    participant U as Run
    participant V as WorkflowValidator
    participant G as DependencyGraph
    participant X as NodeExecutor
    participant R as DataRouter

    C->>E: execute(definition, input)
    E->>U: create, execute(input)
    U->>V: validate(definition)
    V-->>U: valid / errors
    U->>G: build graph
    U->>R: create with workflow input
    loop each top-level node, per strategy
        U->>X: execute_node(node)
        X-->>U: NodeExecutionResult
        alt success
            U->>R: store_output(node_id, output)
        else failure and (not can_fail_gracefully or critical_for_success)
            U->>U: stop scheduling new nodes
        end
        U->>U: check timeout
    end
    U->>R: build workflow output
    U-->>E: WorkflowExecutionResult
    E-->>C: WorkflowExecutionResult
```

Container nodes (group, loop, conditional, switch) run their child nodes through callbacks into the `Run`, so children are never scheduled as top-level nodes and only the selected branch of a conditional or switch runs.

## Executing a task node

```mermaid
sequenceDiagram
    autonumber
    participant X as NodeExecutor
    participant R as DataRouter
    participant M as ModelRegistry
    participant S as SchemaResolver
    participant A as AgentComponent
    participant L as LLM

    X->>X: copy agent_component config
    X->>R: inject recommender parameters (missing keys only, unless inject_recommendation is false)
    X->>X: apply global defaults (missing keys only)
    X->>R: resolve ${...} templates
    X->>X: validate resolved execution_config
    opt no selected_model yet and registry configured
        X->>M: select best model for requirements
    end
    X->>S: resolve schemas and prompts
    X->>R: resolve input_mapping
    X->>A: execute(input)
    A->>A: validate input
    loop until output valid or retries exhausted
        A->>L: chat.completions.create
        L-->>A: response
        A->>A: parse and validate output
    end
    A-->>X: output + execution metadata
```

Parameter precedence per key: explicit node value (including templates) > injected recommender value (unless `inject_recommendation` is `false`) > global default; the registry only picks a model when none was chosen.

## Node types

What each node type does, and how containers run their children, is in the [Node Types](../tyrocraft/docs/workflow_definition_schema.md#node-types) reference.
