# Refactoring handover (#221)

The living handover between the agents carrying out the refactoring tracked in
#221 ([ADR 0001](../adr/0001-layered-architecture.md)). **Read this whole file
first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/refactor-221-round4` (follow-ups #301–#307;
  earlier rounds used `claude/refactor-221-integration`, `claude/refactor-221-followups` and
  `claude/refactor-221-round3`, all merged).
  Work on your own branch, `claude/refactor-<issue>`, created from the latest
  integration branch. Open a PR **into the integration branch**, never into
  `main`.
- **Strictly sequential.** One sub-issue at a time, in the order of the status
  table below.
- **CI is unavailable** (GitHub Actions billing). `scripts/ci_local.sh` is the
  gate.
  - While iterating, run only the relevant tests:
    `.venv/bin/pytest -q --no-cov <files>`.
  - Before merging, run the full script. It must exit 0.
  - Post the `.ci_local.md` summary as a PR comment (see `CLAUDE.md`), then
    merge your PR with a squash merge:
    `gh api -X PUT repos/mn567250/agent-framework/pulls/<PR>/merge -f merge_method=squash`.
- **Never lose work.** Commit and push after every meaningful step. The usage
  limit is tight, and the next agent continues from what is pushed.
- **Token efficiency.**
  - Use targeted `grep` and partial reads.
  - Don't re-read files after editing them.
  - Keep reports short.
- **Stay in scope.** Do your issue only: no drive-by refactors, and no
  reformatting outside your scope. Behaviour and API responses stay the same
  unless the issue says otherwise.
- **Commits** end with the attribution lines given to you.
- **Issue bodies** (`gh api repos/mn567250/agent-framework/issues/<n>`) hold
  the scope and acceptance criteria. Where an issue and this file disagree,
  this file wins: it reflects what is actually implemented.

## Status

| Order | Issue | Title | Status | PR |
|---|---|---|---|---|
| 1 | #222 | Foundation: package, typed errors, AppContext | done | #241 |
| 2 | #223 | Analytics and recommendations | done | #242 |
| 3 | #224 | Copy assets and copy store | done | #243 |
| 4 | #225 | Workflow catalog | done | #244 |
| 5 | #226 | Runs and builds | done | #245 |
| 6 | #227 | Escalations | done | #246 |
| 7 | #228 | Schedules | done | #247 |
| 8 | #229 | Settings and browse | done | #248 |
| 9 | #230 | Client protocol and LocalClient | done | #249 |
| 10 | #231 | HttpClient | done | #250 |
| 11 | #232 | MCP server on the Client protocol | done | #251 |
| 12 | #233 | CLI with every operation | done | #252 |
| 13 | #234 | Ruff ASYNC rules | done | #253 |
| 14 | #235 | FastAPI routers and Pydantic contract | done | #254 |
| 15 | #236 | Async LLM client and engine | done | #255 |
| 16 | #237 | Durable runs: jobs and workers | done | #258 |
| 17 | #238 | Scheduler leader lease | done | #259 |
| 18 | #239 | Event log and SSE | done | #260 |

Set your row to `done` with the PR number. If you stop before finishing, set
it to `partial`, and say under *Open ends* what is left.

## Follow-up status

Second round, strictly in this order. Each PR still says "Closes #<n>".

| Order | Issue | Title | Status | PR |
|---|---|---|---|---|
| 1 | #268 | One lease implementation, fenced scheduler launches | done | #270 |
| 2 | #261 | Resume re-claimed runs from per-node checkpoints | done | #271 |
| 3 | #262 | Fully async node execution, abort in-flight LLM on cancel | done (incremental) | #278 |
| 4 | #263 | Async Client protocol and HttpClient | done | #279 |
| 5 | #265 | Event log on Client, CLI and MCP | done | #280 |
| 6 | #266 | Event log retention and efficient streaming | done (incremental) | #281 |
| 7 | #264 | Pydantic response models in OpenAPI | done | #282 |
| 8 | #267 | CLI parity cleanup | done | #283 |

When you finish one, remove its entry from *Open ends*.

## Round 4 status

Fourth round, strictly in this order. Each PR still says "Closes #<n>".

| Order | Issue | Title | Status | PR |
|---|---|---|---|---|
| 1 | #301 | Root-cause the flaky cross-process worker test | done: the run's status is written inside the job, `JobQueue.finish` marks the job done afterwards; the tests now wait for `done` (`_finished_job`) | #308 |
| 2 | #302 | Stores read and write Pydantic models | done: record models live in `core/records.py` (re-exported by `application/models.py`); stores return/take them, old documents load unchanged (`tests/fixtures/store_documents.json`) | #309 |
| 3 | #303 | No blocking store work on the run's event loop | done: all engine store work awaits `report_status_async` (a thread), in order; a slow-store test checks the loop never stalls | #309 |
| 4 | #304 | Validated request models for every operation | done: every body route reads its model via `api.base.request_model` (after its own checks), a refused body raises the route's old error; OpenAPI names a model per body (`WorkflowDocument`, `SettingsDocument` free-form) | #310 |
| 5 | #305 | Declare each operation once | done: one `@operation` in `protocol.Operations` returns a `Call` (use case + request); the four clients only implement `send` | #310 |
| 6 | #306 | Resume polish: chosen branches and escalation matching | done | #313 |
| 7 | #307 | Restore help text for the analytics CLI options | done | direct PR to main; `PARAM_HELP` table in `interfaces/commands.py` |

When you finish one, update its row and remove its entry from *Open ends*.

## Round 3 status

Third round, strictly in this order. Each PR still says "Closes #<n>".

| Order | Issue | Title | Status | PR |
|---|---|---|---|---|
| 1 | #284 | Close the checkpoint resume gaps | done | #292 |
| 2 | #285 | Make cancel complete for in-flight nodes | done | #293 |
| 3 | #286 | Event log correctness and efficiency | done | #295 |
| 4 | #287 | CLI store commands on the selected project | done | #296 |
| 5 | #288 | Pydantic models everywhere: use cases, clients and API | done | #297 |
| 6 | #289 | Fully async NodeExecutor | done | #298 |
| 7 | #294 | Checkpoint children of container nodes | done | #299 |

When you finish one, update its row and remove its entry from *Open ends*.

## Current architecture

Final state after #222–#239 (ADR 0001 implemented, see *Open ends*). Layers,
outside in; dependencies point inwards only.

- **Interfaces** (`agent_framework/interfaces/`)
  - `api/`: FastAPI, one `APIRouter` per area (`runs`, `analytics`,
    `escalations`, `schedules`, `settings`, `workflows`, `events`; listed in
    `ROUTERS`). `studio.create_app(...)` builds the `AppContext`, the lifespan
    (store, worker, scheduler) and returns `create_api(ctx, lifespan)` with the
    UI's `StaticFiles` at `/`. Routes are `async def` and call use cases via
    `run_in_threadpool`; `Ctx` dependency = `app.state.ctx`. `base.py`:
    `json_body`/`raw_body` (415/413/400), `error_response` + `ERROR_STATUS`,
    `validation_error` (→ 400 `{"error","errors"}`), `request_model(request,
    Model, refused)` (#304: the body as its request model), `body(Model)` OpenAPI
    helpers. Query params are `Optional[str]` parsed by hand (no 422s).
    `/openapi.json` on, `/docs` off. Pydantic request and response models in
    `application/models.py`. Since #288 every JSON route has
    `**returns(Model)` (`base.returns`: `response_model=Model,
    response_model_exclude_unset=True`) and returns the use case's model:
    FastAPI validates it at runtime (a mismatch is a 500
    `ResponseValidationError`) and the body keeps the model's keys and order
    (see *Models* below). `tests/test_api_models.py` asserts a response model on
    every non-stream route, reruns the client contract over HTTP through an ASGI
    wrapper that validates each 2xx body, and checks that the contract reached
    every JSON route (`REACHED`; skipped when run alone).
  - `api/events.py` (#239): `GET /api/runs/{run_id}/events` (from the run's
    start, ends once the run finished, its chained build included (#286: after a
    terminal `run` or any `build` event the stream asks `run_finished` before its
    next read); 404 for an unknown run) and
    `GET /api/events` (all runs, from now on) as Server-Sent Events
    (`id: <seq>`, `event: run|node|escalation`, `data: <event JSON>`,
    `retry: 1000`). Cursor: `Last-Event-ID` header, else `?after=`. Streams
    poll the store every `POLL_SECONDS` (0.5) and close after
    `STREAM_SECONDS` (30; `EventSource` reconnects and resumes); tests
    monkeypatch both. Since #265 also JSON pages for the `Client`:
    `GET /api/event-log?after=&limit=` (from 0, `EVENTS_LIMIT` 100) and
    `GET /api/runs/{run_id}/event-log?after=` (new paths: the SSE paths stay
    streams).
  - `client/`: `Client` (sync `runtime_checkable` Protocol), `LocalClient(ctx)`
    and `HttpClient(base_url | http=httpx.Client)`; since #263 also
    `AsyncClient` with `AsyncLocalClient(ctx)` (use cases via
    `anyio.to_thread`) and `AsyncHttpClient(base_url | http=httpx.AsyncClient)`.
    Since #288 each operation returns its model (`models.Run`, ...). Since #305
    each operation is declared once: `protocol.Operations` holds one
    `@operation @staticmethod def x(args) -> Call[Model]` per operation (with the
    docstring) returning `Call(local, model, method, path, params, body|content)`;
    `local` is the use case on a ctx. `Operation.__get__` makes it a method of
    every client that calls `client.send(call)`: `LocalClient.send` runs `local`,
    `AsyncLocalClient.send` does so in a thread, `HttpClient`/`AsyncHttpClient`
    send the request and parse the body (`http._result`). `Client` and
    `AsyncClient` are base classes (`send`, `close`); the `__get__` overloads type
    `client.x` as `Callable[P, M]` on a `Client` and as a coroutine function on
    an `AsyncClient`, so mypy checks every call. On the class, `Client.x` is the
    declaration (signature, hints, docstring; the CLI derives its commands from
    it). A new operation = use case + `@operation` + route (+ `COMMANDS` row). Method name/arguments = the use case's minus `ctx`, defaults = the
    REST API's, results = the use case's models, errors = `application.errors` classes rebuilt from the error body
    (409 → `Conflict`). `tests/client_contract.py` runs one suite on all four (async clients
    through `client_contract.synced`, an anyio blocking portal; its autouse
    `_returns_models` checks each result's type against the protocol's hint);
    `tests/test_client_local.py::test_every_use_case_is_on_the_protocol`
    (with `HELPERS`, over `vars(Operations)`) keeps the protocol complete; the
    contract's `test_a_new_operation_is_declared_once` adds one at test time. Event
    log (#265): `events(after=0, limit=100)` → `{"events", "next_after"}`,
    `run_events(run_id, after=0)` → `{"run_id", "events", "next_after",
    "finished"}` (`finished` read before the events, so none is missed; since
    #286 `run_finished` is true only once the run's status is final and its
    `studio_builds` record, if any, is no longer `waiting`/`building`, or the run
    is `abandoned`). `events` passes `limit` into the store query.
  - MCP server: `mcp_server.build_server(client: AsyncClient)` (tools are
    hand-written, not derived; `get_execution_events` = `run_events`); tools await
    the client (no thread per tool call over HTTP), `ApplicationError` →
    `tool_error`; `call` dumps the model (`models.dump`), so the tools build their
    output from the same JSON data as before. `agent-framework mcp [--server URL]` builds an
    `AsyncLocalClient`/`AsyncHttpClient` and runs `run_stdio_async` /
    `run_streamable_http_async` in one `anyio.run`, closing the client on
    that loop.
  - CLI: `interfaces/commands.py` derives one argparse command per `Client`
    method from `COMMANDS` (a new operation = one row); `--server URL` →
    `HttpClient`, else `LocalClient(AppContext.from_settings(...))`;
    `runs events RUN_ID [--after] [--follow]` (`commands._follow` polls
    `run_events` every 0.5 s, one line or JSON line per event, until
    `finished`), `events [--after] [--limit]`;
    `--json`; results are printed from `models.dump(result)` (same text and
    JSON as before); exit codes in `commands.EXIT_CODES`. `studio [--no-worker]`,
    `worker [--lease-seconds]`, `mcp`. Since #267 `assets import|export` and
    `store copy` call `Client.copy_assets/copy_store` too: on a positional store
    a `LocalClient(cli._Store(store))` (store only, no settings, paths relative
    to the cwd), with `--server` (instead of the store) an `HttpClient` on the
    server's store (paths on the server), else (#287) a `LocalClient` on the
    project of `--store`/`--settings` (`cli._add_store_options`: only those two,
    as `--workflows/--schemas/--prompts` are the import sources; the CLI makes
    paths absolute against the cwd, as the project's root may differ).
    `Client.copy_assets` takes `kinds` (only the kinds given are imported).
    `analytics [WORKFLOW_ID] [--node] [--last]` is a `COMMANDS` row with
    `Command.call=commands.analytics` (a function on the client returning
    `(result, exit code)`; always JSON, exit 1 on alarm). All print an
    `ApplicationError` via `commands.fail` (`error: ...`, `EXIT_CODES`).
  - UI (`studio/static/app.js`): pages poll at their interval; the run page
    (`api/runs/<id>/events`), run list and Inbox (`api/events`) open an
    `EventSource` after the first load and refresh (debounced 100 ms) on each
    event; polling stops while the stream is connected and takes over on
    `onerror` / without `EventSource`; the stream closes when the page stops
    updating (finished run) or on navigation.
- **Models** (`application/models.py`, #288): every use case returns a
  `models.Model` (`start_run`/`start_build` return the run ID; the clients wrap
  it in `RunAccepted`). `Model` remembers the keys it was validated from and their
  order (`_keys`, wrap validator + serializer); `dump(model)` =
  `model_dump(mode="json", exclude_unset=True)`, so bodies, CLI and MCP output
  keep exactly the keys and order the use case gave. Store records (`Run`,
  `RunNode`, `Escalation`, `Schedule`, `Event`, `BuildRecord`, analytics rows,
  ...) subclass `Record` (`extra="allow"`); keys not always present are optional
  with defaults; numbers that may be whole are `Number` (`int | float`, so `1`
  stays `1`). Since #302 the store records and `Model`/`Record`/`dump` live in
  `core/records.py` (application re-exports them): the core stores
  (`WorkflowStatusLogger`, `EscalationStore`, `ScheduleStore`, `events_after`/
  `record_event`, recommendation items, `log_records`) validate documents when
  reading and return models (`RunRecord` = run plus `nodes`, `NodeMemory`, ...);
  use cases compose views from them (`View.model_validate({**dump(record), ...})`)
  (no ORM; the store stays a document store). Workflow definitions, JSON
  Schemas, run inputs and payload data stay `Object` (documents with JSON Schemas
  of their own). `SettingsView.settings` is the `StudioSettings` dataclass.
- **Application** (`agent_framework/application/`): every operation is a plain
  function `op(ctx, ...) -> Model` in an area module (`analytics`, `assets`,
  `workflows`, `runs`, `escalations`, `schedules`, `settings`, `events`).
  Failures raise `errors.py`: `ApplicationError(message, errors, details)`,
  `BadRequest` 400, `Forbidden` 403, `NotFound` 404, `Conflict` 409,
  `Unavailable` 409, `Invalid` 422. `context.AppContext` holds live settings,
  the store location, `run_store()` (shared write store), `status()` (fresh
  read store), `escalations()`, `catalog()`, loaders, `worker()` (lazy) and
  `close()`; constructors `from_settings(...)` / `from_store(location)`.
  `project_settings.py` owns `StudioSettings` and its file. No starlette
  imports in `application/` (`TYPE_CHECKING` for `AppContext` typing).
  `events.py` (#239): `list_events(ctx, after, run_id)`, `latest_event`,
  `run_finished` (`FINISHED` statuses) — read on `ctx.run_store()` after
  `refresh()`, cheap `last_seq` check first.
- **Runtime** (`agent_framework/runtime/worker.py`): `JobQueue(store)`
  (collection `jobs`, claim/renew/finish/release under a lease, one
  transaction each) and `Worker(store, execute, ...)` (daemon thread, jobs as
  asyncio tasks). `runs.launch` writes run record (`queued`), build record and
  job in one transaction; `runs.execute_job` runs it (re-claimed runs resume
  from checkpoints under the same ID, see *Checkpoints*). A job's lease is a `core.leases.Lease` on the job
  document (`key="job_id"`; fields `holder`, `expires_at`, `token` — formerly
  `worker`/`lease_expires_at`, #268). The Studio starts a worker in its lifespan unless
  `run_worker=False`.
- **Core** (`agent_framework/core/`)
  - Engine: `WorkflowEngine.execute_async()` (async orchestration; `execute()`
    wraps it). Since #289 node execution is async too, with no thread per node:
    top-level nodes and the members of nested parallel groups are asyncio tasks
    on the run's loop (`_execute_parallel`, `_run_parallel_group` via `gather`),
    bounded by `max_parallel`; a sequential run awaits its nodes in its own task.
    The engine's callbacks (`_execute_group`, `_execute_single_node`) are `async`;
    `NodeExecutor` awaits callbacks that return awaitables (`_awaited`), so sync
    test doubles still work. `NodeExecutor.execute_node_async(node)` is the
    entry point (`execute_node` = blocking wrapper: `asyncio.run`, in a thread of
    its own when a loop is running); every node method that does I/O is `async`.
    What is awaited on the loop: LLM requests (`AgentComponent.execute_async` →
    `llm_client.create_async`: a `SyncLLMClient`'s request runs on the shared
    `LLM_LOOP`, where its `AsyncOpenAI` pool lives, awaited via `wrap_future` —
    the "loop-safe pool" option; an async client directly; a sync client in
    `asyncio.to_thread`), MCP calls (`NodeToolbox.open/call_async`,
    `MCPToolManager.resolve_async/call_async`, directly on the run's loop, where
    the connections live), hooks / escalation handlers / tool approval handlers
    (`effects.call`: coroutine functions awaited, others in a thread), human waits
    (`EscalationStore.wait_async`: store reads in a thread, the pause on a
    `_Wakeup` that also wakes tasks), retry backoff (`asyncio.sleep`). In threads
    (`asyncio.to_thread`): status writes (`node_executor._status`), the
    blocking prep of a task node (`_prepare_task_node`: config, model selection,
    schema resolution, input routing, payload record), endpoint client + memory
    recall, memory record, request log, escalation create/resume, cancel checks.
    Components without a coroutine `execute_async` (e.g. a `Mock`) run `execute`
    in a thread (`_execute_component`). `core/effects.py`: logic written once as
    a generator of `Effect(run, arun)` steps, run blocking (`drive`) or awaited
    (`drive_async`; errors are thrown into the generator) — used by
    `AgentComponent` (`execute`/`execute_async`, `_llm_steps`, `_tool_steps`) and
    `NodeToolbox` (`call`/`call_async`).
    Cancel (#289): `NodeExecutor.cancel(by)` sets `cancelled_by`, aborts the
    `RequestScope` (still used by sync callers of `SyncLLMClient`/MCP outside the
    engine) and cancels the tasks running nodes (`_tasks`: each registered by its
    outermost `execute_node_async`; `_stopped`: those cancel() hit; called off the
    loop it schedules `_stop_nodes` with `call_soon_threadsafe`). The innermost
    node of a stopped task turns the `CancelledError` into
    `WorkflowCancelledError` (`_stop_error`: once per stop, `task.uncancel()`),
    records its node failed and raises it, so containers, the strategies and
    the result ("Cancelled by X") see what they saw before. When the run's task
    itself is cancelled (worker lost the job), the engine calls
    `cancel("task cancelled", stop_nodes=False)`: the node tasks stay cancelled
    (`CancelledError` propagates, the run stays resumable) and each open node is
    recorded failed with `WorkflowCancelledError("task cancelled")`
    (`only_if_open`) at once. Cancel triggers: the run's task is cancelled, or a
    cancel request, polled by the engine every `CANCEL_POLL_SECONDS` (1 s)
    during strategy execution (`_watching_cancel_requests`) → run ends
    "Cancelled by X". `_ask_person` doesn't write `node_resumed`/`run_resumed`
    once cancelled or interrupted. Fence: a node whose logic returns after cancel
    raises `WorkflowCancelledError` (result discarded), and once cancelled node
    failures are recorded with `node_finished(only_if_open=True)`.
  - Checkpoints (`checkpoints.py`, #261): with `checkpoints=CheckpointStore(store)`
    (the Studio passes one for real runs, not preflight) the engine saves,
    after each finished **top-level** node (also graceful failures), `{run_id, tokens_used,
    node_id, result, outputs}` in collection `run_checkpoints` (`outputs` = the
    data-router outputs of the node and its descendants). On execution under
    the same run ID it loads them (`_restore_checkpoints`), and
    `_run_top_level_node` returns a restored result (outputs back into the
    router, no node record) instead of executing; strategies are unchanged.
    Since #294 every member of a group or loop body (`_execute_group`, sequential
    and parallel, via `_run_child_node`) is checkpointed too; both go through
    `_checkpointed`. The key is the node's path (`checkpoints.path_key`, field
    `path`, e.g. `loop/2/group/child`): the ContextVar `status_logger.current_path`
    gets the node ID in `_checkpointed` and the iteration in
    `NodeExecutor._run_loop_body`. A resumed container replays: restored children
    put their outputs back in order, so a loop rebuilds `iteration_results` and
    re-evaluates `while`/`for_each` from them, and the first unfinished child
    runs. Since #306 the branch a conditional/switch chose is checkpointed too,
    under the container's path plus its ID (`k/g/b`): `NodeExecutor._choose_branch`
    hands its `decide` to the engine's branch runner (`_run_branch`), which keeps
    the decision before the branch runs (`CheckpointStore.save_choice`, a
    `{run_id, choice_path, choice}` document) and takes a kept one instead of
    deciding again on resume.
    Cleared when the run finishes, not when its task is cancelled (a worker
    that lost its job). All in the engine's `# checkpoints` section plus the
    `_run_top_level_node` wrapper (node execution itself is
    `_execute_top_level_node_async`). Resume decisions: a node that was running,
    a suspended human node included, restarts; a container that was running
    reruns, skipping its checkpointed children (#294).
    Since #284: `_forget_lost_attempt` fails the open node records and keeps
    their escalations (`EscalationStore.keep_for_resume`, internal flag
    `_resumable`, hidden by `_public`), cancelling the run's other active ones;
    `NodeExecutor._ask_person` first takes over the oldest kept escalation of
    the same checkpoint path and kind (internal field `_path`, #306: not the
    title, which may come from LLM output) (`EscalationStore.resume`: new
    `node_run_id`, history `resumed`; an answered one is used at once, no
    suspension), else opens one; `_clear_checkpoints` also cancels kept ones
    nobody asked again (`drop_resumable`). Each checkpoint stores the run's
    `tokens_used` at save; a resumed run counts on from the highest
    (`NodeExecutor.count_tokens`; with parallel nodes this includes tokens a
    lost in-flight attempt spent, so it never undercounts). `on_start` hooks
    run once per run: a `{run_id, started: true}` document in
    `run_checkpoints` (`CheckpointStore.started/mark_started`, written after the
    hook) marks a run that resumes. `mark_abandoned(resumable=...)` skips runs
    a worker will resume; `application.escalations` passes
    `JobQueue(store).pending` (a job `queued`/`claimed`), so the job lease, not
    the 60 s heartbeat, decides for worker runs. A `builds-workflow` run whose conversation finished
    while the chained build ran builds again from the clarified task kept in
    its build record (`task`, hidden in `get_run`; `runs._resume_build`); the
    build itself starts over.
  - Status log (`status_logger.py`), escalations (`escalations.py`),
    scheduler (`schedules.Scheduler`, one leader per store via
    `leases.Lease`, collection `leases`).
  - Leases (`leases.py`, #268): the one implementation, for the scheduler and
    jobs. `Lease(store, name, holder, seconds, collection, key)`; `acquire`
    (take/extend; every takeover increments `token`, kept on `lease.token`),
    `renew` (extend only while holder+token match; never takes over),
    `fenced()` (store transaction + renew, else `LeaseLost`), `release`,
    `holder_now`, `expired()` filter. `Scheduler.tick` runs each schedule's
    overlap check, launch and record inside `lease.fenced()`, so a stalled
    leader starts nothing once another took over; `launch_scheduled` calls
    `start_run(..., wait=False)` (waiting for the worker inside the
    transaction would block it).
  - Event log (`events.py`, #239): `record_event(store, kind, run_id, status,
    **fields)` adds `{seq, kind, run_id, status, at, ...}` to collection
    `events` with the next `seq` from the counter document in `events_seq`,
    inside the caller's transaction (re-entrant `store.transaction()`).
    Writers: every `WorkflowStatusLogger` run/node status change
    (`workflow_queued/started/finished`, `run_suspended/resumed`,
    `node_started/finished/waiting/resumed`; node changes go through
    `_node_status`), `EscalationStore._event` (every escalation history entry
    also logs `kind="escalation"`, `event`, `escalation_id`, `run_id`),
    `mark_abandoned` (run `abandoned`) and `runs._forget_lost_attempt` (nodes
    failed); since #265 `EscalationStore.cancel_run` (`kind="run"`,
    `event="cancel_requested"`, `cancelled_by`, status = the run's unchanged one)
    and build records (`kind="build"`, the record's status, `build_run_id`;
    `runs.launch` and `runs._update_build`, the one writer of build updates).
    `events_after(store, after, run_id, limit)` reads them in `seq` order (`limit`
    in the store query since #286: insertion order is `seq` order).
    Retention (#266): `prune_events(store, before, keep)` deletes events with
    `at` < `before` per run ID unless `keep(run_id)`; the `events_seq` counter
    is untouched, so numbering and cursors go on. `application.events.
    prune_events(ctx, days=None)` (setting `event_retention_days`, default
    `EVENT_RETENTION_DAYS` 30) keeps runs not finished (`run_finished`). Since
    #286 it runs through `prune_events_due(ctx, every=PRUNE_SECONDS)` (3600): a
    fresh holder takes the named lease `PRUNE_LEASE` (`event-retention`) for
    `every` seconds and keeps it, so one process at a time prunes, at most once an
    hour store-wide. Callers: the `maintenance` of the Studio's `Scheduler`
    (leader, on a tick, at most every `maintenance_seconds`) and of every
    `Worker` from `ctx.worker()` (`Worker(maintenance=, maintenance_seconds=
    MAINTENANCE_SECONDS` 600), called in a thread between claims, first one
    interval after the start, so short-lived CLI workers don't prune; errors
    logged).
  - Store (`nosql_engine.py`): `TinyDBEngine` (one process) and
    `SQLiteEngine` (WAL, multi-process, `BEGIN IMMEDIATE` transactions).
    `NOT_COPIED = {"leases", "events", "events_seq"}`: store copies leave
    process state out; a copied store starts a new event sequence.
    `TinyDBEngine.refresh()` also resets each table's cached next ID (#239).
    `SQLiteEngine` indexes a field `(collection, json_extract(...))` once a
    query filtered on it by equality, `$in` or (since #266) a comparison
    (`$gt/$gte/$lt/$lte`), created with that instance's next write; so the
    global `seq > after` query and the lease/analytics range queries use one.
    `resolve_store(root, location)` outside `studio`.
- **Conventions.** One module per area; behaviour and response bodies kept
  stable across the refactoring; Ruff `ASYNC` on (blocking calls in
  `async def` go through `run_in_threadpool`/`anyio.to_thread`); commits and
  PRs per `CLAUDE.md`.

## Lessons learned

Add what the next agent should know: pitfalls, slow tests, things that broke,
useful commands.

- `scripts/ci_local.sh` takes about 3 minutes; the full test suite has about
  1590 tests.
- Ruff here doesn't auto-fix F401 (`--fix` leaves it): remove unused imports
  by hand after moving code.
- Since #229 `AppContext` and all of `application/` import no starlette:
  CLI commands using use cases need no extra.
- Use cases run in the threadpool may call `ctx.apply()` (settings save does).
- Test helpers for analytics: `tests/test_analytics.Recorder` writes runs into
  a `TinyDBEngine(path)`; `core.recommendations.refresh_recommendations`
  creates the Inbox item (the engine does that after real runs).
- A use case that needs only the store can avoid the `studio` extra with a
  Protocol for what it reads from `ctx` (see `application/assets.py`).
- `pytest -n` isn't available in the venv; the studio tests take ~70 s.
- Run status values are `succeeded`/`failed`/`running`/`suspended`; for a
  quick dry run in tests copy `workflows/templates/single_task_summary.json`
  and use `workflows_uc.get_workflow(ctx, file)["run"]["input"]` as input
  (see `tests/test_application_runs.py`).
- Escalation test helper: `ctx.escalations()` + `store.create("human_task",
  title, tests.test_escalations.ACTIONS, run_id=...)` (no run needed); events
  carry `event` (not `type`).
- Tests that monkeypatch a name in `studio` break when its logic moves:
  patch the application module instead (e.g. `schedules.workflow_analytics`).
- httpx normalizes `../` in URL paths before sending: escape dot segments
  (see `http._segment`) when a client must pass such a path to the server.
- `StudioSettings.problems()` rejects `model` without `base_url`; tests that
  pass a settings file must keep them consistent.

- `test_studio.py::test_shows_a_run_in_progress_and_its_final_state` is flaky
  (TinyDB `JSONDecodeError: Extra data` on a concurrent read); rerun.
- Contract suite: a SQLite target store must exist for `copy_store`; use a
  `.json` (TinyDB) target. Dismissing the only recommendation closes the
  Inbox item; acknowledge first.

- MCP tests for `HttpClient` use `HttpClient(http=TestClient(create_app(...)))`
  without entering the TestClient (no lifespan needed with
  `schedule_interval_seconds=None`); calling it from worker threads works.

- Ruff `ASYNC` only flags known blocking calls (`open`, `time.sleep`, sync
  HTTP, subprocess): it doesn't see store/file I/O hidden in our own functions,
  so review `async def` bodies by hand. Polling loops in tests trip ASYNC110
  if the body is only `await asyncio.sleep`; use `asyncio.timeout` (ASYNC109
  forbids a `timeout` parameter on `async def`).

- #236: `test_workflow_engine_async.py` reruns the execution test classes of
  `test_workflow_engine.py` with `execute` patched to await `execute_async`
  (imported `Test*` classes are collected again; module autouse fixtures apply).
  Async LLM doubles: an object whose `chat.completions.create` is `async def`
  (`is_async_client` unwraps decorators; `openai.AsyncOpenAI` qualifies).
- New CLI tests can reuse the contract's `project` fixture via
  `ClientContract.project.__wrapped__(None, tmp_path)`.

- FastAPI ≥0.13x includes routers lazily: `app.routes` holds `_IncludedRouter`
  entries, not `APIRoute`s; iterate `interfaces.api.ROUTERS` instead
  (`tests/test_api.py`). `fastapi` is in the `studio` and `dev` extras (not
  `mcp`: the MCP server needs no web framework); install it into an old
  `.venv` with `uv pip install -p .venv fastapi`.

- #237: dry runs auto-answer human nodes: for a run that stays suspended in
  tests use a human-only workflow with a (never called) `base_url` + model
  (`tests/test_worker.py`). A worker process needs no `--workflows` (the job
  carries the definition) but the model/MCP options. `AppContext` test
  fixtures that `close()` while a run is in flight log "I/O operation on
  closed file" from the draining worker (harmless, as before with threads).

- `test_worker.py::test_cancelling_from_another_process` is flaky (TinyDB
  `JSONDecodeError` on a cross-process read in `JobQueue.claim`); rerun.
- #239: `test_worker.py`'s cross-process tests used a TinyDB store
  (`status.db` is not a SQLite suffix) despite the fixture saying SQLite; with
  both processes now writing events they collided on TinyDB's cached next
  document ID. The fixture now uses `status.sqlite`. SSE tests: Starlette's
  `TestClient` returns only after the stream ends, so streams must end
  (`STREAM_SECONDS` monkeypatched, run streams end with the run).
- #239: events triple the writes per status change, which widened the race
  in `test_studio.py::test_shows_a_run_in_progress_and_its_final_state` (two
  TinyDB instances on one file); the test now waits until the engine's writes
  settle before the app opens the file.
- #268: the stalled-leader test (`test_schedules.py`) stalls the first
  scheduler in a wrapped `ScheduleStore.list` (threading events) while the
  second takes over; it fails against the pre-#268 tick.
- #238: lease tests use real time (`lease_seconds=0.05` + sleep) and two
  `SQLiteEngine`s on one file to stand in for two processes
  (`tests/test_schedules.py`).

- #263: an `httpx.AsyncClient` is bound to the loop it first used: create it
  (`synced` does, via `_create`) and close it on the loop that uses it; the CLI
  therefore no longer calls `MCPServer.run` (own `anyio.run`) but the
  `run_*_async` methods (tests patch those). In-process async HTTP tests:
  `httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=...)`;
  ASGITransport runs no lifespan (enter a `TestClient(app)` for it).
- #262: `tests/test_workflow_engine_async.py` has the abort tests
  (`HangingAsyncClient`, a request that never answers) and asserts no
  `ThreadPoolExecutor` on the async path by monkeypatching it to raise. Ruff
  ASYNC110 rejects `while not ev.is_set(): await sleep`; use
  `await asyncio.to_thread(event.wait, 5)`.
- #265: a new `Client` operation also needs its use-case module in
  `tests/test_client_local.py::MODULES` (non-operations in `HELPERS`); the
  CLI derives the command from `COMMANDS`, the MCP tool is written by hand
  (and listed in `test_mcp_server.py::test_offers_the_workflow_tools`).
  Tests that list exact events (`test_events.py::_changes`) see the new
  cancel/build events. `test_api.py` counts the routes (38) and
  `test_example_scripts.py` lists the MCP tools. The abort of an in-flight
  LLM request lands on `LLM_LOOP` asynchronously: wait for it in tests
  (`client.aborted.wait(5)`), don't assert it is already set.
- #266: SQLite plan tests: `store._where(collection, query)` gives the WHERE
  clause; `EXPLAIN QUERY PLAN` shows `USING INDEX documents_<sha1(field)[:16]>`.
  The index exists only after a query asked for it **and** a later write by
  the same `SQLiteEngine` instance. Backdate events with
  `store.update("events", {...}, {"at": OLD})` to test pruning.
- #261: the cross-process resume test (`test_worker.py::
  test_a_resumed_run_does_not_repeat_its_finished_nodes`) uses two human nodes:
  approve the first, kill the worker at the second. Engine-level checkpoint
  tests simulate a dead worker with a `CheckpointStore` whose `clear` is a no-op.

- #286: `test_events.py::_finished_run_with_build` fakes a `builds-workflow`
  run (status logger + a `studio_builds` record, no LLM); a run stream is read in
  a thread while `_update_build` moves the build on. A `prune_events_due` test
  must expire the `event-retention` lease (`store.update("leases", ...)`) to
  prune again; `every=0` doesn't help while another holder's hour lasts.
- #284: `test_worker.py::test_a_suspended_run_whose_job_is_not_done_is_not_abandoned`
  inserts run and job documents directly (no process needed); engine resume
  tests in `test_checkpoints.py` use `CountingClient` (10 tokens per request)
  and `KeptCheckpoints`. A `CheckpointStore` test double overriding `save`
  must take `tokens_used`.
- #264: to see which response shapes the tests really produce, wrap
  `fastapi.routing.run_endpoint_function` in a throwaway pytest plugin
  (`-p`, on `PYTHONPATH`) and record `dependant.call.__name__` → keys/types.
  `test_api.py` counts 38 routes; a model-less JSON route fails
  `test_api_models.py`.
- #285: abandoned node threads are tested with a blocking *sync* LLM double
  (not abortable) and a cancelled task (`test_workflow_engine_async.py::
  test_a_node_finishing_after_cancel_does_not_record_its_result`); a status
  write after cancel must be fenced in `NodeExecutor`, not in the engine (the
  engine has already returned).
- #294: to lose a worker mid-run in an engine test, an async LLM double hangs
  on its n-th call and the test cancels the run's task
  (`test_checkpoints.py::_lose_worker`). In a parallel group, a sibling's
  checkpoint is written after its answer: wait for it (`saved=`) before
  cancelling, or the test is racy. Loop conditions see `<node>.output.<field>`.
- #267: CLI tests against a server: monkeypatch `interfaces.client.HttpClient`
  with `lambda url: real(http=TestClient(app))` (`test_cli._serve`); the CLI
  imports it at call time.

- #287: a CLI command composed of several client calls is a `Command` with
  `call` (signature, hints and help from that function, `client` skipped); it
  must `sys.exit` (also 0): the analytics tests expect `SystemExit`.

- #288: a model field typed too narrowly turns a real body into a 500: the
  runtime validation found `Recommendation.action = None`. When adding fields,
  prefer `Optional[...] = None` and `Number`. To find real shapes, record the
  route results with a throwaway pytest plugin (see #264) before modelling.
  Tests reading results use attributes (`run.status`, `run.nodes[0].node_id`);
  dict-typed fields (`Object`, `Dict[...]`) keep subscripts. Pydantic's `__eq__`
  also compares `_keys`: models built from differently ordered dicts differ.
  `mypy` needs the serializer without a return annotation (an annotation would
  replace the model's JSON Schema), hence its `type: ignore`.

- #289: `asyncio.run` waits for the default executor's threads when it ends
  (`shutdown_default_executor`): a test with a blocking *sync* double must
  release it inside its coroutine, or `asyncio.run` blocks until the double
  returns (see `test_a_cancelled_node_is_recorded_at_once_and_its_late_result_is_dropped`).
  Private `NodeExecutor` methods are coroutines now: tests calling them use
  `asyncio.run(...)`. Tests that patch `node_executor.AgentComponent` with a
  `Mock` keep working: `_execute_component` runs `execute` in a thread when
  `execute_async` isn't a coroutine function. A step function (`effects.Steps`)
  must not catch `BaseException`, or a task cancellation thrown into it is lost.
  `Task.cancel()` on a task awaiting another task cancels that one and returns
  *its* outcome: an inner task that turns the cancellation into another error
  passes that error up (hence `stop_nodes=False` when the run's own task is
  cancelled).
- #301: a run reaching its terminal status does *not* mean its job is done:
  `Worker._work` calls `JobQueue.finish` after `execute` returns. Tests that
  check the job after the run must wait for it (`_finished_job` in
  `test_worker.py`). To prove such a race, widen the window (e.g. a short sleep
  before `finish`) but keep it under the lease, or the job is claimed again.
- #302: a test whose helper thread answers escalations (`test_human_in_the_loop`)
  hangs, not fails, when that thread raises (e.g. a record used as a dict): the
  run waits forever. After changing store types run the test files one by one
  under `timeout`. Tests that compare whole documents use `tests/records.plain`
  (dumps record models), the rest read attributes.
- #303: to prove async code doesn't block its loop, run a ticker task next to it
  and assert the largest gap between ticks stays below a slow store's delay
  (`test_a_slow_store_does_not_block_other_runs_on_the_loop`); wall-clock
  speedups are noisy because a shared TinyDB store serializes transactions.

## Open ends

What remains after the refactoring, deduplicated, with the issue that left it.

**Not done (follow-up work)** — triaged after round 3 into #301–#307; items without an issue stay here by decision.

- **Checkpoint limits** (#261/#284/#294/#306, by decision): each child checkpoint, and
  each conditional/switch decision, is one more store write (in a thread, #303).
  Escalations kept from before #306 have no `_path` and are not taken over.
- **Async node execution** (#289/#303 done; the rest not filed): all store work of the
  async engine (run and node records, payloads, checkpoints, recommendations)
  awaits `report_status_async` (`asyncio.to_thread`). Synchronous LLM
  clients, hooks and handlers run in threads that can't be aborted: on cancel
  the node no longer waits for them, they finish on their own and their result
  is discarded (`asyncio.run`, i.e. the sync `execute()`, still waits for them
  when it ends). A `SyncLLMClient`'s requests still run on `LLM_LOOP` (one
  shared connection pool per process), awaited from the run's loop; a client
  per loop was not needed. Cancel requests are polled (1 s), not pushed.
  `EscalationStore.wait`, `NodeExecutor.execute_node`, `NodeToolbox.call` and
  `AgentComponent.execute` stay as blocking APIs.
- **Async client** (#263, by design, not filed): the CLI commands keep the sync `Client` (no
  `asyncio.run` wrapping). `AsyncLocalClient` still runs each use case in a
  worker thread (the use cases and store are synchronous).
- **Models** (#288/#302/#304/#305): request bodies are validated with request
  models at the API (`api.base.request_model`); use cases and clients keep
  taking the models' fields as arguments (the `Client` signature is the
  operation's, shared with the CLI and MCP), not the request models. Changed by
  #304 (same status codes): a non-object escalation action body says "The request
  is not valid" (was "Send a JSON object"); a wrongly typed field of a schedule,
  dismiss or copy body is refused with a 400 before the use case (a schedule's
  `workflow_file`/`input` type was a 422); an unknown recommendation verb is a
  404 before the responder check; `dismiss` needs `id`. Workflow definitions,
  JSON Schemas, run inputs and payload data are `Object` by design. Build
  records (`studio_builds`), jobs and leases have no model and stay documents.
  Some nested parts stay `Object` (recommendation `evidence`/`action`, run
  marks, node lessons, escalation `context`).
- **Event log** (#239/#265/#266/#286; push notifications and more streaming pages not filed, by
  decision): a run still going keeps all its events, however old; so does a
  `succeeded` run whose build stays `building` with no job left
  (`run_finished` false). SSE streams and `runs events --follow` poll the
  store (0.5 s, plus a cheap `last_seq` check) instead of an in-process
  notification; the UI does not stream on the escalation detail, workflow or
  analytics pages. A worker's maintenance runs between claims, so a long prune
  delays its next claim (not its running jobs).
- **CLI store commands** (#287; analytics help text done in #307): `assets`/`store copy` take only `--store`/`--settings`
  of the studio options (not `--assets`, `--base-url`, ...: irrelevant to them).
  `analytics` now goes through the common options: without `--store` it uses the
  default project (cwd or home `studio.json`) instead of failing, a missing
  `.json`/SQLite store in an existing directory is created (as for every command),
  and its options have no per-option help text.

**Known limits (by design)**

- TinyDB stores work within one process only; multi-process (workers, several
  Studios) needs SQLite (#237/#238/#239).
- Leases (#238/#268): expiry is wall-clock based (it decides when another
  holder may take over); fencing tokens keep scheduler launches exactly-once
  regardless. Job execution is not fenced: a worker that stalls past its job
  lease runs on until its next `renew` fails (as before). The scheduler's
  `launch` runs inside a store write transaction (preflight included). Since #284 `mark_abandoned` leaves runs with a pending job to the
  worker (the heartbeat only decides for runs without one).
- Store copies leave out `leases`, `events`, `events_seq` (#238/#239).

**Intended behaviour changes**

- #223: the CLI overview's `recommendations` counts the Inbox item (as the
  API); CLI results use the settings' analytics options.
- #230: `LocalClient.copy_assets/copy_store` don't require a settings file
  (the API answers 409 without one).
- #232: `save_workflow` via MCP stores mapping definitions as
  `json.dumps(indent=2)`; the in-process MCP server no longer closes the ctx
  per MCP session (the CLI closes the client when the server stops).
- #263: `build_server` takes an `AsyncClient` (a sync `Client` no longer
  works there); `agent-framework mcp` serves through `MCPServer.run_*_async`.
- #239: `GET /api/runs/{run_id}/events` and `GET /api/events` are new; the UI
  polls only while their stream is down.
- #265: cancel requests and build record changes log events (`run`/
  `cancel_requested`, `build`); the streams carry them, the UI refreshes on
  `build` too. New: `GET /api/event-log`, `GET /api/runs/{run_id}/event-log`,
  `Client.events/run_events`, CLI `runs events`/`events`, MCP
  `get_execution_events`.
- #268: job documents use `holder`/`expires_at`/`token` (jobs claimed under
  the old field names before an upgrade aren't re-claimed); scheduled launches
  no longer wait for the worker to start the run.
- #284: a resumed run takes over its lost attempt's escalations (no new one;
  history event `resumed`), counts its restored nodes' tokens, and doesn't run
  `on_start` hooks again; suspended runs with a pending job are not marked
  `abandoned`.
- #286: `run_events`' `finished` and the run stream's end wait for a
  `builds-workflow` run's chained build (its `build` events come last); workers
  started by `ctx.worker()` (Studio, `agent-framework worker`) prune the event
  log too, at most once an hour store-wide.
- #288: response bodies, CLI and MCP output are unchanged (same keys, values and
  order). Responses are now validated: a body that doesn't match its model is a
  500. Corrected in the OpenAPI description only (the bodies were already so):
  `SettingsView.file`, `Browse.relative`, `WorkflowSummary.node_count`,
  `AssetVersion.revision` and `Recommendation.action`/`evidence` may be null.
  `Client` methods return models instead of dicts (`models.dump` for JSON data).
- #289: nodes run as tasks on the run's loop (no thread per node). A cancelled
  run task records its open nodes failed (`WorkflowCancelledError`, "task
  cancelled") at once instead of when their thread ended; a cancel (task or
  request) no longer waits for a synchronous LLM request or hook in flight.
  Hooks, escalation handlers and tool approval handlers may be `async def`
  (awaited); sync ones run in a thread. New: `AgentComponent.execute_async`,
  `NodeExecutor.execute_node_async`, `NodeToolbox.open/call_async`,
  `MCPToolManager.resolve_async/call_async`, `EscalationStore.wait_async`,
  `llm_client.create_async`, `core/effects.py`; `NodeExecutor.cancel` takes
  `stop_nodes`; group/node callbacks may be async.
- #294: a re-claimed run no longer reruns the finished children of a group or
  loop that was running (nor finished loop iterations); checkpoint documents
  carry `path` (keyed by it; older ones by `node_id`).
- #267: `assets`/`store copy` report use-case errors as `error: ...` with
  `EXIT_CODES` (was argparse usage + exit 2; local argument checks still exit
  2); `POST /api/assets/copy` and `Client.copy_assets` take `kinds`.
