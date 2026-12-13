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

function badge(status) {
  return el("span", { class: `status ${status}` }, status || "unknown");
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
      filter("workflow_id", "Workflow", data.workflow_ids),
      filter("status", "Status", RUN_STATUSES)),
    rows.length
      ? el("table", {},
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", {}, "Version"), el("th", {}, "Status"),
          el("th", {}, "Started"), el("th", { class: "num" }, "Duration"),
          el("th", { class: "num" }, "Nodes executed"), el("th", { class: "num" }, "Nodes failed"))),
        el("tbody", {}, rows))
      : el("p", { class: "empty" }, "No runs recorded yet."));
}

async function renderRun(run) {
  const summary = el("dl", { class: "summary" },
    [
      ["Workflow", `${run.workflow_name || run.workflow_id} (${run.workflow_id})`],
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

  const graph = el("div", { class: "diagram" });
  if (run.diagram) {
    const { svg } = await mermaid.render(`run-graph-${diagramCount++}`, run.diagram);
    graph.innerHTML = svg; // sanitized by Mermaid (securityLevel "strict")
  } else {
    graph.append(el("p", { class: "muted" },
      `No definition of ${run.workflow_id} version ${run.version} in the workflows directory, ` +
      "so the graph can't be drawn."));
  }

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
      el("td", { class: "error" }, node.error ?? "")));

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
    el("h3", {}, "Node executions"),
    el("table", {},
      el("thead", {}, el("tr", {},
        el("th", {}, "Node"), el("th", {}, "Type"), el("th", {}, "Status"),
        el("th", { class: "num" }, "Duration"), el("th", { class: "num" }, "Attempts"),
        el("th", {}, "Model"), el("th", { class: "num" }, "Tokens"),
        el("th", { class: "num" }, "Tool calls"), el("th", {}, "Error"))),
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

// Shows the page for the current hash and keeps it up to date: refetches its
// data at the page's interval and redraws only when the data changed.
async function route() {
  const current = ++generation;
  clearTimeout(timer);
  const hash = location.hash.replace(/^#/, "") || "/";
  const match = hash.match(/^\/runs\/(.+)$/);
  let page;
  if (match) {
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
