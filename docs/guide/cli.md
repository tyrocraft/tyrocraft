# Command Line

Every operation of the Studio API and the MCP server is an `agent-framework` command. By default a command works in-process on the project the [Workflow Studio](studio.md) flags choose (`--settings`, `--store`, `--workflows`, `--base-url`, ...); with `--server URL` it calls a running Studio instead. Results print as text (lists as tables); `--json` prints the API's JSON body.

The project options, which choose the project (or a running Studio) to work on; the command table says which of them each command takes:

<!-- BEGIN GENERATED: cli-options -->
| Option | Does |
|---|---|
| `--store STORE` | Status store a WorkflowStatusLogger writes to: a TinyDB .json file, or SQLite (a .sqlite file or sqlite:///path), created if missing; default: the settings' store |
| `--workflows WORKFLOWS` | Directory with your workflow definitions (as the next two, it implies --assets files) |
| `--schemas DIR` | Your schema directory, searched before the bundled schemas (repeatable) |
| `--prompts DIR` | Your prompt directory, searched before the bundled prompts (repeatable) |
| `--assets {files,store}` | Where your workflows, schemas and prompts live: 'files' (the directories above) or 'store' (in --store, every save a new version); default: the settings', else files |
| `--base-url URL` | OpenAI-compatible endpoint for runs started in the studio (API key: the variable api_key_env names in the settings, OPENAI_API_KEY by default); without it only dry runs and workflows without task nodes can be started |
| `--model MODEL` | Model for task nodes that choose none (the engine's default_model) |
| `--mcp FILE` | mcp.json with the MCP servers runs started in the studio may use, beside the bundled ones; calls to side-effecting tools wait for approval in the Inbox |
| `--model-registry FILE` | Model registry (see populate_model_registry.py) the workflow builder chooses models from, with those --base-url serves; without either, only --model, assumed to call no tools |
| `--settings FILE` | Settings file the Settings page edits (default: studio.json beside --store, else in the current directory, else ~/.agent-framework/studio.json, created with a SQLite store that keeps the assets too); the flags above override it until the next save there |
| `--server URL` | Call a running studio at URL (e.g. http://127.0.0.1:8765) instead of working in-process; the studio options are then ignored |
| `--json` | Print the API's JSON body |
<!-- END GENERATED: cli-options -->

The commands, with their own arguments (`agent-framework COMMAND --help` prints the same help). A client command's text is its operation's docstring, with the Studio API endpoint it calls:

<!-- BEGIN GENERATED: cli-commands -->
| Command | Arguments | Project options | Does |
|---|---|---|---|
| `agent-framework studio` | `--host HOST` `--port PORT` `--allowed-host NAME` `--no-worker` | all but `--server`, `--json` | Serve the Workflow Studio, a web view of workflows and their runs |
| `agent-framework worker` | `--lease-seconds LEASE_SECONDS` `--max-jobs N` | all but `--server`, `--json` | Execute queued runs of the studio's store (SQLite to share it between processes) |
| `agent-framework mcp` | `--http` `--host HOST` `--port PORT` `--allowed-host NAME` `--no-worker` `--no-token` | all but `--json` | Serve the framework as an MCP server (stdio): list, build, save, validate and run workflows, with the studio's settings, store and runs |
| `agent-framework assets import` | `[store]` `--author AUTHOR` `--dry-run` | all but `--assets`, `--base-url`, `--model`, `--mcp`, `--model-registry`, `--json` | Save the files of the directories given in the store, as new versions |
| `agent-framework assets export` | `[store]` `directory` `--dry-run` | `--store`, `--settings`, `--server` | Write the latest version of every stored asset to DIR/workflows, DIR/schemas and DIR/prompts (replacing files of the same path) |
| `agent-framework store copy` | `[source]` `target` `--dry-run` | `--store`, `--settings`, `--server` | Copy everything (runs, Inbox items, logs, assets with every revision, ...) to an empty store, e.g. from TinyDB to SQLite; the source is left as it is |
| `agent-framework workflows list` |  | all | GET /api/workflows: the workflow catalog. |
| `agent-framework workflows get` | `file` | all | GET /api/workflows/{file}: one workflow's description. Raises NotFound. |
| `agent-framework workflows validate` | `JSON` | all | POST /api/validate: {"valid", "errors", ...} of a workflow definition. |
| `agent-framework workflows save` | `file` `FILE` `--replaces REPLACES` `--author AUTHOR` | all | POST /api/workflows/{file}: save a valid workflow (JSON text kept verbatim, or an object). replaces: overwrite the file, if this is still its content_version; author: recorded with a store revision. Raises BadRequest, NotFound, Invalid, Conflict. |
| `agent-framework workflows history` | `kind` `path` | all | GET /api/assets/{kind}/history/{path}: every stored version. Raises NotFound, BadRequest. |
| `agent-framework workflows export` | `file` `--mode MODE` | all | GET /api/workflows/{file}/export: a workflow file to download, as stored or self-contained (schema and prompt references inlined), or a diagram: bpmn (with the self-contained definition, to import anywhere) or bpmn_diagram. Raises NotFound, BadRequest, Invalid (references that resolve to nothing). |
| `agent-framework schemas list` |  | all | GET /api/schemas: every schema, and where it's used. |
| `agent-framework schemas get` | `name` | all | GET /api/schemas/{name}: one schema. Raises NotFound. |
| `agent-framework runs list` | `--workflow-id WORKFLOW_ID` `--status STATUS` `--limit LIMIT` `--finished-after FINISHED_AFTER` | all | GET /api/runs: {"runs", "workflow_ids"}, most recent first (finished_after: only runs that ended after this UTC ISO time). |
| `agent-framework runs get` | `run_id` `--output-only` | all | GET /api/runs/{run_id}: a run with its nodes. Raises NotFound. |
| `agent-framework runs node` | `run_id` `node_run_id` | all | GET /api/runs/{run_id}/nodes/{node_run_id}. Raises NotFound. |
| `agent-framework runs start` | `file` `--input JSON` `--dry-run` `--idempotency-key IDEMPOTENCY_KEY` `--started-by STARTED_BY` `--wait` `--output-only` | all | POST /api/runs: {"run_id"} of a run started in the background; the one started before (repeated) with an idempotency_key that was used already. Raises Unavailable, NotFound, Invalid, Conflict (the key was used for something else). |
| `agent-framework runs resume` | `run_id` `--file FILE` `--from-node FROM_NODE` `--idempotency-key IDEMPOTENCY_KEY` `--wait` `--output-only` | all | POST /api/runs/{run_id}/resume: {"run_id", "resumed_from", "warnings"} of a new run that goes on where a failed, cancelled or abandoned one ended, with the workflow it ran or a changed version of it (a listed file); from_node (one of the plan's from_nodes) and everything after it run again. Raises NotFound, Conflict, Unavailable, Invalid. |
| `agent-framework runs resume-plan` | `run_id` `--file FILE` `--from-node FROM_NODE` | all | GET /api/runs/{run_id}/resume: what resume_run would reuse and run again, and the workflow files (files) and earlier nodes (from_nodes) it can go on with. Raises NotFound, Conflict, Invalid. |
| `agent-framework runs cancel` | `run_id` `--responder RESPONDER` | all | POST /api/runs/{run_id}/cancel. Raises NotFound, Conflict, Invalid. |
| `agent-framework runs events` | `run_id` `--after AFTER` `--follow` | all | GET /api/runs/{run_id}/event-log: the run's events after after: {"run_id", "events", "next_after", "finished"}. Raises NotFound. |
| `agent-framework events` | `--after AFTER` `--limit LIMIT` | all | GET /api/event-log: every run's events after after, oldest first, at most limit: {"events", "next_after"} (the next page's after). |
| `agent-framework logs` | `--before BEFORE` `--after AFTER` `--level LEVEL` `--source SOURCE` `--workflow-id WORKFLOW_ID` `--q Q` `--limit LIMIT` | all | GET /api/logs: the latest log records, or those before or after a cursor, oldest first, at most limit (up to 200): from level up, written in runs or outside them (source process), of a workflow's runs, containing q. |
| `agent-framework build` | `JSON` `--dry-run` `--without-model` `--idempotency-key IDEMPOTENCY_KEY` `--started-by STARTED_BY` `--wait` `--output-only` | all | POST /api/builds: {"run_id"} of a build from a clarified task. without_model: it fails unless the workflow can run without a model. idempotency_key: as for start_run. Raises Unavailable, Invalid. |
| `agent-framework bpmn read` | `FILE` `--calls JSON` | all | POST /api/bpmn: the steps a workflow built from a BPMN file will have, and what it will lack. calls: the workflow file that a call activity runs, by its ID (None: leave it out), if not the offered one with the called ID. Raises Invalid. |
| `agent-framework bpmn build` | `FILE` `--leave-out` `--clarify` `--dry-run` `--without-model` `--calls JSON` `--wait` `--output-only` | all | POST /api/bpmn/builds: {"run_id"} of a build from a BPMN file, which must have no elements that can't be converted unless leave_out. clarify asks for what the file leaves open in a conversation first. without_model: it fails unless the workflow can run without a model. calls: as for read_bpmn. Raises Unavailable, Invalid. |
| `agent-framework escalations list` | `--status STATUS` `--run-id RUN_ID` `--claimed-by CLAIMED_BY` `--unclaimed` `--limit LIMIT` | all | GET /api/escalations: {"escalations", "open_count"}. |
| `agent-framework escalations get` | `escalation_id` | all | GET /api/escalations/{id}: with events, run and graph. Raises NotFound. |
| `agent-framework escalations claim` | `escalation_id` `--responder RESPONDER` | all | POST /api/escalations/{id}/{verb}: claim, release or resolve. Raises NotFound, Invalid, Conflict. |
| `agent-framework escalations release` | `escalation_id` `--responder RESPONDER` | all | POST /api/escalations/{id}/{verb}: claim, release or resolve. Raises NotFound, Invalid, Conflict. |
| `agent-framework escalations resolve` | `escalation_id` `--responder RESPONDER` `--action ACTION` `--response JSON` `--idempotency-key IDEMPOTENCY_KEY` | all | POST /api/escalations/{id}/{verb}: claim, release or resolve. Raises NotFound, Invalid, Conflict. |
| `agent-framework schedules list` |  | all | GET /api/schedules: every schedule and the default time zone. |
| `agent-framework schedules get` | `schedule_id` | all | GET /api/schedules/{id}. Raises NotFound. |
| `agent-framework schedules create` | `JSON` | all | POST /api/schedules. Raises BadRequest, Invalid. |
| `agent-framework schedules update` | `schedule_id` `JSON` | all | PUT /api/schedules/{id}. Raises BadRequest, NotFound, Invalid. |
| `agent-framework schedules delete` | `schedule_id` | all | DELETE /api/schedules/{id}. Raises NotFound. |
| `agent-framework schedules check` | `file` `cron` `--timezone TIMEZONE` | all | GET /api/schedules/check: the interval check, for a form's hint. |
| `agent-framework settings get` |  | all | GET /api/settings: the settings, where they come from, their problems. |
| `agent-framework settings set` | `JSON` | all | PUT /api/settings: check, write and apply the whole settings object. Raises Conflict (no settings file), Invalid (per-field errors). |
| `agent-framework recommendations list` | `--status STATUS` | all | GET /api/recommendations: Inbox items (status: comma-separated). |
| `agent-framework recommendations propose` | `workflow_id` `node_id` `kind` `change` `reason` `proposed_by` `--system-prompt SYSTEM_PROMPT` | all | POST /api/recommendations/{id}: recommend a change of a node's system prompt or output schema. Raises Invalid, NotFound, Conflict. |
| `agent-framework recommendations acknowledge` | `workflow_id` `--responder RESPONDER` | all | POST /api/recommendations/{id}/acknowledge. Raises Invalid, NotFound. |
| `agent-framework recommendations accept` | `workflow_id` `recommendation_id` `--responder RESPONDER` `--value VALUE` | all | POST /api/recommendations/{id}/accept: the change was made. Raises Invalid, NotFound. |
| `agent-framework recommendations dismiss` | `workflow_id` `recommendation_id` `--responder RESPONDER` `--value VALUE` | all | POST /api/recommendations/{id}/dismiss. Raises Invalid, NotFound. |
| `agent-framework recommendations apply` | `workflow_id` `recommendation_id` `prompt_file` `--responder RESPONDER` `--nodes JSON` `--overwrite` | all | POST /api/recommendations/{id}/apply: save a recommended prompt in the asset store and use it in the nodes that have the old one. Raises Invalid, NotFound, BadRequest, Conflict. |
| `agent-framework decisions` | `--workflow-id WORKFLOW_ID` `--limit LIMIT` | all | GET /api/decisions: what people decided on lessons and recommendations, and the acceptance rates. |
| `agent-framework show-again` | `workflow_id` `about` `kind` `source` `--responder RESPONDER` | all | POST /api/decisions/show-again: show the held back suggestions of a source in the Inbox again (about, kind and source as the acceptance rates have them). Raises Invalid, Conflict. |
| `agent-framework improvement targets` | `--scope SCOPE` `--limit LIMIT` | all | GET /api/improvement/targets: the workflows (scope nodes: the nodes several workflows use) with something to improve since their last review, the weakest first. Raises BadRequest. |
| `agent-framework improvement evidence` | `target_id` | all | GET /api/improvement/targets/{id}: what is known about its nodes, without data of the runs. Raises NotFound. |
| `agent-framework improvement review` | `target_id` `summary` | all | POST /api/improvement/targets/{id}/review: it was reviewed, and is listed again once there is something new. Raises NotFound, Invalid. |
| `agent-framework lessons list` | `--workflow-id WORKFLOW_ID` `--status STATUS` | all | GET /api/lessons: what nodes learned (status: active, proposed, rejected or waiting for a person). Raises BadRequest. |
| `agent-framework lessons propose` | `run_id` `node_id` `lesson` `proposed_by` | all | POST /api/lessons: propose a lesson for a task node, from what it did in a run, for a person to approve. Raises NotFound, Invalid. |
| `agent-framework lessons approve` | `lesson_id` `--responder RESPONDER` `--text TEXT` | all | POST /api/lessons/{id}/approve\|reject: decide on a proposed lesson (text: in other words). Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons reject` | `lesson_id` `--responder RESPONDER` | all | POST /api/lessons/{id}/approve\|reject: decide on a proposed lesson (text: in other words). Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons suggest` | `lesson_id` `action` `reason` `proposed_by` `--text TEXT` `--duplicates DUPLICATES` | all | POST /api/lessons/{id}/suggestions: suggest to reword, merge, delete, approve or reject a lesson, for a person to decide. Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons accept` | `lesson_id` `suggestion_id` `--responder RESPONDER` `--text TEXT` | all | POST /api/lessons/{id}/suggestions/{id}/accept\|decline: decide on a suggested change (text: other words). Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons decline` | `lesson_id` `suggestion_id` `--responder RESPONDER` | all | POST /api/lessons/{id}/suggestions/{id}/accept\|decline: decide on a suggested change (text: other words). Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons change` | `lesson_id` `--text TEXT` | all | PUT /api/lessons/{id}: reword, pin or unpin a lesson in use. Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons pin` | `lesson_id` | all | PUT /api/lessons/{id}: reword, pin or unpin a lesson in use. Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons unpin` | `lesson_id` | all | PUT /api/lessons/{id}: reword, pin or unpin a lesson in use. Raises NotFound, Conflict, Invalid. |
| `agent-framework lessons delete` | `lesson_id` | all | DELETE /api/lessons/{id}. Raises NotFound. |
| `agent-framework lessons delete-old` | `--workflow-id WORKFLOW_ID` | all | DELETE /api/lessons/old: delete the lessons of the first format, which may quote output values and are never used. |
| `agent-framework models` | `--refresh` | all | GET /api/models: the models of the model registry and the base URL (refresh: ask the server again). |
| `agent-framework tools` |  | all | GET /api/tools: the tools of the MCP servers. |
| `agent-framework mcp-servers` |  | all | GET /api/mcp-servers: the MCP servers, their tools and what is switched off. |
| `agent-framework builder-workflows` |  | all | GET /api/builder-workflows: the workflows the builder may use as steps, or could. |
| `agent-framework browse` | `[path]` `--files` | all | GET /api/browse: folder (and file) names. Raises NotFound, Forbidden. |
| `agent-framework analytics` | `[workflow_id]` `--node NODE` `--last LAST` | all | Workflow analytics as JSON: every workflow, one workflow (KPIs, history, recommendations) or one node (segments, top errors); exit code 1 when a workflow degrades or has recommendations. |
<!-- END GENERATED: cli-commands -->

`JSON` arguments take a file, `-` for stdin, or JSON text. A run started in-process lives in the command's process, so `runs start` and `build` wait for it to finish (or be suspended) and print it; with `--server` they print the `run_id` unless `--wait` is given. A command executes only the run it starts, or the one it is told to resume, never one that another process left behind; `agent-framework worker` and the Studio do. `--output-only` prints just the run's output.

| Exit code | Meaning |
|---|---|
| 0 | Success |
| 1 | A waited run failed, or `analytics` found something |
| 2 | Bad request, also wrong arguments |
| 3 | Not found |
| 4 | Conflict or unavailable, e.g. no model configured, no Studio at `--server`, or MCP servers that can't be reached (`tools`) |
| 5 | Forbidden |
| 6 | Invalid, e.g. what `workflows validate` finds |
| 7 | A waited run waits for a person |
| 130 | Ctrl-C: the run was cancelled |

A run that waits for a person ends the command. It prints the commands that answer the request and go on:

```console
$ agent-framework runs start expense_approval.json --input input.json
...
Approve the reimbursement (approve or reject):
  agent-framework escalations resolve ESC_ID --responder YOU --action approve
Then go on:
  agent-framework runs resume RUN_ID
```

With `--workflows`, `--schemas` or `--prompts`, a command uses the directories (`--assets files`), also in a project that keeps its assets in the store. The kinds you don't give come from the settings' directories and the bundled files, not from the store.

```bash
agent-framework workflows list --settings ./studio.json
agent-framework runs start single_task_summary.json --input input.json --dry-run --json
agent-framework escalations claim ESC_ID --responder ann --server http://127.0.0.1:8765
```
