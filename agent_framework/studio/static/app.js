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
const openPayloads = new Set(); // payload views the user opened; kept open across refreshes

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

// A captured input or output as collapsible JSON (key: stays open across refreshes)
function payloadView(payload, label, key) {
  if (!payload) return el("span", { class: "muted" }, "–");
  const details = el("details", {
    ontoggle: (event) => {
      if (event.target.open) openPayloads.add(key);
      else openPayloads.delete(key);
    },
  },
  el("summary", {}, `${label} (${bytes(payload.size_bytes)}${payload.truncated ? ", truncated" : ""})`),
  payload.truncated
    ? [
      el("p", { class: "muted" },
        `Showing the first ${bytes(payload.preview.length)} of ${bytes(payload.size_bytes)}: ` +
        "the payload was larger than the status logger's max_payload_bytes."),
      el("pre", { class: "json" }, payload.preview),
    ]
    : el("pre", { class: "json" }, JSON.stringify(payload.data, null, 2)));
  details.open = openPayloads.has(key);
  return details;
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

function show(...children) {
  view.replaceChildren(...children.flat(Infinity).filter((child) => child !== null && child !== undefined));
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
    el("td", {}, badge(run.status)),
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
      ["Status", badge(run.status)],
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
  const nodeData = (node) => {
    const input = payloads[`${node.node_run_id}:input`];
    const output = payloads[`${node.node_run_id}:output`];
    if (!input && !output) return null;
    return [
      input ? payloadView(input, "Input", `${node.node_run_id}:input`) : null,
      output ? payloadView(output, "Output", `${node.node_run_id}:output`) : null,
    ];
  };

  const nodeRows = ordered.map(([node, level]) =>
    el("tr", {},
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
      captured ? el("td", { class: "data" }, nodeData(node)) : null));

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
      ? el("div", { class: "payloads" },
        payloadView(payloads["run:input"], "Workflow input", "run:input"),
        payloadView(payloads["run:output"], "Workflow output", "run:output"))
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
        captured ? el("th", {}, "Input / output") : null)),
      el("tbody", {}, nodeRows)),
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

function requirements(node) {
  const required = node.agent_component?.model_requirements;
  if (!required || typeof required !== "object") return "";
  return Object.entries(required)
    .map(([key, value]) => `${key}: ${
      Array.isArray(value) ? value.join(", ") : typeof value === "string" ? value : JSON.stringify(value)}`)
    .join("; ");
}

async function renderWorkflow(detail) {
  const definition = detail.definition || {};
  const nodes = Array.isArray(definition.nodes) ? definition.nodes.filter((n) => n && typeof n === "object") : [];
  const plan = detail.plan;

  const summary = el("dl", { class: "summary" },
    [
      ["File", el("span", { class: "mono" }, detail.file)],
      ["Workflow ID", definition.workflow_id ?? ""],
      ["Version", definition.version ?? ""],
      ["Strategy", definition.execution_strategy ?? ""],
      ["Description", definition.description ?? ""],
      ["Validation", validity(detail.valid, detail.errors.length)],
    ].map(([term, value]) => [el("dt", {}, term), el("dd", {}, value)]));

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

  const nodeRows = nodes.map((node) =>
    el("tr", {},
      el("td", {}, node.node_id ?? ""),
      el("td", {}, node.node_type ?? ""),
      el("td", {}, node.name ?? "", node.description ? el("div", { class: "muted" }, node.description) : null),
      el("td", {}, Array.isArray(node.dependencies) ? node.dependencies.join(", ") : ""),
      el("td", {}, requirements(node))));

  show(
    el("p", {}, el("a", { href: "#/workflows" }, "← All workflows")),
    el("h2", {}, definition.workflow_name || detail.file),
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
    detail.diagram ? el("p", { class: "muted" }, "A thick border marks a workflow output node.") : null,
    el("h3", {}, "Execution plan"),
    planSection,
    nodes.length
      ? [
        el("h3", {}, "Nodes"),
        el("table", {},
          el("thead", {}, el("tr", {},
            el("th", {}, "Node"), el("th", {}, "Type"), el("th", {}, "Name"),
            el("th", {}, "Dependencies"), el("th", {}, "Model requirements"))),
          el("tbody", {}, nodeRows)),
      ]
      : null,
    definition.workflow_id
      ? el("p", {}, el("a", { href: `#/?${new URLSearchParams({ workflow_id: definition.workflow_id })}` },
        "Runs of this workflow →"))
      : null);
}

// Shows the page for the current hash and keeps it up to date: refetches its
// data at the page's interval and redraws only when the data changed.
async function route() {
  const current = ++generation;
  clearTimeout(timer);
  const hash = location.hash.replace(/^#/, "") || "/";
  const match = hash.match(/^\/runs\/(.+)$/);
  const workflowMatch = hash.match(/^\/workflows\/(.+)$/);
  const section = hash.startsWith("/workflows") ? "workflows" : "runs";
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
