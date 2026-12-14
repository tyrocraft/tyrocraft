// Workflow Studio: read-only views of recorded runs, refreshed while they change.
// Routes: #/?workflow_id=&status=  (run list)   #/runs/<run_id>  (run detail)
"use strict";

const view = document.getElementById("view");
const liveIndicator = document.getElementById("live");
const RUN_STATUSES = ["running", "succeeded", "failed"];
const LIST_REFRESH_MS = 5000; // the run list, always
const RUN_REFRESH_MS = 2000; // a run's detail, while it is running
let diagramCount = 0;
let generation = 0; // bumped on navigation: stops the previous page's refreshes
let timer = null;
let resume = null; // refreshes the current page (when the tab becomes visible again)
// What the user unfolded in captured inputs/outputs; kept across live refreshes
const expandedNodes = new Set(); // node_run_ids whose input/output row is open
const runInputs = new Map(); // workflow file -> the run input being edited (kept across redraws)
const treeState = new Map(); // JSON tree path -> open (true/false); unset means the default
const expandedPrompts = new Set(); // workflow node prompt rows the user opened
const LONG_STRING = 300; // strings longer than this are clipped until "show more"

mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });

// A DOM element; string and number children become text, never HTML.
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

function badge(status, label = status) {
  return el("span", { class: `status ${status}` }, label || "unknown");
}

// Runs started as a dry run in the studio: their outputs are placeholders
function dryRunBadge(run) {
  return (run.tags || []).includes("dry-run") ? [" ", badge("skipped", "dry run")] : null;
}

function validity(valid, errorCount) {
  return valid
    ? badge("succeeded", "valid")
    : badge("failed", `invalid${errorCount ? ` (${errorCount})` : ""}`);
}

// URL of a workflow file's page / API resource ("nested/a.json" keeps its "/")
function workflowPath(file) {
  return file.split("/").map(encodeURIComponent).join("/");
}

async function diagramElement(text, missing) {
  const graph = el("div", { class: "diagram" });
  if (!text) {
    graph.append(el("p", { class: "muted" }, missing));
    return graph;
  }
  try {
    const { svg } = await mermaid.render(`graph-${diagramCount++}`, text);
    graph.innerHTML = svg; // sanitized by Mermaid (securityLevel "strict")
  } catch (error) {
    graph.append(el("p", { class: "error" }, `The graph can't be drawn: ${error.message}`));
  }
  return graph;
}

// A JSON value as a collapsible tree. key identifies it across refreshes. openLevels: how
// many levels start open (0: all folded); by default the root and its small children.
function jsonTree(value, key, depth = 0, label = null, openLevels = null) {
  const name = label === null ? null : el("span", { class: "json-key" }, `${label}: `);
  if (value === null || typeof value !== "object") {
    return el("div", { class: "json-line" }, name, jsonScalar(value, key));
  }
  const entries = Array.isArray(value) ? value.map((v, i) => [i, v]) : Object.entries(value);
  const summary = Array.isArray(value)
    ? `[${entries.length} item${entries.length === 1 ? "" : "s"}]`
    : `{${entries.length} key${entries.length === 1 ? "" : "s"}}`;
  if (!entries.length) {
    return el("div", { class: "json-line" }, name, el("span", { class: "muted" }, Array.isArray(value) ? "[]" : "{}"));
  }
  const openByDefault = openLevels === null
    ? depth === 0 || (depth === 1 && entries.length <= 10)
    : depth < openLevels;
  const open = treeState.has(key) ? treeState.get(key) : openByDefault;
  const details = el("details", {
    class: "json-node",
    ontoggle: (event) => treeState.set(key, event.target.open),
  },
  el("summary", {}, name, el("span", { class: "muted" }, summary)),
  el("div", { class: "json-children" },
    entries.map(([k, v]) => jsonTree(v, `${key}/${k}`, depth + 1, String(k), openLevels))));
  details.open = open;
  return details;
}

function jsonScalar(value, key) {
  if (typeof value !== "string") return el("span", { class: `json-${value === null ? "null" : typeof value}` }, String(value));
  if (value === "[redacted]") return el("span", { class: "json-redacted", title: "Redacted by the status logger" }, value);
  if (value.length <= LONG_STRING) return el("span", { class: "json-string" }, JSON.stringify(value));
  const full = treeState.get(`${key}:full`) === true;
  const toggle = (showFull) => (event) => {
    treeState.set(`${key}:full`, showFull);
    event.target.parentElement.replaceWith(jsonScalar(value, key));
  };
  return full
    ? el("span", { class: "json-string" }, JSON.stringify(value),
      el("button", { class: "link", onclick: toggle(false) }, "show less"))
    : el("span", { class: "json-string" },
      JSON.stringify(value.slice(0, LONG_STRING)).slice(0, -1) + "…\"",
      el("button", { class: "link", onclick: toggle(true) }, `show all ${value.length} characters`));
}

// One captured input or output: its size and its JSON tree (or a truncated preview)
function payloadPanel(payload, title, key) {
  if (!payload) return el("div", { class: "payload" }, el("h4", {}, title), el("p", { class: "muted" }, "Not recorded."));
  return el("div", { class: "payload" },
    el("h4", {}, title, el("span", { class: "muted" }, ` ${bytes(payload.size_bytes)}`)),
    payload.truncated
      ? [
        el("p", { class: "muted" },
          `Truncated: showing the first ${bytes(payload.preview.length)} of ${bytes(payload.size_bytes)}, ` +
          "since the payload was larger than the status logger's max_payload_bytes."),
        el("pre", { class: "json" }, payload.preview),
      ]
      : el("div", { class: "json" }, jsonTree(payload.data, key)));
}

// Input on the left, output on the right
function payloadPair(input, output, key, titles = ["Input", "Output"]) {
  return el("div", { class: "payload-pair" },
    payloadPanel(input, titles[0], `${key}:input`),
    payloadPanel(output, titles[1], `${key}:output`));
}

function bytes(n) {
  if (n === null || n === undefined) return "";
  return n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function duration(ms) {
  if (ms === null || ms === undefined) return "";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function time(iso) {
  return iso ? new Date(iso).toLocaleString() : "";
}

async function fetchJson(url) {
  const response = await fetch(url);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || response.statusText);
  return body;
}

// Replace target's content; arrays are flattened, null and undefined skipped (as in el)
function fill(target, ...children) {
  target.replaceChildren(...children.flat(Infinity).filter((child) => child !== null && child !== undefined));
}

function show(...children) {
  fill(view, ...children);
}

function setLive(state) {
  liveIndicator.className = state ? `live ${state}` : "live";
  liveIndicator.textContent = { on: "● Live", offline: "Reconnecting…" }[state] || "";
}

function renderList(data, params) {
  const filter = (name, label, options) =>
    el("label", {}, label,
      el("select", {
        name,
        onchange: (event) => {
          if (event.target.value) params.set(name, event.target.value);
          else params.delete(name);
          location.hash = `#/?${params}`;
        },
      },
      el("option", { value: "" }, "all"),
      options.map((value) => {
        const option = el("option", { value }, value);
        if (params.get(name) === value) option.selected = true;
        return option;
      })));

  const rows = data.runs.map((run) =>
    el("tr", {
      class: "clickable",
      tabindex: "0",
      onclick: () => { location.hash = `#/runs/${encodeURIComponent(run.run_id)}`; },
      onkeydown: (event) => {
        if (event.key === "Enter") location.hash = `#/runs/${encodeURIComponent(run.run_id)}`;
      },
    },
    el("td", {}, run.workflow_name || run.workflow_id, el("div", { class: "muted" }, run.workflow_id)),
    el("td", {}, run.version ?? ""),
    el("td", {}, badge(run.status), dryRunBadge(run)),
    el("td", {}, time(run.started_at)),
    el("td", { class: "num" }, duration(run.duration_ms)),
    el("td", { class: "num" }, run.nodes_executed ?? ""),
    el("td", { class: "num" }, run.nodes_failed ?? "")));

  show(
    el("h2", {}, "Runs"),
    el("div", { class: "filters" },
      // keep a selected workflow that has no runs (e.g. linked from its page) selectable
      filter("workflow_id", "Workflow", [...new Set([...data.workflow_ids, params.get("workflow_id")].filter(Boolean))].sort()),
      filter("status", "Status", RUN_STATUSES)),
    rows.length
      ? el("table", {},
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", {}, "Version"), el("th", {}, "Status"),
          el("th", {}, "Started"), el("th", { class: "num" }, "Duration"),
          el("th", { class: "num" }, "Nodes executed"), el("th", { class: "num" }, "Nodes failed"))),
        el("tbody", {}, rows))
      : el("p", { class: "empty" },
        params.get("workflow_id") || params.get("status") ? "No runs match these filters." : "No runs recorded yet."));
}

async function renderRun(run) {
  const summary = el("dl", { class: "summary" },
    [
      ["Workflow", run.workflow_file
        ? el("a", { href: `#/workflows/${workflowPath(run.workflow_file)}` },
          `${run.workflow_name || run.workflow_id} (${run.workflow_id})`)
        : `${run.workflow_name || run.workflow_id} (${run.workflow_id})`],
      ["Version", run.version ?? ""],
      ["Run ID", run.run_id],
      ["Status", [badge(run.status), dryRunBadge(run)]],
      ["Started", time(run.started_at)],
      ["Finished", time(run.finished_at)],
      ["Duration", duration(run.duration_ms)],
      ["Nodes", run.status === "running"
        ? `${run.nodes.length} node executions so far`
        : `${run.nodes_executed ?? "?"} executed, ${run.nodes_failed ?? "?"} failed`],
    ].map(([term, value]) => [el("dt", {}, term), el("dd", {}, value)]));

  const graph = await diagramElement(run.diagram,
    `No definition of ${run.workflow_id} version ${run.version} in the workflows directory, ` +
    "so the graph can't be drawn.");

  // Node executions as a tree: each under the container that ran it (in start order)
  const runIds = new Set(run.nodes.map((node) => node.node_id));
  const childrenOf = {};
  for (const node of run.nodes) {
    const parent = runIds.has(node.parent_node_id) ? node.parent_node_id : "";
    (childrenOf[parent] ||= []).push(node);
  }
  const ordered = [];
  const expanded = new Set(); // a container run several times lists its children once
  const visit = (parent, level) => {
    for (const node of childrenOf[parent] || []) {
      ordered.push([node, level]);
      if (!expanded.has(node.node_id)) {
        expanded.add(node.node_id);
        visit(node.node_id, level + 1);
      }
    }
  };
  visit("", 0);
  // Captured inputs and outputs: of the run (node_run_id null) and of each node execution
  const payloads = {};
  for (const payload of run.payloads || []) {
    payloads[`${payload.node_run_id ?? "run"}:${payload.kind}`] = payload;
  }
  const captured = (run.payloads || []).length > 0;
  const columns = captured ? 10 : 9;
  const tbody = el("tbody", {});

  const nodeRow = (node, level) => {
    const input = payloads[`${node.node_run_id}:input`];
    const output = payloads[`${node.node_run_id}:output`];
    const hasData = Boolean(input || output);
    const expanded = hasData && expandedNodes.has(node.node_run_id);
    const toggle = hasData
      ? el("button", {
        class: "link",
        "aria-expanded": String(expanded),
        onclick: () => {
          if (expandedNodes.has(node.node_run_id)) expandedNodes.delete(node.node_run_id);
          else expandedNodes.add(node.node_run_id);
          const [row, detail] = nodeRow(node, level);
          const current = tbody.querySelector(`tr[data-node-run="${node.node_run_id}"]`);
          const next = current.nextElementSibling;
          if (next && next.classList.contains("payload-row")) next.remove();
          current.replaceWith(row);
          if (detail) row.after(detail);
        },
      }, expanded ? "Hide ▾" : "Input / output ▸")
      : null;
    const row = el("tr", { "data-node-run": node.node_run_id },
      el("td", {}, el("span", { class: "indent", style: `width:${level * 16}px` }), node.node_id,
        node.loop_iteration !== null && node.loop_iteration !== undefined
          ? el("span", { class: "muted" }, ` [iteration ${node.loop_iteration}]`) : null),
      el("td", {}, node.node_type),
      el("td", {}, badge(node.status)),
      el("td", { class: "num" }, duration(node.duration_ms)),
      el("td", { class: "num" }, node.attempts ?? ""),
      el("td", {}, node.model ?? ""),
      el("td", { class: "num" }, node.total_tokens ?? ""),
      el("td", { class: "num" }, node.tool_calls ?? ""),
      el("td", { class: "error" }, node.error ?? ""),
      captured ? el("td", {}, toggle) : null);
    const detail = expanded
      ? el("tr", { class: "payload-row" },
        el("td", { colspan: String(columns) }, payloadPair(input, output, node.node_run_id)))
      : null;
    return [row, detail];
  };
  for (const [node, level] of ordered) {
    const [row, detail] = nodeRow(node, level);
    tbody.append(row);
    if (detail) tbody.append(detail);
  }

  const toolRows = run.tool_calls.map((call) =>
    el("tr", {},
      el("td", {}, call.node_id ?? ""),
      el("td", {}, `${call.server}.${call.tool}`),
      el("td", {}, badge(call.status)),
      el("td", { class: "num" }, duration(call.duration_ms)),
      el("td", { class: "num" }, call.argument_chars ?? ""),
      el("td", { class: "num" }, call.result_chars ?? ""),
      el("td", { class: "error" }, call.error_type ?? "")));

  show(
    el("p", {}, el("a", { href: "#/" }, "← All runs")),
    el("h2", {}, run.workflow_name || run.workflow_id),
    summary,
    run.error ? el("p", { class: "error" }, run.error) : null,
    el("h3", {}, "Graph"),
    graph,
    run.diagram
      ? el("div", { class: "legend" },
        ["succeeded", "failed", "skipped", "running", "not_run"].map((s) =>
          el("span", { class: `status ${s}` }, s.replace("_", " "))))
      : null,
    el("h3", {}, "Input and output"),
    captured
      ? payloadPair(payloads["run:input"], payloads["run:output"], "run", ["Workflow input", "Workflow output"])
      : el("p", { class: "muted" },
        "Inputs and outputs weren't captured for this run. To record them, create the status logger " +
        "with WorkflowStatusLogger(capture_payloads=True)."),
    el("h3", {}, "Node executions"),
    el("table", {},
      el("thead", {}, el("tr", {},
        el("th", {}, "Node"), el("th", {}, "Type"), el("th", {}, "Status"),
        el("th", { class: "num" }, "Duration"), el("th", { class: "num" }, "Attempts"),
        el("th", {}, "Model"), el("th", { class: "num" }, "Tokens"),
        el("th", { class: "num" }, "Tool calls"), el("th", {}, "Error"),
        captured ? el("th", {}, "Data") : null)),
      tbody),
    toolRows.length
      ? [
        el("h3", {}, "Tool calls"),
        el("table", {},
          el("thead", {}, el("tr", {},
            el("th", {}, "Node"), el("th", {}, "Tool"), el("th", {}, "Status"),
            el("th", { class: "num" }, "Duration"), el("th", { class: "num" }, "Argument chars"),
            el("th", { class: "num" }, "Result chars"), el("th", {}, "Error"))),
          el("tbody", {}, toolRows)),
      ]
      : null);
}

function renderWorkflows(data) {
  const rows = data.workflows.map((workflow) => {
    const open = () => { location.hash = `#/workflows/${workflowPath(workflow.file)}`; };
    return el("tr", {
      class: "clickable",
      tabindex: "0",
      onclick: open,
      onkeydown: (event) => { if (event.key === "Enter") open(); },
    },
    el("td", { class: "mono" }, workflow.file),
    el("td", {}, workflow.workflow_name ?? "", el("div", { class: "muted" }, workflow.workflow_id ?? "")),
    el("td", {}, workflow.version ?? ""),
    el("td", { class: "num" }, workflow.node_count ?? ""),
    el("td", {}, validity(workflow.valid, workflow.error_count)));
  });
  show(
    el("h2", {}, "Workflows"),
    data.directory
      ? el("p", { class: "muted" }, `Definitions in ${data.directory}. Add or change a file there and it shows up here.`)
      : el("p", { class: "empty" },
        "No workflows directory: start the studio with --workflows DIR to see its definitions."),
    rows.length
      ? el("table", {},
        el("thead", {}, el("tr", {},
          el("th", {}, "File"), el("th", {}, "Workflow"), el("th", {}, "Version"),
          el("th", { class: "num" }, "Nodes"), el("th", {}, "Validation"))),
        el("tbody", {}, rows))
      : data.directory ? el("p", { class: "empty" }, "No JSON files in this directory.") : null);
}

// A node's model requirements as a folded JSON tree
function requirements(node, key) {
  const required = node.agent_component?.model_requirements;
  if (required === undefined || required === null) return "";
  return el("div", { class: "json json-inline" }, jsonTree(required, key, 0, null, 0));
}

async function renderWorkflow(detail) {
  show(
    el("p", {}, el("a", { href: "#/workflows" }, "← All workflows")),
    el("h2", {}, (detail.definition || {}).workflow_name || detail.file),
    detail.valid ? runForm(detail) : null,
    await workflowSections(detail));
}

// Starts a run of a saved workflow (POST /api/runs) and opens its live run page
function runForm(detail) {
  const run = detail.run;
  const input = el("textarea", {
    class: "draft run-input",
    rows: "6",
    spellcheck: "false",
    "aria-label": "Workflow input (JSON)",
  });
  input.value = runInputs.get(detail.file) ?? JSON.stringify(run.input ?? {}, null, 2);
  input.addEventListener("input", () => runInputs.set(detail.file, input.value));
  const message = el("div", {});
  const buttons = [];
  const start = async (dryRun) => {
    let workflowInput;
    try {
      workflowInput = JSON.parse(input.value);
    } catch (error) {
      fill(message, el("p", { class: "error" }, `The input is not JSON: ${error.message}`));
      return;
    }
    for (const button of buttons) button.disabled = true;
    fill(message, el("p", { class: "muted" }, "Starting…"));
    try {
      const response = await fetch("api/runs", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ file: detail.file, input: workflowInput, dry_run: dryRun }),
      });
      const body = await response.json();
      if (response.status === 202) {
        location.hash = `#/runs/${encodeURIComponent(body.run_id)}`;
        return;
      }
      fill(message, el("p", { class: "error" }, body.error),
        body.errors ? el("ul", { class: "errors" }, body.errors.map((e) => el("li", {}, e))) : null);
    } catch (error) {
      fill(message, el("p", { class: "error" }, error.message));
    }
    buttons[0].disabled = !run.available;
    buttons[1].disabled = false;
  };
  buttons.push(
    el("button", { onclick: () => start(false), ...(run.available ? {} : { disabled: "" }) },
      run.model ? `Run with ${run.model}` : "Run"),
    el("button", { onclick: () => start(true) }, "Dry run"));
  return el("details", { class: "run-form", open: "" },
    el("summary", {}, "Run"),
    el("p", { class: "muted" },
      run.available
        ? "Runs with the studio's model, in the background; the run page shows it live."
        : "Start the studio with --base-url URL (and --model NAME) to run with a model.",
      " A dry run needs no model: each task node answers with the smallest valid output for its schema."),
    input,
    el("div", { class: "create-actions" }, buttons),
    message);
}

// The sections of a workflow page for a describe() response (GET /api/workflows/{file},
// POST /api/validate): summary, errors, names left to the engine, graph, plan, nodes
async function workflowSections(detail) {
  const definition = detail.definition || {};
  const context = detail.file ? `workflow:${detail.file}` : "draft"; // keys tree state
  const nodes = Array.isArray(definition.nodes) ? definition.nodes.filter((n) => n && typeof n === "object") : [];
  const plan = detail.plan;

  const summary = el("dl", { class: "summary" },
    [
      detail.file ? ["File", el("span", { class: "mono" }, detail.file)] : null,
      ["Workflow ID", definition.workflow_id ?? ""],
      ["Version", definition.version ?? ""],
      ["Strategy", definition.execution_strategy ?? ""],
      ["Description", definition.description ?? ""],
      ["Validation", validity(detail.valid, detail.errors.length)],
    ].filter(Boolean).map(([term, value]) => [el("dt", {}, term), el("dd", {}, value)]));

  const graph = await diagramElement(detail.diagram, "This file can't be drawn as a workflow graph.");

  const planSection = plan
    ? [
      el("p", {}, "Stages: the nodes in a stage can run in parallel (top-level nodes only)."),
      el("ol", { class: "stages" }, plan.parallel_groups.map((group) => el("li", {}, group.join(", ")))),
      el("dl", { class: "summary" },
        Object.entries(plan.contained_nodes).map(([container, children]) =>
          [el("dt", {}, `${container} runs`), el("dd", {}, children.join(", "))]),
        el("dt", {}, "Critical path"), el("dd", {}, plan.critical_path.join(" → ")),
        el("dt", {}, "Output nodes"), el("dd", {}, plan.output_nodes.join(", "))),
    ]
    : el("p", { class: "muted" }, "No execution plan until the validation errors are fixed.");

  // Task nodes: a "Prompt" toggle opens a full-width row with the prompt template
  const prompts = detail.prompts || {};
  const tbody = el("tbody", {});
  const nodeRow = (node) => {
    const key = `${context}:prompt:${node.node_id}`;
    const prompt = prompts[node.node_id];
    const open = Boolean(prompt) && expandedPrompts.has(key);
    const toggle = prompt
      ? el("button", {
        class: "link",
        "aria-expanded": String(open),
        onclick: () => {
          if (expandedPrompts.has(key)) expandedPrompts.delete(key);
          else expandedPrompts.add(key);
          const current = tbody.querySelector(`tr[data-node="${node.node_id}"]`);
          const next = current.nextElementSibling;
          if (next && next.classList.contains("prompt-row")) next.remove();
          const [row, extra] = nodeRow(node);
          current.replaceWith(row);
          if (extra) row.after(extra);
        },
      }, open ? "Hide ▾" : "Prompt ▸")
      : null;
    const row = el("tr", { "data-node": node.node_id },
      el("td", {}, node.node_id ?? ""),
      el("td", {}, node.node_type ?? ""),
      el("td", {}, node.name ?? "", node.description ? el("div", { class: "muted" }, node.description) : null),
      el("td", {}, Array.isArray(node.dependencies) ? node.dependencies.join(", ") : ""),
      el("td", {}, requirements(node, `${context}:requirements:${node.node_id}`)),
      el("td", {}, toggle));
    const extra = open
      ? el("tr", { class: "prompt-row" }, el("td", { colspan: "6" },
        prompt.error
          ? el("p", { class: "error" }, `The prompt can't be built: ${prompt.error}`)
          : [
            el("p", { class: "muted" },
              "The prompt the node's first attempt sends. At run time its input replaces the " +
              "placeholder; with memory, \"Lessons from previous runs\" are added to the system " +
              "prompt, and retries send fuller schema guidance."),
            el("pre", { class: "prompt" }, prompt.template),
          ]))
      : null;
    return [row, extra];
  };
  for (const node of nodes) {
    const [row, extra] = nodeRow(node);
    tbody.append(row);
    if (extra) tbody.append(extra);
  }

  return [
    summary,
    detail.errors.length
      ? [el("h3", {}, "Validation errors"), el("ul", { class: "errors" }, detail.errors.map((e) => el("li", {}, e)))]
      : null,
    detail.unchecked_references.length
      ? [
        el("h3", {}, "Checked by your engine"),
        el("p", { class: "muted" },
          "Hooks and escalation handlers name functions your application registers with the engine; " +
          "the engine checks them when it runs the workflow."),
        el("table", {},
          el("thead", {}, el("tr", {}, el("th", {}, "Where"), el("th", {}, "Function"))),
          el("tbody", {}, detail.unchecked_references.map((ref) =>
            el("tr", {}, el("td", { class: "mono" }, ref.where), el("td", { class: "mono" }, ref.name))))),
      ]
      : null,
    el("h3", {}, "Graph"),
    graph,
    detail.diagram ? el("p", { class: "muted" }, "○ start, ◎ end after each output node, × decision, + parallel split and join, ↻ loop.") : null,
    el("h3", {}, "Execution plan"),
    planSection,
    nodes.length
      ? [
        el("h3", {}, "Nodes"),
        el("table", {},
          el("thead", {}, el("tr", {},
            el("th", {}, "Node"), el("th", {}, "Type"), el("th", {}, "Name"),
            el("th", {}, "Dependencies"), el("th", {}, "Model requirements"), el("th", {}, ""))),
          tbody),
      ]
      : null,
    detail.definition
      ? [
        el("h3", {}, "Definition"),
        el("div", { class: "json" }, jsonTree(detail.definition, `${context}:definition`, 0, null, 1)),
      ]
      : null,
    detail.file && definition.workflow_id
      ? el("p", {}, el("a", { href: `#/?${new URLSearchParams({ workflow_id: definition.workflow_id })}` },
        "Runs of this workflow →"))
      : null,
  ];
}

// The Create page's draft, kept when you navigate away and back
const draft = { text: "", name: "" };

// Create: paste, open or drop a workflow JSON, check it with the engine's validation, save it
function renderCreate(data) {
  const result = el("div", { class: "create-result" });
  const textarea = el("textarea", {
    class: "draft",
    rows: "16",
    spellcheck: "false",
    "aria-label": "Workflow definition (JSON)",
    placeholder: "Paste a workflow definition (JSON) here, open a file, or drop a .json file on this box.",
  });
  textarea.value = draft.text;
  textarea.addEventListener("input", () => { draft.text = textarea.value; });
  textarea.addEventListener("paste", () => setTimeout(check, 0)); // after the pasted text is in

  const load = async (file) => {
    textarea.value = draft.text = await file.text();
    await check();
  };
  const fileInput = el("input", {
    type: "file",
    accept: ".json,application/json",
    hidden: "",
    onchange: (event) => { if (event.target.files[0]) load(event.target.files[0]); },
  });
  textarea.addEventListener("dragover", (event) => { event.preventDefault(); textarea.classList.add("dragging"); });
  textarea.addEventListener("dragleave", () => textarea.classList.remove("dragging"));
  textarea.addEventListener("drop", (event) => {
    event.preventDefault();
    textarea.classList.remove("dragging");
    if (event.dataTransfer.files[0]) load(event.dataTransfer.files[0]);
  });

  async function post(url) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: textarea.value,
    });
    return { response, body: await response.json() };
  }

  async function check() {
    draft.text = textarea.value;
    if (!textarea.value.trim()) {
      fill(result);
      return;
    }
    const { response, body } = await post("api/validate");
    if (!response.ok) {
      fill(result, el("p", { class: "error" }, body.error));
      return;
    }
    const workflowId = body.definition?.workflow_id;
    if (body.valid && !draft.name && workflowId) draft.name = `${workflowId}.json`;
    fill(result,
      el("h3", {}, body.definition?.workflow_name || workflowId || "Result"),
      body.valid ? saveForm() : null,
      await workflowSections(body));
  }

  function saveForm() {
    if (!data.directory) {
      return el("p", { class: "muted" },
        "Start the studio with --workflows DIR to save workflows into a folder.");
    }
    const name = el("input", { class: "mono", type: "text", size: "40", "aria-label": "File name" });
    name.value = draft.name;
    name.addEventListener("input", () => { draft.name = name.value; });
    const message = el("div", {});
    const save = async () => {
      const { response, body } = await post(`api/workflows/${workflowPath(name.value.trim())}`);
      if (response.status === 201) {
        fill(message, el("p", {}, "Saved as ",
          el("a", { href: `#/workflows/${workflowPath(body.file)}` }, body.file), "."));
        draft.name = "";
      } else {
        fill(message, el("p", { class: "error" }, body.error),
          body.errors ? el("ul", { class: "errors" }, body.errors.map((e) => el("li", {}, e))) : null);
      }
    };
    return el("div", { class: "save" },
      el("label", {}, `Save into ${data.directory} as `, name),
      " ",
      el("button", { onclick: save }, "Save"),
      el("p", { class: "muted" }, "Saves only a valid workflow, as a new file; existing files are never overwritten."),
      message);
  }

  show(
    el("h2", {}, "Create"),
    el("p", { class: "muted" },
      "Check a workflow definition with the engine's validation and save it into the workflows folder."),
    textarea,
    el("div", { class: "create-actions" },
      el("button", { onclick: check }, "Check"),
      el("button", { onclick: () => fileInput.click() }, "Open file…"),
      fileInput),
    result);
  if (draft.text.trim()) check();
}

// Shows the page for the current hash and keeps it up to date: refetches its
// data at the page's interval and redraws only when the data changed.
async function route() {
  const current = ++generation;
  clearTimeout(timer);
  const hash = location.hash.replace(/^#/, "") || "/";
  const match = hash.match(/^\/runs\/(.+)$/);
  const workflowMatch = hash.match(/^\/workflows\/(.+)$/);
  const section = hash.startsWith("/workflows") ? "workflows" : hash === "/create" ? "create" : "runs";
  for (const link of document.querySelectorAll("nav a")) {
    link.classList.toggle("active", link.dataset.section === section);
  }
  let page;
  if (workflowMatch) {
    const file = workflowMatch[1].split("/").map(decodeURIComponent).join("/");
    page = {
      url: `api/workflows/${workflowPath(file)}`,
      render: renderWorkflow,
      interval: () => LIST_REFRESH_MS,
    };
  } else if (hash === "/create") {
    // Rendered once (the draft is the user's); the workflows list says where saves go
    page = { url: "api/workflows", render: renderCreate, interval: () => null };
  } else if (hash === "/workflows") {
    page = { url: "api/workflows", render: renderWorkflows, interval: () => LIST_REFRESH_MS };
  } else if (match) {
    page = {
      url: `api/runs/${encodeURIComponent(decodeURIComponent(match[1]))}`,
      render: renderRun,
      interval: (run) => (run.status === "running" ? RUN_REFRESH_MS : null),
    };
  } else {
    const params = new URLSearchParams(hash.split("?")[1] || "");
    const query = new URLSearchParams();
    for (const key of ["workflow_id", "status"]) if (params.get(key)) query.set(key, params.get(key));
    page = {
      url: `api/runs?${query}`,
      render: (data) => renderList(data, params),
      interval: () => LIST_REFRESH_MS,
    };
  }

  let shown = null; // the JSON on screen
  const refresh = async () => {
    clearTimeout(timer);
    if (current !== generation || document.hidden) return; // resumed on visibilitychange
    let interval;
    try {
      const data = await fetchJson(page.url);
      if (current !== generation) return;
      const text = JSON.stringify(data);
      if (text !== shown) {
        await page.render(data);
        shown = text;
      }
      interval = page.interval(data);
      setLive(interval === null ? null : "on");
    } catch (error) {
      if (current !== generation) return;
      if (shown === null) {
        setLive(null);
        show(el("p", {}, el("a", { href: "#/" }, "← All runs")), el("p", { class: "error" }, error.message));
        return;
      }
      interval = LIST_REFRESH_MS; // keep what is shown, retry (e.g. the server restarts)
      setLive("offline");
    }
    if (interval !== null) timer = setTimeout(refresh, interval);
  };
  resume = refresh;
  await refresh();
}

window.addEventListener("hashchange", route);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && resume) resume();
});
route();
