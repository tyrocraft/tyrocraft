# Performance handover

The living handover between the tasks of the performance umbrella: scope, status and lessons learned. **Read this whole file first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/perf-integration`. Each task has its own branch `claude/perf-<n>-<topic>`, created from the latest integration branch, and a PR **into the integration branch**, never into `main`.
- **Strictly sequential**, in the order of the status table.
- **Gate.** `scripts/ci_local.sh` must exit 0; post `.ci_local.md` as a PR comment (see `CLAUDE.md`), then squash-merge:
  `gh api -X PUT repos/mn567250/agent-framework/pulls/<PR>/merge -f merge_method=squash`.
- **Never lose work.** Commit and push after every step.
- **Token efficiency.** Targeted `grep` and partial reads; while iterating, only the relevant tests.
- **Stay in scope.** Results and API responses stay the same unless the task says otherwise. Every task has a test that fails without it, by counting work or checking order, not by asserting wall-clock limits.

## Status

| # | Task | Status | PR |
|---|---|---|---|
| 1 | SQLite: `$in` uses the field's index | done | #398 |
| 2 | Share resolved schemas between engines | done | #399 |
| 3 | Check each JSON Schema once | done | #400 |
| 4 | DAG scheduler: start a node once its dependencies are done | done | #401 |
| 5 | Synchronous LLM clients: threads follow `max_parallel` | done | #402 |
| 6 | Studio reads don't take SQLite's write lock | done | #403 |
| 7 | Run lists: apply the limit in the store query | done | #404 |
| 8 | Run page: don't load the nodes' payload data | done | #405 |

## Tasks

Numbers: 4 cores, Python 3.11, simulated LLM.

1. `nosql_engine._condition` turns `$in` into a chain of `OR`s, and `ORDER BY id` makes SQLite prefer the collection index. `refresh_recommendations` (after every real run) took 1.1 s with 5,000 stored runs; `IN (...)` with `ORDER BY +id` took 41 ms. Same matches as `TinyDBEngine` (bool, number, None, mixed lists).
2. Every job builds a `WorkflowEngine` with a new `SchemaLoader` (`application/runs.py: engine`), which resolves `workflow_definition_schema` again: 174 loads of 8 files, about 50 ms a run. Loaders are fresh on purpose (files and stored assets may change), so reuse must notice changed content.
3. `Draft7Validator.check_schema` runs for the same schemas on every node and run (`agent_component`, `workflow_validator`, `schema_loader`): about 10 of the 21 ms left after task 2. Remember valid schemas by content, bounded.
4. `WorkflowEngine._execute_parallel` collects a whole wave before it schedules again: 4.1 s where the critical path is 2.2 s. Keep: `max_parallel`, `parallel_candidate` order, token budget, timeout, cancellation, "in-flight nodes finish after a critical failure".
5. `llm_client.create_async` runs a synchronous client in asyncio's default pool (CPU count + 4 threads), shared with store writes: 40 parallel nodes ran 8 at a time.
6. `AppContext.status()` wraps reads in the run store's `transaction()`, on SQLite `BEGIN IMMEDIATE`: writers wait for readers. Only TinyDB needs it (half-written files).
7. `WorkflowStatusLogger.query(limit=...)` loads every run, and `list_runs` loads all of them again for the workflow IDs.
8. `application/runs.get_run` loads every payload of the run; the nodes only show `kind`, `size_bytes` and `truncated`.

## Open ends

Measured or seen, not part of this umbrella:

- Tool calls of one model message and `for_each` iterations run one after another (`agent_component._tool_steps`, `node_executor._execute_loop_node`). In parallel only for tools without side effects, and for loops only as an option: iterations share the current item.
- `Worker(max_jobs=...)` has no option on the command line; a worker takes any number of runs at a time.
- **The next limit is SQLite's single writer.** Through a worker, a 6-node run makes about 57 commits and 50 updates; about 70% of a run's time without model latency is spent in SQLite. So one worker does about 20 dry runs a second and four do no more (before task 2 and 3: 7.5 and 15.7). Fewer, larger transactions would raise it, but weaken crash recovery (events, checkpoints). Runs that wait for a model are far from this limit.
- Input is sent to the model as indented JSON, 6–25% more characters than compact JSON in the bundled examples; the effect on answers is not measured.

## Lessons learned

- `ci_local.sh` takes about 6 minutes serially, nearly all of it pytest.
- **#1.** `$in` lists are passed as one JSON parameter (`json_each`), so long lists work too (over 1,000 values used to raise "Expression tree is too large"). 1,100 → 33 ms with 5,000 runs. To test an index: trace the SQL with `engine._conn.set_trace_callback`, then `EXPLAIN QUERY PLAN` it; an index exists only after the write that follows the first query.
- **#2.** Loaders share resolved schemas in `schema_loader._shared` (pickled: each loader gets its own copy), checked against the content hash of every referenced file. A run with a new engine: 71 → 17 ms.
- Don't spread the test files over processes with `pytest-xdist`: tests rely on the order (`test_application_logs` on log handlers) and on timing (`test_page_layouts` runs a browser). Fixed alphabetical parts work: up to `test_status_logger`, `test_studio`, the rest. If a part fails, the serial `ci_local.sh` decides. Merge only if `.ci_local.md` shows five ✅ for the current commit: PR #398 was merged too early by a script that did not stop on ❌ (checked and green afterwards).
- **#3.** `schema_validator.check_schema` replaces `Draft7Validator.check_schema`; use it for new code too.
- **#4.** Conditions, switches and loops may read outputs of nodes they do not depend on (validation does not check them); only the waves had ordered those. `_undeclared_reads` keeps that order. Tests control the order with `GatedClient` (a request is answered once another node asked), not with sleeps.
- **#5.** Requests of synchronous clients wait in `llm_client._REQUEST_THREADS` (up to 256 threads, started on demand). Hooks, node functions and store work still use asyncio's default threads (CPU count + 4): many long blocking node functions at once would queue there.
- **#6.** `AppContext.status()` reads in `NoSQLEngine.snapshot()`: a WAL read transaction on SQLite; `None` (TinyDB, custom engines) means the writer's lock is held as before. Its engine is opened anew each time and never writes, so fields only it queries get no index (indexes are created by the instance that queried them, at its next write).
- New store features must not add abstract methods or arguments to `NoSQLEngine`: users have their own engines. Give the base class a default built on `find`, and override it in `SQLiteEngine`.
- Two browser tests were flaky on `main` too, fixed in #407. The screenshots shared one browser context, so the draft stored by the `editor` shot could show up on the `new-workflow` page: each shot has its own now. `test_page_layouts` took a long log message, cut to one line on purpose, for a cut-off button; any late log record of an earlier test could cause that. To find such a cause, force the order or the input instead of repeating the test.
- **#7.** `NoSQLEngine.find_latest` and `distinct` (defaults on `find`, SQL in `SQLiteEngine`). `list_runs(limit=20)` with 5,000 runs: 142 → 14 ms, peak 18.7 → 0.1 MB. Still loading every run: `analytics.analytics_overview` and `analytics._runs`.
- **#8.** `NoSQLEngine.find_without` leaves large fields in the store. A run page with 9 MB of node payloads peaks at 0.5 instead of 9.9 MB.
- Maintenance calls `NoSQLEngine.optimize()` (`ANALYZE` on SQLite, #408), so SQLite knows which index finds least: one run's events, 50 → 0.5 ms with 50,000 events. Statistics change the plan of every query: alone, they made the polled "new events" query 200 times slower (it read the collection in ID order), hence `ORDER BY +id` for ranges too. Measure all frequent queries, not only the one to fix.
