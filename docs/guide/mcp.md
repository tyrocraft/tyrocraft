# MCP

The framework uses the [Model Context Protocol](https://modelcontextprotocol.io) both ways: task nodes call tools of MCP servers, and the Studio (or `tyrocraft mcp`) serves the framework to MCP clients.

## MCP Tools

Task nodes can call tools from [MCP](https://modelcontextprotocol.io) servers before they answer. This is how a node can retrieve data or run code.

**1. Configure the servers on the engine**, as a mapping or an `mcp.json`-style file:

```python
engine = WorkflowEngine(
    llm_client=llm_client,
    mcp_servers={
        "mcpServers": {
            "files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"]},
            "crm": {"url": "https://tools.example.com/mcp",
                    "headers": {"Authorization": "Bearer ${CRM_TOKEN}"}},
            "python": {"command": "my-python-sandbox-mcp", "side_effects": True},
        }
    },
    tool_approval_handler="my_app.approvals.approve_tool_call",  # or a callable
)
```

- **Transports.** `command` (with `args`, `env` and `cwd`) starts a local server over stdio; `url` (with `headers`) connects over streamable HTTP. In Python, an entry can also be an in-process `MCPServer`, alone or as `{"server": obj, "side_effects": [...]}`.
- **Secrets.** `${NAME}` in `command`, `env`, `headers` and `url` is replaced with the environment variable when the server is connected (`${NAME:-default}`: with the default, if it isn't set), so secrets stay out of the configuration. A stdio server gets only basic variables (`PATH`, `HOME`, ...) plus those listed in its `env`; other variables of the engine's environment are not inherited, so list each one the server needs (e.g. `"API_TOKEN": "${API_TOKEN}"`).
- **Servers in Python.** `"command": "${TYROCRAFT_PYTHON}"` starts the Python the framework runs in, which has its packages, whatever `python` is on the `PATH`. Set the variable to use another.
- **Timeouts.** `timeout_seconds` (default 60) limits each tool call. *Settings → MCP servers* shows it. A server that isn't ready 60 seconds after it was started or connected to is given up, and its process ended, at the latest when the run ends; the next use tries again.
- **Workflow builder.** `"builder": false` keeps a server's tools from the workflow builder and from the Studio's lists of available tools. Workflows that name them can call them all the same.
- **Dry runs.** By default a dry run calls no tools: a tool node answers with a placeholder. With `"dry_run": true`, tool nodes call the server's tools in dry runs too, except those with `side_effects`; if a call fails, e.g. on a placeholder from an earlier step, its answer is a placeholder. Set it only for tools that are safe to try, as it is for the [basic tools](#basic-tools).
- **On and off.** In a project (the Studio, its workers and the CLI), *Settings → MCP servers* lists every server with its tools, and switches each on or off. The setting `mcp_disabled` keeps what is off, e.g. `["crm", "basic-tools/convert_units"]`; your `mcp.json` stays as it is. The workflow builder doesn't choose what is off, and a workflow that names it fails validation. A server that is off isn't started or connected to. `GET /api/mcp-servers` returns the list, with why a server can't be reached.
- **Side effects.** `side_effects` (`true`, or a list of tool names) marks tools that change something. Tools that their server itself marks as destructive (`destructiveHint: true`) count too, unless you set `"side_effects": false` for the server. A server's hints only add approvals, they never remove one: `readOnlyHint` changes nothing. A name in `side_effects` that the server doesn't have is an error. *Settings → MCP servers* says for which tools neither `mcp.json` nor the server tells whether they change anything: those run without approval. Every call to them goes to the approval handler first, which gets `{workflow_id, node_id, server, tool, arguments}` and returns whether the call may run, or `(approved, reason)` to tell the model why a call was rejected. Without a handler, an engine with an escalation store asks a person ([Human-in-the-Loop](human-in-the-loop.md)). A node with such tools fails if the engine has neither.
- **Unattended tools.** `WorkflowEngine(..., unattended_tools=["ledger/book"])` lets [tool nodes](#tool-calls-without-a-model) call these tools without asking anyone, so that a scheduled run doesn't stop. In a project it is the setting `unattended_tools`, a switch per tool with side effects under *Settings → MCP servers*, off by default. A call that a model chooses (a task node) still asks, a `tool_approval_handler` still decides, and the tool stays marked as `side_effects`. A workflow can't set it, or an imported one could allow itself the call. The run page lists such calls as *not asked (setting)* (`unattended` in the record of the call).

**2. List the tools a node may call** in its `agent_component`, or let `build()` choose them (see [Using the Workflow Builder](building-workflows.md#using-the-workflow-builder)). Workflows name servers only, never commands or URLs:

```json
"agent_component": {
  "input_schema": {...}, "output_schema": {...}, "system_prompt": {...},
  "model_requirements": {"required_capabilities": ["json_output"], "reasoning_depth": "intermediate"},
  "tools": [
    {"server": "crm", "tool": "lookup_customer"},
    {"server": "python", "tool": "run_python"}
  ],
  "max_tool_calls": 10
}
```

**How a node with tools runs:**

- **Allowlist.** A node can only call the tools listed for it. Tool calls use the native OpenAI-compatible `tools` API, which vLLM and SGLang support, so the node gets `function_calling` added to its required capabilities for model selection.
- **The loop.** The model may call tools, and see their results, until it answers. While it can still call tools, no structured output format is enforced, because that would block tool calls. Its final JSON answer is validated and corrected like any other answer.
- **Errors go back to the model.** A failing call (a tool error, invalid arguments, an unknown tool, a call that was not approved or that timed out) is returned to the model as the tool result. This works like the correction of an invalid answer: the model can fix the arguments or try another way. Only a lost or failed server connection fails the node, and then its `error_handling` applies.
- **Tool authors: raise `ToolError` for errors the model should read.** MCP servers built with the Python SDK send the model only the message of a `ToolError` (`from mcp.server.mcpserver.exceptions import ToolError`). Any other exception is treated as a crash: its text stays in the server's log and the model sees only `Error executing tool <name>`, which gives it nothing to correct. Say what was wrong and what would work, e.g. `raise ToolError(f"no order '{order_id}'; order ids look like A-100")`.
- **Budget.** `max_tool_calls` (1–100, default 10) limits a node execution. When the budget is used up, the model is asked once more for its final answer, with tools disabled and the output schema enforced.
- **Connections per run.** A server is started or connected when a node of the run first uses it, and closed when the run ends. A workflow that names a server the engine doesn't have fails validation before any LLM call.
- **Logging.** With a status logger, every call is recorded as metadata only (see [Workflow Status Logging](status-logging.md)).

### Tool Calls without a Model

A [tool node](../../tyrocraft/docs/workflow_definition_schema.md#tool-node) calls one tool with arguments the workflow already has. Its result is the node's output, without an LLM request.

### Basic Tools

Every project has the server `basic-tools`, through the bundled [`mcp.json`](../../tyrocraft/mcp.json): exact tools for what LLMs are commonly bad at. The workflow builder may choose them, and your workflows can name them (`{"server": "basic-tools", "tool": "calculate"}`), also in [tool nodes](#tool-calls-without-a-model).

<!-- BEGIN GENERATED: basic-tools -->
| Tool | Kind | Does |
|---|---|---|
| `calculate(expressions)` | reads | Calculate arithmetic expressions exactly, in decimal. Use it for every calculation that matters, several at once. |
| `aggregate(numbers, percentiles)` | reads | Sum, mean, median, minimum, maximum, standard deviation and percentiles of a list of numbers. |
| `current_time(timezone)` | reads | The current date and time, with weekday, ISO week and quarter. Use it whenever a task depends on today or now. |
| `date_calculate(operation, date, end_date, years, months, weeks, days, business_days, period, holidays)` | reads | Date arithmetic: add to a date, the time between two dates, or the first and last day of a period. |
| `convert_time(datetime, to_timezone, from_timezone)` | reads | Convert a date and time from one time zone to another, with the daylight saving time of that date. |
| `convert_units(value, from_unit, to_unit)` | reads | Convert a value between units of length, mass, volume, temperature or data size. |
| `text_stats(text, find, ignore_case)` | reads | Count the characters, words, lines and bytes of a text, and how often words or letters occur in it. |
| `compare_lists(first, second, sort, ignore_case)` | reads | Deduplicate and sort a list, or compare two: what is in both, in only one, and in either. |
<!-- END GENERATED: basic-tools -->

- **Safe to call.** They have no side effects, need no approval and use neither the network nor files. `calculate` reads arithmetic only, never code, and limits the size of expressions and results. So [dry runs](#mcp-tools) call them too and show real results.
- **Time zone.** Without one in the call, the tools use that of the computer they run on (the variable `TZ`, then the system's; often UTC in a container). The result names it.
- **Where.** Runs start the server as a local process (`python -m tyrocraft.basic_tools_server`), so it needs no running Studio. An engine you create in Python doesn't read the bundled file; pass the server yourself: `mcp_servers={"basic-tools": build_server()}` with `build_server` from `tyrocraft.basic_tools_server`.
- **Your own instead.** A server named `basic-tools` in your `--mcp` file replaces it.

### REST APIs as MCP Tools

A REST API with an OpenAPI spec becomes an MCP server without writing one: [`examples/rest_api_to_mcp/openapi_to_mcp.py`](../../examples/rest_api_to_mcp/openapi_to_mcp.py) serves every operation of a spec (URL or file) as a tool, over stdio or, with `--http PORT`, streamable HTTP at `/mcp`. It runs [mcp-openapi-proxy](https://pypi.org/project/mcp-openapi-proxy/) (`pip install -e ".[openapi]"`); `--help` lists its options. Configure it like any stdio server, with the API key passed through `env`:

```json
"my_api": {
  "command": "python",
  "args": ["examples/rest_api_to_mcp/openapi_to_mcp.py", "https://api.example.com/openapi.json"],
  "env": {"API_KEY": "${MY_API_KEY}"},
  "side_effects": ["post_items"]
}
```

- **Tool names** come from the HTTP method and path, not the `operationId`: `GET /orders/{order_id}` is `get_orders_by_order_id`, `POST /tickets` is `post_tickets`. `--list` prints them for the node's `tools` and the server's `side_effects` (list every operation that changes something); `--paths /orders,/tickets` exposes only some paths.
- **Authentication.** The key is read from `API_KEY` (or the variable named by `--api-key-env`) and sent as `Authorization: Bearer <key>`; `--auth-type` and `--auth-header` change the scheme and header.
- **HTTP errors** reach the model as text such as `404 Client Error: Not Found for url: ...`, without the API's error body, and are not marked as tool errors, so the status log records the call as succeeded.

[`examples/rest_api_to_mcp/`](../../examples/rest_api_to_mcp/) has a small REST API with its spec (`api_server.py`) and a workflow that calls it through the converter (`agent.py`, with `mcp.json`).

## MCP Server

The [Workflow Studio](studio.md) serves the framework itself to MCP clients, as streamable HTTP at `/mcp` on its own port:

```bash
claude mcp add --transport http tyrocraft http://127.0.0.1:8765/mcp
```

- **On by default.** The project setting `mcp_server` (`on` or `off`) switches it at once, for MCP clients and workflows. To keep it from workflows only, switch off `tyrocraft` in the list of [MCP servers](#mcp-tools). Clients need a [token](access.md#commands-programs-and-mcp-clients), and may do what its user may; workflows, and the list of servers in the settings, get one by themselves. Requests from web pages of other hosts are refused.
- **For workflows too.** Every project has the bundled [`mcp.json`](../../tyrocraft/mcp.json), which names this server `tyrocraft`, so a workflow's nodes can list its tools (`{"server": "tyrocraft", "tool": "get_lessons"}`). Your own `--mcp` file adds servers to it; a server of the same name in your file replaces it. Calls that start, build, save, resume or cancel something wait for approval in the Inbox. Its tools are not offered to the workflow builder.
- **Its address** in runs is `TYROCRAFT_MCP_URL`. `tyrocraft studio` sets it from `--host` and `--port` for its own runs; set it for an `tyrocraft worker` when the Studio is not at `http://127.0.0.1:8765/mcp`.

`tyrocraft mcp` serves the same tools without a Studio. It works on the same workflows, store, model and settings as the [Workflow Studio](studio.md) and takes the same flags (`--settings`, `--store`, `--workflows`, `--assets`, `--base-url`, `--model`, `--model-registry`, `--mcp`, ...). Runs it starts are recorded like runs started in the Studio, so the Studio shows them, and human nodes wait in the Studio's Inbox. Schedules are left to the Studio.

```bash
tyrocraft mcp --settings ./studio.json                    # stdio
tyrocraft mcp --store ./data/status.sqlite --http --port 8766  # streamable HTTP at http://127.0.0.1:8766/mcp
claude mcp add tyrocraft -- tyrocraft mcp --settings /path/to/studio.json
tyrocraft mcp --server http://127.0.0.1:8765              # call a running Studio instead
```

With `--http`, requests from web pages of other hosts are refused, as are host names other than `localhost`, IP addresses and those given with `--allowed-host`. Clients send a [personal token](access.md#tokens) as `Authorization: Bearer <token>`, or the server's own from `TYROCRAFT_MCP_TOKEN`, which may do everything. With `--server` only the latter works. `--no-token` serves everybody who reaches the address, for networks you trust.

<!-- BEGIN GENERATED: mcp-tools -->
| Tool | Kind | Does |
|---|---|---|
| `get_workflows(search, prebuilt, offset)` | reads | List the stored workflows, then the prebuilt ones, by file. |
| `get_workflow_definition(file, type, path)` | reads | A workflow's definition (`full`), or its input or output JSON Schema. |
| `validate_workflow(workflow)` | reads | Validate a workflow definition without storing or running it. |
| `save_workflow(file, workflow, replaces)` | adds | Store a valid workflow definition as `file` (a relative path ending in .json). |
| `dry_run_workflow(workflow, workflow_input)` | adds | Try a definition without saving it: a dry run, which needs no model, asks nobody and calls only tools that are safe to try. Returns its `run_id` at once; follow it as any run. Its answers are placeholders: it shows whether the steps fit together. |
| `get_workflow_guide(topic)` | reads | How to write a workflow definition: start with the `overview`, which lists the other topics (one per node type, how data flows, ...), each with its JSON schema. |
| `get_available_tools(search, offset)` | reads | The tools that a workflow's task and tool nodes may call, with the `input_schema` of their arguments. `side_effects`: each call asks a person. |
| `get_available_models(offset)` | reads | The models a task node may name (`selected_model`). `default_model`: the one for nodes that name none. |
| `build_workflow(task_name, task_description, clarifications, dry_run, without_model, idempotency_key)` | adds | Start building a workflow for a task with the prebuilt workflow builder. |
| `execute_workflow(file, workflow_input, dry_run, idempotency_key, claim)` | acts | Start a run of a workflow; returns its `run_id` at once. |
| `get_execution_status(run_id, output_path)` | reads | A run's `status` (running, suspended, succeeded, failed or cancelled) and outcome. |
| `get_node_execution(run_id, node_run_id, path, offset)` | reads | One node execution of a run, to find out why it failed or did what it did. |
| `get_execution_events(run_id, after, wait_seconds, limit)` | reads | The run's events after `after` (an event's `seq`), oldest first: status changes of the run, its nodes, escalations and build. |
| `resume_execution(run_id, file, preview, from_node, idempotency_key, offset)` | acts | Resume a failed, cancelled or abandoned run where it ended, as a new run; returns the new `run_id` at once. |
| `cancel_execution(run_id)` | acts | Cancel a running or suspended run, and its open escalations. |
| `get_runs(workflow_id, status, limit, offset)` | reads | The newest runs, of all workflows or one, also those started elsewhere. |
| `get_workflow_analytics(workflow_id, node_id, last)` | reads | How well a workflow and each of its nodes did in its `last` runs. |
| `get_recommendations(workflow_id, offset)` | reads | Changes to nodes that the statistics of the runs speak for, with their evidence, for each workflow that has any or for one. |
| `get_lessons(workflow_id, status, offset, limit)` | reads | The lessons nodes learned from earlier runs, newest first, of all workflows or one. |
| `get_decisions(workflow_id, limit, offset)` | reads | What people decided on proposed lessons, lesson changes and recommendations, newest first, of all workflows or one. |
| `propose_lesson(run_id, node_id, lesson, proposed_by)` | adds | Propose a lesson for a task node, from what it did in the run `run_id`. |
| `propose_lesson_change(lesson_id, action, reason, text, duplicates, proposed_by)` | adds | Propose a change of a lesson (see get_lessons), for a person to accept or decline. |
| `propose_recommendation(workflow_id, node_id, kind, change, reason, system_prompt, proposed_by)` | adds | Recommend to change a task node's system prompt or output schema, for a person to apply or dismiss in the Studio. |
| `get_improvement_targets(scope, limit)` | reads | The workflows with something to improve since their last review, the weakest first: new errors, proposed lessons, or lessons that may say the same. |
| `get_improvement_evidence(target_id, offset, whole)` | reads | What is known about a target's nodes, without data of their runs. |
| `record_improvement_review(target_id, summary)` | adds | Record that you reviewed a target, with a `summary` of what you found: get_improvement_targets lists it again once there is something new. |
<!-- END GENERATED: mcp-tools -->

Typical flows, which the server's instructions tell a client too:

- **Run:** `get_workflows` > `get_workflow_definition(file, type="input")` > `execute_workflow(file, workflow_input)` > `get_execution_events(run_id, wait_seconds=25)` until it is `finished` > `get_execution_status(run_id)`.
- **A run that waits for a person** says what it asks in `escalations`, with the address of the request if the Studio is known (`answer_at`). There is no tool to answer: an agent that approved its own side effects would make the approval pointless.
- **Find out why a run failed:** `get_execution_status`, then `get_node_execution` with a node's `node_run_id`: its input, the errors it had to correct, its tool calls. What a model answered when that wasn't valid isn't stored: such a text can't be redacted by key as other payloads are.
- **Write a workflow:** `get_workflow_guide`, `get_available_tools`, `get_available_models`, `validate_workflow`, `dry_run_workflow`, `save_workflow`. To replace a saved one, pass the `content_version` that `get_workflow_definition` gave: if somebody changed it since, nothing is saved. Or have it built: `build_workflow`.

An answer has at most about 20,000 characters. A longer output or definition comes as the sizes of its parts, to be read one by one with `output_path` or `path`; a longer list with `next_offset`. The analytics of a workflow with very many nodes name them in `node_ids`, to ask for one by one. Runs that a client starts have the tag `mcp`, and revisions it saves the author `mcp`.

### Tool Sets

By default a client gets every tool. Give it only what it needs, which also makes the list it has to read shorter:

| Set | For |
|---|---|
| `run` | List and describe workflows, run them, follow, resume and cancel runs |
| `author` | Validate, dry-run, save and build workflows, with the guide and the available tools and models |
| `improve` | Analytics, recommendations, lessons, decisions and improvement targets |

`tyrocraft mcp --tools run,author` offers these sets, and `--read-only` leaves out what changes something. For the Studio's `/mcp` it is the setting `mcp_tools` (**Settings** > **Project** > **MCP servers**), with `read-only` as one of its values. It isn't a login: at `/mcp?tools=all` the server offers every tool, which the bundled `mcp.json` uses, so that the [scheduled improvement](improvement.md) works whatever you set.

### Workflows as Tools

A workflow can be a tool of its own: an agent finds it by its description and calls it with the workflow's input as arguments.

```bash
tyrocraft mcp --tools run --workflow-tool expense_approval.json
```

For the Studio's `/mcp`, list the files in the setting `mcp_workflows`. The name of the tool is the `workflow_id`, its description and arguments come from the definition as it is saved at the moment, and `_dry_run` tries it (unless the workflow's input has a field of that name, which then goes to the workflow). The call waits up to 25 seconds and returns the output. A run that takes longer, or that waits for a person, returns its `run_id` and, for a person, what it asks. An invalid workflow isn't offered. If the client's login has ended, or its user has no role in the group (any more), the list of tools is an error that says so; calls that need the project say it, too.

To do what the [scheduled improvement](improvement.md) does, `get_improvement_targets` > `get_improvement_evidence` > suggestions > `record_improvement_review`. To improve a workflow and its [memory](running-workflows.md#agent-memory): `get_recommendations`, `get_workflow_analytics` and `get_runs` show where it fails, `get_lessons` what its nodes learned and whether it helps; `propose_lesson` then suggests a new lesson, `propose_lesson_change` a change of one and `propose_recommendation` a change of a node's prompt or output schema. All wait in the Studio's Inbox until a person decides ([`get_decisions`](analytics.md#recommendations) shows what became of earlier ones): no tool changes the lessons or prompts in use. A build, and a real run of a workflow with task nodes, [needs a model](running-workflows.md#without-a-model) (`--base-url` and `--model`, or the settings); without one the tool fails with *No model configured*. `execute_workflow` and `build_workflow` take `dry_run: true`, which answers every task node with the smallest valid output for its schema: no LLM, placeholder results. Over HTTP the server listens on localhost (`--host` to change) and has no authentication. By default the tools run in-process; with `--server URL` they call a running Studio's REST API instead (the other flags are then ignored). In Python, `build_server(client)` from `tyrocraft.mcp_server` returns the server for an `AsyncClient` from `tyrocraft.interfaces.client`: `AsyncLocalClient(AppContext.from_settings(...))` or `AsyncHttpClient(url)`; you close the client (`await client.close()`, or `async with`). The sync `Client` (`LocalClient`, `HttpClient`) has the same operations for scripts and the CLI. Operations return the Pydantic models of `tyrocraft.application.models` (the REST API's response bodies; `models.dump(result)` gives the JSON data). [`examples/tyrocraft_mcp_server.py`](../../examples/tyrocraft_mcp_server.py) serves the bundled example workflows; `--demo` calls the tools in-process.
