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

The commands, with their own arguments (`agent-framework COMMAND --help` prints the same help). `agent-framework --help` lists them by what they are for:

<!-- BEGIN GENERATED: cli-commands -->
| Command | Arguments | Project options | Does |
|---|---|---|---|
| `agent-framework studio` | `--host HOST` `--port PORT` `--allowed-host NAME` `--no-worker` | all but `--server`, `--json` | Serve the Workflow Studio, a web view of workflows and their runs |
| `agent-framework worker` | `--lease-seconds LEASE_SECONDS` `--max-jobs N` | all but `--server`, `--json` | Execute queued runs of the studio's store (SQLite to share it between processes) |
| `agent-framework mcp` | `--http` `--host HOST` `--port PORT` `--allowed-host NAME` `--no-worker` `--no-token` `--tools SETS` `--read-only` `--workflow-tool FILE` | all but `--json` | Serve the framework as an MCP server (stdio): list, build, save, validate and run workflows, with the studio's settings, store and runs |
| `agent-framework assets import` | `[store]` `--author AUTHOR` `--dry-run` | all but `--assets`, `--base-url`, `--model`, `--mcp`, `--model-registry`, `--json` | Save the files of the directories given in the store, as new versions |
| `agent-framework assets export` | `[store]` `directory` `--dry-run` | `--store`, `--settings`, `--server` | Write the latest version of every stored asset to DIR/workflows, DIR/schemas and DIR/prompts (replacing files of the same path) |
| `agent-framework store copy` | `[source]` `target` `--dry-run` | `--store`, `--settings`, `--server` | Copy everything (runs, Inbox items, logs, assets with every revision, ...) to an empty store, e.g. from TinyDB to SQLite; the source is left as it is |
| `agent-framework init` | `[directory]` | `--base-url`, `--model` | Start a project: a folder with a workflow, an example input and settings |
| `agent-framework run` | `file` `--input JSON` `--dry-run` `--wait` `--output-only` | all | Run a workflow file, wait for it and print the result |
| `agent-framework workflows list` |  | all | List the workflows: yours, and those of the package |
| `agent-framework workflows get` | `file` | all | Show a workflow, whether it is valid and what input it takes |
| `agent-framework workflows validate` | `JSON` | all | Check a workflow definition without saving or running it |
| `agent-framework workflows save` | `file` `FILE` `--replaces REPLACES` `--author AUTHOR` | all | Save a valid workflow definition in the project |
| `agent-framework workflows history` | `kind` `path` | all | List the saved versions of a workflow, schema or prompt |
| `agent-framework workflows export` | `file` `--mode MODE` | all | Print a workflow as a file: as saved, self-contained or as a BPMN diagram |
| `agent-framework schemas list` |  | all | List the schemas: yours, and those of the package |
| `agent-framework schemas get` | `name` | all | Show a schema, with its references resolved, and who uses it |
| `agent-framework runs list` | `--workflow-id WORKFLOW_ID` `--status STATUS` `--limit LIMIT` `--finished-after FINISHED_AFTER` | all | List runs, newest first |
| `agent-framework runs get` | `run_id` `--output-only` | all | Show how a run went, step by step, and its output |
| `agent-framework runs node` | `run_id` `node_run_id` | all | Show one step of a run: its input and output, and its errors |
| `agent-framework runs start` | `file` `--input JSON` `--dry-run` `--idempotency-key IDEMPOTENCY_KEY` `--wait` `--output-only` | all | Run one of the project's workflows and print the result |
| `agent-framework runs resume` | `run_id` `--file FILE` `--from-node FROM_NODE` `--idempotency-key IDEMPOTENCY_KEY` `--wait` `--output-only` | all | Go on with a run that failed, was cancelled or waited for a person |
| `agent-framework runs resume-plan` | `run_id` `--file FILE` `--from-node FROM_NODE` | all | Show what resuming a run would keep and what it would run again |
| `agent-framework runs cancel` | `run_id` `--responder RESPONDER` | all | Stop a run |
| `agent-framework runs events` | `run_id` `--after AFTER` `--follow` | all | List what happened in a run, or follow it |
| `agent-framework events` | `--after AFTER` `--limit LIMIT` | all | List what happened in all runs |
| `agent-framework logs` | `--before BEFORE` `--after AFTER` `--level LEVEL` `--source SOURCE` `--workflow-id WORKFLOW_ID` `--q Q` `--limit LIMIT` | all | Search the log of all runs |
| `agent-framework build` | `JSON` `--dry-run` `--without-model` `--idempotency-key IDEMPOTENCY_KEY` `--wait` `--output-only` | all | Have a workflow built from a description of the task |
| `agent-framework bpmn read` | `FILE` `--calls JSON` | all | Show what a BPMN file contains and what is left open in it |
| `agent-framework bpmn build` | `FILE` `--leave-out` `--clarify` `--dry-run` `--without-model` `--calls JSON` `--wait` `--output-only` | all | Have a workflow built from a BPMN file |
| `agent-framework escalations list` | `--status STATUS` `--run-id RUN_ID` `--claimed-by CLAIMED_BY` `--unclaimed` `--limit LIMIT` | all | List what runs ask or asked |
| `agent-framework escalations get` | `escalation_id` | all | Show one request: what is asked, and the possible answers |
| `agent-framework escalations claim` | `escalation_id` `--responder RESPONDER` | all | Say that you answer a request, so that nobody else does |
| `agent-framework escalations release` | `escalation_id` `--responder RESPONDER` | all | Give back a request you claimed |
| `agent-framework escalations resolve` | `escalation_id` `--responder RESPONDER` `--action ACTION` `--response JSON` `--idempotency-key IDEMPOTENCY_KEY` | all | Answer a request; its run goes on |
| `agent-framework schedules list` |  | all | List the schedules and when they run next |
| `agent-framework schedules get` | `schedule_id` | all | Show one schedule |
| `agent-framework schedules create` | `JSON` | all | Run a workflow at set times |
| `agent-framework schedules update` | `schedule_id` `JSON` | all | Change a schedule |
| `agent-framework schedules delete` | `schedule_id` | all | Delete a schedule |
| `agent-framework schedules check` | `file` `cron` `--timezone TIMEZONE` | all | Check a cron expression and show the next times |
| `agent-framework settings get` |  | all | Show the project's settings |
| `agent-framework settings set` | `JSON` `--send-key` | all | Change settings of the project; the others stay as they are |
| `agent-framework recommendations list` | `--status STATUS` | all | List the recommendations of all workflows |
| `agent-framework recommendations propose` | `workflow_id` `node_id` `kind` `change` `reason` `proposed_by` `--system-prompt SYSTEM_PROMPT` | all | Suggest a new prompt or output schema for a step |
| `agent-framework recommendations acknowledge` | `workflow_id` `--responder RESPONDER` | all | Mark a workflow's recommendations as seen |
| `agent-framework recommendations accept` | `workflow_id` `recommendation_id` `--responder RESPONDER` `--value VALUE` | all | Record that you made the recommended change |
| `agent-framework recommendations dismiss` | `workflow_id` `recommendation_id` `--responder RESPONDER` `--value VALUE` | all | Hide a recommendation until its evidence changes |
| `agent-framework recommendations apply` | `workflow_id` `recommendation_id` `prompt_file` `--responder RESPONDER` `--nodes JSON` `--overwrite` | all | Use a recommended prompt in the steps you choose |
| `agent-framework decisions` | `--workflow-id WORKFLOW_ID` `--limit LIMIT` | all | List what was decided about recommendations and lessons, and what came of it |
| `agent-framework show-again` | `workflow_id` `about` `kind` `source` `--responder RESPONDER` | all | Show a source's suggestions again that are held back because they kept being refused |
| `agent-framework improvement targets` | `--scope SCOPE` `--limit LIMIT` | all | List the workflows or steps most worth improving |
| `agent-framework improvement evidence` | `target_id` | all | Show what is known about a target: rates, errors and examples |
| `agent-framework improvement review` | `target_id` `summary` | all | Record that a target was looked at, and what was found |
| `agent-framework lessons list` | `--workflow-id WORKFLOW_ID` `--status STATUS` | all | List lessons, and whether they help |
| `agent-framework lessons propose` | `run_id` `node_id` `lesson` `proposed_by` | all | Suggest a lesson for a step; a person decides on it |
| `agent-framework lessons approve` | `lesson_id` `--responder RESPONDER` `--text TEXT` | all | Let steps use a proposed lesson |
| `agent-framework lessons reject` | `lesson_id` `--responder RESPONDER` | all | Refuse a proposed lesson |
| `agent-framework lessons suggest` | `lesson_id` `action` `reason` `proposed_by` `--text TEXT` `--duplicates DUPLICATES` | all | Suggest a change of a lesson in use; a person decides on it |
| `agent-framework lessons accept` | `lesson_id` `suggestion_id` `--responder RESPONDER` `--text TEXT` | all | Make a suggested change of a lesson |
| `agent-framework lessons decline` | `lesson_id` `suggestion_id` `--responder RESPONDER` | all | Refuse a suggested change of a lesson |
| `agent-framework lessons change` | `lesson_id` `--text TEXT` | all | Change the text of a lesson |
| `agent-framework lessons pin` | `lesson_id` | all | Always use a lesson, whatever is learned later |
| `agent-framework lessons unpin` | `lesson_id` | all | Use a lesson only while it is among the most relevant |
| `agent-framework lessons delete` | `lesson_id` | all | Delete a lesson |
| `agent-framework lessons delete-old` | `--workflow-id WORKFLOW_ID` | all | Delete a workflow's lessons of earlier prompts and schemas |
| `agent-framework models` | `--refresh` | all | List the models that can be used |
| `agent-framework tools` |  | all | List the tools that workflows can call |
| `agent-framework mcp-servers` |  | all | List the MCP servers, and whether they can be reached |
| `agent-framework builder-workflows` |  | all | List the workflows that the workflow builder may use as steps |
| `agent-framework browse` | `[path]` `--files` | all | List the folders and files at a path of the project |
| `agent-framework analytics` | `[workflow_id]` `--node NODE` `--last LAST` | all | Show how workflows do as JSON: all, one, or one step of it. Exit code 1 if one got worse or has recommendations, e.g. for a scheduled check |
<!-- END GENERATED: cli-commands -->

`run FILE` executes a workflow file at any path, in this process; its run is recorded in the project as every other. `runs start` takes the name of a workflow of the project.

Outside a project (no `studio.json` in the folder, no `--settings` or `--store`), commands work on the one in `~/.agent-framework`. The first command that writes something creates it, and says so on stderr; a command that only reads creates nothing.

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
