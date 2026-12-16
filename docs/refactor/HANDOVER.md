# Refactoring handover (#221)

The living handover between the agents carrying out the refactoring tracked in
#221 ([ADR 0001](../adr/0001-layered-architecture.md)). **Read this whole file
first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/refactor-221-integration`.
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
    `/openapi.json` on, `/docs` off. Pydantic request models and `RunAccepted`
    in `application/models.py`; other responses are the use cases' dicts.
  - `api/events.py` (#239): `GET /api/runs/{run_id}/events` (from the run's
    start, ends once the run finished; 404 for an unknown run) and
    `GET /api/events` (all runs, from now on) as Server-Sent Events
    (`id: <seq>`, `event: run|node|escalation`, `data: <event JSON>`,
    `retry: 1000`). Cursor: `Last-Event-ID` header, else `?after=`. Streams
    poll the store every `POLL_SECONDS` (0.5) and close after
    `STREAM_SECONDS` (30; `EventSource` reconnects and resumes); tests
    monkeypatch both.
  - `client/`: `Client` (sync `runtime_checkable` Protocol), `LocalClient(ctx)`
    and `HttpClient(base_url | http=httpx.Client)`. Method name/arguments =
    the use case's minus `ctx`, defaults = the REST API's, results = API
    bodies, errors = `application.errors` classes rebuilt from the error body
    (409 → `Conflict`). `tests/client_contract.py` runs one suite on both;
    `tests/test_client_local.py::test_every_use_case_is_on_the_protocol`
    (with `HELPERS`) keeps the protocol complete. The event log is not on
    `Client` (streams only).
  - MCP server: `mcp_server.build_server(client)`; tools call the client via
    `anyio.to_thread`, `ApplicationError` → `tool_error`.
    `agent-framework mcp [--server URL]`.
  - CLI: `interfaces/commands.py` derives one argparse command per `Client`
    method from `COMMANDS` (a new operation = one row); `--server URL` →
    `HttpClient`, else `LocalClient(AppContext.from_settings(...))`;
    `--json`; exit codes in `commands.EXIT_CODES`. `studio [--no-worker]`,
    `worker [--lease-seconds]`, `mcp`; `assets`/`store copy` keep positional
    stores (`cli._Store`).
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
  job in one transaction; `runs.execute_job` runs it (re-claimed runs start
  over under the same ID). The Studio starts a worker in its lifespan unless
  `run_worker=False`.
- **Core** (`agent_framework/core/`)
  - Engine: `WorkflowEngine.execute_async()` (async orchestration; node logic
    in a per-run thread pool; LLM I/O on the shared `LLM_LOOP` via
    `SyncLLMClient(AsyncOpenAI)`); `execute()` wraps it.
  - Status log (`status_logger.py`), escalations (`escalations.py`),
    scheduler (`schedules.Scheduler`, one leader per store via
    `leases.Lease`, collection `leases`).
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
    failed). `events_after(store, after, run_id)` reads them in `seq` order.
    Cancel requests (a flag) and build records log no event.
  - Store (`nosql_engine.py`): `TinyDBEngine` (one process) and
    `SQLiteEngine` (WAL, multi-process, `BEGIN IMMEDIATE` transactions).
    `NOT_COPIED = {"leases", "events", "events_seq"}`: store copies leave
    process state out; a copied store starts a new event sequence.
    `TinyDBEngine.refresh()` also resets each table's cached next ID (#239).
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
- #238: lease tests use real time (`lease_seconds=0.05` + sleep) and two
  `SQLiteEngine`s on one file to stand in for two processes
  (`tests/test_schedules.py`).

## Open ends

What remains after the refactoring, deduplicated, with the issue that left it.

**Not done (follow-up work)**

Tracked as sub-issues of #221: #261 per-node checkpoints (high), #262 async
node execution, #263 async client, #264 response models, #265 event log on
Client/CLI/MCP, #266 event log retention, #267 CLI parity cleanup, #268 one
lease implementation with fencing.

- **Per-node checkpoints** (#237): a re-claimed run starts over under the
  same run ID (the lost attempt's node runs are marked failed, its
  escalations cancelled). Resuming needs the engine to restore node outputs
  into the data router and skip finished nodes. A re-claimed
  `builds-workflow` run whose chained build was in progress repeats the
  conversation.
- **Fully async node execution** (#236): node logic still runs in threads;
  only orchestration and LLM I/O are async. An async `NodeExecutor` would
  await the client directly. An in-flight LLM request is not aborted on
  cancel, and cancel is the engine's per-node flag check (an in-flight node
  finishes; keeps "Cancelled by X"); workers could cancel the task instead.
- **Async client** (#230/#233/#236): `Client`, `HttpClient` and the CLI stay
  sync (no async variant). If added: `httpx.AsyncClient`, and
  `commands.run` wraps calls in `asyncio.run`.
- **Response models** (#235): only `RunAccepted` is modelled; other responses
  show as objects in OpenAPI.
- **Event log** (#239): not on the `Client` protocol, CLI or MCP (streams
  only); no retention/pruning (the log grows with runs); SSE streams poll the
  store (0.5 s, plus a cheap `last_seq` check) instead of an in-process
  notification; the global stream's `seq > after` query is not indexed on
  SQLite (only reached when `last_seq` moved). Cancel requests and build
  record changes log no event (the run's later status change does). The UI
  does not stream on the escalation detail, workflow or analytics pages.
- **`assets`/`store copy` without `--server`** (#233): their positional
  stores differ from `Client.copy_assets/copy_store` (project store).
- **`JobQueue`** keeps its own lease code, not `core.leases` (#237/#238).
- **CLI `analytics`** lets `ApplicationError` surface as a traceback
  (unchanged behaviour, #233).

**Known limits (by design)**

- TinyDB stores work within one process only; multi-process (workers, several
  Studios) needs SQLite (#237/#238/#239).
- Scheduler lease (#238): a leader that stalls longer than its lease mid-tick
  may overlap with the new leader for one schedule; the lease is wall-clock
  based. The escalation heartbeat/`mark_abandoned` (60 s) is independent of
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
- #239: `GET /api/runs/{run_id}/events` and `GET /api/events` are new; the UI
  polls only while their stream is down.
