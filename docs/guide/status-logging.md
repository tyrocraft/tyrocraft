# Workflow Status Logging

A `WorkflowStatusLogger` records the status of every run and every node execution, including nodes run inside groups, loops, switches and conditionals.

```python
from tyrocraft.core import TinyDBEngine, WorkflowEngine, WorkflowStatusLogger

status = WorkflowStatusLogger(store=TinyDBEngine("./data/workflow_status.json"))
engine = WorkflowEngine(llm_client=llm_client, status_logger=status)

result = engine.execute(workflow, workflow_input)
run = status.get_run(result.metadata["run_id"])   # the run plus its node executions
for node in run.nodes:
    print(node.node_id, node.status, node.duration_ms, node.model)

# Run history, most recent first
failed = status.query(workflow_id="feedback_pipeline", status="failed", since="2026-01-01")
```

- **Two outputs per event.** Each event is stored as a document through a `NoSQLEngine`. The default store is in-memory TinyDB; pass a file-backed store (`open_store(path)`, see [Choosing a store](stores.md), or another `NoSQLEngine` implementation) to keep the history. Each event is also emitted as a Python `logging` record on the `tyrocraft.status` logger, with the stored document in `record.status_event`.
- **Log levels.** Run start and success are `INFO`, node start is `DEBUG`, a skipped node is `WARNING`, and failures are `ERROR`.
- **Run documents** (`workflow_runs`) hold: `run_id`, `workflow_id`, `workflow_name`, `version`, `tags`, `dry_run` (`true`, only on runs tagged `dry-run`), `status` (`running`, `succeeded` or `failed`; with [human nodes](human-in-the-loop.md) also `suspended`, `cancelled` or `abandoned`), `started_at`, `finished_at`, `duration_ms`, `nodes_executed`, `nodes_failed` and `error`.
- **Node documents** (`workflow_node_runs`) hold: `run_id`, `node_id`, `node_type`, `status` (also `skipped`, and `waiting` while a human node waits), `parent_node_id` (the container that ran the node), `loop_iteration` (0-based, for the nearest enclosing loop), timings, `attempts`, `error`/`error_type`, `error_cause` (the error a node failure started with, e.g. `InputValidationError` when the node's input failed its schema or `DataRoutingError` when its input mapping could not be resolved; `error_type` is then `NodeExecutionError`), `model`, `endpoint_host`, `total_tokens`, `tool_calls` and, for a task node that produced an output, its `confidence` and `requires_human_review`.
- **Tool call documents** (`workflow_tool_calls`, via `status.get_tool_calls(run_id)`) hold one record per [MCP tool](mcp.md#mcp-tools) call: `node_run_id`, `node_id`, `server`, `tool`, `status` (`succeeded`, `failed` or `denied`), `error_type` (`timeout`, with the limit as `timeout_seconds`; `tool_error`: the tool's own; `ToolConnectionError`, `invalid_arguments` or `not_approved`), `side_effects` (`false` only if `mcp.json` says so or the server marks the tool as read-only; missing if it isn't known), `duration_ms`, `argument_chars` and `result_chars`. They never hold the arguments or results.
- **Metadata only, unless you capture payloads.** By default records never contain workflow input, node inputs or node outputs. With `WorkflowStatusLogger(capture_payloads=True)` the logger also records the workflow input and output and each node execution's input (a task node's, after `input_mapping`) and output, per loop iteration, in a separate `workflow_payloads` collection (`status.get_payloads(run_id, node_run_id=None)`):
  - **Redaction.** Values of keys named in `redact_keys` are stored as `"[redacted]"`, case-insensitively and at any depth (default: `password`, `secret`, `token`, `api_key`, `apikey`, `authorization`, `access_token`, `refresh_token`, `private_key`, `credential`, `credentials`).
  - **Size.** A payload over `max_payload_bytes` of JSON (default 1 MB) is stored truncated: `truncated` is true, `preview` holds its start and `size_bytes` its full size.
  - **Retention.** Payloads stay until `status.purge_payloads(before=..., run_id=...)` deletes them; run, node and tool call records stay.

```python
status = WorkflowStatusLogger(store=TinyDBEngine("./data/workflow_status.json"), capture_payloads=True)
status.purge_payloads(before="2026-12-01")   # or run_id=...
```
- **Asset versions (provenance).** Each run document also holds `assets`: the `kind`, `path`, `hash`, `revision` and `source` of the workflow definition and of every schema and prompt it references (transitively, through `$ref`), as resolved when the run starts. Their content is kept in the `asset_snapshots` collection, once per hash, so `status.snapshot(hash)` returns exactly what a run used even after the files or [stored assets](project-assets.md) change. Turn it off with `WorkflowStatusLogger(record_assets=False)`.
- **Last LLM request (analytics).** Each task node execution's record also says what its last LLM request was built from, failed ones included: `llm_parameters` as sent (model, temperature, `max_tokens` after the token budget, ...), `max_tokens_configured` when the integer `token_budget` lowered `max_tokens` (the value before, `null` if none was set; absent when not capped), `llm_attempts` (attempts 1–3 use simple, enhanced and full schema guidance, 4+ a correction prompt), `correction_errors` (the previous response's validation errors, which the prompt quotes from attempt 2 on), `validation_errors` (those of the last response; empty when it was valid), `system_prompt_hash` (the node's resolved system prompt, before constraints, lessons and reviewer note) and `tools` (`server`, `tool` and `hash` of each MCP tool definition the model was offered, never call arguments or results). Tool definitions are kept in `asset_snapshots` once per hash (with `record_assets`); the prompt's content only with `capture_payloads=True`, since resolved `${...}` references can put upstream data in it. A retried node keeps the request of its last attempt. Group node executions by these fields to see, for example, whether a node degrades as its lessons grow or `max_tokens` is capped, or whether a model swap with otherwise equal parameters changes attempts and failures.
- **Log records in the store.** To keep the log with the runs, add a `StoreLogHandler` to any logger. Each record is stored in `log_records` with `seq` (the order they were stored in), `logged_at`, `level`, `logger`, `message`, `module`, `line`, `exception` (the traceback), and the `run_id` and `node_run_id` it was logged in (set while `engine.execute` runs, including in parallel nodes). The Studio shows a run's records on its page, with a level filter (**DEBUG and above** … **CRITICAL**, remembered in the browser).

```python
from tyrocraft.core import StoreLogHandler

handler = StoreLogHandler(store, level=logging.INFO)    # the status store: one database for everything
logging.getLogger("tyrocraft").addHandler(handler)  # and/or your own loggers
handler.records(run_id=result.metadata["run_id"], level="warning")
```
- **The Studio and workers log by themselves.** `tyrocraft studio`, `tyrocraft worker` and `create_app()` store everything their process logs, inside and outside runs, through a `QueuedLogHandler` (a `StoreLogHandler` that writes in batches from its own thread, so logging never waits for the store):
  - **What.** The framework's loggers from the `log_level` [project setting](studio.md) up (default `INFO`; `OFF` stores nothing). Every other logger, your own included, from `WARNING` up; at `DEBUG` everything (but uvicorn's access log). Runs your own engine executes in the same process are left out: add a `StoreLogHandler` for them.
  - **Studio actions** are `INFO` records: a workflow saved, settings changed (the names of the fields, never values), a schedule created, changed or deleted, assets or the store copied, and an Inbox item claimed, released or answered (with who, linked to its run).
  - **Terminal.** The two commands show the same level on stderr (warnings and errors with `OFF`). An application that configured logging itself (handlers on the root logger) keeps its own output; `create_app()` without any shows warnings and errors.
  - **Retention.** Records older than `log_retention_days` (project setting, default 30) are deleted hourly, also those of runs still going. Records of a `StoreLogHandler` you added in the same store are too.
- **Records are models.** The stores read and write the Pydantic models of `tyrocraft.core.records` (`RunRecord`, `RunNode`, `Payload`, `ToolCall`, `Escalation`, `Schedule`, `Event`, ...). There is no ORM: a document validates into its model when read (keys the model doesn't list included), and `dump(model)` gives back the stored document.
- **Never breaks a workflow.** A failing store or logger is reported as a warning; the workflow still runs. `result.metadata["run_id"]` is set for every run, with or without a status logger.
