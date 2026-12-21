// Workflow Studio: analytics. #/analytics lists every workflow with its KPIs (GET
// api/analytics/workflows); #/analytics/<workflow_id>?last= charts its KPIs over a rolling
// window of runs (…/history) and, per node, compares segments and lists top errors (…/nodes/<id>).
// Uses el, fill, show, icon, badge, choice, needName, responder, postJson, updateInboxCount, editCopy, percent, spread, trendArrow, duration and time from app.js
// (loaded after this file, called later).

const ANALYTICS_RANGES = [["50", "50 runs"], ["200", "200 runs"], ["1000", "1000 runs"], ["all", "All runs"]];
const SEGMENT_LABELS = { model: "Model", system_prompt: "System prompt", capped: "Capped max_tokens", lessons: "Lessons used" };
const ERROR_SOURCES = { response: "last response", correction: "correction prompt", failure: "failure" };
const openAnalyticsNodes = new Set(); // node ids whose segments and errors are open
const nodeAnalyses = new Map(); // "workflow|node|last" -> fetch promise of the node's analysis

function svgNode(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  for (const child of children.flat()) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

// A small line chart of points[key] over the run index, with gaps where it is null and a
// dashed line where a version starts. max: the top of the scale (default: the largest value).
function lineChart(points, key, { title, format, max = null, versions = [] }) {
  const values = points.map((p) => p[key]).filter((v) => v !== null && v !== undefined);
  const latest = [...points].reverse().find((p) => p[key] !== null && p[key] !== undefined);
  // A KPI card like the others (label, latest value, note), the chart below
  const card = (note, ...chart) => {
    const kpi = tile(title, latest ? format(latest[key]) : "–", { note });
    kpi.classList.add("chart");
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

const asNumber = (digits) => (v) => (v === null || v === undefined ? "–" : Number(v).toFixed(digits));

// Definition | Analytics, on a workflow's page and on its analytics page
function workflowTabs(workflowId, file, active) {
  const tab = (name, label, href) => {
    const current = active === name;
    if (!href) {
      return el("span", { class: "tab disabled", title: "No definition of this workflow among the workflows" }, label);
    }
    return el("a", { class: current ? "tab active" : "tab", href, ...(current ? { "aria-current": "page" } : {}) }, label);
  };
  // v2: the workflow page's parts are tabs of their own (#/workflows/<file>?tab=), then Analytics
  const part = (name) => (file ? `#/workflows/${workflowPath(file)}${name === "overview" ? "" : `?tab=${name}`}` : null);
  return el("div", { class: "subtabs", role: "navigation", "aria-label": "Workflow" },
    tab("overview", "Overview", part("overview")),
    tab("nodes", "Nodes", part("nodes")),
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
    el("td", { class: "num", "data-label": "Runs" }, `${w.runs}`),
    el("td", { class: "num", "data-label": "Success" }, percent(w.success_rate), trendArrow(w.trend, "success_rate")),
    el("td", { class: "num", "data-label": "Duration" }, spread(w.duration_ms, duration)),
    el("td", { class: "num", "data-label": "Tokens" }, spread(w.tokens, String)),
    el("td", { "data-label": "Last run" }, el("span", { title: time(w.last_run_at) }, window.studioLib.ago(w.last_run_at))),
    el("td", { "data-label": "Degrading" }, w.degrading_nodes.length
      ? el("span", { class: "trend worse" }, `↓ ${w.degrading_nodes.join(", ")}`)
      : el("span", { class: "muted" }, "–")),
    el("td", { class: "num", "data-label": "Recommendations" }, w.recommendations ? el("strong", {}, `${w.recommendations}`) : el("span", { class: "muted" }, "–")));
  });
  show(
    pageHead("Analytics", rows.length
      ? `Each workflow over its last ${data.workflows[0]?.last ?? "N"} finished runs (dry, cancelled and running runs don't count). ` +
        "Workflows with a node or success rate that got worse in the newest 10 runs come first."
      : null),
    rows.length ? analyticsTiles(data.workflows) : null,
    rows.length
      ? el("div", { class: "table-scroll" }, el("table", { class: "runs" },
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", { class: "num" }, "Runs"), el("th", { class: "num" }, "Success rate"),
          el("th", { class: "num" }, "Duration p50 / p95"), el("th", { class: "num" }, "Tokens p50 / p95"),
          el("th", {}, "Last run"), el("th", { title: "Nodes whose failure or first-pass rate got worse in the newest runs" }, "Degrading"), el("th", { class: "num" }, "Recommendations"))),
        el("tbody", {}, rows)))
      : el("div", { class: "empty" },
        el("p", {}, el("strong", {}, "No finished runs to analyse yet.")),
        el("p", { class: "muted" }, "Success rates, durations, tokens, degrading nodes and recommendations show up here " +
          "once a workflow has finished real runs (dry runs don't count)."),
        el("p", {}, linkButton("#/workflows", "Run a workflow", { primary: true, iconName: "play" }))));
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
      note: worse.length ? worse.map((w, i) => [i ? ", " : "", toWorkflow(w)]) : "success and node rates holding",
    }),
    tile("Recommendations", recommendations ? `${recommendations} →` : "0", {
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
  return parts.join(" · ");
}

function segmentSection(name, segments) {
  const label = SEGMENT_LABELS[name];
  const unmatched = segments.not_comparable
    ? ` ${segments.not_comparable} execution${segments.not_comparable === 1 ? " has" : "s have"} no other ${label.toLowerCase()} value with the same other settings.`
    : "";
  if (!segments.comparisons.length) {
    return [el("h5", {}, label), el("p", { class: "muted" }, `Nothing to compare: no executions differ only in this.${unmatched}`)];
  }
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
    el("tbody", {}, analysis.errors.map((e) => el("tr", {},
      el("td", {}, ERROR_SOURCES[e.source] || e.source),
      el("td", { class: "mono" }, e.field || "–"),
      el("td", { class: "mono" }, e.rule),
      el("td", { class: "num" }, `${e.executions}`),
      el("td", { class: "num" }, percent(e.share)),
      el("td", {}, time(e.last_seen)),
      el("td", { class: "example", title: e.example }, e.example.length > 160 ? `${e.example.slice(0, 160)}…` : e.example)))));
}

function nodeAnalysisPanel(workflowId, nodeId, last) {
  const key = `${workflowId}|${nodeId}|${last}`;
  if (!nodeAnalyses.has(key)) {
    const url = `../api/analytics/workflows/${encodeURIComponent(workflowId)}/nodes/${encodeURIComponent(nodeId)}?last=${last}`;
    nodeAnalyses.set(key, fetchJson(url));
  }
  const panel = el("div", { class: "node-analysis" }, el("p", { class: "muted" }, "Loading…"));
  nodeAnalyses.get(key).then((analysis) => fill(panel,
    el("h4", {}, "Segments"),
    el("p", { class: "muted" },
      "Each comparison holds the other recorded settings equal (model, system prompt, LLM parameters but max_tokens, " +
      "tool definitions), so a difference comes from the segment, not from another change."),
    Object.keys(SEGMENT_LABELS).map((name) => segmentSection(name, analysis.segments[name])),
    el("h4", {}, `Top errors (${analysis.executions} executions)`),
    errorTable(analysis)),
  (error) => fill(panel, el("p", { class: "error" }, `Can't load the node's analysis: ${error.message}`)));
  return panel;
}


async function renderWorkflowAnalytics(history, workflowId, last) {
  let file = null;
  try {
    const listed = await fetchJson("../api/workflows");
    file = listed.workflows.find((w) => w.workflow_id === workflowId)?.file ?? null;
  } catch { /* the tab stays disabled */ }
  // The workflow page's head, as on its other tabs (a plain title when its file can't be found)
  const downloadMessage = el("div", {});
  const [detail, summary] = await Promise.all([
    file ? fetchJson(`../api/workflows/${workflowPath(file)}`).catch(() => null) : null,
    fetchJson(`../api/analytics/workflows/${encodeURIComponent(workflowId)}?last=${last}`).catch(() => null)]);
  // Nodes whose failure or first-pass rate got worse in the newest runs, as on the Analytics list
  const worse = summary ? Object.entries(summary.nodes || {})
    .filter(([, node]) => (node.trend || []).some((t) => t.direction === "worse")).map(([id]) => id).sort() : null;
  const toNode = (id) => el("button", { type: "button", class: "link", title: "Show its charts",
    onclick: () => document.getElementById(`node-${id}`)?.scrollIntoView({ behavior: "smooth", block: "start" }) }, id);
  const crumb = ["#/analytics", "Analytics"];
  const head = detail ? workflowHead(detail, downloadMessage, crumb)
    : [crumbs(crumb, history.workflow_name || workflowId), pageHead(history.workflow_name || workflowId, null)];
  const versions = history.versions;
  const range = choice(last, ANALYTICS_RANGES, (value) => { location.hash = `#/analytics/${encodeURIComponent(workflowId)}?last=${value}`; });
  range.setAttribute("aria-label", "Runs shown");
  const nodes = el("div", {});
  const drawNodes = () => fill(nodes, history.nodes.map((node) => {
    const open = openAnalyticsNodes.has(node.node_id);
    return el("section", { class: "node-card analytics-node", id: `node-${node.node_id}` },
      el("div", { class: "log-heading" }, el("h4", {}, node.node_id),
        el("button", {
          class: "link",
          "aria-expanded": String(open),
          onclick: () => {
            if (open) openAnalyticsNodes.delete(node.node_id); else openAnalyticsNodes.add(node.node_id);
            drawNodes();
          },
        }, `Segments and errors ${open ? "▾" : "▸"}`)),
      el("div", { class: "chart-grid" },
        lineChart(node.points, "failure_rate", { title: "Failure rate", format: percent, max: 1, versions }),
        lineChart(node.points, "first_pass_rate", { title: "First-pass rate", format: percent, max: 1, versions }),
        lineChart(node.points, "mean_llm_attempts", { title: "LLM attempts (mean)", format: asNumber(1), versions }),
        lineChart(node.points, "mean_lessons_used", { title: "Lessons used (mean)", format: asNumber(1), versions })),
      open ? nodeAnalysisPanel(workflowId, node.node_id, last) : null);
  }));
  drawNodes();
  view.classList.add("wide"); // a tab of the workflow page: as wide as its other tabs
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
      tile("Nodes getting worse", worse === null ? "–" : worse.length, {
        tone: worse?.length ? "bad" : null,
        note: worse === null ? null : worse.length ? worse.map((id, i) => [i ? ", " : "", toNode(id)])
          : "failure and first-pass rates holding",
      })),
    el("div", { class: "chart-grid side-columns" },
      lineChart(history.workflow, "success_rate", { title: "Success rate", format: percent, max: 1, versions }),
      lineChart(history.workflow, "first_pass_rate", { title: "First-pass rate", format: percent, max: 1, versions }),
      lineChart(history.workflow, "duration_p95", { title: "Duration p95", format: duration, versions }),
      lineChart(history.workflow, "tokens", { title: "Tokens per run (mean)", format: asNumber(0), versions })),
    el("h3", {}, "Nodes"),
    history.nodes.length ? nodes : el("p", { class: "empty" }, "No node executions yet."));
}

// ------------------------------------------------------------ recommendations

const RECOMMENDATION_KINDS = { error: "Error", model: "Model", capping: "Token budget", lessons: "Lessons", change: "Change" };

// A copy of the definition with a recommendation's changes made (path from the definition,
// or from the node named); "scale" multiplies a number, rounded up to the next hundred
function applyChanges(definition, changes) {
  const copy = structuredClone(definition);
  const problems = [];
  for (const change of changes) {
    let target = copy;
    if (change.node_id) {
      target = (copy.nodes || []).find((n) => n.node_id === change.node_id);
      if (!target) { problems.push(`no node ${change.node_id} in this version`); continue; }
    }
    const keys = change.path.split(".");
    const last = keys.pop();
    for (const key of keys) target = (target[key] ??= {});
    if ("scale" in change) {
      if (typeof target[last] !== "number") { problems.push(`${change.path} is not a number to raise`); continue; }
      target[last] = Math.ceil((target[last] * change.scale) / 100) * 100;
    } else {
      target[last] = change.value;
    }
  }
  return { definition: copy, problems };
}

// Opens an Edit copy of the workflow (next version) with the recommendation's changes made
async function prepareEdit(file, recommendation, message) {
  try {
    const detail = await fetchJson(`../api/workflows/${workflowPath(file)}`);
    const { definition, problems } = applyChanges(detail.definition, recommendation.action.changes);
    if (problems.length) {
      fill(message, el("span", { class: "error" }, `Can't prepare it: ${problems.join("; ")}. Change it on the Create page yourself.`));
      return;
    }
    editCopy({ ...detail, definition });
  } catch (error) {
    fill(message, el("span", { class: "error" }, `Can't open the workflow: ${error.message}`));
  }
}

function recommendationCard(workflowId, file, recommendation, refresh) {
  const message = el("span", {});
  const dismiss = async () => {
    if (needName(message)) return;
    const { response, body } = await postJson(`../api/recommendations/${encodeURIComponent(workflowId)}/dismiss`,
      { responder: responder(), id: recommendation.id, value: recommendation.value });
    if (!response.ok) return fill(message, el("span", { class: "error" }, body.error || "Not dismissed"));
    refresh();
  };
  const action = recommendation.action;
  return el("div", { class: `recommendation ${recommendation.kind}` },
    el("div", { class: "recommendation-head" },
      el("span", { class: "status skipped" }, RECOMMENDATION_KINDS[recommendation.kind] || recommendation.kind),
      el("strong", {}, recommendation.title),
      el("a", { href: `#node-${encodeURIComponent(recommendation.node_id)}`, class: "muted", onclick: (event) => {
        event.preventDefault();
        openAnalyticsNodes.add(recommendation.node_id);
        document.getElementById(`node-${recommendation.node_id}`)?.scrollIntoView({ behavior: "smooth" });
      } }, recommendation.node_id)),
    el("p", {}, recommendation.detail),
    recommendation.evidence?.example ? el("p", { class: "mono muted example" }, recommendation.evidence.example) : null,
    el("div", { class: "recommendation-actions" },
      action && file
        ? el("button", { class: "primary", title: "Open an Edit copy (next version) with this change, to review and save",
          onclick: () => prepareEdit(file, recommendation, message) }, icon("edit"), action.label)
        : null,
      el("button", { title: "Hide it until its evidence changes by the trend threshold", onclick: dismiss }, icon("close"), "Dismiss"),
      message));
}

// The workflow's recommendations (over the page's range), its Inbox item's state and Acknowledge
function recommendationsSection(workflowId, file, last, refresh) {
  const section = el("div", { class: "recommendations" }, el("p", { class: "muted" }, "Loading recommendations…"));
  fetchJson(`../api/analytics/workflows/${encodeURIComponent(workflowId)}/recommendations?last=${last}`).then((data) => {
    const item = data.item;
    const message = el("span", {});
    const acknowledge = async () => {
      if (needName(message)) return;
      const { response, body } = await postJson(`../api/recommendations/${encodeURIComponent(workflowId)}/acknowledge`, { responder: responder() });
      if (!response.ok) return fill(message, el("span", { class: "error" }, body.error || "Not acknowledged"));
      updateInboxCount();
      refresh();
    };
    fill(section,
      el("div", { class: "log-heading" }, el("h3", {}, "Recommendations"),
        item ? badge(item.status === "open" ? "open" : item.status === "acknowledged" ? "resolved" : "unset", item.status) : null,
        item?.status === "open" ? el("button", { onclick: acknowledge }, icon("check"), "Acknowledge") : null,
        item?.acknowledged_by ? el("span", { class: "muted" }, `acknowledged by ${item.acknowledged_by}, ${time(item.acknowledged_at)}`) : null,
        message),
      data.recommendations.length
        ? data.recommendations.map((r) => recommendationCard(workflowId, file, r, refresh))
        : el("p", { class: "muted" }, "Nothing to recommend: no rule found clear enough evidence in these runs."),
      data.dismissed ? el("p", { class: "muted" }, `${data.dismissed} dismissed, hidden until their evidence changes.`) : null);
  }, (error) => fill(section, el("p", { class: "error" }, `Can't load the recommendations: ${error.message}`)));
  return section;
}
