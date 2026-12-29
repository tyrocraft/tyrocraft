# ADR 0001: One application core behind CLI, API and MCP

- **Status:** Accepted; implemented (#221). Decisions 1, 4, 5 and 6 revised on 2026-12-20 after implementation, the layout on 2026-12-24, see [Revisions](#revisions). Open work: the [Roadmap](../ROADMAP.md)
- **Date:** 2026-12-16
- **Issue:** #214

## Context

The framework has four entry points: the Workflow Studio UI, its JSON API, the
MCP server and the CLI. Today:

- **The API is the backend.** About 45 Starlette route handlers are defined
  inside `create_app()` in `tyrocraft/studio/__init__.py` (about 2100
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
    cli[CLI] --> client
    client -->|LocalClient, in-process| app
    client -->|HttpClient, remote| api
    api --> app[Application: use cases<br/>commands and queries]
    app --> domain[Domain: workflow model, validator,<br/>planner, run state machine; pure, no I/O]
    app --> ports[Ports: RunRepository, AssetRepository,<br/>JobQueue, EventLog, LLMClient, ToolProvider,<br/>EscalationStore, Clock]
    ports --> adapters[Adapters: SQLite, TinyDB; pluggable,<br/>OpenAI-compatible LLM, MCP tool client, files]
    worker[Workers and scheduler] --> app
```

### 1. One contract per operation

Each operation is a use case with Pydantic v2 request and response models:
`ListWorkflows`, `GetWorkflow`, `ValidateWorkflow`, `SaveWorkflow`,
`StartRun`, `StartBuild`, `GetRun`, `GetNodeRun`, `CancelRun`,
`ListEscalations`, `ActOnEscalation`, the schedule operations, the analytics
and recommendation operations, the event log operations, `CopyAssets`,
`CopyStore`, `GetSettings` and `SaveSettings`.

- **No dicts across layers.** Use cases take and return Pydantic models,
  nested items included (run nodes, workflow definitions, analytics rows,
  build records). The `Client` methods take and return the same models; the
  `HttpClient` parses responses into them.
- **The API validates both ways.** FastAPI validates requests and responses
  against the models, and they are its OpenAPI contract.
- The `Client` protocol (`Operations`) is the single list of operations: the
  REST routes, the MCP tools and the CLI commands are derived from it and its
  models. A new operation is written once.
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

### 4. Asynchronous operations, async edges, synchronous core

- **Asynchronous operations.** Long work never runs inside a request.
  `StartRun` and `StartBuild` answer `202 {run_id}`. Clients follow progress
  with `GetRun` or a Server-Sent Events (SSE) stream.
- **Async edges.** The API (FastAPI), the MCP server, the `AsyncClient`
  (`AsyncLocalClient`, `AsyncHttpClient`), run orchestration, LLM requests
  (`AsyncOpenAI`) and MCP tool calls are `async`.
- **Synchronous core.** Use cases, the domain and the store interface stay
  synchronous. Async callers run them with `asyncio.to_thread`
  (`AsyncLocalClient`, the API). The CLI uses the sync `Client`.
  - Runs wait on LLM requests (seconds), not on the store, so a thread pool
    rarely limits throughput.
  - A server database (Postgres, MongoDB) gets a synchronous adapter behind
    the same store interface (psycopg 3, pymongo). An async core is only
    worth it for very high request concurrency per process; revisit then.
- **Node execution is fully async (#289).** The node executor and the
  components await LLM requests, tools, hooks, human waits and retry backoff
  on the run's loop, so cancelling a run is a task cancellation. Its store
  writes and other blocking work run in threads (`asyncio.to_thread`).
- **No blocking calls inside `async def`.** Synchronous code is wrapped with
  `to_thread`. Ruff's `ASYNC` rules check this.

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
  - Locally, `tyrocraft serve` runs API, worker and scheduler in one
    process. TinyDB stores work in one process only.
  - Several processes (API, workers, scheduler) share a SQLite store (WAL
    mode). SQLite is the supported multi-process store.
  - The store interface stays pluggable. A Postgres or MongoDB adapter is
    added when a server deployment is planned; the code above it is the same.
  - **No ORM.** The store is a document store; its adapter validates the
    application's Pydantic models when reading and dumps them when writing.
    Storage classes never become the API or `Client` contract. SQLModel was
    considered and rejected for now: shared table/API classes would put
    SQLAlchemy into `HttpClient` and remote CLIs, leak storage changes into
    every interface, and mean replacing the document store. A server
    database (SQLAlchemy/SQLModel with Postgres JSONB, or MongoDB) is chosen
    when one is planned.

### 6. Events for notifications

- The event log is a **notification channel**, not the source of truth. Run,
  node, build and escalation records hold the state; run status and analytics
  are read from them, never rebuilt from events.
- Each event is written **in the same store transaction** as the change it
  reports (an outbox): no notification is lost, and none is sent for a
  change that didn't happen.
- The UI and clients subscribe with SSE or read the log from a cursor.
  Old events are deleted by retention.

### 7. Conventions

- **Configuration:** one `Settings` object (pydantic-settings) loaded from
  environment, file and flags.
- **Wiring:** dependencies are built in one composition root,
  `runtime/bootstrap.py`.
- **Logging:** structured, with run and node IDs as context.
- **Tracing (optional):** OpenTelemetry spans per run and node.

### Target layout

```
tyrocraft/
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
- One worker can run many I/O-bound nodes at once.

**Negative**

- A large refactor of `studio/__init__.py`, done in phases (below).
- Moving node execution to async touches `node_executor`,
  `agent_component`, hooks and retries (#289).
- New dependencies: FastAPI, httpx.
- SQLite allows only one writer at a time. A deployment that outgrows it
  needs a server database adapter.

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

## Revisions

**2026-12-20, after implementing #221 and its follow-ups** (decided with the
maintainer):

- **1 (contracts):** use cases, clients and the API take and return Pydantic
  models everywhere, nested items included; the API validates requests and
  responses. Was: models as the contract, with dicts in between in practice
  (#264 documented them only). Work: #288.
- **4 (async):** the core (use cases, domain, store interface) stays
  synchronous behind async edges, instead of async use cases and an async
  database layer (SQLAlchemy with aiosqlite or asyncpg). Node execution still
  becomes fully async (#289).
- **5 (deployment):** (PostgreSQL has come since, as an option: [ADR 0002](0002-postgresql.md).) SQLite is the supported multi-process store; Postgres
  or MongoDB come as a pluggable adapter when a server deployment is planned,
  instead of Postgres being the production target now. No ORM: the document
  store reads and writes the Pydantic models (SQLModel considered, rejected
  for now).
- **6 (events):** the event log is for notifications only. It stays an
  outbox written in the change's transaction, but run status and analytics
  are read from the records, never built from events, and old events are
  deleted by retention.

**2026-12-24, Studio extras out of `core`** (#441):

- **7 (target layout):** `core/` stays one package, the library: the domain,
  ports and adapters are its modules. It imports no other layer. What only the
  Studio, CLI and MCP server need is outside: the scheduler and the leases in
  `runtime/` with the worker, the review of improvement targets and the export
  of self-contained workflows in `application/`. `runtime/` gets the use cases
  it runs as callbacks and doesn't import `application/`.
