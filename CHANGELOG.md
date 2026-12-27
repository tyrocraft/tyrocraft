# Changelog

What changes for users, newest first. Versions follow [semantic versioning](https://semver.org): before 1.0, a minor version may break what is [stable](docs/guide/public-api.md#stable-and-experimental), with an entry here.

## Unreleased

## 0.1.0 (2026-12-27)

### Changed: may need action

- **The project is called `tyrocraft`** (before: `agent-framework`): the package, `import tyrocraft`, the command, the environment variables `TYROCRAFT_…` and the MCP server. Old names don't work any more. To move over:
  - Finish or cancel waiting runs, stop the Studio, workers and MCP servers, and uninstall the package `agent-framework`.
  - Before the first use of `tyrocraft`: `cp -r ~/.agent-framework ~/.tyrocraft`. Then replace the old name in your `studio.json`, `mcp.json`, scripts, service files and imports.
  - **Two old names are ignored without an error, and switch a protection off:** in `mcp_disabled` in `studio.json`, the framework's own MCP server or its tools are on again. As `AGENT_FRAMEWORK_MCP_TOKEN`, `mcp --http` on a local address (also behind a reverse proxy) asks for no login: it is `TYROCRAFT_MCP_TOKEN` now.
  - Workflows with tools of the framework's own MCP server name it `agent-framework` and don't start: export them with `tyrocraft assets export`, replace the name and import them again.
  - In BPMN files exported with their configuration, replace `urn:agent-framework:workflow` with `urn:tyrocraft:workflow`. Otherwise they are read as a plain drawing, without an error.
  - Register the MCP server in its clients again.
- **Tools that their MCP server marks as destructive ask for approval**, also when `mcp.json` doesn't list them in `side_effects`. Set `"side_effects": false` for a server to go without. A name in `side_effects` that the server doesn't have is an error.
- **The Studio answers only to `localhost`, IP addresses and names given with `--allowed-host`.** A reverse proxy has to set `X-Forwarded-For`, or the Studio needs `--allowed-host`.
- **Settings page:** `api_key_env` can only be changed in `studio.json`; `mcp`, `unattended_tools` and `model_registry` only on the machine the Studio runs on. A new server in `base_url` gets the API key once somebody confirms it there.
- **`tyrocraft mcp --http`** needs `TYROCRAFT_MCP_TOKEN` (or `--no-token`) on an address that other machines reach.
- **Commands** execute only the runs they start or are told to resume. Exit codes: 7 for a run that waits for a person, 6 for an invalid workflow in `workflows validate`, 4 for `tools` that can't be reached and for a Studio that doesn't answer. `runs start` and `runs get` print the run and its output instead of every field; `--json` is unchanged.
- **`--workflows`, `--schemas` and `--prompts`** imply `--assets files`; together with `--assets store` they are an error.
- **Rejections by a person** aren't failures any more: `success_rate` leaves them out, `failure_rate` doesn't count them, and `rejection_rate` is new. The stored status stays `failed`, with `rejected: true`.
- **Dependencies:** `openai` 1.90 to 3 (before: 1.x), `mcp` from 2.4.
- **Limits of `WorkflowEngine`** are one argument, `limits=RunLimits(...)`. The seven arguments with the names of its fields still work, with a `DeprecationWarning`. So do arguments after `llm_client` that are given by position: give them by name.

### Added

- Several runs at the same time on one `WorkflowEngine`.
- `tyrocraft run FILE` runs a workflow file at any path. The commands' help is written for their users, and a mistyped command names the closest.
- A task node needs no `model_requirements`, and its prompt can be short.
- `--output-only` for runs, `--version`, `--no-worker` for `mcp`, `--allowed-host`.
- `runs resume` goes on with a run whose question was answered, or whose process has ended.
- Type information for users of the package (`py.typed`).
- A format version in every new store. An older version refuses a store of a newer one.
- MCP server, for agents that run workflows: instructions, titles, hints and parameter descriptions; what a waiting run asks a person (`escalations`), why a node failed (`get_node_execution`), and waiting for a run instead of polling (`wait_seconds`). Answers are limited to about 20,000 characters, and say how to get the rest. Unknown arguments and IDs are errors.
- MCP server, for agents that write workflows: a guide by topic, the available tools and models, dry runs of a definition that isn't saved, and replacing a saved workflow if nobody changed it meanwhile.
- `idempotency_key` for starting and resuming runs and builds: a repeated request starts nothing new.
- Before a run: fields that an `input_mapping` reads and its source can't have are errors, undeclared ones warnings. Schema errors and wrong references are reported together.
- `tyrocraft init` starts a project with a workflow, an example input and settings.
- MCP server: tool sets (`--tools`, `--read-only`, settings `mcp_tools`) and chosen workflows as tools of their own (`--workflow-tool`, `mcp_workflows`).
- `settings set --send-key` lets the API key go to a new server from the command line.
- Studio: the editor suggests the fields of schemas in files too, and a stored workflow says who saved it and when. The guide has pictures.
- A container image for the Studio and its workers, `GET /health`, and a page on [running it as a service](docs/guide/deployment.md).
- Studio: the Runs page searches all runs (`search`, `since`, `dry_runs` and several `status` in `GET /api/runs`) and loads more; a run's page starts with its result; requests show what they are about, when they time out, and lead to the next one. A node is called *step*, and a suspended run *waiting*.
- Studio: schedules without cron, first steps on an empty Studio, settings in two pages (*You* and *Project*), the workflow's other actions in a *More* menu, and only possible dependencies in the editor.
- Studio, by keyboard and screen reader: live updates keep the focus and announce one short message, every page has its own title and main heading, and a link skips the navigation.

### Fixed

- Commands that only read no longer create `~/.tyrocraft`.
- A missing schema file of a workflow is explained instead of answering 500, as are a schedule without `cron` and paths that can't exist.
- Runs left behind by a process that ended go on at once in the next Studio, worker or MCP server, and can be cancelled. SIGTERM is handled like Ctrl-C.
- `max_parallel_nodes` of a workflow no longer applies to later runs and to child workflows.
- An empty model registry no longer keeps `default_model` from being used.
- A dry run stays a dry run when it is resumed with a changed file.
- Studio: figures on the Runs page cover all runs, an answered request follows its run, two tabs don't overwrite each other's draft, and unsaved answers, inputs and settings aren't lost.

### Removed

- `TaskClarifier.execute_conversation()`. The Studio's *Describe it* holds the conversation; in your own application, call `TaskClarifier.execute()` once per turn ([example](docs/guide/building-workflows.md#task-clarification)).
