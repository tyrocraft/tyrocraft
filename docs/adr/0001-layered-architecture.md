# ADR 0001: One application core behind CLI, API and MCP

- **Status:** Accepted; implemented (#221, sub-issues #222–#239) except the open ends listed in [the refactoring handover](../refactor/HANDOVER.md#open-ends)
- **Date:** 2026-12-16
- **Issue:** #214

## Context

The framework has four entry points: the Workflow Studio UI, its JSON API, the
MCP server and the CLI. Today:

- **The API is the backend.** About 45 Starlette route handlers are defined
  inside `create_app()` in `agent_framework/studio/__init__.py` (about 2100
  lines). They hold the business logic directly: input checks, engine
  construction, starting runs and builds, validation and saving, schedules,
  recommendation filtering, copying assets and stores.
- **MCP goes through the API.** `mcp_server.build_server(app)` calls the Studio
  API in-process over an ASGI transport. This is fine.
- **The CLI repeats logic.** `cli.py` calls `core.*` directly for `analytics`,
  `assets import/export` and `store copy`, and the results drift from the API:
  - The analytics overview counts recommendations by recomputing them, while
    the API reads the saved Inbox items.
  - `recommendations()`, `without_dismissed()` and `workflow_analytics()` run
    without the settings' options, while the API passes them.
  - Asset and store copying are implemented twice, with different features
    (dry run, author, replaced files).
- **The CLI covers only some operations.** It has no validate, run, build,
  status, cancel, escalation or schedule commands.
- **Concurrency is mixed.** Some handlers are `def` and run in the thread pool;
  async handlers call `run_in_threadpool`. Each run and build gets its own
  `threading.Thread`. The engine is synchronous and uses `ThreadPoolExecutor`
  for parallel nodes. `core/mcp_tools.py` is async inside and bridged into the
  synchronous engine.
- **Runs live in the process that started them.** Cancellation, the scheduler
  and the tracking of active runs are all in memory, so the API can't run
  with several workers (`uvicorn --workers N`).

Issue #214 asks for a clean architecture where every entry point reaches the
same functionality, with no duplicates.

## Decision

We use **ports and adapters (hexagonal) with one typed application core**.
Every entry point is a thin adapter over that core.

```mermaid
flowchart TB
    ui[UI, single-page app] --> api[REST API, FastAPI]
    mcp[MCP server] --> client{{Client protocol}}
    cli[CLI, Typer] --> client
    client -->|LocalClient, in-process| app
    client -->|HttpClient, remote| api
    api --> app[Application: use cases<br/>commands and queries]
    app --> domain[Domain: workflow model, validator,<br/>planner, run state machine; pure, no I/O]
    app --> ports[Ports: RunRepository, AssetRepository,<br/>JobQueue, EventLog, LLMClient, ToolProvider,<br/>EscalationStore, Clock]
    ports --> adapters[Adapters: SQLite or Postgres,<br/>OpenAI-compatible LLM, MCP tool client, files]
    worker[Workers and scheduler] --> app
```

### 1. One contract per operation

Each operation is a use case with Pydantic v2 request and response models:
`ListWorkflows`, `GetWorkflow`, `ValidateWorkflow`, `SaveWorkflow`,
`StartRun`, `StartBuild`, `GetRun`, `GetNodeRun`, `CancelRun`,
`ListEscalations`, `ActOnEscalation`, the schedule operations, the analytics
and recommendation operations, `CopyAssets`, `CopyStore`, `GetSettings` and
`SaveSettings`.

- The REST routes, the MCP tool schemas and the CLI commands are derived from
  these models. A new operation is written once.
- Failures raise typed errors from `application/errors.py`: `NotFound`,
  `Conflict`, `Invalid` (with `errors`), `Refused` and `Unavailable`.
  - The API maps them to HTTP status codes in one place.
  - The MCP server maps them to `ToolError` in one place.
  - The CLI maps them to a message and an exit code in one place.

### 2. A `Client` protocol with two implementations

- `LocalClient` calls the use cases in-process.
- `HttpClient` calls the REST API (generated from, or typed against, its
  OpenAPI description).
- **CLI and MCP depend only on the protocol.** With no server option they run
  locally on a store. With `--server URL` they talk to a remote API. In remote
  mode the route is exactly the one #214 asks for: MCP > API > backend >
  storage, and CLI > backend > storage locally.
- **The CLI has every operation** the API and MCP have.

### 3. A pure domain

The validator, the execution planner and the run state machine (node pending,
running, succeeded, failed, suspended, cancelled) do no I/O; everything
external goes through ports. The existing `WorkflowValidator`,
`dependency_graph`, schema loading and analytics functions are the starting
point.

### 4. Asynchronous at both levels

- **Asynchronous operations.** Long work never runs inside a request.
  `StartRun` and `StartBuild` answer `202 {run_id}`. Clients follow progress
  with `GetRun`, a Server-Sent Events (SSE) stream, or optionally a webhook.
- **Asynchronous I/O.** Interfaces, use cases and the I/O ports and adapters
  are `async def`:
  - database: SQLAlchemy 2 async with aiosqlite or asyncpg
  - LLMs: `AsyncOpenAI` or `httpx.AsyncClient`
  - tools: the async MCP client
- **The domain stays synchronous**, because it does no I/O.
- **CPU-heavy work** (large validations, analytics over many runs) runs with
  `asyncio.to_thread`.
- **The CLI** wraps calls in `asyncio.run`.
- **No blocking calls inside `async def`.** Synchronous third-party libraries
  are wrapped with `to_thread` inside their adapter. Ruff's `ASYNC` rules
  check this.

### 5. Durable execution in workers

- `StartRun` writes the run and a job in one transaction.
- **Workers** claim jobs with a lease, run nodes as `asyncio` tasks (a
  semaphore per LLM provider for rate limits), and save a checkpoint after
  each node. That gives:
  - **Crash recovery:** a run picks up again after a crash.
  - **Cancellation:** a flag in the database that workers check, so it works
    across processes and cancels the run's tasks.
  - **Waiting for people:** a human node is a suspended state, with no thread
    held open.
- **One scheduler at a time**, chosen by a lease in the database.
- **Deployment:**
  - Locally, `agent-framework serve` runs API, worker and scheduler in one
    process on SQLite (WAL mode).
  - In production they are separate processes on Postgres and scale
    independently. The code is the same.

### 6. Events instead of polling

- Every state change is added to an `EventLog` table in the same transaction
  as the change (an outbox).
- The UI subscribes with SSE.
- Run status and analytics are read models built from those events.

### 7. Conventions

- **Configuration:** one `Settings` object (pydantic-settings) loaded from
  environment, file and flags.
- **Wiring:** dependencies are built in one composition root,
  `runtime/bootstrap.py`.
- **Logging:** structured, with run and node IDs as context.
- **Tracing (optional):** OpenTelemetry spans per run and node.

### Target layout

```
agent_framework/
  domain/        workflow, validation, planner, run state machine, errors
  application/   use cases per area, request/response models, errors
  ports/         repository, queue, event log, LLM and tool protocols
  adapters/      sql/, llm, mcp tools, files
  interfaces/    api/ (FastAPI routers), mcp/, cli/ (Typer), client/ (Local, Http)
  runtime/       worker, scheduler, bootstrap (composition root)
  studio/static  the UI; talks only to the REST API
```

## Consequences

**Positive**

- One implementation per operation; CLI, API and MCP can't drift apart.
- CLI and MCP work against a local store or a remote server.
- The application layer can be tested without HTTP, with fake ports.
- The API can run with several workers, and runs survive restarts.
- One async worker can run many I/O-bound nodes at once.

**Negative**

- A large refactor of `studio/__init__.py`, done in phases (below).
- Moving the engine to async touches `node_executor`, `agent_component` and
  the engine's parallel execution.
- New dependencies: FastAPI, SQLAlchemy and Alembic, Typer.
- SQLite allows only one writer at a time. That's fine locally; production
  with several workers needs Postgres.

## Alternatives considered

- **Keep the API as the backend and make the CLI an HTTP client.** The CLI
  would then need a running server to read a local store, and the logic would
  stay mixed with HTTP code. Rejected.
- **MCP always through the API.** This works but forces HTTP semantics on a
  process that could call the core directly. The Client protocol keeps that
  route for remote use. Rejected as the only route.
- **Keep threads for execution.** This is simple, but runs are tied to one
  process, there's a thread per run, and cancellation is cooperative only.
  Rejected for the target; kept until phase 4.

## Migration

Each phase ships on its own; behaviour and the public API stay compatible
until a phase says otherwise. The tracking issue lists the sub-issues.

1. **Application layer (#214).** Move the logic out of the Studio handlers
   into `application/` use cases with typed errors. The Studio handlers and
   the existing CLI commands call them. This ends the duplication; the HTTP
   API stays the same.
2. **Client protocol and full CLI.** `LocalClient` and `HttpClient`; MCP and
   CLI use the protocol; the CLI gains every operation.
3. **FastAPI and async I/O.** Pydantic models become the API contract
   (OpenAPI). Routers replace the Starlette routes, and the async adapters
   come in.
4. **Durable execution and events.** A job table, workers with leases and
   checkpoints, scheduler leader election, the event log and SSE.
