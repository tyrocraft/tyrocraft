// Workflow Studio: analytics. #/analytics lists every workflow with its KPIs (GET
// api/analytics/workflows); #/analytics/<workflow_id>?last= charts its KPIs over a rolling
// window of runs (…/history) and, per node, compares segments and lists top errors (…/nodes/<id>).
// Uses el, fill, show, badge, choice, needName, responder, postJson, updateInboxCount, editCopy, percent, spread, trendArrow, duration and time from app.js
// (loaded after this file, called later).

const ANALYTICS_RANGES = [["50", "50 runs"], ["200", "200 runs"], ["1000", "1000 runs"], ["all", "All runs"]];
const SEGMENT_LABELS = { model: "Model", system_prompt: "System prompt", capped: "Capped max_tokens", lessons: "Lessons used" };
const ERROR_SOURCES = { response: "last response", correction: "response before a retry", failure: "failure" };
const asNumber = (digits) => (v) => (v === null || v === undefined ? "–" : Number(v).toFixed(digits));
const openAnalyticsNodes = new Set(); // node ids whose charts, errors and segments are open
const nodeAnalyses = new Map(); // "workflow|node|last" -> fetch promise of the node's analysis

function svgNode(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  for (const child of children.flat()) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

// points[key] as lines ("x,y" each point) with gaps where it is null
function lineSegments(points, key, x, y) {
  const lines = [];
  let run = [];
  for (const point of points) {
    const value = point[key];
    if (value === null || value === undefined) {
      if (run.length) lines.push(run);
      run = [];
    } else {
      run.push(`${x(point.index).toFixed(1)},${y(value).toFixed(1)}`);
    }
  }
  if (run.length) lines.push(run);
  return lines;
}

// points[key] as a line in a table row: no axes, a dot at the newest value; muted if it never changed
function sparkline(points, key, max = null) {
  const measured = points.filter((p) => (p[key] ?? null) !== null);
  if (!measured.length) return null;
  const [W, H, pad] = [96, 24, 3];
  const first = points[0].index;
  const span = points[points.length - 1].index - first || 1;
  const values = measured.map((p) => p[key]);
  const highest = max ?? (Math.max(...values) * 1.1 || 1);
  const x = (index) => pad + ((index - first) / span) * (W - 2 * pad);
  const y = (value) => pad + (1 - value / highest) * (H - 2 * pad);
  const newest = measured[measured.length - 1];
  return svgNode("svg", { viewBox: `0 0 ${W} ${H}`, class: values.every((v) => v === values[0]) ? "sparkline flat" : "sparkline", "aria-hidden": "true" },
    lineSegments(points, key, x, y).map((line) => svgNode("polyline", { points: line.join(" ") })),
    svgNode("circle", { cx: x(newest.index), cy: y(newest[key]), r: 2.5 }));
}

// A small line chart of points[key] over the run index, with gaps where it is null and a
// dashed line where a version starts. max: the top of the scale (default: the largest value).
// trends: a rate that got worse draws its line red and says so; muted if it never changed.
function lineChart(points, key, { title, format, max = null, versions = [], trends = [] }) {
  const values = points.map((p) => p[key]).filter((v) => v !== null && v !== undefined);
  const latest = [...points].reverse().find((p) => p[key] !== null && p[key] !== undefined);
  // A KPI card like the others (label, latest value, note), the chart below
  const card = (note, ...chart) => {
    const kpi = tile(title, latest ? [format(latest[key]), trendArrow(trends, key)] : "–", { note });
    kpi.classList.add("chart");
    if (values.every((value) => value === values[0])) kpi.classList.add("flat");
    else if (trends.some((t) => t.metric === key && t.direction === "worse")) kpi.classList.add("worse");
    kpi.append(...chart);
    return kpi;
  };
  if (!values.length) return card(points.length ? "too few executions per window" : "too few runs for a window yet");
  const [W, H, left, right, top, bottom] = [320, 110, 40, 8, 8, 16];
  const first = points[0].index;
  const last = points[points.length - 1].index;
  const highest = max ?? (Math.max(...values) * 1.1 || 1);
  const x = (index) => left + ((index - first) / (last - first || 1)) * (W - left - right);
  const y = (value) => top + (1 - value / highest) * (H - top - bottom);
  const lines = lineSegments(points, key, x, y);
  const markers = versions.filter((v) => v.index > first && v.index <= last).map((v) => svgNode("g", { class: "version" },
    svgNode("line", { x1: x(v.index), x2: x(v.index), y1: top, y2: H - bottom }),
    svgNode("text", { x: x(v.index) + 3, y: top + 9 }, v.version)));
  const dots = points.filter((p) => p[key] !== null && p[key] !== undefined).map((p) =>
    svgNode("circle", { cx: x(p.index), cy: y(p[key]), r: 2.5 },
      svgNode("title", {}, `${time(p.started_at)}: ${format(p[key])} (window ending at run ${p.index + 1})`)));
  return card(`the window up to run ${latest.index + 1}`,
    svgNode("svg", { viewBox: `0 0 ${W} ${H}`, class: "line-chart", role: "img", "aria-label": title },
      svgNode("line", { class: "axis", x1: left, x2: W - right, y1: H - bottom, y2: H - bottom }),
      svgNode("text", { class: "tick", x: left - 4, y: top + 4, "text-anchor": "end" }, format(highest)),
      svgNode("text", { class: "tick", x: left - 4, y: H - bottom, "text-anchor": "end" }, format(0)),
      svgNode("text", { class: "tick", x: left, y: H - 2 }, `run ${first + 1}`),
      svgNode("text", { class: "tick", x: W - right, y: H - 2, "text-anchor": "end" }, `run ${last + 1}`),
      markers,
      lines.map((line) => svgNode("polyline", { points: line.join(" ") })),
      dots));
}


// Definition | Analytics, on a workflow's page and on its analytics page
function workflowTabs(workflowId, file, active) {
  const tab = (name, label, href) => {
    const current = active === name;
    if (!href) {
      return el("span", { class: "tab disabled", title: "No definition of this workflow among the workflows" }, label);
    }
    return el("a", { class: current ? "tab active" : "tab", href, ...(current ? { "aria-current": "page" } : {}) }, label);
  };
  // The workflow page's parts are tabs of their own (#/workflows/<file>?tab=), then Analytics
  const part = (name) => (file ? `#/workflows/${workflowPath(file)}${name === "overview" ? "" : `?tab=${name}`}` : null);
  return el("div", { class: "subtabs", role: "navigation", "aria-label": "Workflow" },
    tab("overview", "Overview", part("overview")),
    tab("nodes", "Steps", part("nodes")),
    tab("plan", "Plan", part("plan")),
    tab("definition", "Definition", part("definition")),
    tab("runs", "Runs", part("runs")),
    workflowId ? tab("analytics", "Analytics", `#/analytics/${encodeURIComponent(workflowId)}`) : null);
}

function renderAnalyticsOverview(data) {
  const rows = data.workflows.map((w) => {
    const open = () => { location.hash = `#/analytics/${encodeURIComponent(w.workflow_id)}`; };
    const degrading = w.degrading_nodes.length > 0 || w.trend.some((t) => t.direction === "worse");
    return el("tr", {
      class: degrading ? "clickable degrading" : "clickable",
      tabindex: "0",
      onclick: open,
      onkeydown: (event) => { if (event.key === "Enter") open(); },
    },
    el("td", { class: "workflow-cell" }, el("div", { class: "run-name" }, el("a", { href: `#/analytics/${encodeURIComponent(w.workflow_id)}`, onclick: (event) => event.stopPropagation() }, w.workflow_name || w.workflow_id)), el("div", { class: "muted small" }, w.workflow_id)),
    el("td", { class: "num", "data-label": "Runs" }, `${w.runs}`,
      el("div", { class: "muted", title: `Last run: ${time(w.last_run_at)}` }, `last ${window.studioLib.ago(w.last_run_at)}`)),
    el("td", { class: "num", "data-label": "Success" }, percent(w.success_rate), trendArrow(w.trend, "success_rate")),
    el("td", { class: "num", "data-label": "Duration" }, spread(w.duration_ms, duration)),
    el("td", { class: "num", "data-label": "Tokens" }, spread(w.tokens, String)),
    el("td", { "data-label": "Degrading" }, w.degrading_nodes.length
      ? el("span", { class: "trend worse" }, `↓ ${w.degrading_nodes.join(", ")}`)
      : el("span", { class: "muted" }, "–")),
    el("td", { class: "num", "data-label": "Recommendations" }, w.recommendations ? el("strong", {}, `${w.recommendations}`) : el("span", { class: "muted" }, "–")));
  });
  show(
    pageHead("Analytics", rows.length
      ? `Each workflow over its last ${data.workflows[0]?.last ?? "N"} finished runs (dry, cancelled and running runs don't count). ` +
        "Workflows with a step or success rate that got worse in the newest 10 runs come first."
      : null),
    rows.length ? analyticsTiles(data.workflows) : null,
    rows.length
      ? el("div", { class: "table-scroll" }, el("table", { class: "runs" },
        gridColumns([1, 0.5, 0.5, 0.5, 0.5], 2),
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", { class: "num" }, "Runs"), el("th", { class: "num" }, "Success rate"),
          el("th", { class: "num" }, "Duration p50 / p95"), el("th", { class: "num" }, "Tokens p50 / p95"),
          el("th", { title: "Steps whose failure or first-pass rate got worse in the newest runs" }, "Degrading"), el("th", { class: "num" }, "Recommendations"))),
        el("tbody", {}, rows)))
      : el("div", { class: "empty" },
        el("p", {}, el("strong", {}, "No finished runs to analyse yet.")),
        el("p", { class: "muted" }, "Success rates, durations, tokens, degrading steps and recommendations show up here " +
          "once a workflow has finished real runs (dry runs don't count)."),
        el("p", {}, linkButton("#/workflows", "Run a workflow", { needs: "runner", primary: true, iconName: "play" }))));
}

// The Analytics list's KPI cards: workflows, finished runs, workflows getting worse, recommendations
function analyticsTiles(workflows) {
  const worse = workflows.filter((w) => w.degrading_nodes.length > 0 || w.trend.some((t) => t.direction === "worse"));
  const recommendations = workflows.reduce((sum, w) => sum + (w.recommendations || 0), 0);
  const toWorkflow = (w) => el("a", { href: `#/analytics/${encodeURIComponent(w.workflow_id)}` }, w.workflow_name || w.workflow_id);
  return el("section", { class: "tiles", "aria-label": "All workflows" },
    tile("Workflows", workflows.length, { note: "with finished runs" }),
    tile("Finished runs", workflows.reduce((sum, w) => sum + w.runs, 0), { note: `the last ${workflows[0]?.last ?? "N"} per workflow at most` }),
    tile("Getting worse", worse.length, {
      tone: worse.length ? "bad" : null,
      note: worse.length ? worse.map((w, i) => [i ? ", " : "", toWorkflow(w)]) : "success and step rates holding",
    }),
    tile("Recommendations", recommendations ? [recommendations, " ", icon("arrow")] : "0", {
      href: recommendations ? "#/inbox" : null,
      tone: recommendations ? "attention" : null,
      note: recommendations ? "new, in the Inbox" : "nothing new to change",
    }));
}

// What a comparison kept equal, in words
function heldText(held) {
  const parts = [];
  if ("model" in held) parts.push(`model ${held.model ?? "–"}`);
  if ("system_prompt" in held) parts.push(`system prompt ${held.system_prompt ?? "–"}`);
  if ("parameters" in held) {
    const entries = Object.entries(held.parameters || {});
    parts.push(entries.length ? entries.map(([k, v]) => `${k} ${JSON.stringify(v)}`).join(", ") : "no other parameters");
  }
  if ("tools" in held) parts.push(held.tools.length ? `tools ${held.tools.join(", ")}` : "no tools");
  if (held.control_share != null) parts.push(`${percent(held.control_share)} without lessons`);
  return parts.join(" · ");
}

// Whether lessons help, of a step or a workflow (none: from an earlier server)
function lessonsAnswer(heading, effect) {
  return effect ? [el(heading, {}, "Do lessons help?"), el("p", { class: "lessons-answer" }, el("strong", {}, `${effect.title}. `), effect.text)] : null;
}

function segmentSection(name, segments) {
  const label = SEGMENT_LABELS[name];
  const unmatched = segments.not_comparable
    ? ` ${segments.not_comparable} execution${segments.not_comparable === 1 ? " has" : "s have"} no other ${label.toLowerCase()} value with the same other settings.`
    : "";
  return [
    el("h5", {}, label),
    segments.comparisons.map((comparison) => [
      el("p", { class: "muted" }, `Held equal: ${heldText(comparison.held)} (${comparison.executions} executions)`),
      el("table", { class: "segments" },
        el("thead", {}, el("tr", {},
          el("th", {}, label), el("th", { class: "num" }, "Executions"), el("th", { class: "num" }, "Failed"),
          el("th", { class: "num" }, "First pass"), el("th", { class: "num" }, "LLM attempts"),
          el("th", { class: "num" }, "Duration p50 / p95"), el("th", { class: "num" }, "Tokens p50 / p95"))),
        el("tbody", {}, comparison.segments.map((s) => el("tr", {},
          el("td", { class: "mono" }, s.label),
          el("td", { class: "num" }, `${s.executions}`),
          el("td", { class: "num" }, percent(s.failure_rate)),
          el("td", { class: "num" }, percent(s.first_pass_rate)),
          el("td", { class: "num" }, asNumber(1)(s.mean_llm_attempts)),
          el("td", { class: "num" }, spread(s.duration_ms, duration)),
          el("td", { class: "num" }, spread(s.tokens, String)))))),
      comparison.segments.some((s) => s.executions < 5)
        ? el("p", { class: "muted" }, "Rates of segments with fewer than 5 executions are not shown (–).") : null,
    ]),
    unmatched ? el("p", { class: "muted" }, unmatched.trim()) : null,
  ];
}

function errorTable(analysis) {
  if (!analysis.errors.length) return el("p", { class: "muted" }, "No errors recorded.");
  return el("table", { class: "errors" },
    el("thead", {}, el("tr", {},
      el("th", {}, "Source"), el("th", {}, "Field"), el("th", {}, "Rule"), el("th", { class: "num" }, "Executions"),
      el("th", { class: "num" }, "Share"), el("th", {}, "Last seen"), el("th", {}, "Example"))),
    el("tbody", {}, analysis.errors.map((e) => ({ ...e, cause: window.studioLib.errorCause(e.example) })).map((e) => el("tr", {},
      el("td", {}, ERROR_SOURCES[e.source] || e.source),
      el("td", { class: "mono" }, e.field || "–"),
      el("td", { class: "mono" }, e.rule),
      el("td", { class: "num" }, `${e.executions}`),
      el("td", { class: "num" }, percent(e.share)),
      el("td", {}, time(e.last_seen)),
      el("td", { class: "example", title: e.example }, e.cause.length > 160 ? `${e.cause.slice(0, 160)}…` : e.cause)))));
}

function nodeAnalysisPanel(workflowId, nodeId, last) {
  const key = `${workflowId}|${nodeId}|${last}`;
  if (!nodeAnalyses.has(key)) {
    const url = `api/analytics/workflows/${encodeURIComponent(workflowId)}/nodes/${encodeURIComponent(nodeId)}?last=${last}`;
    nodeAnalyses.set(key, fetchJson(url));
  }
  const panel = el("div", { class: "node-analysis" }, el("p", { class: "muted" }, "Loading…"));
  nodeAnalyses.get(key).then((analysis) => {
    const names = Object.keys(SEGMENT_LABELS);
    const compared = names.filter((name) => analysis.segments[name].comparisons.length);
    const others = names.filter((name) => !compared.includes(name)).map((name) => SEGMENT_LABELS[name].toLowerCase());
    fill(panel,
      el("h4", {}, `Top errors (${analysis.executions} executions)`),
      errorTable(analysis),
      lessonsAnswer("h4", analysis.lessons),
      el("h4", {}, "Segments"),
      compared.length ? el("p", { class: "muted" },
        "Each comparison holds the other recorded settings equal (model, system prompt, LLM parameters but max_tokens, " +
        "tool definitions), so a difference comes from the segment, not from another change.") : null,
      compared.map((name) => segmentSection(name, analysis.segments[name])),
      others.length ? el("p", { class: "muted" }, `Nothing to compare by ${others.join(", ")}: no executions differ only in ${others.length > 1 ? "one of these" : "this"}.`) : null);
  },
  (error) => fill(panel, el("p", { class: "error" }, `Can't load the step's analysis: ${error.message}`)));
  return panel;
}

// A node's KPIs: a table column with a sparkline each, and a chart each when the node is open
const NODE_METRICS = [
  { key: "failure_rate", title: "Failure rate", format: (rate) => percent(rate), max: 1 },
  { key: "first_pass_rate", title: "First-pass rate", format: (rate) => percent(rate), max: 1 },
  { key: "mean_llm_attempts", title: "LLM attempts (mean)", format: asNumber(1) },
  { key: "mean_lessons_used", title: "Lessons used (mean)", format: asNumber(1), zeroIsNone: true },
];

// One row per node, those getting worse and failing most first; a click opens its charts,
// top errors and segments below it. kpis: the nodes' KPIs over the runs shown, or null
function nodeTable(history, kpis, workflowId, last, redraw) {
  const { latestValue, worstFirst } = window.studioLib;
  // Without a column for what no node has (e.g. lessons while memory is off; a rate of 0 is a value)
  const has = (value, m) => (m.zeroIsNone ? value > 0 : (value ?? null) !== null);
  const metrics = NODE_METRICS.filter((m) => history.nodes.some((node) => node.points.some((p) => has(p[m.key], m))));
  const rows = worstFirst(history.nodes, kpis).map((node) => {
    const id = node.node_id;
    const open = openAnalyticsNodes.has(id);
    const trend = kpis?.[id]?.trend || [];
    const toggle = (event) => {
      if (event.target.closest("a, button") && event.target.closest("button") !== name) return;
      if (open) openAnalyticsNodes.delete(id); else openAnalyticsNodes.add(id);
      redraw();
      document.querySelector(`[id="node-${CSS.escape(id)}"] button`)?.focus({ preventScroll: true });
    };
    const name = el("button", { type: "button", class: "link mono", "aria-expanded": String(open) }, typeIcon(node.node_type), id);
    const row = el("tr", { id: `node-${id}`, class: trend.some((t) => t.direction === "worse") ? "clickable degrading" : "clickable", onclick: toggle },
      el("td", { class: "workflow-cell" }, name),
      el("td", { class: "num", "data-label": "Executions" }, kpis?.[id] ? `${kpis[id].executions}` : "–"),
      metrics.map((m) => el("td", { class: "metric", "data-label": m.title },
        el("div", {}, el("span", {}, m.format(latestValue(node.points, m.key)), trendArrow(trend, m.key)), sparkline(node.points, m.key, m.max)))));
    if (!open) return row;
    const charts = metrics.filter((m) => latestValue(node.points, m.key) !== null);
    return [row, el("tr", { class: "node-details" }, el("td", { colspan: metrics.length + 2 },
      charts.length
        ? el("div", { class: "chart-grid" }, charts.map((m) => lineChart(node.points, m.key, { ...m, versions: history.versions, trends: trend })))
        : el("p", { class: "muted" }, "Too few executions per window to chart."),
      nodeAnalysisPanel(workflowId, id, last)))];
  });
  return el("div", { class: "table-scroll" }, el("table", { class: "runs analytics-nodes" },
    gridColumns([1, 0.5, 0.5, 1], metrics.length - 2),
    el("thead", {}, el("tr", {}, el("th", {}, "Step"), el("th", { class: "num" }, "Executions"),
      metrics.map((m) => el("th", { title: `Its newest value, over a window of ${history.window} runs, and its course over the runs shown` }, m.title)))),
    el("tbody", {}, rows)));
}

async function renderWorkflowAnalytics(history, workflowId, last) {
  let file = null;
  try {
    const listed = await fetchJson("api/workflows");
    file = listed.workflows.find((w) => w.workflow_id === workflowId)?.file ?? null;
  } catch { /* the tab stays disabled */ }
  // The workflow page's head, as on its other tabs (a plain title when its file can't be found)
  const downloadMessage = el("div", {});
  const [detail, summary] = await Promise.all([
    file ? fetchJson(`api/workflows/${workflowPath(file)}`).catch(() => null) : null,
    fetchJson(`api/analytics/workflows/${encodeURIComponent(workflowId)}?last=${last}`).catch(() => null)]);
  // Nodes whose failure or first-pass rate got worse in the newest runs, as on the Analytics list
  const worse = summary ? Object.entries(summary.nodes || {})
    .filter(([, node]) => (node.trend || []).some((t) => t.direction === "worse")).map(([id]) => id).sort() : null;
  const toNode = (id) => el("button", { type: "button", class: "link", title: "Open its charts",
    onclick: () => {
      openAnalyticsNodes.add(id);
      drawNodes();
      document.getElementById(`node-${id}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    } }, id);
  const crumb = ["#/analytics", "Analytics"];
  const head = detail ? workflowHead(detail, downloadMessage, crumb)
    : [crumbs(crumb, history.workflow_name || workflowId), pageHead(history.workflow_name || workflowId, null)];
  const versions = history.versions;
  const trends = summary?.workflow?.trend || [];
  const range = choice(last, ANALYTICS_RANGES, (value) => { location.hash = `#/analytics/${encodeURIComponent(workflowId)}?last=${value}`; });
  range.setAttribute("aria-label", "Runs shown");
  const nodes = el("div", {});
  const drawNodes = () => fill(nodes, nodeTable(history, summary?.nodes || null, workflowId, last, drawNodes));
  drawNodes();
  show(
    head,
    downloadMessage,
    workflowTabs(workflowId, file, "analytics"),
    recommendationsSection(workflowId, file, last, () => renderWorkflowAnalytics(history, workflowId, last)),
    el("div", { class: "log-heading" }, el("h3", {}, "Workflow"), range),
    // KPI cards in the charts' columns: what the charts cover, and the nodes getting worse
    el("section", { class: "tiles chart-columns side-columns", "aria-label": "What the charts cover" },
      tile("Finished runs", history.runs, { note: history.last ? `the last ${history.last} at most` : null }),
      tile("Each point", `${history.window} runs`, { note: "the runs up to it" }),
      tile("Version", versions.length ? versions[versions.length - 1].version : "–", {
        note: versions.length > 1 ? [`${versions.length} versions: `, versions.map((v, i) => [i ? ", " : "",
          el("span", { title: `since ${time(v.since)}` }, v.version)])]
          : versions.length ? el("span", { title: time(versions[0].since) }, `since ${window.studioLib.ago(versions[0].since)}`) : null,
      }),
      tile("Steps getting worse", worse === null ? "–" : worse.length, {
        tone: worse?.length ? "bad" : null,
        note: worse === null ? null : worse.length ? worse.map((id, i) => [i ? ", " : "", toNode(id)])
          : "failure and first-pass rates holding",
      })),
    el("div", { class: "chart-grid side-columns" },
      lineChart(history.workflow, "success_rate", { title: "Success rate", format: percent, max: 1, versions, trends }),
      lineChart(history.workflow, "first_pass_rate", { title: "First-pass rate", format: percent, max: 1, versions, trends }),
      lineChart(history.workflow, "duration_p95", { title: "Duration p95", format: duration, versions }),
      lineChart(history.workflow, "tokens", { title: "Tokens per run (mean)", format: asNumber(0), versions })),
    el("h3", {}, "Steps"),
    history.nodes.length ? nodes : el("p", { class: "empty" }, "No step runs yet."),
    lessonsAnswer("h3", history.lessons),
    lessonsSection(workflowId),
    decisionsSection(workflowId));
}

// ------------------------------------------------------------ recommendations

const RECOMMENDATION_KINDS = { error: "Error", model: "Model", capping: "Token budget", lessons: "Lessons", change: "Change", speed: "Speed", limit: "Decision limit", category: "Decisions on a category", reason: "Reason for rejection", tool: "Unreliable tool", prompt: "Prompt", schema: "Output schema" };

// A copy of the definition with a recommendation's changes made (path from the definition,
// or from the node named): sets "value"; "scale" multiplies a number, rounded up to the next hundred;
// "add" adds to a list, "remove" takes the part with this field out of it; "merge" sets
// entries of an object, or takes out those that are null
function applyChanges(definition, changes) {
  const copy = structuredClone(definition);
  const problems = [];
  for (const change of changes) {
    let target = copy;
    if (change.node_id) {
      target = (copy.nodes || []).find((n) => n.node_id === change.node_id);
      if (!target) { problems.push(`no step ${change.node_id} in this version`); continue; }
    }
    const keys = change.path.split(".");
    const last = keys.pop();
    // A step of another type now: it has no such settings
    if (change.node_id && keys.length && !target[keys[0]]) target = null;
    for (const key of target ? keys : []) {
      // In a list such as a person's actions, the part with that ID
      target = Array.isArray(target) ? target.find((part) => part?.id === key) : (target[key] ??= {});
      if (!target) break;
    }
    if (!target) { problems.push(`no ${change.path} in this version`); continue; }
    if ("scale" in change) {
      if (typeof target[last] !== "number") { problems.push(`${change.path} is not a number to raise`); continue; }
      target[last] = Math.ceil((target[last] * change.scale) / 100) * 100;
    } else if ("merge" in change) {
      const merged = Object.entries({ ...target[last], ...change.merge });
      target[last] = Object.fromEntries(merged.filter(([, value]) => value !== null));
    } else if ("add" in change) {
      target[last] = [...(target[last] || []), change.add];
    } else if ("remove" in change) {
      const [[key, value]] = Object.entries(change.remove);
      const kept = (target[last] || []).filter((part) => part[key] !== value);
      if (kept.length === (target[last] || []).length) { problems.push(`no ${value} in ${change.path} in this version`); continue; }
      target[last] = kept;
    } else {
      target[last] = change.value;
    }
  }
  return { definition: copy, problems };
}

// Opens an Edit copy of the workflow (next version) with the recommendation's changes made
async function prepareEdit(workflowId, file, recommendation, changes, message) {
  try {
    const detail = await fetchJson(`api/workflows/${workflowPath(file)}`);
    const { definition, problems } = applyChanges(detail.definition, changes);
    if (problems.length) {
      fill(message, el("span", { class: "error" }, `Can't prepare it: ${problems.join("; ")}. Change it on the Create page yourself.`));
      return;
    }
    editCopy({ ...detail, definition }, { workflow_id: workflowId, id: recommendation.id, value: recommendation.value, shared: recommendation.uses?.some((u) => u.workflow_id !== workflowId || u.node_id !== recommendation.node_id) });
  } catch (error) {
    fill(message, el("span", { class: "error" }, `Can't open the workflow: ${error.message}`));
  }
}

// Records that a recommendation's change was made ("mark-applied") or won't be ("dismiss")
function decideOn(workflowId, { id, value }, verb) {
  return postJson(`api/recommendations/${encodeURIComponent(workflowId)}/${verb}`, { responder: responder() || "studio", id, value });
}

// Saves the recommended prompt in the store and uses it in the nodes, after asking; whether it did
async function applyPrompt(workflowId, recommendation, promptFile, nodes, message) {
  if (needName(message)) return false;
  if (!nodes.length) { fill(message, el("span", { class: "error" }, "Tick at least one step.")); return false; }
  if (!confirm(`Use the new prompt in ${nodes.length === 1 ? "1 step" : `${nodes.length} steps`}, saved as ${promptFile}?\n\n` +
      nodes.map((n) => `${n.workflow_id} / ${n.node_id}`).join("\n") +
      "\n\nLessons learned from errors with the old prompt no longer apply to them.")) return false;
  const send = (overwrite) => postJson(`api/recommendations/${encodeURIComponent(workflowId)}/apply`,
    { responder: responder(), id: recommendation.id, prompt_file: promptFile, nodes, overwrite });
  let { response, body } = await send(false);
  if (response.status === 409 && body.used_by) {
    if (!confirm(`${body.error}:\n\n${body.used_by.join("\n") || "(none)"}\n\nChange it?`)) return false;
    ({ response, body } = await send(true));
  }
  if (!response.ok) {
    fill(message, el("span", { class: "error" }, [body.error || "Not saved", ...(body.errors || [])].join("; ")));
    return false;
  }
  return true;
}

// The nodes that still have the prompt a recommendation replaces, each a link to its workflow;
// with save_as (assets in the store), a form that gives those ticked the new prompt
function promptUses(workflowId, recommendation, refresh) {
  const uses = recommendation.uses;
  if (!uses) return null;
  if (!uses.length) return el("p", {}, "No step has the old prompt any more. Mark this as applied if you made the change.");
  const saveAs = recommendation.save_as;
  if (!saveAs && uses.every((u) => u.workflow_id === workflowId && u.node_id === recommendation.node_id)) return null;
  const files = new Set(uses.map((u) => u.prompt_file));
  const [shared] = files;
  const ticks = uses.map((u) => {
    const box = saveAs ? el("input", { type: "checkbox", "aria-label": `Use the new prompt in ${u.workflow_id} / ${u.node_id}` }) : null;
    if (box) box.checked = u.same_schema;
    return box;
  });
  const name = el("input", { class: "mono", type: "text", size: "32", "aria-label": "Prompt name" });
  name.value = saveAs || "";
  const message = el("span", {});
  const apply = async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const nodes = uses.filter((_, i) => ticks[i].checked).map((u) => ({ workflow_id: u.workflow_id, node_id: u.node_id }));
      if (await applyPrompt(workflowId, recommendation, name.value.trim(), nodes, message)) {
        updateInboxCount();
        refresh();
      }
    } catch (error) {
      fill(message, el("span", { class: "error" }, `Not saved: ${error.message}`));
    } finally {
      button.disabled = false;
    }
  };
  return el("div", { class: "prompt-uses" },
    el("p", {}, `${uses.length === 1 ? "1 step has" : `${uses.length} steps have`} the old prompt. `, saveAs
      ? "Tick those to change: they will share the new prompt, so later changes are one edit."
      : files.size === 1 && shared
      ? ["Edit ", el("code", {}, shared), " to change all of them."]
      : "To change all of them, save the new prompt as a prompt file and use it in each.",
      recommendation.action ? ` “${recommendation.action.label}” changes only ${recommendation.node_id} in this workflow.` : null),
    el("ul", {}, uses.map((u, i) => el("li", {}, ticks[i],
      el("a", { href: `#/workflows/${workflowPath(u.file)}?tab=nodes` }, `${u.workflow_id} / ${u.node_id}`),
      el("span", { class: "muted" }, ` ${u.prompt_file ?? "inline"}${u.same_schema ? "" : ", other output schema"}`)))),
    saveAs ? el("div", { class: "recommendation-actions" }, el("label", {}, "Save the prompt as ", name),
      el("button", { needs: "creator", title: "Save the prompt and a new revision of each workflow that doesn't refer to it yet", onclick: apply },
        icon("save"), "Use in the ticked steps"), message) : null);
}

// The recommendations whose old prompt nodes of the workflow have ({ workflow_id, id, value, uses })
async function promptChanges(workflowId) {
  try {
    const { items } = await fetchJson("api/recommendations");
    return items.flatMap((item) => item.recommendations.map((r) => ({ ...r, workflow_id: item.workflow_id })))
      .filter((r) => r.uses && (!workflowId || r.uses.some((u) => u.workflow_id === workflowId)));
  } catch { return []; }
}

// After a save: records those of promptChanges() as applied whose old prompt no node has any more
async function acceptPromptChanges(before) {
  if (!before.length) return;
  const done = new Set((await promptChanges()).filter((r) => !r.uses.length).map((r) => r.id + r.workflow_id));
  for (const r of before) if (done.has(r.id + r.workflow_id)) await decideOn(r.workflow_id, r, "mark-applied");
}

function recommendationCard(workflowId, file, recommendation, refresh) {
  const message = el("span", {});
  const decide = async (verb) => {
    if (needName(message)) return;
    const { response, body } = await decideOn(workflowId, recommendation, verb);
    if (!response.ok) return fill(message, el("span", { class: "error" }, body.error || "Not saved"));
    updateInboxCount();
    refresh();
  };
  const action = recommendation.action;
  // Where a person has to choose, the first entry is none, so that nobody applies one unseen
  const choice = action?.options ? el("select", {}, el("option", { value: "" }, "Choose…"),
    action.options.map((option, i) => el("option", { value: String(i) }, option.label))) : null;
  const prepare = () => {
    if (choice && !choice.value) { choice.focus(); return fill(message, el("span", { class: "error" }, recommendation.kind === "tool" ? "Choose what the step does instead." : "Choose where these cases go instead.")); }
    fill(message);
    return prepareEdit(workflowId, file, recommendation, (choice ? action.options[Number(choice.value)] : action).changes, message);
  };
  const requests = (records) => el("ul", {}, records.map((e) =>
    el("li", {}, el("a", { href: `#/escalations/${encodeURIComponent(e.escalation_id)}` }, `Request in run ${e.run_id.slice(0, 8)}`))));
  const { examples, categories } = recommendation.evidence || {};
  return el("div", { class: `recommendation ${recommendation.kind}` },
    el("div", { class: "recommendation-head" },
      el("span", { class: "status skipped" }, RECOMMENDATION_KINDS[recommendation.kind] || recommendation.kind),
      el("strong", {}, recommendation.title),
      !recommendation.node_id ? el("span", { class: "muted" }, "whole workflow") : el("a", { href: `#node-${encodeURIComponent(recommendation.node_id)}`, class: "muted", onclick: (event) => {
        event.preventDefault();
        openAnalyticsNodes.add(recommendation.node_id);
        document.getElementById(`node-${recommendation.node_id}`)?.scrollIntoView({ behavior: "smooth" });
      } }, recommendation.node_id)),
    el("p", {}, recommendation.detail),
    recommendation.system_prompt
      ? el("details", {}, el("summary", {}, "The whole new prompt"), el("pre", {}, recommendation.system_prompt)) : null,
    promptUses(workflowId, recommendation, refresh),
    recommendation.reason ? el("p", {}, `Why: ${recommendation.reason}`) : null,
    recommendation.source ? el("p", { class: "muted" }, `From ${decisionSource(recommendation.source)}, ${time(recommendation.proposed_at)}`) : null,
    recommendation.kind === "tool" && recommendation.evidence.error === "timeout"
      ? el("p", {}, "To change the limit, set ", el("code", {}, "timeout_seconds"), " of the server in your mcp.json: see ", el("a", { needs: "super_admin", href: "#/settings/project" }, "Settings"), " → MCP servers.") : null,
    recommendation.evidence?.example ? el("p", { class: "mono muted example" }, recommendation.evidence.example) : null,
    recommendation.evidence?.needs ? el("p", { class: "muted" }, `It takes at least ${recommendation.evidence.needs}: see `, el("a", { needs: "admin", href: "#/settings/project" }, "Settings"), " → Recommendations.") : null,
    recommendation.evidence?.exceptions?.length ? el("details", {}, el("summary", {}, `${recommendation.kind !== "reason" ? "Not simply approved" : recommendation.id.split(":")[2] === "ask" ? "Not rejected" : "Rejected"}: ${recommendation.evidence.exceptions.length}`),
      requests(recommendation.evidence.exceptions)) : null,
    examples?.length ? el("details", {}, el("summary", {}, examples.length < categories
      ? `The latest request of ${examples.length} of the ${categories} categories, the most frequent first` : "The latest request of each category"),
      requests(examples)) : null,
    el("div", { class: "recommendation-actions" },
      choice && file && mayDo("creator") ? el("label", {}, recommendation.kind === "tool" ? "Change it to " : "Send them to ", choice) : null,
      action && file
        ? el("button", { needs: "creator", class: "primary", title: "Open an Edit copy (next version) with this change, to review and save",
          onclick: prepare }, icon("edit"), action.label)
        : null,
      el("button", { needs: "creator", title: "You made this change: hide it unless later runs show the same", onclick: () => decide("mark-applied") }, icon("check"), "Mark as applied"),
      el("button", { needs: "creator", title: "Hide it until its evidence changes by the trend threshold", onclick: () => decide("dismiss") }, icon("close"), "Dismiss"),
      message));
}

// The workflow's recommendations (over the page's range), its Inbox item's state and Acknowledge
function recommendationsSection(workflowId, file, last, refresh) {
  const section = el("div", { class: "recommendations" }, el("p", { class: "muted" }, "Loading recommendations…"));
  fetchJson(`api/analytics/workflows/${encodeURIComponent(workflowId)}/recommendations?last=${last}`).then((data) => {
    const item = data.item;
    const message = el("span", {});
    const acknowledge = async () => {
      if (needName(message)) return;
      const { response, body } = await postJson(`api/recommendations/${encodeURIComponent(workflowId)}/acknowledge`, { responder: responder() });
      if (!response.ok) return fill(message, el("span", { class: "error" }, body.error || "Not acknowledged"));
      updateInboxCount();
      refresh();
    };
    fill(section,
      el("div", { class: "log-heading" }, el("h3", {}, "Recommendations"),
        item ? badge(item.status === "open" ? "open" : item.status === "acknowledged" ? "resolved" : "unset", item.status) : null,
        item?.status === "open" ? el("button", { needs: "creator", onclick: acknowledge }, icon("check"), "Acknowledge") : null,
        item?.acknowledged_by ? el("span", { class: "muted" }, `acknowledged by ${item.acknowledged_by}, ${time(item.acknowledged_at)}`) : null,
        message),
      data.recommendations.length
        ? data.recommendations.map((r) => recommendationCard(workflowId, file, r, refresh))
        : el("p", { class: "muted" }, "Nothing to recommend: no rule found clear enough evidence in these runs."),
      data.dismissed ? el("p", { class: "muted" }, `${data.dismissed} applied or dismissed, hidden until their evidence changes.`) : null);
  }, (error) => fill(section, el("p", { class: "error" }, `Can't load the recommendations: ${error.message}`)));
  return section;
}

// ------------------------------------------------------------ decisions

const SUGGESTIONS = { lesson: "Proposed lesson", lesson_change: "Lesson change", recommendation: "Recommendation" };
const decisionKind = (d) => (d.about === "lesson" ? SUGGESTIONS.lesson
  : `${SUGGESTIONS[d.about] ?? d.about}: ${(RECOMMENDATION_KINDS[d.kind] ?? d.kind).toLowerCase()}`);
const decisionSource = (source) => ({ rules: "the Studio's rules", person: "people", mcp: "AI assistants (MCP)", "mcp:improvement": "the improvement workflows" }[source] ?? source.replace(/^mcp:/, ""));

// What people decided on the workflow's lessons and recommendations, and how often they
// accepted them, with a button to show again what the Inbox holds back; nothing while there
// are no decisions
function decisionsSection(workflowId) {
  const section = el("section", { class: "decisions", "aria-label": "Decisions" });
  const message = el("span", {});
  const showAgain = async ({ about, kind, source }) => {
    if (needName(message)) return;
    const { response, body } = await postJson("api/decisions/show-again", { workflow_id: workflowId, about, kind, source, responder: responder() });
    if (!response.ok) return fill(message, el("span", { class: "error" }, body.error || "Not saved"));
    updateInboxCount();
    route();
  };
  fetchJson(`api/decisions?workflow_id=${encodeURIComponent(workflowId)}&limit=20`).then((data) => {
    if (!data.total) return;
    const rates = ({ executions, first_pass_rate: first, failure_rate: failed }) => (executions
      ? `${percent(first)} first pass, ${percent(failed)} failed (${executions} executions)` : "no executions yet");
    const runTime = ({ timed_runs: runs, run_ms: ms }) => (runs
      ? `, median run time ${duration(ms)} (${runs} ${runs === 1 ? "run" : "runs"})` : "");
    const side = (part) => rates(part) + runTime(part);
    fill(section,
      el("h3", {}, "Decisions"),
      el("p", { class: "muted" }, "What people decided on suggestions: recommendations, proposed lessons and lesson changes, and how often they agreed."),
      el("div", { class: "table-scroll" }, el("table", { class: "runs" },
        el("thead", {}, el("tr", {}, ["Suggestion", "By", "Accepted"].map((h) => el("th", {}, h)))),
        el("tbody", {}, data.rates.map((r) => el("tr", {},
          el("td", {}, decisionKind(r)), el("td", {}, decisionSource(r.source)),
          el("td", {}, `${r.accepted} of ${r.decisions} (${percent(r.rate)})`,
            r.held_back ? el("div", { class: "muted" }, "Held back: not shown in the Inbox, as people declined the latest ones. ",
              el("button", { needs: "creator", onclick: () => showAgain(r) }, "Show again")) : null)))))),
      message,
      el("details", {},
        el("summary", {}, data.total > data.decisions.length ? `The latest ${data.decisions.length} of ${data.total}` : "Each decision"),
        el("ul", {}, data.decisions.map((d) => el("li", {},
          `${time(d.at)}: ${d.by || "someone"} ${d.accepted ? "accepted" : "declined"} “${d.text || d.lesson || d.item_id}” (${decisionKind(d)}, ${d.node_id ?? "whole workflow"})`,
          d.effect ? el("div", { class: "muted" }, `Before: ${side(d.effect.before)}. After: ${side(d.effect.after)}.`) : null)))));
  }, (error) => fill(section, el("p", { class: "error" }, `Can't load the decisions: ${error.message}`)));
  return section;
}
