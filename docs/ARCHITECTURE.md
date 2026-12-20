# Architecture

This page shows how the core classes in `agent_framework/core` fit together and what happens when a workflow runs. For the workflow JSON format see the [Workflow Definition Schema](../agent_framework/docs/workflow_definition_schema.md); for model recommender wiring see the [Model Recommender Integration Guide](./model_recommender_integration_guide.md).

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
    scheduler["core/schedules<br/>Scheduler (leader lease)"] --> app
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
  Studio process or `agent-framework worker`) claim them under a lease
  (`core/leases.py`, the one lease implementation).
- **`core/`**: the async engine (`execute_async`), the status log, escalations,
  the scheduler (one leader per store via `core/leases.py`; each launch is
  fenced by the lease's token in the transaction that writes the job) and the event log
  (`core/events.py`: each run, node, escalation and build change and each
  cancel request is added in the transaction that makes it, streamed at
  `GET /api/events` and `GET /api/runs/{run_id}/events`, and on the `Client`
  as `events` / `run_events`, hence the CLI and MCP; workers and the scheduler leader
  prune it after `event_retention_days`).

## Components

```mermaid
flowchart TB
    user([Caller]) -->|"execute(definition, input)"| engine[WorkflowEngine]

    subgraph setup [Per execution]
        validator[WorkflowValidator]
        depgraph[DependencyGraph]
        router[DataRouter]
        executor[NodeExecutor]
    end

    engine --> validator
    engine --> depgraph
    engine --> router
    engine --> executor

    validator --> schemaLoader[SchemaLoader]
    executor --> resolver[SchemaResolver]
    resolver --> schemaLoader
    resolver --> promptLoader[PromptLoader]
    executor --> router
    executor --> aggregator[ResultAggregator]
    executor --> registry[(ModelRegistry<br/>NoSQLEngine)]
    executor --> agent[AgentComponent]
    engine -.->|"optional"| status[(WorkflowStatusLogger<br/>NoSQLEngine + logging)]
    executor -.-> status
    engine -.->|"optional"| memory[(NodeMemory<br/>NoSQLEngine)]
    executor -.->|"lessons"| memory
    agent --> llm[[OpenAI-compatible LLM]]
    engine -.->|"optional, per run"| mcp[MCPToolManager]
    executor -.->|"NodeToolbox"| agent
    agent -.->|"tool calls"| mcp
    mcp -.-> servers[[MCP servers<br/>stdio / HTTP]]

    schemaLoader -.-> schemas[/"agent_framework/schemas"/]
    promptLoader -.-> prompts[/"agent_framework/prompts"/]
```

| Class | Responsibility |
|-------|----------------|
| `WorkflowEngine` | Entry point. Validates, builds the graph, schedules top-level nodes for the chosen strategy, enforces the timeout, collects results and builds the workflow output. |
| `WorkflowValidator` | JSON Schema validation of the definition plus reference, cycle, data-flow, aggregation, task-node and switch checks. |
| `DependencyGraph` | Nodes and dependencies: execution order, ready nodes, parallel groups, output nodes, critical path. |
| `DataRouter` | Stores node outputs, resolves `input_mapping` (`workflow_input...`, `node_id.output...`, loop items), resolves `${...}` templates and injects model recommender parameters. |
| `NodeExecutor` | Executes one node by type (task, group, loop, conditional, switch, aggregator); applies error handling (retry, then skip, fallback, escalate or fail). |
| `SchemaResolver` | Turns schema/prompt sources (`inline`, `file`, `reference`, `component`) into concrete schemas and prompt text. |
| `SchemaLoader` / `PromptLoader` | Load and cache schemas (resolving `$ref` and merging object `allOf`) and prompt files; default to the bundled directories. |
| `AgentComponent` | One LLM call with input validation, output validation and correction retries; reports confidence and whether human review is needed. With a toolbox, lets the model call tools (native `tools` API) within a budget before it answers. |
| `MCPToolManager` / `NodeToolbox` | Optional (`[mcp]` extra). The run's MCP server connections (opened lazily, closed when the run ends, on a background event loop); a task node's allowlisted tools, call budget and approval of side-effecting tools. |
| `ModelRegistry` | Model metadata and capability scores used to pick a model that meets a node's `model_requirements`. |
| `ResultAggregator` | Aggregation strategies for aggregator nodes (`merge`, `concat`, `best_score`, ...). |
| `WorkflowStatusLogger` | Optional. Records each run (engine), each node execution, nested ones included (executor), and each MCP tool call, as `NoSQLEngine` documents and `agent_framework.status` log records; metadata only unless payloads are captured. Each run also records the asset versions it used, with content snapshots. `StoreLogHandler` keeps log records in the store, linked to their run. |
| `NodeMemory` | Optional agent memory. The executor records lessons from each task node's LLM run (validation rejections, human review) per `workflow_id`, `version` and node, and appends the most relevant ones to the node's next system prompt. |

## Executing a workflow

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller
    participant E as WorkflowEngine
    participant V as WorkflowValidator
    participant G as DependencyGraph
    participant X as NodeExecutor
    participant R as DataRouter

    C->>E: execute(definition, input)
    E->>V: validate(definition)
    V-->>E: valid / errors
    E->>G: build graph
    E->>R: create with workflow input
    loop each top-level node, per strategy
        E->>X: execute_node(node)
        X-->>E: NodeExecutionResult
        alt success
            E->>R: store_output(node_id, output)
        else failure and (not can_fail_gracefully or critical_for_success)
            E->>E: stop scheduling new nodes
        end
        E->>E: check timeout
    end
    E->>R: build workflow output
    E-->>C: WorkflowExecutionResult
```

Container nodes (group, loop, conditional, switch) run their child nodes through callbacks into the engine, so children are never scheduled as top-level nodes and only the selected branch of a conditional or switch runs.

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

```mermaid
flowchart LR
    task["task<br/>one AgentComponent call"]
    group["group<br/>children sequential or parallel"]
    loop["loop<br/>loop_body per iteration:<br/>for_each, count,<br/>until_success, until_condition"]
    cond["conditional<br/>if_true / if_false"]
    switch["switch<br/>cases / default"]
    agg["aggregator<br/>combine source_nodes"]

    group -->|runs| task
    loop -->|runs| task
    cond -->|runs one| task
    switch -->|runs one| task
    task -->|outputs| agg
```

The [support ticket triage example](../agent_framework/examples/workflows/support_ticket_triage.json) uses every node type in one workflow.
