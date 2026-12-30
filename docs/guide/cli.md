# Command Line

Every operation of the Studio API and the MCP server is a `tyrocraft` command. By default a command works in-process on the project the [Workflow Studio](studio.md) flags choose (`--settings`, `--store`, `--workflows`, `--base-url`, ...); with `--server URL` it calls a running Studio instead. Results print as text (lists as tables); `--json` prints the API's JSON body.

The project options, which choose the project (or a running Studio) to work on; the command table says which of them each command takes:

<!-- BEGIN GENERATED: cli-options -->
| Option | Does |
|---|---|
| `--store STORE` | Status store a WorkflowStatusLogger writes to: a SQLite file (or sqlite:///path), or TinyDB if a new one ends in .json; created if missing, unless the command only reads; default: the settings' store |
| `--workflows WORKFLOWS` | Directory with your workflow definitions (as the next two, it implies --assets files) |
| `--schemas DIR` | Your schema directory, searched before the bundled schemas (repeatable) |
| `--prompts DIR` | Your prompt directory, searched before the bundled prompts (repeatable) |
| `--assets {files,store}` | Where your workflows, schemas and prompts live: 'files' (the directories above) or 'store' (in --store, every save a new version); default: the settings', else files |
| `--base-url URL` | OpenAI-compatible endpoint for runs started in the studio (API key: the variable api_key_env names in the settings, OPENAI_API_KEY by default); without it only dry runs and workflows without task nodes can be started |
| `--model MODEL` | Model for task nodes that choose none (the engine's default_model) |
| `--mcp FILE` | mcp.json with the MCP servers runs started in the studio may use, beside the bundled ones; calls to side-effecting tools wait for approval in the Inbox |
| `--model-registry FILE` | Model registry (see populate_model_registry.py) the workflow builder chooses models from, with those --base-url serves; without either, only --model, assumed to call no tools |
| `--settings FILE` | Settings file the Settings page edits (default: studio.json beside --store, else in the current directory, else ~/.tyrocraft/studio.json; the Studio creates a missing one, with an encrypted store that keeps the assets too); the flags above override it until the next save there |
| `--server URL` | Call a running studio at URL (e.g. http://127.0.0.1:8765) instead of working in-process; the studio options are then ignored |
| `--group NAME` | The group whose project to work on (default: the server's own, the group default) |
| `--json` | Print the API's JSON body |
<!-- END GENERATED: cli-options -->

The commands, with their own arguments (`tyrocraft COMMAND --help` prints the same help). `tyrocraft --help` lists them by what they are for:

<!-- BEGIN GENERATED: cli-commands -->
| Command | Arguments | Project options | Does |
|---|---|---|---|
| `tyrocraft studio` | `--host HOST` `--port PORT` `--no-browser` `--no-login` `--trusted-proxy ADDRESS` `--user-header NAME` `--allowed-host NAME` `--no-worker` `--max-server-jobs N` | all but `--server`, `--group`, `--json` | Serve the Workflow Studio, a web view of workflows and their runs |
| `tyrocraft worker` | `--lease-seconds LEASE_SECONDS` `--max-jobs N` `--max-server-jobs N` | all but `--server`, `--json` | Execute queued runs of the studio's store (SQLite to share it between processes) |
| `tyrocraft mcp` | `--http` `--host HOST` `--port PORT` `--allowed-host NAME` `--no-worker` `--no-token` `--tools SETS` `--read-only` `--workflow-tool FILE` | all but `--json` | Serve the framework as an MCP server (stdio): list, build, save, validate and run workflows, with the studio's settings, store and runs |
| `tyrocraft assets import` | `[store]` `--author AUTHOR` `--dry-run` | all but `--assets`, `--base-url`, `--model`, `--mcp`, `--model-registry`, `--json` | Save the files of the directories given in the store, as new versions |
| `tyrocraft assets export` | `[store]` `directory` `--dry-run` | `--store`, `--settings`, `--server`, `--group` | Write the latest version of every stored asset to DIR/workflows, DIR/schemas and DIR/prompts (replacing files of the same path) |
| `tyrocraft store copy` | `[source]` `target` `--dry-run` `--with-groups` | `--store`, `--settings`, `--server`, `--group` | Copy everything (runs, Inbox items, logs, assets with every revision, ...) to an empty store, e.g. from TinyDB to SQLite; the source is left as it is |
| `tyrocraft store backup` | `[source]` `target` | `--store`, `--settings`, `--group` | Copy a SQLite store to a new file while it is in use, encrypted with the same key if it is |
| `tyrocraft store key` | `--show` `--to-keychain` `--from-keychain` | none | Say where the key of this account's encrypted stores comes from |
| `tyrocraft init` | `[directory]` `--served` | `--base-url`, `--model` | Start a project: a folder with a workflow, an example input and settings |
| `tyrocraft run` | `file` `--input JSON` `--dry-run` `--wait` `--output-only` | all | Run a workflow file, wait for it and print the result |
| `tyrocraft workflows list` |  | all | List the workflows: yours, and those of the package |
| `tyrocraft workflows get` | `file` | all | Show a workflow, whether it is valid and what input it takes |
| `tyrocraft workflows validate` | `JSON` | all | Check a workflow definition without saving or running it |
| `tyrocraft workflows save` | `file` `FILE` `--replaces REPLACES` `--author AUTHOR` | all | Save a valid workflow definition in the project |
| `tyrocraft workflows history` | `kind` `path` | all | List the saved versions of a workflow, schema or prompt |
| `tyrocraft workflows export` | `file` `--mode MODE` | all | Print a workflow as a file: as saved, self-contained or as a BPMN diagram |
| `tyrocraft workflows copy` | `file` `to_group` `[name]` | all | Copy a workflow to another group, with the schemas and prompts it uses |
| `tyrocraft schemas list` |  | all | List the schemas: yours, and those of the package |
| `tyrocraft schemas get` | `name` | all | Show a schema, with its references resolved, and who uses it |
| `tyrocraft runs list` | `--workflow-id WORKFLOW_ID` `--status STATUS` `--limit LIMIT` `--finished-after FINISHED_AFTER` | all | List runs, newest first |
| `tyrocraft runs get` | `run_id` `--output-only` | all | Show how a run went, step by step, and its output |
| `tyrocraft runs node` | `run_id` `node_run_id` | all | Show one step of a run: its input and output, and its errors |
| `tyrocraft runs start` | `file` `--input JSON` `--dry-run` `--idempotency-key IDEMPOTENCY_KEY` `--no-claim` `--wait` `--output-only` | all | Run one of the project's workflows and print the result |
| `tyrocraft runs resume` | `run_id` `--file FILE` `--from-node FROM_NODE` `--idempotency-key IDEMPOTENCY_KEY` `--no-claim` `--wait` `--output-only` | all | Go on with a run that failed, was cancelled or waited for a person |
| `tyrocraft runs resume-plan` | `run_id` `--file FILE` `--from-node FROM_NODE` | all | Show what resuming a run would keep and what it would run again |
| `tyrocraft runs cancel` | `run_id` `--responder RESPONDER` | all | Stop a run |
| `tyrocraft runs events` | `run_id` `--after AFTER` `--follow` | all | List what happened in a run, or follow it |
| `tyrocraft events` | `--after AFTER` `--limit LIMIT` | all | List what happened in all runs |
| `tyrocraft logs` | `--before BEFORE` `--after AFTER` `--level LEVEL` `--source SOURCE` `--workflow-id WORKFLOW_ID` `--q Q` `--limit LIMIT` | all | Search the log of all runs |
| `tyrocraft build` | `JSON` `--dry-run` `--without-model` `--idempotency-key IDEMPOTENCY_KEY` `--no-claim` `--wait` `--output-only` | all | Have a workflow built from a description of the task |
| `tyrocraft bpmn read` | `FILE` `--calls JSON` | all | Show what a BPMN file contains and what is left open in it |
| `tyrocraft bpmn build` | `FILE` `--leave-out` `--clarify` `--dry-run` `--without-model` `--calls JSON` `--wait` `--output-only` | all | Have a workflow built from a BPMN file |
| `tyrocraft escalations list` | `--status STATUS` `--run-id RUN_ID` `--claimed-by CLAIMED_BY` `--unclaimed` `--limit LIMIT` | all | List what runs ask or asked |
| `tyrocraft escalations get` | `escalation_id` | all | Show one request: what is asked, and the possible answers |
| `tyrocraft escalations claim` | `escalation_id` `--responder RESPONDER` | all | Say that you answer a request, so that nobody else does |
| `tyrocraft escalations release` | `escalation_id` `--responder RESPONDER` | all | Give back a request you claimed |
| `tyrocraft escalations resolve` | `escalation_id` `--responder RESPONDER` `--action ACTION` `--response JSON` `--idempotency-key IDEMPOTENCY_KEY` | all | Answer a request; its run goes on |
| `tyrocraft escalations take-over` | `escalation_id` `--responder RESPONDER` `--holder HOLDER` | all | Claim a request that somebody else holds, who may be away |
| `tyrocraft schedules list` |  | all | List the schedules and when they run next |
| `tyrocraft schedules get` | `schedule_id` | all | Show one schedule |
| `tyrocraft schedules create` | `JSON` | all | Run a workflow at set times |
| `tyrocraft schedules update` | `schedule_id` `JSON` | all | Change a schedule |
| `tyrocraft schedules delete` | `schedule_id` | all | Delete a schedule |
| `tyrocraft schedules check` | `file` `cron` `--timezone TIMEZONE` | all | Check a cron expression and show the next times |
| `tyrocraft settings get` |  | all | Show the project's settings |
| `tyrocraft settings set` | `JSON` `--send-key` `--replaces REPLACES` | all | Replace the project's settings; those left out get their default, except max_token_days, which stays |
| `tyrocraft settings export` |  | all | Print the settings to take to another project, with the MCP configuration |
| `tyrocraft settings import` | `JSON` | all | Take over exported settings; those left out stay as they are |
| `tyrocraft recommendations list` | `--status STATUS` | all | List the recommendations of all workflows |
| `tyrocraft recommendations propose` | `workflow_id` `node_id` `kind` `change` `reason` `proposed_by` `--system-prompt SYSTEM_PROMPT` | all | Propose a new prompt or output schema for a step |
| `tyrocraft recommendations acknowledge` | `workflow_id` `--responder RESPONDER` | all | Mark a workflow's recommendations as seen |
| `tyrocraft recommendations mark-applied` | `workflow_id` `recommendation_id` `--responder RESPONDER` `--value VALUE` | all | Record that you made the recommended change |
| `tyrocraft recommendations dismiss` | `workflow_id` `recommendation_id` `--responder RESPONDER` `--value VALUE` | all | Hide a recommendation until its evidence changes |
| `tyrocraft recommendations apply` | `workflow_id` `recommendation_id` `prompt_file` `--responder RESPONDER` `--nodes JSON` `--overwrite` | all | Use a recommended prompt in the steps you choose |
| `tyrocraft learning report` | `--names` | all | Show whether lessons and improvements help and people agree, to share: without names, prompts or data |
| `tyrocraft decisions` | `--workflow-id WORKFLOW_ID` `--limit LIMIT` | all | List what was decided about recommendations and lessons, and what came of it |
| `tyrocraft show-again` | `workflow_id` `about` `kind` `source` `--responder RESPONDER` | all | Show a source's suggestions again that are held back because they kept being refused |
| `tyrocraft improvement targets` | `--scope SCOPE` `--limit LIMIT` | all | List the workflows or steps most worth improving |
| `tyrocraft improvement evidence` | `target_id` | all | Show what is known about a target: rates, errors and examples |
| `tyrocraft improvement review` | `target_id` `summary` | all | Record that a target was looked at, and what was found |
| `tyrocraft lessons list` | `--workflow-id WORKFLOW_ID` `--status STATUS` | all | List lessons, and whether they help |
| `tyrocraft lessons propose` | `run_id` `node_id` `lesson` `proposed_by` | all | Propose a lesson for a step; a person decides on it |
| `tyrocraft lessons approve` | `lesson_id` `--responder RESPONDER` `--text TEXT` | all | Let steps use a proposed lesson |
| `tyrocraft lessons reject` | `lesson_id` `--responder RESPONDER` | all | Refuse a proposed lesson |
| `tyrocraft lessons propose-change` | `lesson_id` `action` `reason` `proposed_by` `--text TEXT` `--duplicates DUPLICATES` | all | Propose a change of a lesson; a person decides on it |
| `tyrocraft lessons accept` | `lesson_id` `change_id` `--responder RESPONDER` `--text TEXT` | all | Make a proposed change of a lesson |
| `tyrocraft lessons decline` | `lesson_id` `change_id` `--responder RESPONDER` | all | Refuse a proposed change of a lesson |
| `tyrocraft lessons change` | `lesson_id` `--text TEXT` | all | Change the text of a lesson |
| `tyrocraft lessons pin` | `lesson_id` | all | Always use a lesson, whatever is learned later |
| `tyrocraft lessons unpin` | `lesson_id` | all | Use a lesson only while it is among the most relevant |
| `tyrocraft lessons delete` | `lesson_id` | all | Delete a lesson |
| `tyrocraft lessons delete-old` | `--workflow-id WORKFLOW_ID` | all | Delete a workflow's lessons of earlier prompts and schemas |
| `tyrocraft users list` |  | all | List the users with their roles |
| `tyrocraft users members` |  | all | List who has a role in the group |
| `tyrocraft users add` | `name` `--role ROLE` `--expires EXPIRES` | all | Add a user and print their first token, which is only shown then |
| `tyrocraft users set-role` | `name` `role` | all | Change what a user may do |
| `tyrocraft users disable` | `name` | all | Lock a user out; their tokens stop working at once |
| `tyrocraft users enable` | `name` | all | Let a disabled user in again, with the tokens they had |
| `tyrocraft users remove` | `name` | all | Delete a user and their tokens |
| `tyrocraft users link` | `name` | all | Print a link that logs a user in once |
| `tyrocraft users changes` | `--limit LIMIT` | all | List who changed which user, role or token, newest first |
| `tyrocraft groups list` |  | all | List the groups, your role in each and how many requests wait there |
| `tyrocraft groups create` | `name` | all | Make a group with an encrypted project of its own |
| `tyrocraft groups rename` | `name` `new_name` | all | Give a group another name |
| `tyrocraft groups delete` | `name` `confirm` | all | Stop a group's runs and delete all of its data |
| `tyrocraft logins list` | `--user USER` `--limit LIMIT` | all | List where your tokens and logins were used, with warnings of what may not be you |
| `tyrocraft logins seen` | `until` | all | Say that you know what logins list warned of |
| `tyrocraft logins end` | `login_id` | all | Log a browser out |
| `tyrocraft tokens list` | `--user USER` | all | List tokens: whose, what for, when last used and until when valid |
| `tyrocraft tokens create` | `name` `--user USER` `--expires EXPIRES` `--only-group ONLY_GROUP` `--max-role MAX_ROLE` `--only-from ONLY_FROM` | all | Create a token and print it, which is only possible then |
| `tyrocraft tokens revoke` | `token_id` `--stop-runs` | all | Make a token invalid at once, with those made with it |
| `tyrocraft tokens runs` | `token_id` | all | List the unfinished runs that were started with a token |
| `tyrocraft tokens changes` | `--user USER` `--limit LIMIT` | all | List who changed your tokens, login links and roles, newest first |
| `tyrocraft models` | `--refresh` | all | List the models that can be used |
| `tyrocraft tools` |  | all | List the tools that workflows can call |
| `tyrocraft mcp-servers` |  | all | List the MCP servers, and whether they can be reached |
| `tyrocraft builder-workflows` |  | all | List the workflows that the workflow builder may use as steps |
| `tyrocraft extra-checks` |  | all | Estimate how many cases extra checks of the limits would pick from |
| `tyrocraft browse` | `[path]` `--files` | all | List the folders and files at a path of the project |
| `tyrocraft analytics` | `[workflow_id]` `--node NODE` `--last LAST` | all | Show how workflows do as JSON: all, one, or one step of it. Exit code 1 if one got worse or has recommendations, e.g. for a scheduled check |
<!-- END GENERATED: cli-commands -->

`run FILE` executes a workflow file at any path, in this process; its run is recorded in the project as every other. `runs start` takes the name of a workflow of the project.

Outside a project (no `studio.json` in the folder, no `--settings` or `--store`), commands work on the one in `~/.tyrocraft`. The first command that writes something creates it, and says so on stderr; a command that only reads creates nothing.

A command that only reads refuses a `--store` that doesn't exist (exit code 2), so that a mistyped path doesn't look like a project without runs. The store that a project's settings name may be missing until the first run.

`JSON` arguments take a file, `-` for stdin, or JSON text. A run started in-process lives in the command's process, so `runs start` and `build` wait for it to finish (or be suspended) and print it; with `--server` they print the `run_id` unless `--wait` is given. A command executes only the run it starts, or the one it is told to resume, never one that another process left behind; `tyrocraft worker` and the Studio do. `--output-only` prints just the run's output.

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
$ tyrocraft runs start expense_approval.json --input input.json
...
Approve the reimbursement (approve or reject):
  tyrocraft escalations resolve ESC_ID --responder YOU --action approve
Then go on:
  tyrocraft runs resume RUN_ID
```

With `--workflows`, `--schemas` or `--prompts`, a command uses the directories (`--assets files`), also in a project that keeps its assets in the store. The kinds you don't give come from the settings' directories and the bundled files, not from the store.

```bash
tyrocraft workflows list --settings ./studio.json
tyrocraft runs start single_task_summary.json --input input.json --dry-run --json
tyrocraft escalations claim ESC_ID --responder ann --server http://127.0.0.1:8765
```
