# Refactoring handover (#221)

The living handover between the agents carrying out the refactoring tracked in
#221 ([ADR 0001](../adr/0001-layered-architecture.md)). **Read this whole file
first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/refactor-221-followups` (follow-ups #261–#268;
  the first round used `claude/refactor-221-integration`, now merged).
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
    `validation_error` (→ 400 `{"error","errors"}`), `body(Model)` OpenAPI
    helpers. Query params are `Optional[str]` parsed by hand (no 422s).
    `/openapi.json` on, `/docs` off. Pydantic request and response models in
    `application/models.py`. Since #264 every JSON route documents its
    response with `**returns(Model[, status])` (`base.returns`:
    `response_model=None` + `responses={status: {"model": Model}}`), so the
    handler's dict is still sent untouched (byte-identical bodies) while
    `/openapi.json` shows the model; `RunAccepted` stays a real
    `response_model`. Store records (`Run`, `NodeRun`, `Escalation`,
    `Schedule`, `Event`, ...) subclass `models.Record` (`extra="allow"`);
    keys not always present are optional, nested free-form data is `Object`
    (`Dict[str, Any]`). A new route needs a model: `tests/test_api_models.py`
    asserts a `$ref` schema for every non-stream route and reruns the client
    contract over HTTP through an ASGI wrapper that validates each 2xx body
    against its route's model (`scope["route"]`).
  - `api/events.py` (#239): `GET /api/runs/{run_id}/events` (from the run's
    start, ends once the run finished; 404 for an unknown run) and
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
    The operations are declared once, in the generic `protocol.Operations[R_co]`
    (`Client` = `Operations[Record]` + `close`, `AsyncClient` =
    `Operations[Awaitable[Record]]` + `async close`), and implemented once per
    transport in generic bases (`local._LocalOperations`, `http._HttpOperations`):
    sync/async classes differ only in `_call`/`_request`, `close` and the
    context manager. A new operation = one protocol method + one base method. Method name/arguments =
    the use case's minus `ctx`, defaults = the REST API's, results = API
    bodies, errors = `application.errors` classes rebuilt from the error body
    (409 → `Conflict`). `tests/client_contract.py` runs one suite on all four (async clients
    through `client_contract.synced`, an anyio blocking portal);
    `tests/test_client_local.py::test_every_use_case_is_on_the_protocol`
    (with `HELPERS`, over `vars(Operations)`) keeps the protocol complete. Event
    log (#265): `events(after=0, limit=100)` → `{"events", "next_after"}`,
    `run_events(run_id, after=0)` → `{"run_id", "events", "next_after",
    "finished"}` (`finished` read before the events, so none is missed).
  - MCP server: `mcp_server.build_server(client: AsyncClient)` (tools are
    hand-written, not derived; `get_execution_events` = `run_events`); tools await
    the client (no thread per tool call over HTTP), `ApplicationError` →
    `tool_error`. `agent-framework mcp [--server URL]` builds an
    `AsyncLocalClient`/`AsyncHttpClient` and runs `run_stdio_async` /
    `run_streamable_http_async` in one `anyio.run`, closing the client on
    that loop.
  - CLI: `interfaces/commands.py` derives one argparse command per `Client`
    method from `COMMANDS` (a new operation = one row); `--server URL` →
    `HttpClient`, else `LocalClient(AppContext.from_settings(...))`;
    `runs events RUN_ID [--after] [--follow]` (`commands._follow` polls
    `run_events` every 0.5 s, one line or JSON line per event, until
    `finished`), `events [--after] [--limit]`;
    `--json`; exit codes in `commands.EXIT_CODES`. `studio [--no-worker]`,
    `worker [--lease-seconds]`, `mcp`. Since #267 `assets import|export` and
    `store copy` call `Client.copy_assets/copy_store` too: on a positional store
    a `LocalClient(cli._Store(store))` (store only, no settings, paths relative
    to the cwd), with `--server` (instead of the store) an `HttpClient` on the
    server's store (paths on the server). `Client.copy_assets` takes `kinds`
    (only the kinds given are imported). All four plus `analytics` print an
    `ApplicationError` via `commands.fail` (`error: ...`, `EXIT_CODES`).
  - UI (`studio/static/app.js`): pages poll at their interval; the run page
    (`api/runs/<id>/events`), run list and Inbox (`api/events`) open an
    `EventSource` after the first load and refresh (debounced 100 ms) on each
    event; polling stops while the stream is connected and takes over on
    `onerror` / without `EventSource`; the stream closes when the page stops
    updating (finished run) or on navigation.
- **Application** (`agent_framework/application/`): every operation is a plain
  function `op(ctx, ...) -> dict` in an area module (`analytics`, `assets`,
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
    wraps it). No thread pool on this path (#262): each node's (still
    synchronous) logic runs in a daemon thread of its own (`_in_thread`); top-level
    nodes and the members of nested parallel groups are asyncio tasks on the
    run's loop (`_run_parallel_group`; the group's node thread waits via
    `run_coroutine_threadsafe`), bounded by `max_parallel`. LLM I/O runs on the
    shared `LLM_LOOP` via `SyncLLMClient(AsyncOpenAI)`, MCP calls on the run's
    MCP loop; node threads wait for both in the run's `llm_client.RequestScope`
    (`NodeExecutor.requests`, set as the `request_scope` contextvar; also the
    nested group waits). `NodeExecutor.cancel(by)` aborts the scope: in-flight
    requests are cancelled and their waiters raise `WorkflowCancelledError`
    (not wrapped in `LLMError`). Cancel triggers: the run's task is cancelled
    (worker lost the job → "task cancelled") or a cancel request, polled by the
    engine every `CANCEL_POLL_SECONDS` (1 s) during strategy execution
    (`_watching_cancel_requests`) → run ends "Cancelled by X".
  - Checkpoints (`checkpoints.py`, #261): with `checkpoints=CheckpointStore(store)`
    (the Studio passes one for real runs, not preflight) the engine saves,
    after each finished **top-level** node (also graceful failures), `{run_id,
    node_id, result, outputs}` in collection `run_checkpoints` (`outputs` = the
    data-router outputs of the node and its descendants). On execution under
    the same run ID it loads them (`_restore_checkpoints`), and
    `_run_top_level_node` returns a restored result (outputs back into the
    router, no node record) instead of executing; strategies are unchanged.
    Cleared when the run finishes, not when its task is cancelled (a worker
    that lost its job). All in the engine's `# checkpoints` section plus the
    `_run_top_level_node` wrapper (node execution itself is
    `_execute_top_level_node_async`). Resume decisions: a node that was running,
    a suspended human node included, restarts (`_forget_lost_attempt` fails its
    record and cancels its escalation; a new escalation opens); a container
    restarts as a whole. A `builds-workflow` run whose conversation finished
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
    `events_after(store, after, run_id)` reads them in `seq` order.
    Retention (#266): `prune_events(store, before, keep)` deletes events with
    `at` < `before` per run ID unless `keep(run_id)`; the `events_seq` counter
    is untouched, so numbering and cursors go on. `application.events.
    prune_events(ctx, days=None)` (setting `event_retention_days`, default
    `EVENT_RETENTION_DAYS` 30) keeps runs not in `FINISHED`; it is the
    `maintenance` of the Studio's `Scheduler`, which the leader calls on a tick
    at most every `maintenance_seconds` (3600; errors logged).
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
  quick dry run in tests copy `examples/workflows/single_task_summary.json`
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

- #264: to see which response shapes the tests really produce, wrap
  `fastapi.routing.run_endpoint_function` in a throwaway pytest plugin
  (`-p`, on `PYTHONPATH`) and record `dependant.call.__name__` → keys/types.
  `test_api.py` counts 38 routes; a model-less JSON route fails
  `test_api_models.py`.
- #267: CLI tests against a server: monkeypatch `interfaces.client.HttpClient`
  with `lambda url: real(http=TestClient(app))` (`test_cli._serve`); the CLI
  imports it at call time.

## Open ends

What remains after the refactoring, deduplicated, with the issue that left it.

**Not done (follow-up work)** — triaged after round 2 into #284–#289.

- **Checkpoint limits** (#261, → #284): only top-level nodes are checkpointed (a
  container that was running restarts with all its children); the token
  budget's `tokens_used` doesn't count restored nodes; `on_start` hooks run
  again on resume; a suspended human node gets a new escalation (an answer
  given to the cancelled one is lost). The escalation heartbeat /
  `mark_abandoned` (60 s) was left independent of the job lease: with the
  default 30 s lease a re-claimed suspended run resumes first; with
  `--lease-seconds` > 60 `mark_abandoned` may win (run `abandoned`, not resumed).
- **Node logic still synchronous** (#262, done incrementally; → #285 cancel, #289 async): `NodeExecutor`
  and `AgentComponent` are sync code in a thread per node; LLM requests are
  not awaited on the run's loop but on `LLM_LOOP` (an `AsyncOpenAI` client's
  connection pool is bound to one loop). A fully async `NodeExecutor` (2.4k
  lines plus `AgentComponent`, hooks, human waits, retry backoff) remains.
  Not abortable on cancel: requests of sync LLM clients, retry backoff sleeps,
  hooks; an aborted node's thread is abandoned (daemon) and may still record
  its node status. Cancel requests are polled (1 s), not pushed.
- **Async client** (#263, by design, not filed): the CLI commands keep the sync `Client` (no
  `asyncio.run` wrapping). `AsyncLocalClient` still runs each use case in a
  worker thread (the use cases and store are synchronous).
- **Response models** (#264, → #288): documentation only (not enforced at runtime);
  nested items (run nodes, workflow definitions, analytics rows, build
  records, ...) are free-form objects. The validating contract rerun covers 33
  of 36 JSON routes: not `POST /api/builds`, `POST /api/runs/{id}/cancel`,
  `GET /api/assets/{kind}/history/{path}`.
- **Event log** (#239/#265/#266, → #286; push notifications and more streaming pages not filed): retention runs only where a Studio's
  scheduler runs (`schedule_interval_seconds` set); `agent-framework worker`
  alone doesn't prune. A run still going keeps all its events, however old.
  Not done from #266 (optional there): SSE streams and `runs events --follow`
  poll the store (0.5 s, plus a cheap `last_seq` check) instead of an
  in-process notification; the UI does not stream on the escalation detail,
  workflow or analytics pages. `run_events`' `finished` (and the run stream's
  end) follows the run status: a `builds-workflow` run's chained build events
  come after it. `events` reads all events after `after` before applying
  `limit`.
- **CLI store commands** (#267, → #287): `assets`/`store copy` work on a positional
  store or `--server`, not on the project of `--settings`/`--store` like the
  other commands (their `--workflows/--schemas/--prompts` would clash with
  the studio options). `analytics` keeps its own options (not `COMMANDS`).

**Known limits (by design)**

- TinyDB stores work within one process only; multi-process (workers, several
  Studios) needs SQLite (#237/#238/#239).
- Leases (#238/#268): expiry is wall-clock based (it decides when another
  holder may take over); fencing tokens keep scheduler launches exactly-once
  regardless. Job execution is not fenced: a worker that stalls past its job
  lease runs on until its next `renew` fails (as before). The scheduler's
  `launch` runs inside a store write transaction (preflight included). The escalation heartbeat/`mark_abandoned` (60 s) is independent of
  the job lease (#237).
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
- #267: `assets`/`store copy` report use-case errors as `error: ...` with
  `EXIT_CODES` (was argparse usage + exit 2; local argument checks still exit
  2); `POST /api/assets/copy` and `Client.copy_assets` take `kinds`.
