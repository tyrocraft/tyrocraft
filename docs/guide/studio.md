# Workflow Studio

The Workflow Studio is a local web view of the runs a [status logger](status-logging.md) recorded in a file and of the workflow definitions in a directory, from which you can also start runs. This page is for those who set it up, write workflows for it or develop it; how to use it is in the user guide: [Getting Started](../../agent_framework/studio/static/guide/getting-started.md), [Answer Requests](../../agent_framework/studio/static/guide/answer-requests.md), [Run a Workflow](../../agent_framework/studio/static/guide/run-workflows.md), [Create a Workflow](../../agent_framework/studio/static/guide/create-workflows.md), [When a Run Fails](../../agent_framework/studio/static/guide/failed-runs.md) and [Track Quality](../../agent_framework/studio/static/guide/track-quality.md). It needs the `studio` extra (`pip install -e ".[studio]"`):

```bash
agent-framework studio
# Workflow Studio on http://127.0.0.1:8765
# first run: creates ~/.agent-framework/ with studio.json and workflow_status.sqlite,
# which keeps your workflows, schemas and prompts too (see Project assets)

# or a project of your own: a TinyDB store and a workflows directory
agent-framework studio --store ./data/workflow_status.json --workflows ./workflows
# or a SQLite store (either is created if missing)
agent-framework studio --store sqlite:///data/workflow_status.sqlite --workflows ./workflows
# Workflow Studio on http://127.0.0.1:8765

# to start runs with a model too (the API key, if any, from OPENAI_API_KEY)
agent-framework studio --store ./data/workflow_status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct

# and to let the workflow builder choose from your registered models
agent-framework studio --store ./data/workflow_status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct \
    --model-registry ./data/models.db
```

**Workers.** Starting a run records it as `queued` together with a durable job in the store; a worker claims the job with a lease (renewed while it works), executes the run and marks the job done. The studio runs one worker in its own process (so do the CLI and the MCP server when they work in-process), and a run starts as soon as it is queued, unless the worker is at its limit (`max_jobs`, below). To execute runs in separate processes instead, start the studio with `--no-worker` and run any number of workers on the same store, which must then be SQLite (WAL mode shares it between processes):

```bash
agent-framework studio --store sqlite:///data/status.sqlite --no-worker
agent-framework worker --store sqlite:///data/status.sqlite --base-url http://localhost:8000/v1 --model m
```

A worker takes the studio's options (settings, store, model, MCP servers). If a worker dies, its runs are claimed again by another worker once their lease expires (`--lease-seconds`, default 30) and go on under the same run ID: finished nodes are restored from their checkpoints, those that were running start again (the lost attempt's open node executions are marked failed). Ctrl-C hands a worker's runs back to the queue at once. Cancelling a run sets a flag on it that the worker checks before each node, so it works from any process; a queued run that is cancelled never starts.

By default a worker takes any number of runs at a time, which can be too many for a local model server. Limit them with the project setting `max_jobs`, for the studio's own worker (a saved change applies at once) and as the default of separate ones, or with `agent-framework worker --max-jobs N`. The limit is per worker process and counts runs, not model requests: a run with parallel nodes or loop iterations sends several at a time. The other runs stay `queued`. A run that waits for a person (`suspended`) doesn't count, even while parallel branches of it go on; once answered it continues at once, so more than N runs can be active for a while.

- **App bar**: Runs, Workflows, Schedules and Analytics, with Logs and Schemas under **More** (closes on Escape or a click elsewhere); the Inbox, with its count, at the end of the third column; in the fourth the [connection state](../../agent_framework/studio/static/guide/getting-started.md#find-your-way-around), which always shows, then Help, the theme and Settings. New workflows start on the Workflows page, and your name shows in the Inbox. The theme button says what it does on hover. **?** opens the [user guide](#help) at the page for where you are.
- **Page frame**:
  - Every page has the same head: on a page inside a section (a run, a workflow and its Analytics tab, a schema, an Inbox item) a breadcrumb (the section, then the page's name), the title with its badges, a line of facts, and the page's actions at the top right on the title's line.
  - Every page is up to 1400 px wide, so all start at the same left edge; longer texts keep a readable width.
  - On windows wider than 1240 px every page, and the header with it, has the same four equal columns, the last one its side column. The page's buttons, the last KPI card, the side panel, the editor's inspector and the actions of a list's rows sit in the side column; KPI cards, charts, filters, the start cards and the templates below them, and the Settings form start on a column, and a list's columns on one, on half of one or on an even share of the side column (`gridColumns()` in `static/app.js`).
  - Narrower, the buttons go below the title, the panel below the page, and lists size their columns by their content.
  - A page that fails to load links back to its section.
  - **KPI cards** are one card everywhere: the metric's name, its value (bold) and a note that always says what the value covers or why there is none (*last 24 h*, *of the last 3 finished runs*, *no finished runs to compare yet*).
  - Either/or choices (*Real run*/*Dry run*, *Form*/*JSON*) are segmented controls; filters are chips with counts. Controls are 32 px tall. Each page opens at its top.
- **Look**: black app bar, neutral greys, and colour for status only: green done, red failed or getting worse, orange waiting. Links are underlined. An action has the same icon everywhere, and ✕ only closes, cancels or dismisses. The typeface is [Overpass](https://github.com/RedHatOfficial/Overpass), shipped in `static/fonts/` (SIL Open Font License).
- **Narrower screens**: up to 1240 px wide the sections show as icons. Up to 640 px (phones) they move to a tab bar at the bottom, the header keeps the logo, the connection state (as a dot), Help, the theme and Settings, and lists show as cards. Each group of filter chips sits in one row you scroll sideways, and they and *Hide dry runs* are 44 px tall. Buttons in a row share its width evenly, and the graph's tools show as icons. In the Create editor the bar keeps **←**, the name and the verdict on one line and the buttons on the next; the palette is a strip you scroll sideways above the canvas; a selected node opens in a sheet at the bottom (with a close button), and **JSON** fills the screen.
- **Runs** (`#/`): the runs, most recent first ([using it](../../agent_framework/studio/static/guide/run-workflows.md#follow-a-run)).
  - KPI cards for the last 24 hours, dry runs left out: runs started, success rate (succeeded of those that succeeded or failed; those a person rejected are named beside it), runs waiting for a person (any age; links to the Inbox), and the p95 duration of finished runs. They and the numbers in the status filter come from the server (`GET /api/runs?overview=true`) and cover all runs, also when *Runs per page* lists only some.
  - Status chips with counts; *Running* groups `queued` and `running`, *Failed* groups `failed` and `abandoned`, and *Cancelled* shows only when there are any. They filter the listed runs in the browser (`#/?status=failed`), so each chip counts the runs it would show. **Hide dry runs** (`hide_dry=1`) leaves dry runs out of the chips and the table; the workflow filter (`workflow_id=`) still asks the server.
  - The table: status first; the workflow with its version, how the run started (*manual*, *scheduled*, *dry run* or *dry run · draft*, from its tags) and its error (one muted line; hover for all of it); its **route**, the nodes it ran as small shapes in the order they first ran (a circle for a human task, a diamond for a gateway or group, a dashed box for a loop, a hexagon for a function, two overlapping squares for a child workflow, a triangle for an aggregator, otherwise a box; outlined green when done, filled red when failed and orange when waiting; hover for the name); when it started, in words (*5 min ago*; hover for the time); its duration with a bar relative to the longest listed run; how many nodes it ran and how many of them failed.
- **Analytics** (`#/analytics`, [using it](../../agent_framework/studio/static/guide/track-quality.md)):
  - The overview shows every workflow with its runs, success rate and trend, duration and tokens per run (p50 / p95), last run and degrading nodes, over its last `analytics_last_runs` runs, degrading workflows first (`GET /api/analytics/workflows`).
  - A workflow's analytics page (`#/analytics/<workflow_id>`, also linked from a run's success-rate card) charts, over the last 50, 200 (default), 1000 or all runs, a rolling window of 10 runs: the workflow's success rate, first-pass rate, duration p95 and tokens per run, with a dashed line where a version starts, and in a table each node's failure rate, first-pass rate, LLM attempts and lessons used (`GET /api/analytics/workflows/{workflow_id}/history?last=`).
    Click a node to open its charts, its top errors and its comparisons by model, system prompt, capped `max_tokens` and lessons used, the other settings held equal (`GET /api/analytics/workflows/{workflow_id}/nodes/{node_id}?last=`); see [Workflow Analytics](analytics.md).
    A line is grey if its KPI never changed.
  - **Recommendations** list the [recommendations](analytics.md#recommendations) over the page's runs; the button of one with an `action` opens an Edit copy with its `changes` applied ([using them](../../agent_framework/studio/static/guide/track-quality.md#use-the-recommendations); `GET /api/analytics/workflows/{workflow_id}/recommendations?last=`, `POST /api/recommendations/{workflow_id}/acknowledge` and `.../dismiss`).
    The overview counts each workflow's recommendations, and the **Inbox** lists workflows with new ones (`GET /api/recommendations?status=`); its count includes them.
    Runs started in the Studio refresh them with the trend settings.
  - The list: KPI cards over the listed workflows: how many, their finished runs, those getting worse (named, linked to their analytics) and their new recommendations (links to the Inbox). Each workflow's name links to its analytics, and its last run shows in words (*3 h ago*; hover for the time), as on the Runs page. Without finished real runs it says what the page will show and links to the Workflows to run one.
  - A workflow's page is the workflow page's **Analytics** tab, with the same head as its other tabs (its breadcrumb starts at *Analytics*).
    - Above the workflow's charts, KPI cards in their columns: the finished runs shown, the runs each point covers, the version (since when, or all versions shown), and the number of **nodes getting worse** (failure or first-pass rate, as in the list's *Degrading*), each named below it and opening its charts.
    - The nodes' table has one row per node: each KPI's newest value, an arrow if it moved in the newest 10 runs, and its course as a small line (grey if it never changed). Nodes getting worse come first, then those with the higher failure and the lower first-pass rate; a column no node has a value for is left out (e.g. lessons while memory is off).
    - Each chart is the same KPI card (its name, the latest value, then the window it covers) with the chart below. On wide windows the last card and chart share the column of the page's actions, as the run page's last tile shares the side panel's.
- **Run page** (`#/runs/<run_id>`):
  - A headline, in a box outlined in the run's status colour, says what happened: *Succeeded*, *Failed at `<node>`* (the first failed node execution no failed one ran under; click it to select it), *Running* (with the moving dots of the chat's *Thinking* bubble), *Waiting for a person*, … with the workflow, the cause of the run's error (such as a model endpoint's message and status code; **Full error** folds out the whole text, here and in the node panel), and its version, trigger, start, duration, models, tokens and ID. A dry run says so once, in its *dry run* badge. Beside it are the run's actions: **Re-run** opens the workflow's page with `?from_run=<run_id>`; a run that can be resumed (see **Resuming a run** below) has **Resume** and **Resume from…**, an active one **Cancel run**. What the run waits for, the chat and the build follow.
  - KPI cards set the run against the workflow's [analytics](analytics.md) over its last finished runs: its duration (with their p95) and tokens (with their p50), marked when above p95; its node executions and failures; the workflow's success rate (links to its analytics).
  - Tabs:
    - **Graph** (the legend folds away; *Colour by* the run's statuses, or each node's failure or first-pass rate),
    - **Timeline** (each node execution as a bar on the run's time axis, children indented under their container; failed bars hatched),
    - **Nodes** (the node executions as a tree under the container that ran them, with loop iterations, duration, attempts, model, tokens and errors; a *Memory* column with each one's lessons, *used* (in its prompt) and *learned* (recorded by it), and their totals above the table, see **Memory** below; and a *Baseline* column with each node's failure and first-pass rate, hover it for all its KPIs),
    - **Input & output** (the workflow's, for runs recorded with `capture_payloads=True`, each as a read-only [form](#forms) or **JSON**; without the workflow's definition of that version, or a schema in it, only JSON),
    - and, when there are any, **Tool calls** (with who approved each, a link to the question) and **Log** (its records open as on the **Logs** page).
    The open tab stays while you move between runs and is in the URL (`?tab=timeline`), so a reload or a shared link opens it too.
  - **Chat, live**: while the assistant works, its *Thinking* bubble (and *Building your workflow*) has moving dots (still ones if your system asks for reduced motion) and counts the time since your last message (or since the build started; *Thinking* gives way to the build). The conversation is centered in its card; a long conversation scrolls in its own frame above the message box and stays at its newest message unless you scrolled up. A live update keeps the message box's focus and cursor, and after you send a message the next question's box takes the focus (unless you focused something else meanwhile).
  - **Node panel**: the node selected in the graph, the timeline or the table opens beside the tabs (below them on narrow windows): its status, type, duration, attempts, model, tokens, tool calls, memory, error, its failure and first-pass rate over the last runs, and its captured input and output as [forms](#forms) or JSON (loaded from `GET /api/runs/{run_id}/nodes/{node_run_id}`) and lessons. ↑ / ↓ marks a rate that moved in the newest 10 runs (red: worse), and a duration, token count or number of LLM attempts of this run above the baseline's p95 is highlighted. A node run several times (loops) offers each execution. A [workflow node](../../agent_framework/docs/workflow_definition_schema.md#workflow-node) (`⧉`, coloured in the graph by its child run's status) links to its child run, whose page links back to the parent run in its headline; the parent run page also shows the questions its child runs wait for. A failed run opens with its failed node selected.
  - **Answer here.** While the run waits for a person, its question is shown at the top of the run page and answered there in one step (under your name, without claiming it first), with the answers of the **Escalation page** below; **Open in Inbox** leads there. Other questions the run waits for are linked above it. The next question appears by itself. The Inbox lists the same escalations.
  - **Chat.** A human node with `"presentation": "chat"` is shown as a conversation: its questions (the last open question in the context's `history`, or else the node's `message`), your answers, *Thinking…* while the next step runs, a message box for its action whose response is one string, and its other actions as buttons once the conversation has started. A context `progress` (0–100) shows as a meter; `ready` with a `proposal` (`task_name`, `task_description`) shows the proposal.
- **Workflows** (`#/workflows`): a search (names, IDs, files and descriptions; every word must match) and *All* / *Yours* / *Prebuilt* / *Examples*, then each workflow by name with its description, file and version, its last real run and the success rate of its finished runs (among the latest 500 runs), node count and **Run** (**Fix** for an invalid one), which opens its page. The list has every `*.json` file in `--workflows` (searched recursively). Files that aren't valid JSON, aren't objects or have no `workflow_id` are listed too, with the reason. After them come the package's **prebuilt workflows** (`agent_framework/workflows/`: the workflow builder and, in `templates/`, the templates, which the studio tags **example**), listed as `prebuilt:<file>` even without `--workflows`: you can view and run them like your own, but they are read-only, so use **Edit a copy** or **Duplicate** to save a copy into your folder.
- **Clarify and build a workflow** (the prebuilt `clarify_and_build.json`): describe a task in a conversation and get a validated workflow ([using it](../../agent_framework/studio/static/guide/create-workflows.md#describe-it-in-a-chat)). Its two [workflow nodes](../../agent_framework/docs/workflow_definition_schema.md#workflow-node) run the prebuilt `clarify_task.json` (*Clarify a task*), then the prebuilt `workflow_builder.json` on the clarified task, each as a run of its own linked to this one.
  - The run page shows the questions of its *Clarify a task* run as a chat. Each message answers the [task clarifier](../../agent_framework/docs/README_LLM_COMPONENTS.md), which asks until the task is clear (it takes for granted that the task becomes a workflow of this framework, given its content as input and returning its result as output) and then proposes the task.
  - The builder chooses models as [`engine.build()`](building-workflows.md#using-the-workflow-builder) does: those of the model registry from `--model-registry` and of the server at `--base-url`, or else `--model` alone, assumed to call no tools. The run's `build` (API) has the builder run's `status` (`building`, `succeeded` or `failed`), its `build_run_id`, and once it succeeded the `workflow_definition` with its `graph` and its `validation`. The run page shows the build's progress, then the built workflow's graph and **Create as new workflow**, which opens it on the Create page as a draft to review and save. A run of the workflow builder itself shows the same.
  - A failed or cancelled conversation builds nothing. *Clarify a task* alone ends with the clarified task. A dry run goes through one placeholder conversation and a dry-run build.
- **Workflow page** (`#/workflows/<file>`):
  - The head: name, the number of problems if it is invalid, ID, version, strategy, node count and file, and description; **Edit** (as a new version; *Edit a copy* for a prebuilt one or an example), **Duplicate**, **Download** and **Self-contained**.
  - Tabs, each with its own URL:
    - **Overview** (KPI cards of its recent runs, dry runs left out: the last run (links to it) and its status, the success rate and p95 duration of the last finished runs, and the nodes (links to the Nodes tab); then every validation error (`WorkflowValidator`), the graph, names checked by your engine and schema files, beside the Run panel),
    - **Nodes** (`?tab=nodes`: their dependencies and model requirements, with *Prompt*),
    - **Plan** (`?tab=plan`, for a valid workflow, from `execution_plan()`: KPI cards with its stages, how many nodes run at once, its nodes and what it returns; then the nodes in the order they run, by stage, or one step per node in a sequential workflow; a container opens to show the nodes inside it. Select a node to see beside the list what it waits for, what runs at the same time and what needs it; the list marks every node *before* and *after* it),
    - **Definition** (`?tab=definition`),
    - **Runs** (`?tab=runs`, its last 50) and
    - **Analytics** (the analytics page, which shows the same tabs).
  - Model requirements and the definition use the same collapsible JSON tree as captured inputs and outputs (the definition opens at its top level). Hook and escalation handler names are listed as *checked by your engine*: they name functions your application registers, which the studio can't see. The schema files the workflow uses are listed with where each is used, linked to their Schemas page.
  - **Run panel** ([using it](../../agent_framework/studio/static/guide/run-workflows.md#start-a-run)): *Real run* (without a model configured, disabled for a workflow that [needs a model](running-workflows.md#without-a-model)) or *Dry run*; the first one shown follows *Offer a dry run first* in Settings. The input is a [**Form**](#forms) generated from the input schema or **JSON**, both with Copy, Paste, Download and Upload of the whole input, the same value either way, kept while you stay in the studio. **Example** comes from the definition's `workflow_input.examples`, *From a past run…* from a recent run's captured input. **Re-run** on a run page opens the page with `?from_run=<run_id>`, which fills in that run's input (once; a run without a captured input leaves the example and says so).
- **Download** (on a workflow page, and on a run's page for the workflow file with the run's ID and version):
  - **Download** gives the file as saved, byte for byte.
  - **Self-contained** gives a copy that runs anywhere, `<file>_self_contained.json`. In it every schema and prompt reference (the `workflow_input` and `workflow_output` schemas, each node's `input_schema`, `output_schema`, `system_prompt` and `correction_prompt`, and human actions' `response_schema`) is replaced by an `inline` source of what the engine would load: from your directories (or the store) first, then the bundled files, with every `$ref` inside a schema resolved, so it validates and runs without your schema and prompt directories.
    `metadata.exported` lists what was inlined (`where`, `kind`, `reference`, `file`, `origin`: `yours` or `bundled`), when (`exported_at`), and the hook and escalation handler names left as names (`unchecked_references`: they name code, which an engine elsewhere registers itself).
    A reference that resolves to nothing gives no file but the list of them.
  - From the command line: `agent-framework workflows export FILE --mode self_contained > out.json`.
  - In Python, `inline_references(definition, schema_loader, prompt_loader)` in `agent_framework.application.workflow_export` gives the same without `unchecked_references` (it raises `UnresolvedReferences`, whose `missing` names them).
  - **BPMN** and **Diagram only** download it [as BPMN](building-workflows.md#export-as-bpmn).
- **Schemas** (`#/schemas`, under **More**): every JSON Schema the studio's schema loader can load: those in your `--schemas` directories first, then the package's, in that order (the first with a name wins, as in the engine; one of yours that replaces a bundled one says so). Each has a page with its file, title and description, **Used by** (the workflows in `--workflows` and the prebuilt ones that refer to it by file or `reference`, and where: e.g. `classify.agent_component.output_schema`), its properties (including those of `allOf` parts), its examples, and the schema resolved (every `$ref` replaced, as the engine validates against it) and as written. A file the engine can't use shows why. Schema file fields in the Create page's node forms link to it too. Read-only. The list has a search (name, title, description) and *All* / *Yours* / *Package*, and shows how many workflows use each schema.
- **Help** (`#/help[/<page>][?section=<heading>]`, **?** in the header): see [Help](#help).
- **Theme**: light or dark, following your system setting; the button in the header switches between system, light and dark, and the browser remembers the choice. Everything works offline: the fonts, icons and scripts come with the studio.
- **Graphs**:
  - The studio draws the API's `graph` ([`to_graph`](visualization.md)) itself as SVG, in the same BPMN style as the Mermaid diagram (each node is marked with the icon of its type, as in the editor's palette, e.g. a speech bubble for an LLM task).
  - The drawing fills its canvas, with the tools on the canvas above the graph: drag it to pan, zoom with Ctrl + scroll (or pinch) or the **+** / **−** buttons. **Fit** centres the whole graph, at 60% to 100% of its full size; one that needs more room scrolls.
  - **Click** a node (or focus it and press Enter) to select it: on a run page it opens in the node panel, on the Create page in the inspector; click it again or the background to clear.
  - **Hover** over (or focus) a node to trace it: what it depends on and what depends on it stay, the rest fades. Its tooltip shows its kind and status and, on a run, its executions, duration, attempts and error.
  - While a run is live, the graph keeps its zoom, position and selection and only its colours change.
  - **Copy as Mermaid** copies the graph as a [Mermaid](https://mermaid.js.org) flowchart (`diagram` in the API, see [Workflow Visualization](visualization.md)), e.g. to paste into a README or a GitHub issue.
  - A run's edges are coloured as in [Workflow Visualization](visualization.md): green where data passed, red where the next node rejected its input.
- **Create** (`#/create`, **New workflow** on the Workflows page): write or edit a workflow definition, checked with the engine's validation as you type ([using it](../../agent_framework/studio/static/guide/create-workflows.md)).
  - Without a draft (or at `#/create?start`: every **New workflow** link and the editor's **←**)
    it asks [how to start](../../agent_framework/studio/static/guide/create-workflows.md):
    - **Describe it** is the prebuilt *Clarify and build a workflow*.
    - **Start from a template** (`#/create/templates`) copies one of your workflows or one of the package's templates (`prebuilt:templates/<file>`; those with a level: *Starter* up to 2 nodes, *Intermediate* up to 6, else *Advanced*) under a new `workflow_id`, listed by number of nodes.
    - **Blank canvas** is `new_workflow.json`.
    - **Import JSON** (`#/create/json`) opens a pasted, uploaded or dropped definition in the editor.
    - **Import BPMN** (`#/create/bpmn`) shows what [a BPMN file](building-workflows.md#from-a-bpmn-file) becomes (`POST /api/bpmn`) and builds it (`POST /api/bpmn/builds`), or opens [an exported workflow](building-workflows.md#export-as-bpmn) in the editor.
    An unsaved draft is offered to **Resume** or **Discard**.
    On a workflow page, **Edit** opens a copy with the next patch version, suggested as `<file>_v<version>.json`, and **Duplicate** opens a copy with a new `workflow_id`.
  - The editor: a bar with the workflow name, the check's verdict (*valid* or *N problems*), **Undo**/**Redo** (as icons), **JSON** (the definition in a drawer over the canvas, with Copy, Paste, Download and Upload), **Dry run** and **Save as…** (both in a dialog, once the draft is valid; the dry run uses the workflow page's Run panel). Below it, the palette (*Add a node*, *Copy a node from…*, *How to edit*), the canvas and the inspector: the selected node's form, or with none selected the workflow's ID, version, description, timeout, token budget and Memory (every node but a human one has a timeout field too, a task node also one for `max_tokens`; empty, a workflow or task node gets the project's [default](running-workflows.md#failure-semantics)); under them the problems, each selecting the node it names. *Plan, schemas and all checks* folds away below. **Download** names the draft `<workflow_id>.json`.
  - **Canvas**: the workflow graph, laid out automatically, edited directly ([how](../../agent_framework/studio/static/guide/create-workflows.md#edit-the-steps)). Every edit is written into the JSON and checked again.
    - **Copy a node from** a saved, prebuilt or example workflow: the copy keeps its ID (or gets `<id>_2`, ...), follows the selected node, and drops references to nodes this workflow doesn't have (members, branch targets, `consumed_by`, fallback). Schema and prompt files stay shared; inline ones are copied. Its input mapping is copied as it was and listed after the copy, to check against this workflow's input. Later changes to the original don't follow.
    - **Containers**: a node moved into a group or loop (**Move into**) becomes the last member, leaves any other container, and no longer depends on the container or the container on it.
    - Validation errors are marked on the nodes they name, and on the lines of a dependency cycle.
    - **Undo** and **Redo** (Ctrl+Z, Ctrl+Shift+Z) step through the JSON's changes from typing, the forms and the canvas.
  - **Node forms** edit the common fields and write them back into the JSON:
    - duplicate, remove and reorder nodes (nodes are added from the palette)
    - the node ID (renaming updates dependencies, member lists, branch targets, fallbacks and paths such as `classify.output.category` in input mappings, their templates and conditions)
    - the name and dependencies
    - the inputs (`input_mapping`): each copies a path (**from**, with suggestions) or has a [fixed value or template](../../agent_framework/docs/workflow_definition_schema.md#fixed-values-and-templates) (**value**), with an optional `transform`. A value is read as JSON if it is JSON, else as text (`"5"` in quotes is a text, `5` a number); its type is shown. **Add an input** starts with the next input the step takes, and the name field suggests them: the tool's parameters, or the fields of an inline input schema, required ones first. A path to another node's output, also in a template, adds that node to the dependencies. A `default` is edited in the JSON.
    - "workflow output"
    - for task nodes, the model (`model_requirements.selected_model`; empty: the default model), offered from the models the model registry and the server list (`GET /api/models`, with where each is listed, loaded, context window, tools and vision; **Refresh** asks the server again), with a note for one neither lists (it may be served elsewhere); then the system prompt and the input and output schemas, inline or as a file in your directories
    - the members of groups, loops and aggregators

    Branch conditions and switch cases are edited in the JSON.
  - **Saving**: a valid workflow can be saved (**Save as…**) into `--workflows` under a name you choose (default `<workflow_id>.json`, subfolders allowed). It is saved only as a new file, never overwriting one, and only inside the folder. To change a saved workflow, save an edited copy as a new version.
  - **Drafts**: the one draft is kept in the browser (localStorage).
  - **Dry run** runs the valid draft as it is, unsaved, tagged `draft` (save it to run it with a model). Its run page links the workflow file of the same `workflow_id` and version, if one is listed.
- **Starting runs.** A valid workflow's page has a **Run panel** (see **Workflow page** above). Its input starts as the workflow's first example input, or else every input property with placeholder values. As **JSON**, **Paste** replaces it with the clipboard's text, **Upload** (or a `.json` file dropped on the box) with a file's; **Copy** and **Download** (`<workflow_id>_input.json`) take it as it is. A real run uses the model from `--base-url` (an OpenAI-compatible endpoint; the API key comes from `OPENAI_API_KEY` and never reaches the browser) and `--model` (the engine's `default_model`). **Dry run** needs no model: each task node answers with the smallest valid output for its schema (`agent_framework.dry_run.DryRunClient`), so you see which nodes run, in which order, and where data routing fails. Dry runs are tagged `dry-run` and marked *dry run*, since their outputs are placeholders that also decide branches.
  - Nothing starts if `engine.preflight()` finds a problem (the definition, hooks, tool servers or the input schema); the problems are listed instead.
  - A run started here gets no imported `module.function` hooks, so workflows that need them are refused. It gets the framework's own [MCP server](mcp.md#mcp-server), the [basic tools](mcp.md#basic-tools) and the servers of `--mcp mcp.json`, except what is [switched off](mcp.md#mcp-tools); calls to side-effecting tools then wait for approval in the Inbox.
  - The run is recorded in `--store` with its inputs and outputs (`capture_payloads=True`), in the background, and the browser opens its live run page.
  - It has an escalation store on `--store`, so [human nodes](human-in-the-loop.md) and `wait_for_human` ask in the Inbox.
- **Schedules** (`#/schedules`; **New schedule** and **Edit** open the form on a page of its own, `#/schedules/new` and `#/schedules/<id>`):
  - Run a workflow file on a cron schedule while the studio runs ([using it](../../agent_framework/studio/static/guide/run-workflows.md#run-on-a-schedule)).
  - Besides numbers and `*`, the standard 5-field cron expression takes ranges, lists, steps and `jan`/`mon` names; one the page can't put in words (such as day names) shows as written.
  - The time zone is an IANA name (default: the server's), and the input, edited as on the Run panel, is checked like a run's input when saved.
  - Runs use the studio's model and are tagged `scheduled`; a schedule's last run is `started`, `skipped` or `failed`, with why.
  - Every project gets the schedules of the [improvement workflows](improvement.md) once; they catch up on a missed run, and are `waiting` while they lack a model or the MCP server.
  - Several studio processes (or workers) can share one store: only the one holding the store's `scheduler` lease starts runs; when it stops (or dies, after the lease's three scheduling intervals, at least 30 s) another takes over and starts the runs that came due meanwhile once.
  - The overlap policy is `skip` (default) or `allow`; with `skip`, a schedule that would run more often than the p95 duration of its workflow's recent runs is refused, and the form shows both as you type.
  - Schedules live in the store's `schedules` collection (`GET`/`POST /api/schedules`, `GET`/`PUT`/`DELETE /api/schedules/{id}`, `GET /api/schedules/check?file=&cron=&timezone=`; in Python, `agent_framework.runtime.scheduler`).
- **Logs** (`#/logs`): what the studio, its workers and their runs log, as one stream with the newest record at the bottom. What is stored, and for how long, is under [status logging](status-logging.md).
  - **Following.** At the bottom, the list follows new records. Scrolling up, opening a record or selecting text stops that, so what you read stays in place; *N new records ↓* (those your filters match) returns to the latest. Older records load as you scroll up.
  - **Filters**: the lowest level (kept in the browser), the source (*Runs*, *Studio and workers*, or one workflow's runs) and a text in the message, logger, run ID or traceback.
  - **A record** shows its time, level, source (its run's workflow, linked to the run, or the part of the process that wrote it), node and message. The message is cut to one line; click it for all of it, its logger, source line and run. JSON in it (or Python data, such as a request the OpenAI client logs at `DEBUG`) opens as the tree of **Input & output**, nested objects and arrays folded. An error shows its last line there; the traceback is under *Technical details*, with **Copy**.
- **Inbox** (`#/inbox`): what runs are waiting for ([using it](../../agent_framework/studio/static/guide/answer-requests.md)): a human node's question (`human_task`), with the tool calls that an action [approves too](human-in-the-loop.md#approving-a-decision-and-its-calls-at-once), a failed node to decide on (`node_failure`, from `wait_for_human`), and a tool call to approve (`tool_approval`), from runs started here or by any process sharing `--store`.
  - **Responder.** The [name](../../agent_framework/studio/static/guide/getting-started.md#set-your-name) kept in the browser is sent as `responder` with every claim, answer and cancel; there is no login.
  - **List.** The filter and the severity are in the address (`#/inbox?filter=open&severity=high`).
  - **Finished runs.** *Open* also lists the runs that finished since *Mark all as read* and counts them as Inbox items: `failed` and `abandoned` ones by default, `succeeded` ones if switched on under *Settings → You*; no dry runs, `cancelled` runs or child runs of workflow nodes. They are read from the run records (`GET /api/runs?finished_after=`), not stored as Inbox items; the read marker is kept in the browser and starts at the first visit, or when the setting is switched on.
  - **Escalation page.** The question (the message, the context as a read-only [form](#forms) and the answers), its facts, the run's graph with the node selected and the history of events.
    - One button per action: the first one that doesn't fail the node is the main one, and those that do (outcome `fail`, e.g. *Reject*) stand apart and ask you to confirm. An action with a response schema opens a [form](#forms) generated from it; the answer given shows in the same form afterwards. At a human node, a field starts with the context's value of the same name and type, so *Edit and approve* opens with the drafted `reply`. The server checks the response against the schema.
    - A half-filled form survives the page's live refreshes.
  - **Abandoned runs.** Listing the Inbox marks suspended runs whose process stopped (no heartbeat for a minute) as `abandoned` and cancels their escalations; a run whose job a worker will claim again stays suspended and resumes on the same escalation.
- **Cancelling a run** ([using it](../../agent_framework/studio/static/guide/failed-runs.md#stop-a-run)). In-flight LLM requests and tool calls are aborted. The run ends `cancelled`, and so do its open escalations. A suspended run's page also links to what it waits for.
- **Resuming a run** ([using it](../../agent_framework/studio/static/guide/failed-runs.md#go-on-or-start-again)). A `failed`, `cancelled` or `abandoned` run can be resumed: a new run of the workflow it ran, with the same input, linked to the old one (`resumed_from`).
  - Finished nodes, loop iterations, group members, chosen branches and answers are restored from the old run's checkpoints and don't run again; the page shows them as succeeded, and the earlier answers with them. The failed node and the containers around it run again. If a container was retried, the attempt that got furthest counts.
  - A [workflow node](../../agent_framework/docs/workflow_definition_schema.md#workflow-node)'s failed child run is resumed too, by the same rules, if it gets the same input; else that child starts over. Resume the run at the top: a child run can't be resumed by itself.
  - From an earlier node: the chosen node and everything that depends on it or reads from it run again; the rest is reused.
    - Nodes inside groups, branches and loops can be chosen too, by their path: `review/1/draft` is node `draft` in iteration 1 (the second; they count from 0) of loop `review`. The loop keeps the iterations before that one and runs those after it again.
    - A chosen group, loop or branch node runs again as a whole, and a chosen workflow node starts its child run over. Nodes inside a child run can't be chosen.
    - It can be combined with a changed version (below).
  - **Resume from…** can also go on with a fixed workflow: one of the listed files with the run's `workflow_id`:
    - A finished node is reused unless it, a node it runs (a group's members, a loop's body, a child workflow, the fallback node whose output it has) or anything it depends on or reads from changed. What counts is what affects its result: prompt, schemas, model, sampling parameters, tools, input mapping, conditions, `inherited_constraints`' domain, tone and audience, ... Names, descriptions, timeouts, error handling, token and tool call limits, memory and layout don't.
    - Edited schema and prompt files count too, also for **Resume**: a finished node whose prompt file changed runs again.
    - A loop that hadn't finished keeps its finished iterations even if a node in its body changed: they stay as the old version made them, answers included, and it goes on with the others ([parallel iterations](../../agent_framework/docs/workflow_definition_schema.md#parallel-iterations) may leave some unfinished before finished ones). With another body or list of items it starts over. A finished loop runs again if anything in it changed.
  - Calls of tools with [`side_effects`](mcp.md) that the failed node executions, and finished nodes that run again, already made are listed below the headline, as they may be repeated. Each call still waits for its approval, unless its tool runs [unattended](mcp.md#mcp-tools).
  - A run can be resumed for `checkpoint_retention_days` (default 30) after it ended; after that, or if it ended before its first node, resuming is refused (409). Runs started outside the Studio can be resumed if their engine had `checkpoints=CheckpointStore(store)`; in code, `CheckpointStore(store).resume(run_id, new_run_id)`, then execute the workflow with `run_id=new_run_id`.
  - Also as `POST /api/runs/{run_id}/resume` (body `{}`, `{"file": ...}` for a changed version, `{"from_node": ...}` for an earlier node, or both), `agent-framework runs resume` (`--file`, `--from-node`), `resume_run` on the clients and `resume_execution` on the [MCP server](mcp.md#mcp-server). They return the new `run_id` and the `warnings`. The preview is `GET /api/runs/{run_id}/resume?file=&from_node=`, `agent-framework runs resume-plan`, `resume_plan` and `resume_execution` with `preview`; its `from_nodes` lists the nodes to choose from.
- **Prompt templates.** In a workflow's Nodes table (and on the Create page), *Prompt* opens what a task node's first attempt sends: its resolved system prompt, the workflow's inherited constraints and the output schema guidance, with a placeholder for its input. It is built by the engine's own code (`task_prompt_template`), so it matches what a run sends; at run time memory may add "Lessons from previous runs", and retries send fuller schema guidance. A prompt that can't be built shows why.
- **Memory.**
  - Real runs started in the Studio use [agent memory](running-workflows.md#agent-memory): lessons are kept in the store's `agent_memories` collection, beside the runs. Dry runs record none.
  - On the Create page, the *Memory* card in the inspector, shown when no node is selected (its summary shows the settings, e.g. *on · 5 lessons per node*), switches it on or off for the workflow and sets `max_injected`, `workflow_scope`, `retire_after`, `control_share` (in percent), `learn_from_people` and `improve` (written into `global_config.memory`; on unless the workflow says otherwise).
  - On a run's page, *2 used · 1 learned* opens the lessons a node execution's prompt got, exactly as sent and with how many runs had seen each then (a lesson of another node, with `workflow_scope`, is marked `[node_id]`), and the lessons it learned.
    A retried node builds its prompt anew, so its later attempts may get the lessons its first attempt learned: each lesson names the attempt that first got it.
  - A workflow's analytics page lists its lessons with their effect, to reword, pin or delete, and offers to delete those of the first format (`GET /api/lessons?workflow_id=`, `PUT` and `DELETE /api/lessons/{id}`, `DELETE /api/lessons/old`).
  - The **Inbox** lists and counts proposed lessons, to approve, reworded if need be, or reject (`POST /api/lessons/{id}/approve`, `.../reject`), and suggested changes of lessons, to accept or decline (`POST /api/lessons/{id}/suggestions/{id}/accept`, `.../decline`).
- **Settings** (`#/settings`, the gear in the header): a side nav of its cards and the project's groups, and a Save bar that stays at the bottom of the window and says when there are unsaved changes. It has three parts:
  - **You**, kept in this browser: your name (shown in the Inbox, editable only here), theme, how often lists refresh, runs per page, which Inbox tab opens first, whether the Inbox lists failed and successful finished runs, whether workflow pages offer a dry run first, and browser notifications of new Inbox items.
  - **Project**, kept in `studio.json`: see [Project settings](#project-settings).
  - **Server**, read-only: the status store, the settings file and the address, set when the studio starts.

- **Your schemas and prompts.** `--schemas DIR` and `--prompts DIR` (each repeatable) add your directories before the bundled ones, as `schema_dirs` and `prompt_dirs` do for the engine, so the studio validates against, and builds prompts from, the same files as your engine. They are read fresh on each request, so edits show up.
- **Graphs need the definition.** Runs store `workflow_id` and `version`, not the definition: the studio draws a run's graph from the file in `--workflows` (searched recursively), or else the prebuilt workflow, with the same `workflow_id` and `version`. Without one, it shows the node executions only.
- **Live updates.** The store and the workflows directory are read on every request, so runs that another process is recording and files you add or change show up by themselves. The run list, a run's page and the Inbox follow the server's event stream (Server-Sent Events, `GET /api/events` and `GET /api/runs/{run_id}/events`) and redraw when it reports a change; while the stream is down they poll instead, as the workflow pages always do (lists as often as *Settings → You* says, a running run's page every 2 seconds, until the run finishes). Pages redraw only when their data changed, polling pauses while the browser tab is hidden, and the header shows "Live" (or "Reconnecting…" while the server can't be reached).
- **Who can reach it.** It has no login, so these rules apply:
  - Requests are refused if they name a host other than `localhost`, an IP address or a name given with `--allowed-host` (for example that of a reverse proxy). This keeps out websites that point their own name at your computer.
  - `api_key_env` can't be changed on the Settings page or through the API, only in `studio.json`, followed by a restart. Otherwise a caller could have any environment variable sent to a server of their choice.
  - `unattended_tools`, `mcp` and `model_registry`, which switch off approvals, start programs and name model servers, can only be changed from the machine the Studio runs on. The same goes for copying assets and stores to files. A request from outside a container doesn't count as one, nor does any request once `--allowed-host` is given, or one that a proxy marks as passed on. So a reverse proxy has to set `X-Forwarded-For`, or the Studio needs `--allowed-host`.
  - The API key isn't sent to a new server in `base_url` until somebody confirms it on that machine: the Settings page asks when you save, and a restart confirms it too.
- **Local, and writes only new files, runs and answers.**
  - It binds to `127.0.0.1` by default (`--host`, `--port` to change) and has no login: anyone who can reach it can start and cancel runs on your model and answer escalations.
  - The only changes it makes are saving a valid workflow as a new file from the Create page, recording the runs it starts and its log, the claims, answers and cancels made in it, and the schedules created, changed or deleted on the Schedules page; it never overwrites or deletes anything else.
  - It shows the inputs and outputs of runs recorded with `capture_payloads=True`: the workflow's input and output side by side, and per node execution a full-width row with its input on the left and output on the right, as collapsible JSON trees (nested objects and arrays fold, long strings are clipped until "show all", `"[redacted]"` values are marked).
    Each has **Copy** and **Download**, as icons in its lower right corner (`<run_id>_input.json`, `<run_id>_output.json`, or `<run_id>_<node_id>_…` for a node's), as indented JSON; a payload truncated by `max_payload_bytes` has neither, since only a preview is stored.
    Other runs show metadata only.
- **Self-contained.** The UI is plain HTML and JavaScript without third-party code, served by the package: no Node.js and no internet access needed.

`create_app(store_path, workflows_dir, schema_dirs, prompt_dirs, llm_client, default_model, mcp_servers, model_registry_path)` in `agent_framework.studio` returns the studio as an ASGI app for other servers.

Its JSON API:

- `GET /api/runs?workflow_id=&status=&limit=&route=` (`route=true`: each run with its `route`, the nodes it ran in the order they first ran, each with `node_id`, `node_type` and `status`)
- `GET /api/runs/{run_id}` (with `nodes`, `tool_calls`, `build` (for a run that builds a workflow, see *Clarify and build a workflow* above; else `null`), the Mermaid `diagram`, the same as data in `graph` ([`to_graph`](visualization.md)), its `workflow_file` and, with captured `payloads`, the `input_schema` and `output_schema` of its workflow; `GET /api/runs/{run_id}/nodes/{node_run_id}` has those of a task node)
- `GET /api/workflows` (your files, then the prebuilt ones, each with `prebuilt` and the definition's `description`)
- `GET /api/workflows/{file}` (with `prebuilt`, `definition`, `valid`, `errors`, `unchecked_references`, `schemas` (the schema files it uses: `{where, name}`), `diagram`, `graph`, `plan` and, for a valid definition, its `input_schema` and `output_schema` with `$ref` resolved)
- `GET /api/workflows/{file}/export?mode=stored|self_contained` (the **Download** above, as an attachment; 422 with the `errors` for references that resolve to nothing, 404 for a file that isn't listed)
- `POST /api/validate`, which returns the same as `GET /api/workflows/{file}` for a workflow definition sent as the request body (`application/json`, at most 2 MiB) and stores nothing.
- `GET /api/schemas` lists the schemas (`name`, `source` `yours` or `bundled`, `path`, `shadows`, `title`, `description`, `error`, `used_by` count) and the schema `directories` in search order
- `GET /api/schemas/{name}` (e.g. `common/workflow`) returns one with its `raw` and `resolved` forms and `used_by` (`file`, `prebuilt`, `workflow_id`, `workflow_name`, `where`), or 404 for a name that isn't listed.
- `POST /api/workflows/{file}` saves a workflow definition sent the same way into the workflows directory, byte-for-byte: only a valid one (else 422), only as a new file (409 if it exists), only under a relative `*.json` name inside the directory that doesn't start with `prebuilt:` (else 400).
- `POST /api/runs` starts a run, `{"file": ..., "input": {...}, "dry_run": false}` (same content type and limit), or a dry run of an unsaved definition, `{"definition": {...}, "input": {...}, "dry_run": true}` (tagged `draft`; 400 if not a dry run), and returns its `run_id` (202).
  It returns 409 for a real run of a workflow that [needs a model](running-workflows.md#without-a-model) without an `llm_client`, 404 for a file that isn't listed, and 422 with the `errors` from `preflight()`.
- `GET /api/workflows/{file}` and `POST /api/validate` also say how to `run` it: `needs_model` (it, or a workflow it runs, has a task node), `available` (a real run can start: a model is configured or none is needed), the `model`, an example `input` and `warnings` (one per task node whose `selected_model`, not a `${...}` template, neither the model registry nor the server lists, when one of them lists models; the Run panel shows them).
- `GET /api/models?refresh=1` lists the models to choose from: the model registry's, then those the base URL serves ([discovered](serving-models.md#discovering-the-served-models); `refresh=1` asks the server again), each with `model_id`, `source` (`registry`, `discovered` or `both`), `capabilities`, `context_window` and `loaded`, with the `default_model`, `discovered_from` (the base URL asked) and the `discovery_error`.
- `GET /api/tools` lists the tools of the studio's MCP servers (`tool_id`, `server`, `tool`, `description`, `parameters`, `side_effects`), with an `error` when a server can't be reached; with `GET /api/models` they are the choices for a field marked [`x-available`](../../agent_framework/docs/workflow_definition_schema.md#available-models-and-tools).
- `POST /api/builds` builds a workflow from a clarified task (task clarifier output), `{"task": {...}, "dry_run": false}`, as a run of the prebuilt workflow builder in the background, and returns its `run_id` (202). Its `GET /api/runs/{run_id}` has the result under `build` (with `build_run_id` its own `run_id`).
  It returns 422 for a task that isn't task clarifier output, and 409 without an `llm_client` or without a model (`default_model`, a model registry or an OpenAI client's base URL) to build with.
- `GET /api/runs/{run_id}` also lists the run's `escalations` (then those of the runs its [workflow nodes](../../agent_framework/docs/workflow_definition_schema.md#workflow-node) run, and theirs) and those child runs as `children`; a child run has `parent_run_id` and `parent_node_id`, and the workflow node's execution its `child_run_id`.
- `POST /api/runs/{run_id}/cancel` (`{"responder": ...}`) cancels a running or suspended run (202; 409 once it has finished).
- `GET /api/runs/{run_id}/events` streams the run's changes (run, node, and escalation status, and cancel requests) as Server-Sent Events until it has finished, and `GET /api/events` those of all runs from now on; both resume after the `Last-Event-ID` header (or `?after=<id>`).
- The same events as JSON pages: `GET /api/runs/{run_id}/event-log?after=` (`{"run_id", "events", "next_after", "finished"}`; pass `next_after` as `after` until `finished`) and `GET /api/logs?before=&after=&level=&source=&workflow_id=&q=&limit=` (log records, oldest first: the latest, or those before or after a cursor), `GET /api/event-log?after=&limit=` (all runs from the start, at most `limit` (100), `{"events", "next_after"}`).
  The log keeps events for `event_retention_days` (project setting, default 30): workers and the Studio's scheduler leader drop older ones hourly (one process at a time), except those of runs not finished yet; numbering goes on, so cursors stay valid.
- `GET /api/escalations?status=open,claimed&claimed_by=&unclaimed=1&run_id=&limit=` lists escalations with the `open_count`.
- `GET /api/escalations/{id}` returns one with its `events`, its `run` and the run's `graph`.
- `POST /api/escalations/{id}/claim`, `/release` and `/resolve` take `{"responder", "action", "response", "idempotency_key"}` and answer 409 on a conflict and 422 with the `errors` of an invalid response.

It serves only listed files: those in the workflows directory and the prebuilt ones.
Its validation is the engine's: `WorkflowValidator.validate()`, which `engine.validate()` and `execute()` use too; only hook and escalation handler names are left to the engine that runs the workflow.

## Project settings

The **Project** part of the Settings page is kept in `studio.json` beside `--store`
(without `--store`, in the current directory if there is one there, else in `~/.agent-framework/`, created on first use with `{"store": "sqlite:///workflow_status.sqlite", "assets": "store"}`, so the one database keeps your runs and your [assets](project-assets.md);
or the file given with `--settings FILE`).
Relative paths are relative to the file, so you can commit it with your workflows.
**Browse…** (**Add…** for the lists) next to each path opens a folder browser of the machine the studio runs on, anywhere on its disk (`GET /api/browse?path=&files=1`, names only, never contents; a browser's own file dialog can't give the page a real path).
A path inside the settings file's folder is filled in relative to it.

A setting with a flag in the table below has a command-line flag too; a flag overrides the file until you save on the Settings page.
**Save** checks the values (directories and files must exist, a model needs a base URL), writes the file and applies it to the next request, with no restart.
The API is `GET /api/settings` and `PUT /api/settings` (the whole object).

<!-- BEGIN GENERATED: studio-settings -->
| Setting | Meaning | Default | Flag |
|---|---|---|---|
| `store` | The status store, as for `--store`; read only when the studio starts | not set | `--store` |
| `assets` | Where your [workflows, schemas and prompts](project-assets.md) live: `files` (the directories of the next three settings) or `store` (in the status store, versioned) | `files` | `--assets` |
| `workflows` | Directory with your workflow definitions | not set | `--workflows` |
| `schemas` | Your schema directories, searched in order, before the bundled schemas | none | `--schemas` |
| `prompts` | Your prompt directories, searched in order, before the bundled prompts | none | `--prompts` |
| `mcp` | `mcp.json` with MCP servers that runs may use, beside the bundled ones | not set | `--mcp` |
| `model_registry` | Model registry that the workflow builder chooses models from | not set | `--model-registry` |
| `base_url` | OpenAI-compatible endpoint for runs started in the studio | not set | `--base-url` |
| `model` | The default model, for task nodes that choose none | not set | `--model` |
| `api_key_env` | Name of the environment variable that holds the API key; the key itself is never stored | `OPENAI_API_KEY` | none |
| `mcp_server` | Whether the Studio serves its [MCP server](mcp.md#mcp-server) at `/mcp`, for MCP clients and for workflows that name the server `agent-framework`: `on` or `off` | `on` | none |
| `mcp_disabled` | [MCP servers and tools](mcp.md#mcp-tools) switched off, so workflows can't use them, bundled ones included: `crm` (a server) or `crm/lookup_customer` (a tool); names of what isn't configured have no effect | none | none |
| `unattended_tools` | Tools with side effects (`ledger/book`) that tool nodes call [without a question](mcp.md#mcp-tools). Set only here, never in a workflow: an imported one could allow itself the call | none | none |
| `builder_workflows` | Workflows (`clarify.json`, `prebuilt:<file>`) that the workflow builder may [use as steps](building-workflows.md#existing-workflows-as-steps) | none | none |
| `max_builder_workflows` | The most workflows `builder_workflows` takes | 100 | none |
| `log_level` | What the Studio and workers [store of their log](status-logging.md) and show on their terminal, from this level up: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` or `OFF`; a run's page shows its part | `INFO` | none |
| `log_retention_days` | Days log records are kept | 30 | none |
| `max_jobs` | Most runs a [worker](#workflow-studio) process executes at a time, those waiting for a person not counted | no limit | `--max-jobs` (`agent-framework worker` only) |
| `analytics_last_runs` | [Analytics](analytics.md): the last N finished runs they cover | 50 | none |
| `degradation_delta` | Analytics: how much a rate must move between the newest 10 runs and the rest to be a trend, in percentage points | 10 | none |
| `degradation_min_executions` | Analytics: how many executions a trend needs | 10 | none |
| `hold_back_decisions` | The Inbox [holds back](analytics.md#recommendations) suggestions that people keep declining: it looks at the last N decisions on a source's suggestions of one kind in the workflow | 10 | none |
| `hold_back_below` | It holds them back when less than this percentage of those decisions accepted | 10 | none |
| `event_retention_days` | Days the event log keeps the events of finished runs | 30 | none |
| `checkpoint_retention_days` | Days a run that didn't succeed can be resumed: its checkpoints are kept that long | 30 | none |
| `workflow_timeout_seconds` | Time limit of a run, in seconds, where the workflow sets none | 1800 | none |
| `node_timeout_seconds` | Time limit per attempt of a task node, in seconds, where the node sets none | no limit | none |
| `workflow_timeout_override_seconds` | Replaces the time limit that workflows set, prebuilt workflows included, in seconds | not set | none |
| `node_timeout_override_seconds` | Replaces the time limit that task nodes set, prebuilt workflows included, in seconds | not set | none |
| `default_max_tokens` | Token limit per LLM request of a task node, where the node sets none | not sent: the server decides | none |
| `max_tokens_override` | Replaces the token limit per LLM request that task nodes set, prebuilt workflows included | not set | none |
| `default_token_budget` | Token budget of a run, where the workflow sets none | no limit | none |
| `token_budget_override` | Replaces the token budget that workflows set, prebuilt workflows included | not set | none |
<!-- END GENERATED: studio-settings -->

The time and token limits apply to runs started in the studio (how limits work: [Failure Semantics](running-workflows.md#failure-semantics)).

`store` is the status store, as for `--store`: a TinyDB `.json` file, or SQLite (a `.sqlite` file or `sqlite:///path`), either created if missing (see [Choosing a store](stores.md)).
With it set, `--store` can be left out.
Unlike the other fields it is read only when the studio starts: a new store saved here applies after a restart, and *Server* shows which one until then.
Saving copies no data: **Copy all data to the new store**, shown when you change the field, copies everything into the new store first (it must be empty or new; see [Moving to another store](stores.md#moving-to-another-store)).

`model`, the default model, is a dropdown of the models the model registry and the server at the saved `base_url` list, as in the Create page's node forms, and says how many are listed or why the server's are missing.
*Other* takes any other ID; with no model listed, the field is a text box.

For example, a `studio.json` that replaces the flags of the example above:

```json
{"workflows": "workflows", "prompts": ["prompts"], "base_url": "http://localhost:8000/v1", "model": "Qwen/Qwen2.5-7B-Instruct"}
```

## Forms

One component shows every JSON value with fields: the input on the Run panel and of a schedule, the captured input and output of a run and its nodes, and the Inbox's questions and answers.

- **To fill in**, from a JSON Schema: text, numbers, yes/no, choices for enums, lists one per line, nested objects, and raw JSON for anything else. A `readOnly` property has no field. A field marked [`x-available`](../../agent_framework/docs/workflow_definition_schema.md#available-models-and-tools) is a picker of the models (`GET /api/models`) or tools (`GET /api/tools`) that match its filters: a single choice for a string, checkboxes up to `maxItems` for an array, a chosen value no longer available still listed.
- **To read**, from the value: the fields it has, in the schema's order and with its titles and descriptions, then those the schema doesn't name. Without a schema the keys name them. Objects nested more than three deep and those or lists with over 50 entries are JSON trees.
- **Each field** has **Copy** (a list one item per line, an object as JSON) and, to fill in, **Paste**, which reads the same back; a text field also has **Upload** for a text file (UTF-8), and a long text **Download** as `.txt`, also to read. Text that doesn't fit the field's type or choices is refused with the reason, and the field keeps its value.

## Help

The user guide is the Markdown files in `agent_framework/studio/static/guide/`, so they come with the package and need no internet access.
**?** opens the page (and heading) for the part of the Studio you are in, and a run that failed, was cancelled or abandoned opens *When a Run Fails*.
How the pages are shown, and the Markdown they may use, is in [Architecture](../ARCHITECTURE.md#studio-ui).
