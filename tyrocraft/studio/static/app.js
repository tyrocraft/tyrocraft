// Workflow Studio: read-only views of recorded runs, refreshed while they change.
// Routes: #/?workflow_id=&status=  (run list)   #/runs/<run_id>  (run detail)
//         #/workflows[/<file>]   #/create[/templates|/json|/bpmn]   #/schemas[/<name>]   #/inbox?filter=   #/escalations/<id>
//         #/members   #/users   #/settings[/project]   #/analytics[/<workflow_id>?last=]   #/schedules[/new|/<id>]   #/logs   #/help[/<page>?section=]
"use strict";

const view = document.getElementById("view");
const liveIndicator = document.getElementById("live");
// A run in one of these may still change: its page keeps refreshing
const ACTIVE_RUN_STATUSES = ["queued", "running", "suspended"];
const listRefreshMs = () => prefs().refreshSeconds * 1000; // lists, always (Settings)
const RUN_REFRESH_MS = 2000; // a run's detail, while it is running
let shownPath = null; // the address of the page on screen, without its query
let generation = 0; // bumped on navigation: stops the previous page's refreshes
let timer = null;
let resume = null; // refreshes the current page (when the tab becomes visible again)
let stream = null; // the current page's event stream (Server-Sent Events), if it has one
let streaming = false; // the stream is connected: changes come from it, not from polling
// What the user unfolded in captured inputs/outputs; kept across live refreshes
const expandedNodes = new Set(); // node_run_ids whose input/output row is open
const expandedMemory = new Set(); // node_run_ids whose lessons row is open
// Node executions fetched for an open row: node_run_id -> {key, promise, detail}; fetched
// again once the node's record changes (key), as a live run records its output and lessons
const nodeDetails = new Map();
// A Map whose entries survive a reload of the tab (sessionStorage), for what is typed but not sent
class KeptMap extends Map {
  constructor(name) {
    super();
    this.key = groupKey(`workflow-studio.${name}`);
    try { for (const [key, value] of JSON.parse(sessionStorage.getItem(this.key)) || []) super.set(key, value); } catch { /* none, or not readable */ }
  }

  keep() {
    try { sessionStorage.setItem(this.key, JSON.stringify([...this])); } catch { /* storage full or off */ }
    return this;
  }

  set(key, value) { super.set(key, value); return this.key ? this.keep() : this; }

  delete(key) { const had = super.delete(key); this.keep(); return had; }
}
const runInputs = new KeptMap("inputs"); // workflow file -> the run input being edited
const treeState = new Map(); // JSON tree path -> open (true/false); unset means the default
const expandedPrompts = new Set(); // workflow node prompt rows the user opened
const LONG_STRING = 300; // strings longer than this are clipped until "show more"
let selectedNode = null; // the workflow node selected in the graph (see selectNode); reset on navigation
let shownGraph = null; // the graph drawing on screen, kept while only statuses change (see graphElement)
let graphColour = "run"; // what a run's graph colours: this run's statuses, or a KPI (KPI_COLOURS)
let selectionListener = null; // the current page's reaction to a selected node (the run page's node panel)
let runTab = "graph"; // the run page's open tab, kept across runs and in the URL (?tab=), so a reload keeps it
let createJsonOpen = false; // whether the Create page shows the JSON drawer

// A DOM element; string and number children become text, never HTML.
// needs: the role it takes. Without it, a button, link or switch says so instead of acting
function el(tag, { needs, ...attrs } = {}, ...children) {
  const node = document.createElement(tag);
  if (needs && !mayDo(needs)) {
    const { href, disabled, onclick, class: name, ...others } = attrs;
    attrs = { ...others, class: `${name ?? ""} denied`.trim(), title: needsRole(needs), "aria-disabled": "true",
      ...(tag === "a" ? { role: "link", tabindex: "0" } : tag === "button" ? { type: "button" } : {}) };
    const refuse = (event) => { event.preventDefault(); event.stopPropagation(); sayDenied(needs); }; // not what its row does, either
    node.addEventListener("click", refuse);
    if (tag === "a") node.addEventListener("keydown", (event) => { if (event.key === "Enter") refuse(event); }); // without an address, Enter doesn't click
  }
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

// The icon for an escalation's action: by its id, else by its outcome
const ACTION_ICONS = { approve: "check", continue: "check", edit: "edit", provide_output: "edit", reject: "reject",
  deny: "reject", fail: "reject", retry: "retry", skip: "skip" };
function actionIcon(action) {
  return icon(ACTION_ICONS[action.id] || ACTION_ICONS[action.outcome] || "send");
}

// A page's key facts as a grid of tiles: [term, value] pairs (null skipped). Long values
// span two columns (WIDE_FACTS) or the whole row (Description).
const WIDE_FACTS = new Set(["Workflow", "Run ID", "Run", "File", "Source", "Started", "Finished", "Created", "Times out"]);
function facts(pairs) {
  return el("dl", { class: "summary facts" }, pairs.filter(Boolean).map(([term, value]) =>
    el("div", { class: term === "Description" ? "fact full" : WIDE_FACTS.has(term) ? "fact wide" : "fact" },
      el("dt", {}, term), el("dd", {}, value))));
}

// An error by its cause; the full text, if it says more, folds out (and stays open across redraws)
const openErrors = new Set();
function errorText(error, cause = window.studioLib.errorCause(error)) {
  return el("div", { class: "error-text" },
    el("p", { class: "error" }, cause),
    cause === error ? null : el("details", {
      ...(openErrors.has(error) ? { open: "" } : {}),
      ontoggle: (event) => openErrors[event.target.open ? "add" : "delete"](error),
    }, el("summary", {}, "Full error"), el("pre", {}, error)));
}

// Related buttons joined into one segmented control
// The columns of a list, on the page's grid (style.css): the width of each in grid columns
// (0.5 is half of one), then how many share the side column. Narrower windows size them by content
function gridColumns(widths, side) {
  return el("colgroup", { class: "grid" },
    widths.map((width) => el("col", { style: `--span: ${width}` })),
    Array.from({ length: side }, () => el("col", { class: "side", style: `--of: ${side}` })));
}

function group(label, ...buttons) {
  return el("div", { class: "btn-group", role: "group", "aria-label": label }, buttons);
}

function badge(status, label = window.studioLib.word(status)) {
  return el("span", { class: `status ${status}` }, label || "unknown");
}

// Runs started as a dry run in the studio: their outputs are placeholders
function dryRunBadge(run) {
  return (run.tags || []).includes("dry-run") ? [" ", badge("skipped", "dry run")] : null;
}

// Only what is invalid says so
function validity(valid, errorCount) {
  return valid
    ? null
    : badge("failed", `invalid${errorCount ? ` (${errorCount})` : ""}`);
}

// URL of a workflow file's page / API resource ("nested/a.json" keeps its "/")
function workflowPath(file) {
  return file.split("/").map(encodeURIComponent).join("/");
}
// A link to a schema's page ("common/fields" keeps its "/")
function schemaLink(name, text = name) {
  return el("a", { href: `#/schemas/${workflowPath(name)}`, class: "mono" }, text);
}

// A button that copies text (or what text() returns) to the clipboard and says whether it worked
function copyButton(label, text, title) {
  const text_ = el("span", {}, label);
  const button = el("button", { type: "button", title }, icon("copy"), text_);
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(typeof text === "function" ? text() : text);
      text_.textContent = "Copied";
    } catch {
      text_.textContent = "Copy failed";
    }
    setTimeout(() => { text_.textContent = label; }, 1500);
  });
  return button;
}

// A small icon button; act() may be async and throw what went wrong, which say(text) shows
function iconAction(name, label, act, say) {
  const button = el("button", { type: "button", class: "icon field-action", title: label, "aria-label": label }, icon(name));
  button.addEventListener("click", async () => {
    say("");
    try {
      await act();
      fill(button, icon("check"));
    } catch (error) {
      say(error.message);
      fill(button, icon("reject"));
    }
    setTimeout(() => fill(button, icon(name)), 1500);
  });
  return button;
}

// A form field's Copy: text() is what it copies
function copyAction(label, text, say) {
  return iconAction("copy", `Copy ${label}`, async () => {
    if (!text()) throw new Error("There is nothing to copy");
    try { await navigator.clipboard.writeText(text()); } catch { throw new Error("Copy failed"); }
  }, say);
}

// A long text's Download, as <label>.txt
function downloadAction(label, text, say) {
  return iconAction("download", `Download ${label} as a text file`, () => {
    if (!text()) throw new Error("There is nothing to download");
    saveFile(new Blob([text()], { type: "text/plain" }), `${label.replace(/[^\p{L}\p{N}._-]+/gu, "_")}.txt`);
  }, say);
}

// Where a form field says what went wrong with its Copy or Paste
function fieldNote() {
  const note = el("p", { class: "error field-note", role: "status" });
  return [note, (text) => { note.textContent = text; }];
}

// Lets the user choose a file: use(file)
function pickFile(accept, use) {
  const input = el("input", { type: "file", accept });
  input.addEventListener("change", () => { if (input.files[0]) use(input.files[0]); });
  input.click();
}

// A choice of a segmented control
function segment(on, label, choose) {
  return el("button", {
    type: "button", role: "radio", "aria-checked": String(on), class: on ? "seg on" : "seg", onclick: choose,
  }, label);
}

// Saves a Blob as a download named name
function saveFile(blob, name) {
  const link = el("a", { href: URL.createObjectURL(blob), download: name });
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 0);
}

// Downloads of a listed workflow file (GET api/workflows/{file}/export): as stored, or
// self-contained (schema and prompt references inlined), or as BPMN; a refusal is shown in message
function workflowDownloads(file, message) {
  const download = async (mode) => {
    fill(message);
    const response = await fetch(`api/workflows/${workflowPath(file)}/export?mode=${mode}`);
    if (!response.ok) {
      fill(message, problems(await response.json()));
      return;
    }
    const name = /filename\*=UTF-8''([^;]+)/.exec(response.headers.get("content-disposition") || "")?.[1];
    saveFile(await response.blob(), name ? decodeURIComponent(name) : "workflow.json");
  };
  return [
    { iconName: "download", label: "Download", text: "The file as saved", run: () => download("stored") },
    { iconName: "package", label: "Download self-contained", text: "With its schemas and prompts in it, so it runs anywhere", run: () => download("self_contained") },
    { iconName: "workflow", label: "Download as BPMN", text: "A diagram for BPMN tools with the whole workflow in it, to import it again", run: () => download("bpmn") },
    { iconName: "workflow", label: "Download the BPMN diagram", text: "Only the diagram, without prompts and schemas", run: () => download("bpmn_diagram") }];
}

// A button that unfolds actions, each with a line on what it is for: { iconName, label, text, run }
function actionMenu(label, items) {
  const menu = el("details", { class: "menu" }, el("summary", {}, icon("more"), label),
    el("div", { class: "menu-items" }, items.map((item) => el("button", { type: "button", ...(item.needs ? { needs: item.needs } : {}), onclick: () => {
      menu.open = false;
      menu.querySelector("summary").focus();
      item.run();
    } }, icon(item.iconName), el("span", {}, item.label, el("span", { class: "muted small" }, item.text))))));
  return menu;
}

// A JSON text's actions: Copy and Download (as filename, or what it returns) of text(); with
// set(text), also Paste and Upload, which replace it, and a .json file dropped on box (its textarea).
// format: another kind of text than JSON
function jsonActions(label, { text, filename, set, box, format = { name: "JSON", extension: ".json", type: "application/json" } }) {
  const name = () => (typeof filename === "function" ? filename() : filename);
  const download = () => saveFile(new Blob([text()], { type: format.type }), name());
  const open = (file) => { if (file) file.text().then(set); };
  const pasteLabel = el("span", {}, "Paste");
  const paste = async () => {
    try {
      set(await navigator.clipboard.readText());
    } catch {
      pasteLabel.textContent = "Paste failed: use Ctrl+V";
      setTimeout(() => { pasteLabel.textContent = "Paste"; }, 2500);
    }
  };
  const pick = () => pickFile(`${format.extension},${format.type}`, open);
  if (set && box) {
    box.addEventListener("dragover", (event) => { event.preventDefault(); box.classList.add("dragging"); });
    box.addEventListener("dragleave", () => box.classList.remove("dragging"));
    box.addEventListener("drop", (event) => {
      event.preventDefault();
      box.classList.remove("dragging");
      open(event.dataTransfer.files[0]);
    });
  }
  const copy = copyButton("Copy", text, `Copy the ${format.name} to the clipboard`);
  const save = el("button", { type: "button", title: `Download as a ${format.extension} file`, onclick: download }, icon("download"), "Download");
  if (!set) return group(label, copy, save);
  return el("div", { class: "json-actions" },
    group(`${label}: clipboard`, copy,
      el("button", { type: "button", title: "Replace with the clipboard's text", onclick: paste }, icon("paste"), pasteLabel)),
    group(`${label}: file`, save,
      el("button", { type: "button", title: `Replace with a ${format.extension} file${box ? " (or drop one on the box)" : ""}`, onclick: pick }, icon("upload"), "Upload")));
}

const NODE ="g.node[data-node-id]"; // a workflow node's element in a graph drawing

// Selects a workflow node (null: none): marked in the graph and in the node tables below it
// (rows with data-node; node forms open), which scroll to it if scroll is set. Kept across live refreshes.
function selectNode(nodeId, scroll = false) {
  selectedNode = nodeId;
  showSelection(scroll);
  if (selectionListener) selectionListener(nodeId);
}

function showSelection(scroll = false) {
  for (const marked of view.querySelectorAll("svg.graph g.node.selected, .selected[data-node]")) marked.classList.remove("selected");
  if (selectedNode === null) return;
  const id = CSS.escape(selectedNode);
  for (const node of view.querySelectorAll(`svg.graph g.node[data-node-id="${id}"]`)) node.classList.add("selected");
  const rows = [...view.querySelectorAll(`tr[data-node="${id}"], details[data-node="${id}"], .timeline-row[data-node="${id}"]`)];
  for (const row of rows) {
    row.classList.add("selected");
    if (row.tagName === "DETAILS") row.open = true; // a node form on the Create page
  }
  const target = rows.find((row) => !row.closest(".inspector")); // the Create page's inspector shows its card anyway
  if (scroll && target) target.scrollIntoView({ behavior: "smooth", block: "center" });
}

// A workflow graph (the API's `graph`, see graph.js) on a canvas: the drawing fills it, so zoom and pan
// use all of it. Fitted, the graph is centred at 60% to 100% of its size (a larger one scrolls).
// Drag to pan; Ctrl + scroll (or pinch) and the buttons zoom; Fit shows all of it again. Click (or Enter
// on) a node to select it; hover (or focus) one to trace what it depends on and what depends on it.
// options.diagram: the API's Mermaid text, for a Copy button; options.describe(nodeId): tooltip lines.
// While only statuses change (live refreshes), the drawing on screen is kept and updated: zoom,
// pan and focus stay. options.key: the drawing is kept only while it stays the same too.
// options.edit (the Create page's canvas, see editable): a drag from a node calls
// edit.drop(from, to, event) with the node ID it ends on (null: the empty canvas); Delete removes
// the focused node or dependency edge.
function graphElement(graph, missing, options = {}) {
  if (shownGraph && graph && WorkflowGraph.sameShape(shownGraph.graph, graph) &&
      shownGraph.options.key === options.key) {
    WorkflowGraph.update(shownGraph.drawing, graph, options);
    Object.assign(shownGraph, { graph, options });
    return shownGraph.view;
  }
  shownGraph = null;
  const canvas = el("div", { class: "diagram" });
  if (!graph) {
    canvas.append(el("p", { class: "muted" }, missing));
    return canvas;
  }
  let drawing;
  try {
    drawing = WorkflowGraph.render(graph, options);
  } catch (error) {
    canvas.append(el("p", { class: "error" }, `The graph can't be drawn: ${error.message}`));
    return canvas;
  }
  const view = el("div", { class: "graph-frame" }); // the tools on the canvas; Fit leaves room for them
  const state = { graph, options, view, drawing };
  if (options.edit) editable(drawing, graph, options.edit);
  const { width, height } = drawing.viewBox.baseVal; // what Fit shows: the whole graph
  const fit = { x: width / 2, y: height / 2, zoom: 1 };
  let at = fit; // the graph point in the middle of the canvas below its tools, and the zoom relative to Fit
  const toolsHeight = () => view.querySelector(".graph-tools").offsetHeight;
  // Pixels per graph unit: fitted, never larger than 1:1
  const scaleOf = (rect, zoom) => Math.min(1, rect.width / width, (rect.height - toolsHeight()) / height) * zoom;
  const show = () => {
    const rect = drawing.getBoundingClientRect();
    if (!rect.width || !rect.height) return; // not on the page
    const scale = scaleOf(rect, at.zoom);
    const [w, h] = [rect.width / scale, rect.height / scale];
    drawing.setAttribute("viewBox", `${at.x - w / 2} ${at.y - (h + toolsHeight() / scale) / 2} ${w} ${h}`);
  };
  new ResizeObserver(show).observe(drawing); // also once it is on the page
  // Zoom by factor (> 1: in) around a point given in pixels from that middle
  const zoomBy = (factor, dx = 0, dy = 0) => {
    const rect = drawing.getBoundingClientRect();
    const zoom = Math.min(8, Math.max(1 / 4, at.zoom * factor));
    const shift = 1 / scaleOf(rect, at.zoom) - 1 / scaleOf(rect, zoom);
    at = { x: at.x + dx * shift, y: at.y + dy * shift, zoom };
    show();
  };
  drawing.addEventListener("wheel", (event) => {
    if (!event.ctrlKey && !event.metaKey) return; // plain scrolling scrolls the page
    event.preventDefault();
    const rect = drawing.getBoundingClientRect();
    zoomBy(Math.exp(-event.deltaY / 300), event.clientX - (rect.left + rect.right) / 2, event.clientY - (rect.top + toolsHeight() + rect.bottom) / 2);
  }, { passive: false });

  // Drag to pan (mouse; touch scrolls the page). A press that doesn't move is a click.
  // On the canvas, a drag from a node draws a line to connect it to the node it ends on.
  let drag = null;
  let pressed = null; // the node a mouse press started on (pointer capture retargets the click)
  let dragged = false;
  drawing.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.pointerType !== "mouse") return;
    const from = state.options.edit ? event.target.closest(LINKABLE) : null;
    drag = { x: event.clientX, y: event.clientY, at, from, line: null };
    pressed = event.target.closest(NODE);
    dragged = false;
    drawing.setPointerCapture(event.pointerId);
  });
  // A pointer's position in the drawing's coordinates
  const pointAt = (event) => new DOMPoint(event.clientX, event.clientY).matrixTransform(drawing.getScreenCTM().inverse());
  drawing.addEventListener("pointermove", (event) => {
    if (!drag) return;
    if (!dragged && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 4) return;
    dragged = true;
    if (drag.from) {
      if (!drag.line) {
        const shape = drag.from.getBBox();
        drag.line = document.createElementNS(drawing.namespaceURI, "line");
        drag.line.setAttribute("class", "connecting");
        drag.line.setAttribute("x1", shape.x + shape.width / 2);
        drag.line.setAttribute("y1", shape.y + shape.height / 2);
        drawing.append(drag.line);
      }
      const point = pointAt(event);
      drag.line.setAttribute("x2", point.x);
      drag.line.setAttribute("y2", point.y);
      const over = document.elementFromPoint(event.clientX, event.clientY)?.closest(LINKABLE);
      for (const node of drawing.querySelectorAll("g.node.target")) node.classList.remove("target");
      if (over && over !== drag.from) over.classList.add("target");
      return;
    }
    drawing.classList.add("dragging");
    const scale = scaleOf(drawing.getBoundingClientRect(), at.zoom);
    at = { ...at, x: drag.at.x - (event.clientX - drag.x) / scale, y: drag.at.y - (event.clientY - drag.y) / scale };
    show();
  });
  const stop = (event) => {
    if (drag?.line) {
      drag.line.remove();
      for (const node of drawing.querySelectorAll("g.node.target")) node.classList.remove("target");
      const under = event.type === "pointerup" ? document.elementFromPoint(event.clientX, event.clientY) : null;
      const to = under?.closest(LINKABLE);
      if (under && drawing.contains(under) && to !== drag.from) {
        state.options.edit.drop(drag.from.dataset.nodeId, to ? to.dataset.nodeId : null, event);
      }
    }
    drag = null;
    drawing.classList.remove("dragging");
  };
  drawing.addEventListener("pointerup", stop);
  drawing.addEventListener("pointercancel", stop);
  drawing.addEventListener("click", (event) => {
    const node = pressed || event.target.closest(NODE);
    pressed = null;
    if (dragged) return;
    if (event.target.classList.contains("edge-hit")) { // selects it, for Delete
      event.target.focus();
      return;
    }
    const nodeId = node ? node.dataset.nodeId : null;
    selectNode(nodeId === selectedNode ? null : nodeId, nodeId !== null); // again, or the background: none
  });
  drawing.addEventListener("keydown", (event) => {
    const node = event.target.closest(NODE);
    const { edit } = state.options;
    if (edit && (event.key === "Delete" || event.key === "Backspace")) {
      const hit = event.target.closest(".edge-hit");
      const dependency = hit ? edit.dependency(state.graph.edges[Number(hit.dataset.index)]) : null;
      if (dependency) edit.disconnect(dependency.from, dependency.to);
      else if (node) edit.remove(node.dataset.nodeId);
      else return;
      event.preventDefault();
      return;
    }
    if (!node || (event.key !== "Enter" && event.key !== " ")) return;
    event.preventDefault();
    selectNode(node.dataset.nodeId === selectedNode ? null : node.dataset.nodeId, true);
  });

  // Trace a node's upstream and downstream: everything else fades
  let traced = null;
  const trace = (node) => {
    const id = node && !drag ? node.dataset.id : null;
    if (id === traced) return;
    traced = id;
    drawing.classList.toggle("tracing", id !== null);
    const { ids, edges } = id === null ? { ids: new Set(), edges: new Set() } : WorkflowGraph.related(state.graph, id);
    for (const element of drawing.querySelectorAll("g.node")) element.classList.toggle("lit", ids.has(element.dataset.id));
    for (const line of drawing.querySelectorAll("[data-index]")) line.classList.toggle("lit", edges.has(Number(line.dataset.index)));
  };
  drawing.addEventListener("pointerover", (event) => trace(event.target.closest("g.node")));
  drawing.addEventListener("pointerleave", () => trace(null));
  drawing.addEventListener("focusin", (event) => trace(event.target.closest("g.node")));
  drawing.addEventListener("focusout", () => trace(null));

  canvas.append(drawing);
  // The canvas sizes the drawing from these (style.css)
  drawing.style.setProperty("--frame-width", width);
  drawing.style.setProperty("--frame-height", height);
  view.append(
    el("div", { class: "graph-tools", title: "Drag to pan, Ctrl + scroll to zoom, click a step to find it below" },
      group("Zoom",
        el("button", { type: "button", class: "icon", title: "Zoom in", "aria-label": "Zoom in", onclick: () => zoomBy(1.25) }, icon("plus")),
        el("button", { type: "button", class: "icon", title: "Zoom out", "aria-label": "Zoom out", onclick: () => zoomBy(0.8) }, icon("minus")),
        el("button", { type: "button", title: "Show the whole graph", onclick: () => { at = fit; show(); } }, icon("fit"), "Fit")),
      options.diagram
        ? copyButton("Copy as Mermaid", () => state.options.diagram,
          "Copy the graph as a Mermaid flowchart (renders on GitHub)")
        : null),
    canvas);
  shownGraph = state;
  return view;
}

const LINKABLE = "g.node[data-node-id][tabindex]"; // a node a canvas line can start or end on (no end event)

// The canvas (graphElement's options.edit): marks the nodes and cycle edges validation points at
// (edit.problems, see WorkflowEdit.problems) and lays a wide, focusable line over each edge that
// draws a dependency (edit.dependency(edge) -> {from, to} or null), to select it for Delete.
function editable(drawing, graph, edit) {
  for (const node of drawing.querySelectorAll(LINKABLE)) {
    const errors = edit.problems.nodes.get(node.dataset.nodeId);
    if (!errors) continue;
    node.classList.add("invalid");
    node.querySelector("title").textContent += `\n${errors.join("\n")}`;
  }
  const byId = new Map(graph.nodes.map((element) => [element.id, element]));
  const hits = document.createElementNS(drawing.namespaceURI, "g");
  hits.setAttribute("class", "edge-hits");
  for (const path of drawing.querySelectorAll("path.edge")) {
    const edge = graph.edges[Number(path.dataset.index)];
    if (edit.problems.pairs.has([edge.source, edge.target].map((id) => byId.get(id)?.node_id).join(" "))) {
      path.classList.add("invalid");
    }
    const dependency = edit.dependency(edge);
    if (!dependency) continue;
    const label = `${dependency.to} depends on ${dependency.from} (Delete removes it)`;
    const hit = document.createElementNS(drawing.namespaceURI, "path");
    for (const [name, value] of Object.entries({
      class: "edge-hit", d: path.getAttribute("d"), "data-index": path.dataset.index,
      tabindex: "0", role: "button", "aria-label": label,
    })) hit.setAttribute(name, value);
    const title = document.createElementNS(drawing.namespaceURI, "title");
    title.textContent = label;
    hit.append(title);
    hits.append(hit);
  }
  drawing.querySelector("g.nodes").before(hits);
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

// A JSON tree (or the same value shown as content) with Copy and Download (saved as <name>.json) in its corner
function jsonBox(value, key, title, name, openLevels = null, content = null) {
  return el("div", { class: "json-box" },
    content ?? el("div", { class: "json" }, jsonTree(value, key, 0, null, openLevels)),
    jsonActions(title, { text: () => JSON.stringify(value, null, 2), filename: `${name}.json` }));
}

// Whether a value has fields to show as a form
function hasFields(value) {
  return Boolean(value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length);
}

// A recorded value to read: a form if it has fields (named by its schema, else by their keys), else JSON
function valueView(value, key, schema) {
  return hasFields(value)
    ? el("div", { class: "value-form" }, schemaForm(schema ?? {}, { value }, key))
    : el("div", { class: "json" }, jsonTree(value, key));
}

// One captured input or output: its size and its value (or a truncated preview), with a schema
// (of an object) as a form or JSON, else as JSON
function payloadPanel(payload, title, key, name, schema) {
  if (!payload) return el("div", { class: "payload" }, el("h4", {}, title), el("p", { class: "muted" }, "Not recorded."));
  const data = payload.data;
  const formable = Boolean(schema && !payload.truncated && hasFields(data));
  const asForm = formable && treeState.get(`${key}:as-json`) !== true;
  const panel = el("div", { class: "payload" });
  const view = (label, json) => segment(asForm !== json, label, () => {
    treeState.set(`${key}:as-json`, json);
    panel.replaceWith(payloadPanel(payload, title, key, name, schema));
  });
  fill(panel,
    el("div", { class: "payload-head" },
      el("h4", {}, title, el("span", { class: "muted" }, ` ${bytes(payload.size_bytes)}`)),
      formable ? el("div", { class: "segmented compact", role: "radiogroup", "aria-label": `${title} as` },
        view("Form", false), view("JSON", true)) : null),
    payload.truncated
      ? [
        el("p", { class: "muted" },
          `Truncated: showing the first ${bytes(payload.preview.length)} of ${bytes(payload.size_bytes)}, ` +
          "since the payload was larger than the status logger's max_payload_bytes."),
        el("pre", { class: "json" }, payload.preview),
      ]
      : jsonBox(data, key, title, name, null, asForm ? valueView(data, key, schema) : null));
  return panel;
}

function memoryCounts(used, learned, group) {
  return `${used} used · ${learned} learned${group === "control" ? " · control group" : ""}`;
}

// A node execution's lessons: those its prompt got ("Lessons from previous runs") and those it
// recorded. A lesson another node learned (workflow_scope) is marked [node_id], as in the prompt;
// with several attempts (each builds its prompt anew), each names the attempt that first got it.
function lessonsPanel(node, lessons) {
  const used = lessons?.used ?? [];
  const learned = lessons?.learned ?? [];
  return el("div", { class: "payload lessons" },
    el("h4", {}, "Used in the prompt"),
    used.length
      ? el("ul", {}, used.map((m) => el("li", {},
        m.node_id !== node.node_id ? el("span", { class: "mono muted" }, `[${m.node_id}] `) : null,
        m.lesson,
        el("span", { class: "muted" }, [
          m.count ? ` · seen in ${m.count} ${m.count === 1 ? "run" : "runs"}` : "",
          lessons.attempts > 1 ? ` · from attempt ${m.attempt}` : "",
        ].join("")))))
      : el("p", { class: "muted" }, lessons?.group === "control"
        ? "None: this execution was picked at random to run without its lessons, to measure whether they help."
        : "None: there were no lessons yet."),
    el("h4", {}, "Learned from this execution"),
    learned.length
      ? el("ul", {}, learned.map((lesson) => el("li", {}, lesson)))
      : el("p", { class: "muted" }, "Nothing: no output was rejected."));
}

// What a succeeded run returned, first on its page; a build's and a chat's result has its own place
const LONG_RESULT = 1500; // characters of JSON from which it opens folded
function resultCard(run, output) {
  if (run.status !== "succeeded" || run.build || (run.escalations || []).some((e) => e.presentation === "chat")) return null;
  if (!output) return null; // not recorded: the tab says how to
  const dry = window.studioLib.isDryRun(run);
  const long = JSON.stringify(output.data ?? output.preview ?? "").length > LONG_RESULT;
  const panel = payloadPanel(output, dry ? "Result (placeholder of a dry run)" : "Result", "run:result", `${run.run_id}_output`, run.output_schema);
  const folded = long && treeState.get("run:result:open") !== true;
  const card = el("section", { class: folded ? "result-card folded" : "result-card" }, panel,
    long ? el("button", { type: "button", class: "link", "aria-expanded": String(!folded), onclick: () => {
      treeState.set("run:result:open", folded);
      card.replaceWith(resultCard(run, output));
    } }, folded ? "Show all" : "Show less") : null);
  return card;
}

// Input on the left, output on the right, with their schemas; name: the downloads' file name stem
function payloadPair(input, output, key, name, schemas, titles = ["Input", "Output"]) {
  return el("div", { class: "payload-pair" }, payloadPanels(input, output, key, name, schemas, titles));
}
function payloadPanels(input, output, key, name, schemas, titles = ["Input", "Output"]) {
  return [payloadPanel(input, titles[0], `${key}:input`, `${name}_input`, schemas[0]),
    payloadPanel(output, titles[1], `${key}:output`, `${name}_output`, schemas[1])];
}
// A node execution's schemas; a node without one still has a form, its fields named by their keys
const nodeSchemas = (detail) => [detail.input_schema ?? {}, detail.output_schema ?? {}];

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
  if (!response.ok) throw Object.assign(new Error(body.error || response.statusText), { status: response.status });
  return body;
}

// Replace target's content; arrays are flattened, null and undefined skipped (as in el)
function fill(target, ...children) {
  target.replaceChildren(...children.flat(Infinity).filter((child) => child !== null && child !== undefined));
}

// GET api/models (the model registry's models, then the server's), fetched at most every
// 30 seconds unless refreshed or forgotten (a saved base URL)
let modelsRequest = null;
let modelsRequestedAt = 0;
function listedModels(refresh = false) {
  if (refresh || !modelsRequest || Date.now() - modelsRequestedAt > 30000) {
    modelsRequestedAt = Date.now();
    modelsRequest = fetch(`api/models${refresh ? "?refresh=1" : ""}`)
      .then((response) => response.json())
      .catch((error) => ({ models: [], default_model: null, discovered_from: null, discovery_error: error.message }));
  }
  return modelsRequest;
}

function forgetModels() {
  modelsRequest = null;
}

// Schemas by name, resolved (GET api/schemas/{name}), asked at most every 30 s; null for one that
// can't be loaded, which validation reports
const schemaRequests = new Map(); // name -> { at, promise }
async function listedSchemas(names) {
  const found = await Promise.all(names.map((name) => {
    let request = schemaRequests.get(name);
    if (!request || Date.now() - request.at > 30000) {
      request = { at: Date.now(), promise: fetchJson(`api/schemas/${workflowPath(name)}`).then((detail) => detail.resolved, () => null) };
      schemaRequests.set(name, request);
    }
    return request.promise;
  }));
  return Object.fromEntries(names.map((name, i) => [name, found[i]]));
}

// The MCP servers' tools (GET /api/tools), asked once per page load, and again once the settings change
let toolsRequest = null;
function listedTools() {
  toolsRequest ??= fetch("api/tools").then((response) => response.json())
    .catch((error) => ({ tools: [], error: error.message }));
  return toolsRequest;
}

function forgetTools() {
  toolsRequest = null;
}

// A field's "x-available" marker as { source, ...filters }, or null (see core/availability.py)
function availableSpec(schema) {
  const marker = schema?.["x-available"];
  if (!marker) return null;
  return typeof marker === "string" ? { source: marker } : marker;
}

// The IDs an "x-available" marker allows: the listed models' or tools' that pass its filters, or
// the files of the workflows offered to the workflow builder
async function availableIds(spec) {
  if (spec.source === "workflows") {
    return (await fetchJson("api/builder-workflows")).workflows.filter((w) => w.offered).map((w) => w.file);
  }
  let records = (await listedTools()).tools;
  if (spec.source === "models") {
    // As a run determines them: the listed models, else the default model alone (assumed, no tools)
    const listed = await listedModels();
    records = listed.models?.length ? listed.models
      : listed.default_model ? [{ model_id: listed.default_model, capabilities: ["reasoning", "json_output", "instruction_following"] }] : [];
  }
  const idKey = spec.source === "models" ? "model_id" : "tool_id";
  const passes = (record) => Object.entries(spec).every(([key, wanted]) => key === "source" ||
    (Array.isArray(wanted) ? wanted.every((w) => (record[key] || []).includes(w)) : record[key] === wanted));
  return (records || []).filter(passes).map((record) => record[idKey]);
}

// What the model lists say about a model: where it is listed, loaded, context, tools, vision
function modelLabel(model) {
  return [
    { registry: "registry", discovered: "server", both: "registry + server" }[model.source],
    model.loaded === true ? "loaded" : model.loaded === false ? "not loaded" : null,
    model.context_window ? `${Math.round(model.context_window / 1024)}k context` : null,
    model.capabilities.includes("function_calling") ? "tools" : null,
    model.capabilities.includes("vision_understanding") ? "vision" : null,
  ].filter(Boolean).join(" · ");
}

// Offers the listed models in a dropdown that sets a model input. The input itself shows for
// an ID that isn't listed: "Other…", or nothing is listed. With it, a Refresh button and a
// status that describe(listed) fills after each load; the input's placeholder names "no model".
function modelPicker(input, describe) {
  const other = "\0other";  // no model has this ID
  const select = el("select", { "aria-label": "Listed models", hidden: "" });
  select.disabled = input.readOnly;
  const status = el("span", { class: "model-status" });
  const load = async (refresh) => {
    const listed = await listedModels(refresh);
    fill(status, describe(listed));
    const ids = ["", ...listed.models.map((model) => model.model_id)];
    fill(select, el("option", { value: "" }, input.placeholder || "None"),
      listed.models.map((model) => el("option", { value: model.model_id }, [model.model_id, modelLabel(model)].filter(Boolean).join(" · "))),
      el("option", { value: other }, "Other (type its ID)…"));
    const value = input.value.trim();
    select.value = ids.includes(value) ? value : other;
    select.hidden = !listed.models.length;
    input.hidden = !select.hidden && select.value !== other;
  };
  select.addEventListener("change", () => {
    input.hidden = select.value !== other;
    if (!input.hidden) return input.select();
    input.value = select.value;
    for (const type of ["input", "change"]) input.dispatchEvent(new Event(type, { bubbles: true }));
  });
  input.addEventListener("input", () => listedModels().then((listed) => fill(status, describe(listed))));
  load(false);
  const refresh = el("button", { type: "button", title: "Ask the server for its models again", onclick: () => load(true) }, "Refresh");
  return { select, status, refresh };
}

function show(...children) {
  fill(view, ...children);
}

// The connection state, always shown so the header never shifts: live (the page updates
// itself), reconnecting, or idle (a page that doesn't update itself)
function setLive(state) {
  const shown = state || "idle";
  liveIndicator.className = `live ${shown}`;
  liveIndicator.textContent = { on: "Live", offline: "Reconnecting…", idle: "Idle" }[shown];
  liveIndicator.title = { on: "This page updates as runs change", offline: "Lost the connection; retrying",
    idle: "This page doesn't update by itself" }[shown];
}

// A page's head: its title, a line on what it shows and its main actions
function pageHead(title, subtitle, ...actions) {
  return el("div", { class: "page-head" },
    el("div", { class: "page-title" }, el("h1", {}, title), subtitle ? el("p", { class: "muted" }, subtitle) : null),
    actions.length ? el("div", { class: "page-actions" }, actions) : null);
}

// A page's breadcrumb: its section, then the page; each crumb a [href, label] link or a label
function crumbs(...items) {
  return el("nav", { class: "breadcrumb", "aria-label": "Breadcrumb" }, items.map((item, i) => [
    i ? el("span", { "aria-hidden": "true" }, "/") : null,
    Array.isArray(item) ? el("a", { href: item[0] }, item[1]) : el("span", {}, item)]));
}

// A link styled as a button: navigation, not an action on the page
function linkButton(href, label, { needs = null, primary = false, iconName = null, title = null } = {}) {
  return el("a", { ...(needs ? { needs } : {}), href, class: primary ? "button primary" : "button", ...(title ? { title } : {}) },
    iconName ? icon(iconName) : null, label);
}

// One overview tile: a label and a value, optionally a link
function tile(label, value, { href = null, tone = null, title = null, note = null } = {}) {
  const attrs = { class: tone ? `tile ${tone}` : "tile", ...(title ? { title } : {}) };
  const content = [el("span", { class: "tile-label" }, label), el("span", { class: "tile-value" }, value),
    note ? el("span", { class: "tile-note" }, note) : null];
  return href ? el("a", { ...attrs, href }, content) : el("div", attrs, content);
}

// The icon of a node's type, before its name
function typeIcon(type) {
  return NODE_TYPES.includes(type) ? icon(type) : null;
}
// What the marks in a workflow's graph mean, for its legend
function graphMarks() {
  return el("p", { class: "muted graph-marks" },
    ["○ start, and end after each output step", "× decision", "+ parallel split and join"].map((text) => el("span", {}, text)),
    [["task", "LLM task"], ["human", "human"], ["loop", "loop"], ["aggregator", "aggregator"], ["function", "function"], ["tool", "tool call"], ["workflow", "child workflow"]]
      .map(([type, label]) => el("span", {}, icon(type), label)));
}
// A node as a small shape, as the graph draws its type; attrs: e.g. its status as a class
const MINI_DIAMOND = ["path", { d: "M6 1 11 6 6 11 1 6z" }];
const MINI_SHAPES = {
  human: ["circle", { cx: 6, cy: 6, r: 4.5 }],
  aggregator: ["path", { d: "M1.5 2h9L6 10.5z" }],
  conditional: MINI_DIAMOND, switch: MINI_DIAMOND, group: MINI_DIAMOND,
  loop: ["rect", { x: 1.5, y: 2.5, width: 9, height: 7, "stroke-dasharray": "2 1.4" }],
  function: ["path", { d: "M3.5 1.7h5L11 6 8.5 10.3h-5L1 6z" }],
  workflow: ["path", { d: "M1.2 1.2h6.6v3h3v6.6H4.2v-3h-3z" }],
};
function miniNode(type, status) {
  const [tag, attrs] = MINI_SHAPES[type] || ["rect", { x: 1.5, y: 2.5, width: 9, height: 7 }];
  return svgNode("svg", { viewBox: "0 0 12 12", class: `mini-node ${status}`, "aria-hidden": "true" }, svgNode(tag, attrs));
}
// A run's nodes in the order they ran, in the colours of their statuses
function routeOf(run) {
  const stops = run.route || [];
  if (!stops.length) return null;
  const say = (separator) => stops.map((stop) => `${stop.node_id}: ${stop.status}`).join(separator);
  return el("div", { class: "route", role: "img", "aria-label": say(", "), title: say("\n") },
    stops.map((stop, i) => [i ? el("span", { class: "route-line" }) : null, miniNode(stop.node_type, stop.status)]));
}

// A run's row in a run list (status, workflow, its nodes, started, duration, node counts); longest: the
// longest listed duration, which the duration bars are relative to
function runRow(run, longest, { workflow = true } = {}) {
  const lib = window.studioLib;
  const open = () => { location.hash = `#/runs/${encodeURIComponent(run.run_id)}`; };
  const failed = (run.route || []).filter((stop) => stop.status === "failed").length; // those its mini nodes show
  return el("tr", {
    class: "clickable",
    tabindex: "0",
    onclick: open,
    onkeydown: (event) => { if (event.key === "Enter") open(); },
  },
  el("td", {}, badge(lib.shownStatus(run))),
  el("td", { class: "run-name" },
    workflow
      ? el("a", { href: `#/runs/${encodeURIComponent(run.run_id)}`, onclick: (event) => event.stopPropagation() },
        run.workflow_name || run.workflow_id)
      : null,
    el("div", { class: workflow ? "run-meta" : "run-meta solo" },
      run.version ? `v${run.version}` : null, run.version ? " · " : null, lib.trigger(run),
      run.error ? el("span", { class: "run-error", title: run.error }, ` · ${window.studioLib.errorCause(run.error)}`) : null)),
  el("td", { class: "route-cell" }, routeOf(run)),
  el("td", { class: "nowrap" }, el("span", { title: time(run.started_at) }, lib.ago(run.started_at))),
  el("td", { class: "num" },
    el("span", { class: "duration" },
      run.duration_ms ? el("span", { class: "duration-bar", "aria-hidden": "true" },
        el("span", { style: `width:${Math.max(3, (run.duration_ms / longest) * 100)}%` })) : null,
      el("span", { class: "duration-value" }, duration(run.duration_ms) || "–"))),
  el("td", { class: "num", "data-label": "Steps" }, run.route?.length || "",
    failed ? el("span", { class: "nodes-failed" }, ` · ${failed} failed`) : null));
}

function runTable(rows, { workflow = true } = {}) {
  return el("div", { class: "table-scroll" }, el("table", { class: "runs" },
    gridColumns([0.5, 1.5, 1], 3),
    el("thead", {}, el("tr", {},
      el("th", {}, "Status"), el("th", {}, workflow ? "Workflow" : "Run"), el("th", {}, "Route"),
      el("th", {}, "Started"), el("th", { class: "num" }, "Duration"), el("th", { class: "num" }, "Steps"))),
    el("tbody", {}, rows)));
}

const STATUS_CHIPS = [["all", "All"], ["running", "Running"], ["waiting", "Waiting"], ["failed", "Failed"],
  ["rejected", "Rejected"], ["succeeded", "Succeeded"], ["cancelled", "Cancelled"]];

// The run list: the last day at a glance, status chips with counts (filtered here, so
// every chip can count), dry runs optionally hidden, then the runs, status first
function renderList(data, params) {
  const lib = window.studioLib;
  // Another choice starts with the newest runs again
  const go = () => { params.delete("show"); location.hash = `#/?${params}`; };
  const hideDry = params.get("hide_dry") === "1";
  const group = lib.STATUS_GROUPS[params.get("status")] ? params.get("status") : "all";
  const runs = data.runs; // filtered by the server
  // Over all runs, whatever part of them is listed (Settings → Runs per page)
  const byStatus = hideDry ? data.overview.real_counts : data.overview.counts;
  const counts = lib.statusCounts(byStatus);
  const day = data.overview.last_day;
  const judged = day.succeeded + day.failed;
  const waiting = data.overview.real_counts.suspended;
  const only = params.get("workflow_id");
  const span = only ? `last 24 h, only ${only}` : "last 24 h";
  const longest = Math.max(1, ...runs.map((run) => run.duration_ms || 0));

  const chip = ([key, label]) => (["cancelled", "rejected"].includes(key) && !counts[key] && group !== key ? null
    : el("button", {
      type: "button",
      class: key === group ? "chip on" : "chip",
      "aria-pressed": String(key === group),
      onclick: () => { if (key === "all") params.delete("status"); else params.set("status", key); go(); },
    }, label, el("span", { class: "chip-count" }, counts[key])));

  const workflows = [...new Set([...data.workflow_ids, params.get("workflow_id")].filter(Boolean))].sort();
  const workflowSelect = el("select", {
    "aria-label": "Workflow",
    onchange: (event) => {
      if (event.target.value) params.set("workflow_id", event.target.value); else params.delete("workflow_id");
      go();
    },
  }, el("option", { value: "" }, "All workflows"), workflows.map((id) => {
    const option = el("option", { value: id }, id);
    if (params.get("workflow_id") === id) option.selected = true;
    return option;
  }));

  const rows = runs.map((run) => runRow(run, longest));

  const filtered = group !== "all" || hideDry || ["workflow_id", "q", "days"].some((name) => params.get(name));
  // Sent once typing pauses; keepFocus() keeps the text and the focus
  const search = el("input", { type: "search", class: "run-search", placeholder: "Run ID, workflow or error", "aria-label": "Search runs" });
  search.value = params.get("q") || "";
  search.addEventListener("input", () => {
    clearTimeout(searching);
    searching = setTimeout(() => {
      if (search.value.trim()) params.set("q", search.value.trim()); else params.delete("q");
      go();
    }, 300);
  });
  const period = choice(params.get("days") || "", [["", "Any time"], ["1", "Last 24 hours"], ["7", "Last 7 days"], ["30", "Last 30 days"]],
    (value) => { if (value) params.set("days", value); else params.delete("days"); go(); });
  period.setAttribute("aria-label", "Started");
  show(
    pageHead("Runs", "Everything your workflows did, newest first.",
      linkButton("#/workflows", "Start a run", { needs: "runner", primary: true, iconName: "play" })),
    (counts.all || filtered ? null : firstSteps()) ?? el("section", { class: "tiles", "aria-label": "Last 24 hours, dry runs left out" },
      tile("Runs", day.runs, { note: `${span}, dry runs left out` }),
      tile("Success rate", judged ? percent(day.succeeded / judged) : "–",
        { title: "Succeeded of the runs that finished (succeeded or failed). Runs that a person rejected don't count: they worked",
          note: day.rejected ? `${span}, besides ${day.rejected} rejected` : `of the finished runs, ${span}` }),
      tile("Waiting for a person", waiting ? [waiting, " ", icon("arrow")] : "0",
        { href: "#/inbox", tone: waiting ? "attention" : null, note: waiting ? "in the Inbox" : "nothing waiting" }),
      tile("p95 duration", day.p95_ms === null ? "–" : duration(day.p95_ms), { note: `of the finished runs, ${span}` })),
    el("div", { class: "toolbar" },
      el("div", { class: "chips", role: "group", "aria-label": "Status" }, STATUS_CHIPS.map(chip)),
      el("span", { class: "spacer" }),
      el("label", { class: "switch-label" },
        el("input", {
          type: "checkbox",
          ...(hideDry ? { checked: "" } : {}),
          onchange: (event) => { if (event.target.checked) params.set("hide_dry", "1"); else params.delete("hide_dry"); go(); },
        }), "Hide dry runs"),
      search, period, workflowSelect),
    rows.length
      ? [runTable(rows), rows.length < data.total
        ? el("p", { class: "list-more" }, el("span", { class: "muted" }, `The newest ${rows.length} of ${data.total}. `),
          el("button", { type: "button", onclick: () => { params.set("show", String(rows.length + pageSize())); location.hash = `#/?${params}`; } }, "Load more"))
        : null]
      : el("div", { class: "empty" },
        filtered ? ["No runs match these filters. ", el("a", { href: "#/" }, "Clear filters")]
          : ["No runs yet. ", el("a", { needs: "runner", href: "#/workflows" }, "Start one from a workflow"), " or ",
            el("a", { needs: "creator", href: "#/create?start" }, "create a workflow"), "."]),
    onlyMine());
}

let searching = null; // the pause after typing into the search of the run list
const pageSize = () => prefs().runsLimit || 50;

// Analytics: KPIs of the run's workflow over its last runs (run.analytics, from
// GET api/analytics/workflows/{id}). Rates are null below the minimum sample: shown as "–".
const KPI_COLOURS = {
  failure_rate: { label: "Failure rate", legend: ["≤ 5%", "≤ 20%", "> 20%"], band: (r) => (r <= 0.05 ? 0 : r <= 0.2 ? 1 : 2) },
  first_pass_rate: { label: "First-pass rate", legend: ["≥ 90%", "≥ 70%", "< 70%"], band: (r) => (r >= 0.9 ? 0 : r >= 0.7 ? 1 : 2) },
};
const BAND_STATUSES = ["succeeded", "skipped", "failed"];
const MARK_LABELS = { duration_ms: "duration", tokens: "tokens", llm_attempts: "LLM attempts" };

function percent(rate) {
  return rate === null || rate === undefined ? "–" : `${Math.round(rate * 100)}%`;
}

function spread(values, format) {
  return values.p50 === null ? "–" : `${format(values.p50)} / ${format(values.p95)}`;
}

// ↑ or ↓ when the rate moved between the newest runs and the earlier ones (red: worse)
function trendArrow(trends, metric) {
  const trend = (trends || []).find((t) => t.metric === metric);
  if (!trend) return null;
  return el("span", {
    class: `trend ${trend.direction}`,
    title: `${trend.direction === "worse" ? "Worse" : "Better"}: ${percent(trend.recent)} in the newest runs, ${percent(trend.earlier)} before`,
  }, trend.recent > trend.earlier ? " ↑" : " ↓");
}

// All KPIs of a node, as tooltip lines
function kpiLines(kpis, analytics) {
  const number = (n, digits = 1) => (n === null || n === undefined ? "–" : n.toFixed(digits));
  return [
    `${kpis.executions} executions in the last ${analytics.runs} runs`,
    `failed ${percent(kpis.failure_rate)} · rejected ${percent(kpis.rejection_rate)} · skipped ${percent(kpis.skip_rate)} · escalated ${percent(kpis.escalation_rate)}`,
    `first pass ${percent(kpis.first_pass_rate)} · LLM attempts ${number(kpis.mean_llm_attempts)} on average · corrected ${percent(kpis.correction_rate)}`,
    `max_tokens capped ${percent(kpis.cap_rate)} · human review ${percent(kpis.human_review_rate)} · confidence ${number(kpis.mean_confidence, 2)}`,
    `duration p50 / p95 ${spread(kpis.duration_ms, duration)} · tokens ${spread(kpis.tokens, String)}`,
    `${kpis.tool_calls} tool calls · tool errors ${percent(kpis.tool_error_rate)}`,
  ].join("\n");
}

// A node execution's detail (payloads, lessons), fetched again once its record changes
function nodeDetail(run, node) {
  const key = JSON.stringify([node.status, node.memory, node.payloads]);
  let entry = nodeDetails.get(node.node_run_id);
  if (!entry || entry.key !== key) {
    const url = `api/runs/${encodeURIComponent(run.run_id)}/nodes/${encodeURIComponent(node.node_run_id)}`;
    entry = { key, detail: entry?.detail, promise: fetchJson(url) };
    nodeDetails.set(node.node_run_id, entry);
    const fetched = entry;
    fetched.promise.then((detail) => { fetched.detail = detail; });
  }
  return entry;
}

// Tabs that show one of their panels (the others hidden): [[key, label, panel], ...]; a
// panel of null leaves its tab out. onchange(key) after a switch.
function tabPanels(tabs, current, onchange) {
  const shown = tabs.filter(([, , panel]) => panel);
  const active = shown.some(([key]) => key === current) ? current : shown[0]?.[0];
  const buttons = shown.map(([key, label]) => el("button", {
    type: "button", role: "tab", class: key === active ? "tab active" : "tab", "aria-selected": String(key === active),
    onclick: () => {
      for (const [k, , panel] of shown) panel.hidden = k !== key;
      for (const button of buttons) {
        const on = button.dataset.tab === key;
        button.classList.toggle("active", on);
        button.setAttribute("aria-selected", String(on));
      }
      onchange(key);
    },
  }, label));
  buttons.forEach((button, i) => { button.dataset.tab = shown[i][0]; });
  const panels = shown.map(([key, , panel]) => {
    panel.hidden = key !== active;
    panel.setAttribute("role", "tabpanel");
    return panel;
  });
  return [el("div", { class: "subtabs", role: "tablist" }, buttons), panels];
}

// The run's node executions on one time axis (lib.timeline): click a bar to select its node
function timelineChart(run) {
  const { span_ms: span, rows } = window.studioLib.timeline(run);
  const byId = Object.fromEntries(run.nodes.map((node) => [node.node_run_id, node]));
  return el("div", { class: "timeline" },
    el("div", { class: "timeline-axis", "aria-hidden": "true" }, el("span", {}),
      el("div", {}, [0, 0.25, 0.5, 0.75, 1].map((f) => el("span", { style: `left:${f * 100}%` }, duration(span * f) || "0 ms")))),
    rows.map((row) => {
      const node = byId[row.node_run_id];
      const label = `${row.node_id}${node.loop_iteration !== null && node.loop_iteration !== undefined ? ` [${node.loop_iteration}]` : ""}`;
      return el("div", { class: "timeline-row", "data-node": row.node_id },
        el("span", { class: "timeline-label", style: `padding-left:${row.level * 14}px`, title: label }, label),
        el("div", { class: "timeline-track" },
          el("button", {
            type: "button",
            class: `timeline-bar ${row.status}${row.running ? " live" : ""}`,
            style: `left:${row.offset * 100}%;width:max(6px, ${row.width * 100}%)`,
            title: `${label} · ${row.status} · ${duration(node.duration_ms) || "running"}`,
            onclick: () => selectNode(row.node_id === selectedNode ? null : row.node_id),
          }, el("span", {}, duration(node.duration_ms)))));
    }));
}

// The side panel of the node selected in the graph, timeline or table: its execution in
// this run (the failed one, else the last; a loop's others to choose from), error, KPIs
// over the last runs, and captured input / output and lessons
const panelExecution = new Map(); // node_id -> the node_run_id chosen in the panel
const shownRunIds = new Set(); // runs whose page was drawn: a failed run selects its failed node once
// A workflow node's child run (#256): its status and a link to its page
function childRunLink(run, childRunId) {
  const child = (run.children || []).find((c) => c.run_id === childRunId);
  return el("p", { class: "child-run" }, child ? [badge(window.studioLib.shownStatus(child)), " "] : null,
    el("a", { href: `#/runs/${encodeURIComponent(childRunId)}` },
      `Open the run of ${child?.workflow_name || child?.workflow_id || "its workflow"}`));
}

// A workflow node's status in the graph is its child run's, once it has one (#256),
// in the graph's node statuses
const RUN_AS_NODE_STATUS = { queued: "running", suspended: "waiting", cancelled: "failed", abandoned: "failed" };
function withChildStatuses(run, graph) {
  if (!graph || !(run.children || []).length) return graph;
  const childStatus = Object.fromEntries(run.children.map((c) => [c.run_id, RUN_AS_NODE_STATUS[c.status] || c.status]));
  const status = {};
  for (const node of run.nodes) if (childStatus[node.child_run_id]) status[node.node_id] = childStatus[node.child_run_id];
  return { ...graph, nodes: graph.nodes.map((n) => (status[n.node_id] ? { ...n, status: status[n.node_id] } : n)) };
}

function nodePanel(run, nodeId) {
  const panel = el("aside", { class: "node-panel", "aria-label": "Selected node" });
  if (!nodeId) {
    fill(panel, el("p", { class: "muted" }, "Select a step in the graph, timeline or table to see its execution here."));
    return panel;
  }
  const executions = run.nodes.filter((node) => node.node_id === nodeId);
  const close = el("button", { type: "button", class: "icon", "aria-label": "Close", title: "Close", onclick: () => selectNode(null) }, icon("close"));
  const graphNode = run.graph?.nodes.find((n) => n.node_id === nodeId);
  if (!executions.length) {
    fill(panel, el("div", { class: "panel-head" }, el("h3", { class: "mono" }, nodeId), close),
      el("p", { class: "muted" }, `${graphNode?.kind ? `${graphNode.kind} · ` : ""}not run in this run.`));
    return panel;
  }
  const chosen = executions.find((node) => node.node_run_id === panelExecution.get(nodeId))
    || window.studioLib.currentExecutions(executions).find((node) => node.status === "failed") || executions[executions.length - 1];
  const kpis = run.analytics?.nodes?.[nodeId];
  const data = el("div", { class: "panel-data" });
  const entry = nodeDetail(run, chosen);
  const draw = (detail) => {
    const input = detail.payloads.find((p) => p.kind === "input");
    const output = detail.payloads.find((p) => p.kind === "output");
    fill(data,
      chosen.payloads?.length
        ? payloadPanels(input, output, `panel:${chosen.node_run_id}`, `${run.run_id}_${nodeId}`, nodeSchemas(detail))
        : el("p", { class: "muted" }, "Input and output weren't captured for this step execution."),
      chosen.memory ? lessonsPanel(chosen, detail.lessons) : null);
  };
  if (entry.detail) draw(entry.detail); else fill(data, el("p", { class: "muted" }, "Loading…"));
  entry.promise.then(draw, (error) => fill(data, el("p", { class: "error" }, `Can't load the step execution: ${error.message}`)));
  fill(panel,
    el("div", { class: "panel-head" },
      el("div", {}, badge(chosen.status), " ", el("span", { class: "muted" }, chosen.node_type)),
      close),
    el("h3", { class: "mono" }, typeIcon(chosen.node_type), nodeId),
    executions.length > 1
      ? el("label", { class: "panel-execution" }, "Execution",
        choice(chosen.node_run_id, executions.map((node, i) => [node.node_run_id,
          `${i + 1} of ${executions.length}${node.loop_iteration !== null && node.loop_iteration !== undefined ? ` · iteration ${node.loop_iteration}` : ""} · ${node.status}`]),
        (value) => { panelExecution.set(nodeId, value); selectNode(nodeId); }))
      : null,
    el("dl", { class: "panel-facts" },
      [["Duration", duration(chosen.duration_ms)], ["Attempts", chosen.attempts], ["Model", chosen.model],
        ["Tokens", chosen.total_tokens], ["Tool calls", chosen.tool_calls],
        ["Memory", chosen.memory ? memoryCounts(chosen.memory.used, chosen.memory.learned, chosen.memory.group) : null]]
        .filter(([, value]) => value !== null && value !== undefined && value !== "")
        .map(([term, value]) => el("div", {}, el("dt", {}, term), el("dd", {}, value)))),
    chosen.child_run_id ? childRunLink(run, chosen.child_run_id) : null,
    chosen.error ? errorText(chosen.error) : null,
    kpis ? el("p", { class: "muted panel-kpis", title: kpiLines(kpis, run.analytics) },
      `Last ${run.analytics.runs} runs: failed ${percent(kpis.failure_rate)}`,
      chosen.node_type === "task" ? ` · first pass ${percent(kpis.first_pass_rate)}` : "") : null,
    data);
  return panel;
}

async function renderRun(run) {
  const shownIds = new Set(run.nodes.map((node) => node.node_run_id));
  for (const id of nodeDetails.keys()) if (!shownIds.has(id)) nodeDetails.delete(id);
  const withMemory = run.nodes.filter((node) => node.memory);
  const analytics = run.analytics;
  const baselineColumn = Boolean(analytics?.runs); // other runs to compare with
  const sum = (key) => withMemory.reduce((total, node) => total + node.memory[key], 0);

  // Tooltip lines for a node of the graph: its executions in this run
  const executions = {};
  for (const node of run.nodes) (executions[node.node_id] ||= []).push(node);
  const describe = (nodeId) => {
    const runs = executions[nodeId];
    if (!runs) return "not run";
    const attempts = Math.max(0, ...runs.map((node) => node.attempts || 0));
    const facts = [
      runs.length > 1 ? `${runs.length} executions` : null,
      duration(runs.reduce((sum, node) => sum + (node.duration_ms || 0), 0)),
      attempts ? `${attempts} attempt${attempts === 1 ? "" : "s"}` : null,
    ].filter(Boolean).join(" · ");
    const error = runs.find((node) => node.error)?.error;
    return error ? `${facts}\n${error.length > 200 ? `${error.slice(0, 200)}…` : error}` : facts;
  };
  // The graph coloured by this run's statuses, or by a KPI of each node over the last runs
  const kpi = KPI_COLOURS[graphColour] && baselineColumn ? graphColour : null;
  const shown = kpi && run.graph
    ? {
      ...run.graph,
      nodes: run.graph.nodes.map((n) => {
        const rate = n.kind === "start" || n.kind === "end" ? undefined : analytics.nodes[n.node_id]?.[kpi];
        return { ...n, status: rate === undefined ? null : rate === null ? "not_run" : BAND_STATUSES[KPI_COLOURS[kpi].band(rate)] };
      }),
      edges: run.graph.edges.map((e) => ({ ...e, status: null })),
    }
    : withChildStatuses(run, run.graph);
  const kpiDescribe = (nodeId) => (analytics.nodes[nodeId] ? kpiLines(analytics.nodes[nodeId], analytics) : "not run in the last runs");
  const graph = graphElement(shown,
    `No definition of ${run.workflow_id} version ${run.version} in the workflows directory, ` +
    "so the graph can't be drawn.", { diagram: run.diagram, describe: kpi ? kpiDescribe : describe, key: kpi || "run" });
  const colourChoice = baselineColumn && run.graph
    ? choice(kpi || "run", [["run", "This run"], ...Object.entries(KPI_COLOURS).map(([k, c]) => [k, `${c.label} (last ${analytics.runs} runs)`])],
      (value) => { graphColour = value; renderRun(run); })
    : null;
  colourChoice?.setAttribute("aria-label", "Colour the graph by");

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
  // Captured inputs and outputs: the run's here, a node execution's fetched when its row opens
  const payloads = {};
  for (const payload of run.payloads || []) payloads[`run:${payload.kind}`] = payload;
  const captured = (run.payloads || []).length > 0 || run.nodes.some((node) => node.payloads?.length);
  const memoryColumn = withMemory.length > 0;
  const has = (field) => run.nodes.some((node) => node[field]); // a column that no step has a value for is left out
  const columns = 4 + ["attempts", "model", "total_tokens", "tool_calls", "error"].filter(has).length + (captured ? 1 : 0) + (memoryColumn ? 1 : 0) + (baselineColumn ? 1 : 0);
  // The node's KPIs over the last runs, and what of this execution is above their p95
  const baselineCell = (node) => {
    const kpis = analytics.nodes[node.node_id];
    if (!kpis) return el("td", { class: "muted", title: "Not run in the last runs" }, "–");
    const marks = analytics.run?.nodes?.[node.node_run_id] || [];
    return el("td", { class: "baseline", title: kpiLines(kpis, analytics) },
      `failed ${percent(kpis.failure_rate)}`, trendArrow(kpis.trend, "failure_rate"),
      node.node_type === "task"
        ? [` · first pass ${percent(kpis.first_pass_rate)}`, trendArrow(kpis.trend, "first_pass_rate")] : null,
      marks.length
        ? el("div", { class: "above" }, `above p95: ${marks.map((m) => MARK_LABELS[m]).join(", ")}`) : null);
  };
  const marked = (node, name) => (analytics?.run?.nodes?.[node.node_run_id] || []).includes(name);
  const tbody = el("tbody", {});

  // The open row of a node execution: its input/output and/or its lessons
  const detailRow = (node) => {
    const cell = el("td", { colspan: String(columns) }, el("p", { class: "muted" }, "Loading…"));
    const draw = (detail) => {
      const input = detail.payloads.find((p) => p.kind === "input");
      const output = detail.payloads.find((p) => p.kind === "output");
      fill(cell,
        expandedNodes.has(node.node_run_id) ? payloadPair(input, output, node.node_run_id, `${run.run_id}_${node.node_id}`, nodeSchemas(detail)) : null,
        expandedMemory.has(node.node_run_id) ? lessonsPanel(node, detail.lessons) : null);
    };
    const entry = nodeDetail(run, node);
    if (entry.detail) draw(entry.detail); // the last fetch meanwhile, so a refresh doesn't flicker
    entry.promise.then(draw, (error) => fill(cell, el("p", { class: "error" }, `Can't load the step execution: ${error.message}`)));
    return el("tr", { class: "payload-row" }, cell);
  };

  const nodeRow = (node, level) => {
    const hasData = Boolean(node.payloads?.length);
    const dataOpen = hasData && expandedNodes.has(node.node_run_id);
    const memoryOpen = Boolean(node.memory) && expandedMemory.has(node.node_run_id);
    const redraw = () => {
      const [row, detail] = nodeRow(node, level);
      const current = tbody.querySelector(`tr[data-node-run="${node.node_run_id}"]`);
      const next = current.nextElementSibling;
      if (next && next.classList.contains("payload-row")) next.remove();
      current.replaceWith(row);
      if (detail) row.after(detail);
    };
    const opener = (set, open, label) => el("button", {
      class: "link",
      "aria-expanded": String(open),
      onclick: () => {
        if (set.has(node.node_run_id)) set.delete(node.node_run_id); else set.add(node.node_run_id);
        redraw();
      },
    }, label);
    const row = el("tr", { "data-node-run": node.node_run_id, "data-node": node.node_id },
      el("td", {}, el("span", { class: "indent", style: `width:${level * 16}px` }), node.node_id,
        node.loop_iteration !== null && node.loop_iteration !== undefined
          ? el("span", { class: "muted" }, ` [iteration ${node.loop_iteration}]`) : null),
      el("td", {}, node.node_type),
      el("td", {}, badge(window.studioLib.shownStatus(node))),
      el("td", { class: marked(node, "duration_ms") ? "num above" : "num" }, duration(node.duration_ms)),
      has("attempts") ? el("td", { class: "num" }, node.attempts ?? "") : null,
      has("model") ? el("td", {}, node.model ?? "") : null,
      has("total_tokens") ? el("td", { class: marked(node, "tokens") ? "num above" : "num" }, node.total_tokens ?? "") : null,
      has("tool_calls") ? el("td", { class: "num" }, node.tool_calls ?? "") : null,
      has("error") ? el("td", { class: "error" }, node.error ?? "") : null,
      memoryColumn
        ? el("td", {}, node.memory
          ? opener(expandedMemory, memoryOpen, memoryCounts(node.memory.used, node.memory.learned))
          : el("span", { class: "muted", title: "Agent memory was off for this step" }, "–"))
        : null,
      baselineColumn ? baselineCell(node) : null,
      captured ? el("td", {}, hasData ? opener(expandedNodes, dataOpen, "Input / output") : null) : null);
    return [row, dataOpen || memoryOpen ? detailRow(node) : null];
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
      el("td", {}, callApproval(call)),
      el("td", { class: "num" }, duration(call.duration_ms)),
      el("td", { class: "num" }, call.argument_chars ?? ""),
      el("td", { class: "num" }, call.result_chars ?? ""),
      el("td", { class: "error" }, call.error_type ?? "")));

  // What happened first (headline, error, actions), then the numbers, then tabs with a node panel
  const lib = window.studioLib;
  const head = lib.headline(run);
  const totalTokens = lib.tokens(run);
  const models = [...new Set(run.nodes.map((node) => node.model).filter(Boolean))];
  const marks = analytics?.run?.marks || [];
  const name = run.workflow_name || run.workflow_id;
  for (const row of tbody.querySelectorAll("tr[data-node]")) {
    row.classList.add("clickable");
    row.addEventListener("click", (event) => {
      if (event.target.closest("button, a")) return;
      selectNode(row.dataset.node === selectedNode ? null : row.dataset.node);
    });
  }
  if (selectedNode === null && head.node_id && !shownRunIds.has(run.run_id)) selectedNode = head.node_id;
  shownRunIds.add(run.run_id);
  const panelSlot = el("div", { class: "panel-slot" }, nodePanel(run, selectedNode));
  selectionListener = (nodeId) => fill(panelSlot, nodePanel(run, nodeId));
  // A dry run says so once, in its badge: not again as its trigger or its "dry-run" model
  const dry = lib.isDryRun(run);
  const shownModels = dry ? models.filter((model) => model !== "dry-run") : models;
  const meta = [
    run.version ? `v${run.version}` : null,
    dry ? ((run.tags || []).includes("draft") ? "draft" : null) : lib.trigger(run),
    el("span", { title: time(run.started_at) }, `started ${lib.ago(run.started_at)}${run.started_by ? ` by ${run.started_by}` : ""}`),
    run.duration_ms ? duration(run.duration_ms) : null,
    shownModels.length ? shownModels.join(", ") : null,
    totalTokens !== null ? `${totalTokens.toLocaleString()} tokens` : null,
    el("span", { class: "mono", title: "Run ID" }, run.run_id),
    run.parent_run_id
      ? el("a", { href: `#/runs/${encodeURIComponent(run.parent_run_id)}`, title: "The run whose workflow step runs this one" },
        `run by step ${run.parent_node_id} of run ${run.parent_run_id.slice(0, 8)}`)
      : null,
    run.resumed_from
      ? el("a", { href: `#/runs/${encodeURIComponent(run.resumed_from)}`, title: "The run this one goes on from: its finished steps ran there" },
        `resumes run ${run.resumed_from.slice(0, 8)}`)
      : null,
  ].filter(Boolean);
  const success = analytics?.runs ? analytics.workflow.success_rate : null;
  const durationP95 = analytics?.runs ? analytics.workflow.duration_ms.p95 : null;
  // The note when there is no p95 / p50 to compare with, as the Workflow success card says it
  const noComparison = analytics?.runs ? `too few of the last ${analytics.runs} runs to compare` : "no finished runs to compare yet";
  const tokensP50 = analytics?.runs ? analytics.workflow.tokens.p50 : null;
  const actions = runActions(run);
  const restoreChat = keepChat();
  show(
    crumbs(["#/", "Runs"], run.workflow_file ? [`#/workflows/${workflowPath(run.workflow_file)}`, name] : name),
    el("section", { class: `run-hero ${head.tone}` },
      el("div", { class: "hero-text" },
        el("h1", {}, head.node_id
          ? [`${head.lead} at `, el("button", { type: "button", class: "link mono", onclick: () => selectNode(head.node_id) }, head.node_id)]
          : head.title, run.status === "running" ? movingDots() : null, dryRunBadge(run)),
        el("p", { class: "hero-name" }, name),
        run.error ? errorText(run.error, lib.runErrorCause(run)) : null,
        el("p", { class: "hero-meta" }, meta.map((item, i) => [i ? " · " : "", item]))),
      el("div", { class: "page-actions side-actions" },
        actions.buttons,
        run.workflow_file
          ? linkButton(`#/workflows/${workflowPath(run.workflow_file)}?from_run=${encodeURIComponent(run.run_id)}`, "Re-run",
            { needs: "runner", primary: run.status === "failed" && !run.resumable, iconName: "retry", title: "Open the workflow's Run form with this run's input" })
          : null)),
    actions.details,
    answerPanel(run),
    resultCard(run, payloads["run:output"]),
    buildPanel(run),
    el("section", { class: "tiles side-tiles", "aria-label": "This run against the workflow's last runs" },
      tile("Duration", duration(run.duration_ms) || "–", {
        tone: marks.includes("duration_ms") ? "warning" : null,
        note: durationP95 !== null ? `p95 of last ${analytics.runs}: ${duration(durationP95)}` : noComparison,
      }),
      tile("Tokens", totalTokens === null ? "–" : totalTokens.toLocaleString(), {
        tone: marks.includes("tokens") ? "warning" : null,
        note: tokensP50 !== null ? `p50 of last ${analytics.runs}: ${tokensP50}` : noComparison,
      }),
      tile("Steps run", run.nodes.length, {
        tone: run.nodes.some((node) => node.status === "failed") ? "bad" : null,
        note: [ACTIVE_RUN_STATUSES.includes(run.status) ? "so far" : null,
          run.nodes.filter((node) => node.status === "failed").length
            ? `${run.nodes.filter((node) => node.status === "failed").length} failed` : null].filter(Boolean).join(" · ") || "none failed",
      }),
      tile("Workflow success", success === null || success === undefined ? "–" : percent(success), {
        href: `#/analytics/${encodeURIComponent(run.workflow_id)}`,
        note: !analytics?.runs ? "no finished runs to compare yet"
          : success === null || success === undefined ? `too few of the last ${analytics.runs} runs to rate`
          : [`last ${analytics.runs} runs`, trendArrow(analytics.workflow.trend, "success_rate")],
        title: "The workflow's analytics",
      })),
    el("div", { class: "run-layout" },
      el("div", { class: "run-main" },
        tabPanels([
          ["graph", "Graph", el("div", {},
            colourChoice ? el("div", { class: "toolbar" }, el("span", { class: "muted" }, "Colour by"), colourChoice) : null,
            graph,
            kpi
              ? el("div", { class: "legend" },
                BAND_STATUSES.map((st, i) => el("span", { class: `status ${st}` }, KPI_COLOURS[kpi].legend[i])),
                el("span", { class: "status not_run" }, "too few executions"))
              : run.graph
              ? el("details", { class: "legend-help" }, el("summary", {}, "Legend"),
                el("div", { class: "legend" },
                  ["succeeded", "failed", "skipped", "running", "waiting", "not_run"].map((st) =>
                    el("span", { class: `status ${st}` }, st.replace("_", " "))),
                  el("span", { class: "edge-key succeeded" }, "data passed"),
                  el("span", { class: "edge-key rejected" }, "input rejected"),
                  el("span", { class: "edge-key" }, "not run or failed")), graphMarks())
              : null)],
          ["timeline", "Timeline", run.nodes.length ? timelineChart(run) : el("p", { class: "empty" }, "No step has run yet.")],
          ["nodes", `Steps (${run.nodes.length})`, el("div", {},
            withMemory.length
              ? el("p", { class: "muted" }, `Memory, all steps: ${memoryCounts(sum("used"), sum("learned"))}`) : null,
            el("div", { class: "table-scroll" },
            el("table", {},
              el("thead", {}, el("tr", {},
                el("th", {}, "Step"), el("th", {}, "Type"), el("th", {}, "Status"),
                el("th", { class: "num" }, "Duration"), has("attempts") ? el("th", { class: "num" }, "Attempts") : null,
                has("model") ? el("th", {}, "Model") : null, has("total_tokens") ? el("th", { class: "num" }, "Tokens") : null,
                has("tool_calls") ? el("th", { class: "num" }, "Tool calls") : null, has("error") ? el("th", {}, "Error") : null,
                memoryColumn ? el("th", {}, "Memory") : null,
                baselineColumn
                  ? el("th", { title: `The step over the last ${analytics.runs} runs; hover a cell for all its KPIs` }, "Baseline")
                  : null,
                captured ? el("th", {}, "Data") : null)),
              tbody)))],
          ["io", "Input & output", el("div", {},
            (run.payloads || []).length
              ? payloadPair(payloads["run:input"], payloads["run:output"], "run", run.run_id,
                [run.input_schema, run.output_schema], ["Workflow input", "Workflow output"])
              : el("p", { class: "empty" },
                "Inputs and outputs weren't captured for this run. To record them, create the status logger " +
                "with WorkflowStatusLogger(capture_payloads=True)."))],
          ["tools", `Tool calls (${toolRows.length})`, toolRows.length
            ? el("div", { class: "table-scroll" }, el("table", {},
              el("thead", {}, el("tr", {},
                el("th", {}, "Step"), el("th", {}, "Tool"), el("th", {}, "Status"), el("th", {}, "Approved by"),
                el("th", { class: "num" }, "Duration"), el("th", { class: "num" }, "Argument chars"),
                el("th", { class: "num" }, "Result chars"), el("th", {}, "Error"))),
              el("tbody", {}, toolRows)))
            : null],
          ["log", `Log (${run.logs?.length || 0})`, run.logs?.length ? el("div", {}, logSection(run.logs)) : null],
        ], runTab, (key) => {
          runTab = key;
          // In the URL without a navigation (replaceState fires no hashchange): a reload or a shared link opens it
          const query = key === "graph" ? "" : `?tab=${key}`;
          history.replaceState(null, "", `#/runs/${encodeURIComponent(run.run_id)}${query}`);
        })),
      panelSlot));
  restoreChat();
}

// The run's log records, those below the level chosen (a preference) hidden
function logSection(logs) {
  const rows = logs.map((r) => el("tr", { "data-level": r.level },
    el("td", { class: "mono" }, r.logged_at.slice(11, 23)),
    el("td", { class: ["ERROR", "CRITICAL"].includes(r.level) ? "error" : "" }, r.level),
    el("td", { class: "mono" }, r.logger),
    logMessage(r)));
  const count = el("span", { class: "muted" });
  const apply = (level) => {
    const minimum = LOG_LEVELS.indexOf(level);
    const shown = rows.filter((row) => !(row.hidden = LOG_LEVELS.indexOf(row.dataset.level) < minimum)).length;
    count.textContent = shown === rows.length ? `${rows.length} records` : `${shown} of ${rows.length} records`;
  };
  const level = choice(prefs().logLevel, LOG_LEVELS.map((l) => [l, `${l} and above`]),
    (value) => { setPref("logLevel", value); apply(value); });
  level.setAttribute("aria-label", "Lowest level shown");
  apply(prefs().logLevel);
  return [
    el("div", { class: "log-heading" }, el("h3", {}, "Log"), level, count),
    el("div", { class: "log-run" }, el("table", {},
      el("thead", {}, el("tr", {},
        el("th", {}, "Time"), el("th", {}, "Level"), el("th", {}, "Logger"), el("th", {}, "Message"))),
      el("tbody", {}, rows))),
  ];
}

// The Workflows list: search and Yours / Prebuilt / Examples, then each workflow by name with what it
// does, how it last ran and its success rate (its last real runs among the latest 500), and Run
const workflowFilter = { query: "", kind: "all" };
let workflowStats = {}; // the last ones: until new ones are here, a redraw keeps their links
function renderWorkflows(data) {
  const lib = window.studioLib;
  const all = data.workflows;
  const body = el("div", {});
  fetchJson("api/runs?limit=500").then((runs) => {
    workflowStats = lib.statsByWorkflow(runs.runs);
    draw();
  }, () => {});

  const search = el("input", { type: "search", class: "list-search", placeholder: "Search workflows",
    "aria-label": "Search workflows" });
  search.value = workflowFilter.query;
  search.addEventListener("input", () => { workflowFilter.query = search.value; draw(); });
  const chips = el("div", { class: "chips", role: "group", "aria-label": "Which workflows" });

  const row = (workflow) => {
    const href = `#/workflows/${workflowPath(workflow.file)}`;
    const open = () => { location.hash = href; };
    const stat = workflowStats[workflow.workflow_id] || null;
    const last = stat?.last;
    return el("tr", { class: "clickable", tabindex: "0", "data-id": workflow.file, onclick: open,
      onkeydown: (event) => { if (event.key === "Enter" && event.target === event.currentTarget) open(); } },
    el("td", { class: "workflow-cell" },
      el("span", { class: "run-name" }, workflow.workflow_name || workflow.workflow_id || workflow.file),
      workflow.prebuilt ? badge("unset", lib.workflowKind(workflow)) : null,
      validity(workflow.valid, workflow.error_count),
      workflow.description ? el("span", { class: "workflow-text" }, workflow.description) : null,
      el("span", { class: "run-meta mono" }, [workflow.file.replace(/^prebuilt:/, ""), workflow.version ? `v${workflow.version}` : null,
        workflow.revision ? `revision ${workflow.revision}` : null].filter(Boolean).join(" · "))),
    el("td", { "data-label": "Last run" }, last
      ? [badge(last.status), " ",
        el("a", { class: "muted", href: `#/runs/${encodeURIComponent(last.run_id)}`, onclick: (event) => event.stopPropagation() }, lib.ago(last.started_at))]
      : el("span", { class: "muted" }, "never")),
    el("td", { class: "num", "data-label": "Success" }, stat?.success_rate === null || !stat
      ? el("span", { class: "muted" }, "–")
      : el("span", { title: `${stat.finished} finished runs` }, `${Math.round(stat.success_rate * 100)}%`)),
    el("td", { class: "num", "data-label": "Steps" }, workflow.node_count ?? ""),
    el("td", { class: "row-action" }, workflow.valid
      ? linkButton(`${href}`, "Run", { needs: "runner", iconName: "play", title: "Open it to run it" })
      : linkButton(`${href}`, "Fix", { needs: "creator", iconName: "edit", title: "Open it to see what to fix" })));
  };

  function draw() {
    const restore = keepFocus(view); // the runs' figures come later, and a filter is a click here
    fill(chips, [["all", "All"], ["yours", "Yours"], ["prebuilt", "Prebuilt"], ["example", "Examples"]].map(([kind, label]) => el("button", {
      type: "button", class: workflowFilter.kind === kind ? "chip on" : "chip", "aria-pressed": String(workflowFilter.kind === kind),
      onclick: () => { workflowFilter.kind = kind; draw(); },
    }, label, el("span", { class: "chip-count" }, lib.filterWorkflows(all, "", kind).length))));
    const shown = lib.filterWorkflows(all, workflowFilter.query, workflowFilter.kind);
    const filtered = workflowFilter.query.trim() || workflowFilter.kind !== "all";
    fill(body, shown.length
      ? el("div", { class: "table-scroll" }, el("table", { class: "runs workflows" },
        gridColumns([2, 1], 3),
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", {}, "Last run"), el("th", { class: "num" }, "Success"),
          el("th", { class: "num" }, "Steps"), el("th", {}, el("span", { class: "sr-only" }, "Action")))),
        el("tbody", {}, shown.map(row))))
      : filtered
        ? el("p", { class: "empty" }, "No workflows match. ", el("button", { type: "button", class: "link", onclick: () => {
          workflowFilter.query = search.value = "";
          workflowFilter.kind = "all";
          draw();
        } }, "Clear filters"))
        : el("p", { class: "empty" }, "No workflows yet. ", el("a", { needs: "creator", href: "#/create?start" }, "Create one"), "."));
    restore();
    watchTables(body);
  }

  show(
    pageHead("Workflows",
      data.store
        ? "Stored definitions: each save is a new revision, and earlier ones are kept. Prebuilt workflows and examples come with the package."
        : data.directory
          ? `Definitions in ${data.directory}: add or change a file there and it shows up here. Prebuilt workflows and examples come with the package.`
          : "Prebuilt workflows and examples only: start the studio with --workflows DIR to see your own.",
      linkButton("#/create?start", "New workflow", { needs: "creator", primary: true, iconName: "create" })),
    el("div", { class: "toolbar" }, search, chips),
    body);
  draw();
}

// A node's model requirements as a folded JSON tree
function requirements(node, key) {
  const required = node.agent_component?.model_requirements;
  if (required === undefined || required === null) return "";
  return el("div", { class: "json json-inline" }, jsonTree(required, key, 0, null, 0));
}

// The workflow page: a head with what it is and how it has run, its actions, then tabs:
// Overview (graph and checks beside the Run panel), Nodes, Plan, Definition, Runs, Analytics
// A workflow's last 50 runs, newest first (none without a workflow_id or when they can't be read)
async function workflowRecentRuns(workflowId) {
  return workflowId
    ? fetchJson(`api/runs?${new URLSearchParams({ workflow_id: workflowId, limit: "50", route: "true" })}`).then((data) => data.runs, () => [])
    : [];
}

// The workflow page's head, the same on each of its tabs (Analytics too): the breadcrumb (from
// section), name, validity, facts, description, how it has run (from recent, its last runs),
// and its actions, which report into downloadMessage
function workflowHead(detail, downloadMessage, section = ["#/workflows", "Workflows"]) {
  const definition = detail.definition && typeof detail.definition === "object" ? detail.definition : {};
  const name = definition.workflow_name || detail.file;
  const nodeCount = Array.isArray(definition.nodes) ? definition.nodes.length : 0;
  return [
    crumbs(section, name),
    el("div", { class: "page-head" },
      el("div", { class: "page-title" },
        el("div", { class: "title-row" }, el("h1", {}, name), validity(detail.valid, detail.errors.length),
          detail.prebuilt ? badge("unset", studioLib.workflowKind(detail)) : null),
        el("p", { class: "muted page-meta" }, [definition.workflow_id, definition.version ? `v${definition.version}` : null, definition.execution_strategy,
          `${nodeCount} step${nodeCount === 1 ? "" : "s"}`].filter(Boolean).join(" · "), " · ",
          el("span", { class: "mono", title: "Workflow file" }, detail.file),
          detail.revision ? ` · revision ${detail.revision}` : null,
          detail.saved_at ? el("span", { title: time(detail.saved_at) }, ` saved ${studioLib.ago(detail.saved_at)}`,
            detail.saved_by ? ` by ${detail.saved_by === "mcp" ? "an MCP client" : detail.saved_by}` : null) : null),
        definition.description ? el("p", { class: "workflow-description" }, definition.description) : null),
      el("div", { class: "page-actions side-actions" },
        Object.keys(definition).length
          ? el("button", { needs: "creator", title: "Open a copy with the next version on the Create page", onclick: () => editCopy(detail) }, icon("edit"),
            detail.prebuilt ? "Edit a copy" : "Edit")
          : null,
        actionMenu("More", [
          ...(Object.keys(definition).length
            ? [{ iconName: "duplicate", needs: "creator", label: "Duplicate", text: "Start a new workflow from a copy", run: () => duplicate(detail) }] : []),
          ...workflowDownloads(detail.file, downloadMessage)]))),
  ];
}

// The workflow's KPI cards (its recent runs, dry runs left out), the last in the side column
function workflowTiles(definition, file, recent) {
  const lib = window.studioLib;
  const stats = lib.workflowStats(recent);
  const finished = stats.finished ? `of the last ${stats.finished} finished runs` : "no finished runs yet";
  const nodeCount = Array.isArray(definition.nodes) ? definition.nodes.length : 0;
  return el("section", { class: "tiles side-tiles", "aria-label": "This workflow's recent runs, dry runs left out" },
    tile("Last run", stats.last ? lib.ago(stats.last.started_at) : "–", {
      href: stats.last ? `#/runs/${encodeURIComponent(stats.last.run_id)}` : null,
      tone: stats.last?.status === "failed" ? "bad" : null,
      title: stats.last ? time(stats.last.started_at) : null,
      note: stats.last ? stats.last.status : "not run yet (dry runs don't count)",
    }),
    tile("Success rate", stats.success_rate === null ? "–" : percent(stats.success_rate), { note: finished }),
    tile("p95 duration", stats.p95_ms === null ? "–" : duration(stats.p95_ms), { note: finished }),
    tile("Steps", nodeCount, { href: `#/workflows/${workflowPath(file)}?tab=nodes`, note: definition.execution_strategy || "the workflow's steps" }));
}

async function renderWorkflow(detail, params = new URLSearchParams()) {
  const definition = detail.definition && typeof detail.definition === "object" ? detail.definition : {};
  const tab = ["nodes", "plan", "definition", "runs"].includes(params.get("tab")) ? params.get("tab") : "overview";
  const downloadMessage = el("div", {});
  const recent = await workflowRecentRuns(definition.workflow_id);
  const sections = await workflowSections(detail);
  const [, errors, unchecked, schemas, , planSection, nodesSection, definitionSection] = sections; // the head has the summary

  const content = {
    overview: [workflowTiles(definition, detail.file, recent), el("div", { class: "workflow-layout" },
      el("div", { class: "workflow-main" },
        errors,
        el("div", { class: "card-section" },
          graphElement(detail.graph, "This file can't be drawn as a workflow graph.", { diagram: detail.diagram }),
          detail.graph ? el("details", { class: "legend-help" }, el("summary", {}, "Legend"),
            graphMarks()) : null),
        unchecked, schemas),
      detail.valid
        ? runPanel(detail, params)
        : el("aside", { class: "run-panel" }, el("h3", {}, "Run this workflow"),
          el("p", { class: "muted" }, mayDo("creator") ? "Fix the validation errors to run it: Edit opens a copy to fix on the Create page."
            : `It can't run until its validation errors are fixed. ${needsRole("creator")}.`)))],
    nodes: nodesSection || el("p", { class: "empty" }, "No steps."),
    plan: planSection,
    definition: definitionSection,
    runs: recent.length
      ? [runTable(recent.map((run) => runRow(run, Math.max(1, ...recent.map((r) => r.duration_ms || 0)), { workflow: false })),
        { workflow: false }),
      el("p", {}, el("a", { href: `#/?${new URLSearchParams({ workflow_id: definition.workflow_id })}` }, "All runs of this workflow"))]
      : el("p", { class: "empty" }, "No runs of this workflow yet."),
  }[tab];

  show(
    workflowHead(detail, downloadMessage),
    downloadMessage,
    workflowTabs(definition.workflow_id, detail.file, tab),
    content);
}

// The Run panel of a workflow page. Real run or dry run (a real run of a workflow
// with task nodes needs a model: the panel says so and links to Settings); the input as a form generated from the input schema
// or as JSON (the same value, kept across redraws); filled from an example, a past run's
// captured input (?from_run=<run_id>: Re-run on a run page) or a file
const claimChoices = new Map(); // workflow file -> whether the next run's requests are claimed
const runModes = new Map(); // workflow file -> "real" | "dry"
const inputViews = new Map(); // workflow file -> "form" | "json"

// The editor of a workflow's input: a form of its schema (if it has fields) or the JSON itself, the
// same text either way. text() is that text, set(text) keeps a change; key: whose choice of view it is
function inputEditor({ schema, key, text, set, filename }) {
  const formable = Boolean(schema && (schema.properties || schema.type === "object"));
  const root = el("div", { class: "input-editor" });
  const draw = () => {
    const view = formable ? (inputViews.get(key) || "form") : "json";
    const choose = (value, label) => segment(view === value, label, () => { inputViews.set(key, value); draw(); });
    let editor;
    let box; // the JSON's textarea
    let replace;
    if (view === "form") {
      let value;
      try { value = JSON.parse(text()); } catch { value = {}; }
      const state = { value };
      editor = el("div", { class: "run-input-form" }, schemaForm(schema, state));
      const keep = () => set(JSON.stringify(state.value ?? {}, null, 2));
      editor.addEventListener("input", keep);
      editor.addEventListener("change", keep);
    } else {
      box = el("textarea", { class: "draft run-input", rows: "10", spellcheck: "false", "aria-label": "Workflow input (JSON)" });
      box.value = text();
      box.addEventListener("input", () => set(box.value));
      editor = box;
      replace = (pasted) => { box.value = pasted; set(pasted); };
    }
    fill(root,
      el("div", { class: "run-input-head" }, el("span", {}, "Input"),
        formable ? el("div", { class: "segmented compact", role: "radiogroup", "aria-label": "Input as" },
          choose("form", "Form"), choose("json", "JSON")) : null),
      // The form's fields have their own; the whole input is copied, pasted and loaded as JSON
      view === "json" ? jsonActions("Workflow input", { text, filename, set: replace, box }) : null,
      editor);
  };
  draw();
  return root;
}

const prefilled = new Set(); // "<file>:<run_id>": a past run's input loaded once, not again on redraws
function runPanel(detail, params) {
  if (!mayDo("runner")) { // said first, not after the input is filled in
    return el("aside", { class: "run-panel", "aria-label": "Run this workflow" },
      el("h3", {}, "Run this workflow"), el("p", { class: "muted" }, `${needsRole("runner")}.`));
  }
  const run = detail.run;
  const file = detail.file ?? null; // none: the Create page's draft, which runs only as a dry run
  const key = file ?? "draft";
  const definition = detail.definition || {};
  const examples = Array.isArray(definition.workflow_input?.examples) ? definition.workflow_input.examples : [];
  const mode = !file ? "dry" : runModes.get(key) || (run.available && !prefs().dryRunFirst ? "real" : "dry");
  const text = () => runInputs.get(key) ?? JSON.stringify(run.input ?? {}, null, 2);
  const message = el("div", {});
  const panel = el("aside", { class: "run-panel", "aria-label": "Run this workflow" });
  const redraw = () => panel.replaceWith(runPanel(detail, params));
  const setText = (value) => { runInputs.set(key, value); redraw(); };

  const fromRun = params.get("from_run");
  if (fromRun && !prefilled.has(`${key}:${fromRun}`)) {
    prefilled.add(`${key}:${fromRun}`);
    fetchJson(`api/runs/${encodeURIComponent(fromRun)}`).then((past) => {
      const input = (past.payloads || []).find((payload) => payload.kind === "input");
      if (input && !input.truncated && input.data !== undefined) setText(JSON.stringify(input.data, null, 2));
      else fill(message, el("p", { class: "muted" }, "That run's input wasn't captured, so the input is the example."));
    }, () => fill(message, el("p", { class: "error" }, "Can't load the run to re-run.")));
  }

  const recentRuns = el("select", { "aria-label": "Load the input of a past run" }, el("option", { value: "" }, "From a past run…"));
  if (definition.workflow_id) {
    fetchJson(`api/runs?${new URLSearchParams({ workflow_id: definition.workflow_id, limit: "10" })}`).then((data) => {
      for (const past of data.runs) {
        recentRuns.append(el("option", { value: past.run_id },
          `${window.studioLib.ago(past.started_at)} · ${past.status}${window.studioLib.isDryRun(past) ? " · dry run" : ""}`));
      }
    }, () => {});
  }
  recentRuns.addEventListener("change", () => {
    if (!recentRuns.value) return;
    prefilled.delete(`${key}:${recentRuns.value}`);
    redrawFrom(recentRuns.value);
  });
  const redrawFrom = (runId) => {
    const next = new URLSearchParams(params);
    next.set("from_run", runId);
    panel.replaceWith(runPanel(detail, next));
  };

  const real = mode === "real";
  const start = async () => {
    let workflowInput;
    try {
      workflowInput = JSON.parse(text());
    } catch (error) {
      fill(message, el("p", { class: "error" }, `The input is not JSON: ${error.message}`));
      return;
    }
    cta.disabled = true;
    fill(message, el("p", { class: "muted" }, "Starting…"));
    try {
      const response = await fetch("api/runs", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(file ? { file, input: workflowInput, dry_run: !real, ...(session.name ? { claim: claim.checked } : {}) }
          : { definition, input: workflowInput, dry_run: true }),
      });
      const body = await response.json();
      if (response.status === 202) {
        runInputs.delete(key);
        location.hash = `#/runs/${encodeURIComponent(body.run_id)}`;
        return;
      }
      showProblems(message, body, panel);
    } catch (error) {
      fill(message, el("p", { class: "error" }, error.message));
    }
    cta.disabled = false;
  };
  const claim = el("input", { type: "checkbox", ...((claimChoices.get(key) ?? session.claim_requests) ? { checked: "" } : {}),
    onchange: () => claimChoices.set(key, claim.checked) });
  const cta = el("button", { needs: "runner", type: "button", class: "primary run-cta", onclick: start,
    ...(real && !run.available ? { disabled: "" } : {}) },
  icon(real ? "play" : "flask"),
  real ? (run.available ? `Run${run.needs_model && run.model ? ` with ${run.model}` : ""}` : "Run (needs a model)") : "Start dry run");

  const runMode = (value, label) => segment(mode === value, label, () => { runModes.set(key, value); redraw(); });

  fill(panel,
    el("h3", {}, file ? "Run this workflow" : "Dry run this draft"),
    file
      ? el("div", { class: "segmented", role: "radiogroup", "aria-label": "Run mode" },
        runMode("real", "Real run"), runMode("dry", "Dry run"))
      : el("p", { class: "muted small" }, "A draft runs as a dry run; save it for a real run."),
    real && !run.available
      ? el("p", { class: "notice warning" }, "This workflow needs a model and none is set up, so only dry runs can start. ",
        el("a", { needs: "super_admin", href: "#/settings/project" }, "Set up a model in Settings"))
      : real
        ? el("p", { class: "muted small" }, run.needs_model
          ? `Runs with ${run.model || "the studio's model"} in the background; the run page follows it live.`
          : "This workflow needs no model. It runs in the background; the run page follows it live.")
        : el("p", { class: "muted small" }, (run.needs_model
          ? "Each task step answers with the smallest valid output for its schema: check which steps run and where data routing fails, without a model."
          : "Tools answer with placeholders, except those allowed in dry runs, such as the basic tools; questions to people take their first action: check which steps run and where data routing fails.")
          + " Branches follow those placeholders."),
    run.warnings?.length ? el("ul", { class: "warnings" }, run.warnings.map((w) => el("li", {}, w))) : null,
    file === BUILDER && !mayDo("creator")
      ? el("p", { class: "notice warning" }, `You can't save the workflow that it builds. ${needsRole("creator")}.`) : null,
    inputEditor({
      schema: detail.input_schema, key, text,
      set: (value) => runInputs.set(key, value),
      filename: `${definition.workflow_id || "workflow"}_input.json`,
    }),
    el("div", { class: "run-load" },
      examples.length > 1
        ? choice("", [["", "Example…"], ...examples.map((_, i) => [String(i), `Example ${i + 1}`])], (value) => {
          if (value !== "") setText(JSON.stringify(examples[Number(value)], null, 2));
        })
        : examples.length
          ? el("button", { type: "button", onclick: () => setText(JSON.stringify(examples[0], null, 2)) }, "Example")
          : null,
      recentRuns),
    file && real && session.name ? el("label", { class: "setting check" }, claim, "Claim its requests for me") : null,
    cta,
    message);
  return panel;
}

// The Plan tab's KPI cards
function planTiles(definition, plan) {
  const { oneByOne, stages, widest } = window.studioLib.planItems(definition, plan);
  const inside = plan.total_nodes - plan.execution_order.length;
  const atOnce = Math.min(widest, definition.global_config?.max_parallel_nodes ?? widest);
  const outputs = plan.output_nodes;
  return el("section", { class: "tiles side-tiles", "aria-label": "Execution plan" },
    tile(oneByOne ? "Steps" : "Stages", stages, { note: oneByOne ? "one after the other" : "each starts when the one before it is done" }),
    tile("At once", atOnce, { note: oneByOne ? `runs one step at a time (${definition.execution_strategy})` : "the most steps that run together" }),
    tile("Steps", plan.total_nodes, { note: inside ? `${inside} of them inside other steps` : "none inside other steps" }),
    tile("Returns", outputs.length === 1 ? outputs[0] : `${outputs.length} steps`,
      { note: outputs.length === 1 ? "its output is the workflow's result" : outputs.join(", ") }));
}

// The plan as a list of nodes in the order they run, beside the selected node's connections
const planStates = new Map(); // workflow -> { selected: node_id, open: containers whose nodes show }
function planBrowser(detail, context) {
  const lib = window.studioLib;
  const { oneByOne, items } = lib.planItems(detail.definition, detail.plan);
  if (!planStates.has(context)) planStates.set(context, { selected: null, open: new Set() });
  const state = planStates.get(context);
  const chosen = items.find((item) => item.node_id === state.selected) || items[0];
  const browser = el("div", { class: "workflow-layout plan" });
  const redraw = (focus) => {
    const next = planBrowser(detail, context);
    browser.replaceWith(next);
    [...next.querySelectorAll("[data-focus]")].find((e) => e.dataset.focus === focus)?.focus();
  };
  const select = (id) => {
    state.selected = id;
    for (let up = items.find((item) => item.node_id === id)?.parent; up; up = items.find((item) => item.node_id === up)?.parent) state.open.add(up);
    redraw(`select:${id}`);
  };
  const before = lib.planReach(items, chosen, "before");
  const after = lib.planReach(items, chosen, "after");
  const roleOf = (item) => {
    if (item.node_id === chosen.node_id) return "selected";
    if (item.parent !== chosen.parent) return null;
    return before.has(item.node_id) ? "before" : after.has(item.node_id) ? "after" : null;
  };
  const word = oneByOne ? "Step" : "Stage";
  const shown = new Set(); // the containers whose nodes show: open, and so are those around them
  const rows = items.filter((item) => {
    const visible = !item.parent || shown.has(item.parent);
    if (visible && state.open.has(item.node_id)) shown.add(item.node_id);
    return visible;
  }).map((item, i, all) => {
    const starts = item.stage !== all[i - 1]?.stage;
    const role = roleOf(item);
    const open = state.open.has(item.node_id);
    return el("li", { class: ["plan-row", starts ? "starts" : null, role].filter(Boolean).join(" "), style: `--depth: ${item.depth}` },
      el("span", { class: "plan-stage" }, starts ? `${word} ${item.stage}` : ""),
      el("button", {
        type: "button", class: "plan-node", "data-focus": `select:${item.node_id}`, "aria-pressed": String(role === "selected"),
        onclick: () => select(item.node_id),
      }, typeIcon(item.type), el("span", { class: "plan-name" }, item.node_id),
      item.returns ? el("span", { class: "muted" }, "returns") : item.fallback ? el("span", { class: "muted" }, "fallback") : null,
      role && role !== "selected" ? el("span", { class: "plan-role" }, role) : null),
      item.note
        ? el("button", {
          type: "button", class: "link plan-toggle", "data-focus": `open:${item.node_id}`, "aria-expanded": String(open),
          "aria-label": `${item.node_id}: ${item.note}`,
          onclick: () => { state.open[open ? "delete" : "add"](item.node_id); redraw(`open:${item.node_id}`); },
        }, item.note)
        : null);
  });

  const typeOf = (id) => items.find((item) => item.node_id === id)?.type;
  const links = (title, ids, none) => (ids.length || none
    ? el("div", {}, el("h4", {}, title),
      ids.length
        ? el("div", { class: "plan-links" }, ids.map((id) =>
          el("button", { type: "button", class: "plan-node", onclick: () => select(id) }, typeIcon(typeOf(id)), el("span", { class: "plan-name" }, id))))
        : el("p", { class: "muted" }, none))
    : null);
  const inside = items.filter((item) => item.parent === chosen.node_id).map((item) => item.node_id);
  const node = detail.definition.nodes.find((n) => n.node_id === chosen.node_id) || {};
  fill(browser,
    el("ol", { class: "workflow-main plan-list", "aria-label": "Steps in the order they run" }, rows),
    el("div", { class: "panel-slot" }, el("aside", { class: "node-panel", "aria-label": "Selected node" },
      el("h3", { class: "mono" }, typeIcon(chosen.type), chosen.node_id),
      el("p", { class: "muted" }, `${chosen.type} · ${word.toLowerCase()} ${chosen.stage}`),
      node.description ? el("p", {}, node.description) : null,
      Object.keys(node.input_mapping || {}).length
        ? el("div", {}, el("h4", {}, "Inputs"), el("ul", { class: "plan-inputs mono" },
          Object.entries(node.input_mapping).map(([name, mapping]) => el("li", {}, `${name} ← ${WorkflowEdit.mappingText(mapping)}`)))) : null,
      chosen.parent ? links("Runs inside", [chosen.parent]) : null,
      links("Waits for", chosen.before, chosen.parent ? null : "Nothing: it can start right away."),
      oneByOne ? null : links("Runs at the same time", chosen.beside),
      links("Needed by", chosen.after, chosen.parent ? null : "No other step."),
      after.size > chosen.after.length
        ? el("p", { class: "muted" }, `${after.size} later steps depend on it, directly or through others.`) : null,
      inside.length ? links(`Inside it: ${chosen.note}`, inside) : null,
      detail.file
        ? el("p", {}, el("a", { href: `#/workflows/${workflowPath(detail.file)}?tab=nodes` }, "Model requirements and prompts"))
        : null)));
  return browser;
}

// The sections of a workflow page for a describe() response (GET /api/workflows/{file},
// POST /api/validate): summary, errors, names left to the engine, plan, nodes (the pages
// draw the graph above it: the Workflow page read-only, the Create page as its canvas)
async function workflowSections(detail) {
  const definition = detail.definition || {};
  const context = detail.file ? `workflow:${detail.file}` : "draft"; // keys tree state
  const nodes = Array.isArray(definition.nodes) ? definition.nodes.filter((n) => n && typeof n === "object") : [];
  const plan = detail.plan;

  const summary = facts(
    [
      detail.file ? ["File", el("span", { class: "mono" }, detail.file)] : null,
      ["Workflow ID", definition.workflow_id ?? ""],
      ["Version", definition.version ?? ""],
      ["Strategy", definition.execution_strategy ?? ""],
      ["Validation", validity(detail.valid, detail.errors.length) || "valid"],
      ["Description", definition.description ?? ""],
    ]);

  const planSection = plan
    ? [planTiles(definition, plan), planBrowser(detail, context)]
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
      }, "Prompt")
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
              "The prompt the step's first attempt sends. At run time its input replaces the " +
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

  // [summary, errors, unchecked, schemas, plan heading, plan, nodes, definition, runs link]:
  // the Create page shows them in order, the workflow page places each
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
    detail.schemas?.length
      ? [
        el("h3", {}, "Schemas"),
        el("p", { class: "muted" }, "The schema files this workflow uses, from your schema directories or the package."),
        el("table", {},
          el("thead", {}, el("tr", {}, el("th", {}, "Where"), el("th", {}, "Schema"))),
          el("tbody", {}, detail.schemas.map((ref) =>
            el("tr", {}, el("td", { class: "mono" }, ref.where), el("td", {}, schemaLink(ref.name)))))),
      ]
      : null,
    el("h3", {}, "Execution plan"),
    planSection,
    nodes.length
      ? [
        el("h3", {}, "Steps"),
        el("table", {},
          el("thead", {}, el("tr", {},
            el("th", {}, "Step"), el("th", {}, "Type"), el("th", {}, "Name"),
            el("th", {}, "Dependencies"), el("th", {}, "Model requirements"), el("th", {}, el("span", { class: "sr-only" }, "Actions")))),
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
        "Runs of this workflow"))
      : null,
  ];
}

// Schemas: every schema the studio's schema loader finds, yours first, then the package's
// The Schemas list with a search (name, title, description) and All / Yours / Package
const schemaFilter = { query: "", source: "all" };
function renderSchemas(data) {
  const all = data.schemas;
  const body = el("div", {});
  const search = el("input", { type: "search", class: "list-search", placeholder: "Search schemas", "aria-label": "Search schemas" });
  search.value = schemaFilter.query;
  search.addEventListener("input", () => { schemaFilter.query = search.value; draw(); });
  const chips = el("div", { class: "chips", role: "group", "aria-label": "Which schemas" });
  const ofSource = (source) => all.filter((schema) => source === "all" || (schema.source === "yours") === (source === "yours"));

  const row = (schema) => {
    const open = () => { location.hash = `#/schemas/${workflowPath(schema.name)}`; };
    return el("tr", { class: "clickable", tabindex: "0", onclick: open, onkeydown: (event) => { if (event.key === "Enter") open(); } },
      el("td", { class: "workflow-cell" },
        el("span", { class: "run-name mono" }, schema.name),
        schema.source === "yours" ? badge("running", "yours") : null,
        schema.title ? el("span", { class: "workflow-text" }, schema.title) : null,
        schema.description ? el("span", { class: "workflow-text muted" }, schema.description) : null,
        schema.error ? el("span", { class: "run-error" }, schema.error) : null,
        schema.shadows ? el("span", { class: "run-meta" }, "Replaces the package's schema of this name.") : null),
      el("td", { class: "num", "data-label": "Used by" }, schema.used_by
        ? `${schema.used_by} workflow${schema.used_by === 1 ? "" : "s"}` : el("span", { class: "muted" }, "unused")));
  };

  function draw() {
    fill(chips, [["all", "All"], ["yours", "Yours"], ["package", "Package"]].map(([source, label]) => el("button", {
      type: "button", class: schemaFilter.source === source ? "chip on" : "chip", "aria-pressed": String(schemaFilter.source === source),
      onclick: () => { schemaFilter.source = source; draw(); },
    }, label, el("span", { class: "chip-count" }, ofSource(source).length))));
    const words = schemaFilter.query.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = ofSource(schemaFilter.source).filter((schema) => {
      const text = [schema.name, schema.title, schema.description].filter(Boolean).join(" ").toLowerCase();
      return words.every((word) => text.includes(word));
    });
    fill(body, shown.length
      ? el("div", { class: "table-scroll" }, el("table", { class: "runs" },
        gridColumns([3], 1),
        el("thead", {}, el("tr", {}, el("th", {}, "Schema"), el("th", { class: "num" }, "Used by"))),
        el("tbody", {}, shown.map(row))))
      : el("p", { class: "empty" }, words.length || schemaFilter.source !== "all"
        ? ["No schemas match. ", el("button", { type: "button", class: "link", onclick: () => {
          schemaFilter.query = search.value = "";
          schemaFilter.source = "all";
          draw();
        } }, "Clear filters")]
        : "No schemas."));
  }

  show(
    pageHead("Schemas", [
      "The JSON Schemas workflows refer to by file name, looked up in this order (the first match wins): ",
      data.directories.map((d, i) => [i ? ", then " : "", el("span", { class: "mono" }, d.path),
        d.source === "bundled" ? " (the package's)" : ""]),
      ". Start the studio with --schemas DIR to add your own."]),
    el("div", { class: "toolbar" }, search, chips),
    body);
  draw();
}

// One schema: where it comes from and is used, its properties, examples, and the JSON as written and resolved
function renderSchema(schema) {
  const key = `schema:${schema.name}`;
  const resolved = schema.resolved && typeof schema.resolved === "object" ? schema.resolved : {};
  // Properties of the schema and of its allOf parts (a schema that extends another)
  const parts = [resolved, ...(Array.isArray(resolved.allOf) ? resolved.allOf : [])].filter((p) => p && typeof p === "object");
  const properties = Object.assign({}, ...parts.map((p) => (p.properties && typeof p.properties === "object" ? p.properties : {})));
  const required = new Set(parts.flatMap((p) => (Array.isArray(p.required) ? p.required : [])));
  const examples = parts.map((p) => p.examples).find(Array.isArray) || [];
  const type = (property) => {
    if (!property || typeof property !== "object") return "";
    const t = Array.isArray(property.type) ? property.type.join(" | ") : property.type;
    if (t === "array" && property.items?.type) return `array of ${property.items.type}`;
    return t ?? (property.enum ? "enum" : property.oneOf || property.anyOf ? "one of" : "");
  };
  show(
    crumbs(["#/schemas", "Schemas"], schema.name),
    el("div", { class: "page-head" }, el("div", { class: "page-title" }, el("h1", { class: "mono" }, schema.name))),
    facts(
      [
        ["File", el("span", { class: "mono" }, schema.path)],
        ["Source", schema.source === "yours"
          ? `your schema directory${schema.shadows ? ", replacing the package's schema of the same name" : ""}`
          : "the package"],
        schema.title ? ["Title", schema.title] : null,
        schema.description ? ["Description", schema.description] : null,
      ]),
    schema.error ? el("p", { class: "error" }, `The engine can't use this schema: ${schema.error}`) : null,
    el("h3", {}, "Used by"),
    schema.used_by.length
      ? el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Workflow"), el("th", {}, "Where"))),
        el("tbody", {}, schema.used_by.map((use) => el("tr", {},
          el("td", {}, el("a", { href: `#/workflows/${workflowPath(use.file)}` }, use.workflow_name || use.file),
            el("div", { class: "muted" }, use.file)),
          el("td", { class: "mono" }, use.where)))))
      : el("p", { class: "muted" }, "No workflow in the workflows directory or the package refers to it by file."),
    Object.keys(properties).length
      ? [
        el("h3", {}, "Properties"),
        el("table", {},
          el("thead", {}, el("tr", {},
            el("th", {}, "Property"), el("th", {}, "Type"), el("th", {}, "Required"), el("th", {}, "Description"))),
          el("tbody", {}, Object.entries(properties).map(([name, property]) => el("tr", {},
            el("td", { class: "mono" }, name),
            el("td", {}, type(property)),
            el("td", {}, required.has(name) ? "yes" : ""),
            el("td", {}, property?.description ?? ""))))),
      ]
      : null,
    examples.length
      ? [el("h3", {}, "Examples"), el("div", { class: "json" }, jsonTree(examples, `${key}:examples`, 0, null, 2))]
      : null,
    schema.resolved
      ? [
        el("h3", {}, "Resolved"),
        el("p", { class: "muted" }, "With every $ref replaced, as the engine validates against it."),
        el("div", { class: "json" }, jsonTree(schema.resolved, `${key}:resolved`, 0, null, 1)),
      ]
      : null,
    schema.raw
      ? [el("h3", {}, "As written"), el("div", { class: "json" }, jsonTree(schema.raw, `${key}:raw`, 0, null, 1))]
      : null);
}

// The Create page's draft, kept in the browser (localStorage) across navigation and reloads
const DRAFT_KEY = groupKey("workflow-studio.draft");
function storedDraft(text = localStorage.getItem(DRAFT_KEY)) {
  try {
    const stored = JSON.parse(text);
    if (stored && typeof stored.text === "string") return { text: stored.text, name: stored.name || "", applies: stored.applies };
  } catch { /* no or unreadable draft */ }
  return { text: "", name: "" };
}
const draft = storedDraft();
let draftEdited = false; // whether this tab changed the draft since it last read it
let otherDraft = null; // another tab's draft that this one's work is up against: nothing is stored until a person chose
function storeDraft() {
  draftEdited = true;
  if (otherDraft) return;
  try { localStorage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch { /* storage full or off */ }
}

// Another tab stored its draft: take it over, unless this tab has edits of its own
window.addEventListener("storage", (event) => {
  if (event.key !== DRAFT_KEY) return;
  const other = storedDraft(event.newValue);
  if (other.text === draft.text && other.name === draft.name) {
    otherDraft = null;
    document.querySelector(".draft-conflict")?.remove();
    return;
  }
  if (!draftEdited || !draft.text.trim()) { useDraft(other); return; }
  otherDraft = other;
  if (document.querySelector(".draft-conflict")) return;
  document.body.append(el("div", { class: "draft-conflict", role: "alert" },
    el("p", {}, "Another tab changed the workflow draft. Only one can be kept."),
    el("button", { type: "button", onclick: () => useDraft(otherDraft) }, "Load that one"),
    el("button", { type: "button", class: "primary", onclick: () => {
      otherDraft = null;
      document.querySelector(".draft-conflict").remove();
      storeDraft();
    } }, "Keep mine")));
});

function useDraft(other) {
  Object.assign(draft, { applies: undefined }, other);
  draftEdited = false;
  otherDraft = null;
  document.querySelector(".draft-conflict")?.remove();
  if (location.hash.startsWith("#/create")) route();
}

// Puts a definition into the draft (asking before it replaces another one) and opens the Create page.
// applies: the recommendation the draft makes the change of ({ workflow_id, id, value, shared }), recorded once it is
// saved, if shared (several nodes have the prompt) by acceptPromptChanges
function openDraft(definition, name, applies) {
  const text = JSON.stringify(definition, null, 2);
  if (draft.text.trim() && draft.text !== text &&
      !confirm("Replace the draft on the Create page? It is not saved.")) return false;
  draft.text = text;
  draft.name = name;
  draft.applies = applies;
  storeDraft();
  if (location.hash === "#/create") route(); else location.hash = "#/create";
  return true;
}

// "1.0.0" -> "1.0.1"; other versions are left as they are
function bumpVersion(version) {
  const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(String(version ?? ""));
  return match ? `${match[1]}.${match[2]}.${Number(match[3]) + 1}` : version;
}

// A file name in your folder for a copy of a listed file (prebuilt ones are "prebuilt:<file>",
// templates "prebuilt:templates/<file>")
function ownFile(file) {
  return file.replace(/^prebuilt:(templates\/)?/, "");
}

// Edit: a copy with the next version, to save as a new file (files are never overwritten)
function editCopy(detail, applies) {
  const definition = structuredClone(detail.definition);
  definition.version = bumpVersion(definition.version);
  const stem = ownFile(detail.file).replace(/\.json$/, "").replace(/_v\d+\.\d+\.\d+$/, "");
  return openDraft(definition, `${stem}_v${definition.version}.json`, applies);
}

// Duplicate: a copy with a new workflow_id
function duplicate(detail) {
  const definition = structuredClone(detail.definition);
  definition.workflow_id = `${definition.workflow_id}_copy`;
  if (definition.workflow_name) definition.workflow_name = `${definition.workflow_name} (copy)`;
  const file = ownFile(detail.file);
  const folder = file.includes("/") ? file.replace(/[^/]*$/, "") : "";
  return openDraft(definition, `${folder}${definition.workflow_id}.json`);
}

let nodeTemplates = null; // node_templates.json, fetched on first use
const NODE_TYPES = ["task", "group", "loop", "conditional", "switch", "aggregator", "human", "function", "tool", "workflow"];
// The forms under the JSON box: one card per node, editing the definition in place;
// commit() writes it back into the JSON box
// A number that can be off: a switch before its field, which stays disabled with its last value
// while the switch is off. onchange gets whether it is on
function switchedNumber(label, input, on, onchange) {
  const box = toggle(on, `Switch: ${label}`, () => {
    input.disabled = !box.checked;
    onchange(box.checked);
  });
  input.disabled = !on;
  input.setAttribute("aria-label", label);
  return { box, row: el("div", { class: "switched-number" }, box, input) };
}

// The workflow's agent memory (global_config.memory): on/off, lessons per node, workflow scope.
// A card like the node cards, collapsed unless state.open; its summary shows the settings.
function memoryForm(definition, commit, state) {
  const memory = WorkflowEdit.memoryOf(definition);
  const status = el("span", { class: "muted" });
  const describe = ({ enabled, max_injected: max, workflow_scope: scope }) => {
    status.textContent = !enabled ? "off"
      : `on · ${max || "no"} ${max === 1 ? "lesson" : "lessons"} per step${scope ? " · workflow scope" : ""}`;
  };
  const set = (changes) => {
    WorkflowEdit.setMemory(definition, changes);
    describe(WorkflowEdit.memoryOf(definition));
    commit();
  };
  // A whole number from 1 to max with its switch, stored divided by scale (a percentage as a
  // share), or as 0 while it is off. Where the default is null, an empty field takes it
  const number = (label, key, max, scale = 1) => {
    const automatic = WorkflowEdit.memoryOf({})[key] === null;
    const input = el("input", { type: "number", ...(automatic ? { placeholder: "automatic" } : {}), min: "1", max: String(max), step: "1", onchange: () => {
      const value = Number(input.value);
      if (automatic && input.value === "" && !input.validity.badInput) {
        WorkflowEdit.switchMemory(definition, key, true, true);
        return set({});
      }
      if (!Number.isInteger(value) || value < 1 || value > max) return draw();
      set({ [key]: value / scale });
    } });
    const draw = () => {
      const { [key]: value, switched_off: last } = WorkflowEdit.memoryOf(definition);
      const shown = value || last?.[key];
      input.value = shown ? Number((shown * scale).toFixed(2)) : "";
    };
    const { box, row } = switchedNumber(label, input, memory[key] !== 0, (on) => {
      WorkflowEdit.switchMemory(definition, key, on);
      set({});
      draw();
    });
    draw();
    const enable = (enabled) => { box.disabled = !enabled; input.disabled = !enabled || !box.checked; };
    return { enable, field: el("div", { class: "field" }, el("span", {}, label), row) };
  };
  const check = (key) => {
    const input = el("input", { type: "checkbox", onchange: () => set({ [key]: input.checked }) });
    input.checked = memory[key] === true;
    return input;
  };
  const numbers = [
    number("Lessons per step (max_injected, 1–50)", "max_injected", 50),
    number("Stop using a lesson after so many runs without the mistake (retire_after)", "retire_after", 100000),
    number("Executions without lessons, to measure whether they help, in % (control_share, 1–50; empty: 50 at first, then 10)", "control_share", 50, 100),
  ];
  const scope = check("workflow_scope");
  const people = check("learn_from_people");
  const improve = check("improve");
  const enabled = check("enabled");
  const enable = () => {
    for (const input of [scope, people, improve]) input.disabled = !enabled.checked;
    for (const each of numbers) each.enable(enabled.checked);
  };
  enabled.addEventListener("change", enable);
  enable();
  describe(memory);
  const details = el("details", { class: "node-card memory-card", ...(state.open ? { open: "" } : {}) },
    el("summary", {}, "Memory ", status),
    el("p", { class: "muted" },
      "Task steps learn from real runs (not dry runs): lessons are kept in the run store per " +
      "workflow and step, and the most relevant are added to the step's system prompt."),
    el("label", { class: "check field" }, enabled, " Memory on (global_config.memory.enabled)"),
    numbers[0].field,
    el("label", { class: "check field" }, scope, " Also the lessons of the other steps (workflow_scope)"),
    numbers[1].field,
    numbers[2].field,
    el("label", { class: "check field" }, people, " Propose lessons from what people do for failed steps, and from their reasons and edits at human steps; a person approves each (learn_from_people)"),
    el("label", { class: "check field" }, improve, " Review this workflow on a schedule and suggest improvements; a person decides on each (improve)"));
  details.addEventListener("toggle", () => { state.open = details.open; });
  return el("div", { class: "node-forms" }, details);
}

// A timeout as a number and its unit; empty: none, so the project's default applies if the
// project has one for it (inSettings: workflows and task nodes), else no limit.
// onchange gets {value, unit}, or null when emptied
function timeoutField(label, spec, inSettings, onchange) {
  const current = window.studioLib.timeoutOf(spec);
  const value = el("input", { type: "number", min: "0", step: "any", placeholder: inSettings ? "project default" : "no limit", "aria-label": label });
  const unit = el("select", { "aria-label": `${label}: unit` },
    ["milliseconds", "seconds", "minutes", "hours"].map((name) => el("option", { value: name }, name)));
  value.value = current?.value ?? "";
  unit.value = current?.unit ?? "minutes";
  const changed = () => {
    const number = Number(value.value);
    if (!(number > 0)) value.value = ""; // 0 and less set no timeout either
    onchange(number > 0 ? { value: number, unit: unit.value } : null);
  };
  value.addEventListener("change", changed);
  unit.addEventListener("change", () => { if (value.value) changed(); });
  return el("div", { class: "field" }, el("span", {}, label), el("div", { class: "path-input" }, value, unit),
    inSettings ? el("span", { class: "muted small" }, "An override in Settings replaces it.") : null);
}

// A token limit; empty: none, so the project's default applies. A value that is no number
// (a budget label, a template) shows as the placeholder. onchange gets the number, or null when emptied
function tokenField(label, current, range, onchange) {
  const input = el("input", { type: "number", step: "1", ...range, "aria-label": label,
    placeholder: typeof current === "string" ? current : "project default" });
  input.value = typeof current === "number" ? current : "";
  input.addEventListener("change", () => {
    if (!input.reportValidity()) return;
    onchange(input.value ? Number(input.value) : null);
  });
  return el("label", { class: "field" }, el("span", {}, label), input,
    el("span", { class: "muted small" }, "An override in Settings replaces it."));
}

// The inspector's card when no node is selected: the workflow's own fields
function workflowCard(definition, commit) {
  const field = (label, key, attrs = {}) => {
    const input = el(attrs.rows ? "textarea" : "input", { type: "text", class: attrs.mono ? "mono" : "", ...(attrs.rows ? { rows: attrs.rows } : {}) });
    input.value = definition[key] ?? "";
    input.addEventListener("change", () => {
      if (input.value.trim()) definition[key] = input.value.trim(); else delete definition[key];
      commit({ redraw: true });
    });
    return el("label", { class: "field" }, el("span", {}, label), input);
  };
  return el("div", { class: "node-forms" }, el("div", { class: "node-card workflow-card" },
    field("Workflow ID (workflow_id)", "workflow_id", { mono: true }),
    field("Version", "version", { mono: true }),
    field("Description", "description", { rows: "3" }),
    timeoutField("Timeout of the whole run (workflow_timeout)", definition.global_config?.workflow_timeout, true, (timeout) => {
      const config = definition.global_config ?? (definition.global_config = {});
      if (timeout) config.workflow_timeout = timeout; else delete config.workflow_timeout;
      if (!Object.keys(config).length) delete definition.global_config;
      commit();
    }),
    tokenField("Token budget of the whole run (token_budget)", definition.inherited_constraints?.token_budget, { min: "1" }, (tokens) => {
      // The schema wants every constraint named
      definition.inherited_constraints = { domain: null, tone: null, audience: null, other_constraints: [], ...definition.inherited_constraints, token_budget: tokens };
      commit();
    }),
    el("p", { class: "muted small" }, `${(definition.nodes || []).length} step${(definition.nodes || []).length === 1 ? "" : "s"}. Inputs and outputs (workflow_input, workflow_output) are edited in the JSON.`)));
}

function nodeForms(definition, commit, openCards) {
  const nodes = definition.nodes.filter((node) => node && typeof node === "object");
  const ids = nodes.map((node) => node.node_id);
  const message = el("p", { class: "error" });

  // The node's inputs (input_mapping), a row each: a path to copy, or a fixed value with
  // ${...} templates; a default stays as it is in the JSON
  const inputsField = (node) => {
    const mapping = node.input_mapping || {};
    const listId = `sources-${node.node_id}`;
    const nameList = el("datalist", { id: `inputs-${node.node_id}` });
    const pathList = el("datalist", { id: listId });
    let unused = [];
    const offer = (schemas, tools) => {
      unused = WorkflowEdit.inputNames(node, tools, schemas).filter((name) => !(name in mapping));
      fill(nameList, unused.map((name) => el("option", { value: name })));
      fill(pathList, WorkflowEdit.sourcePaths(definition, node.node_id, schemas).map((path) => el("option", { value: path })));
    };
    offer();
    Promise.all([listedSchemas(WorkflowEdit.schemaNames(definition)), node.node_type === "tool" ? listedTools() : {}])
      .then(([schemas, { tools }]) => offer(schemas, tools));
    const rename = (name, input) => {
      const to = input.value.trim();
      if (!to || (to !== name && to in mapping)) {
        if (to) message.textContent = `There is already an input '${to}'`;
        input.value = name;
        return;
      }
      node.input_mapping = Object.fromEntries(Object.entries(mapping).map(([key, entry]) => [key === name ? to : key, entry]));
      commit({ redraw: true });
    };
    const row = ([name, entry]) => {
      if (!entry || typeof entry !== "object") return el("p", { class: "muted" }, `${name}: edit it in the JSON`);
      const fixed = "value" in entry;
      const label = el("input", { type: "text", class: "mono", list: nameList.id, "aria-label": "Input name", onchange: () => rename(name, label) });
      label.value = name;
      const kind = el("select", { "aria-label": `${name}: copied or fixed`, onchange: () => {
        mapping[name] = WorkflowEdit.switchMapping(entry);
        commit({ redraw: true });
      } }, el("option", { value: "from" }, "from"), el("option", { value: "value" }, "value"));
      kind.value = fixed ? "value" : "from";
      const type = el("span", { class: "muted small" });
      const describe = () => {
        const value = entry.value;
        type.textContent = !fixed ? "" : value === null ? "null" : Array.isArray(value) ? "list" : typeof value === "string" ? "text" : typeof value;
      };
      describe();
      const input = el("input", { type: "text", class: "mono", "aria-label": `${name}: ${fixed ? "value" : "path"}`,
        ...(fixed ? { placeholder: "km, 5, [\"${step.output.field} * 2\"]" } : { list: listId, placeholder: "workflow_input.field" }),
        onchange: () => {
          if (fixed) entry.value = WorkflowEdit.parseValue(input.value); else entry.from = input.value.trim();
          describe();
          commit({ redraw: WorkflowEdit.connectReads(definition, entry, node.node_id) });
        } });
      input.value = fixed ? WorkflowEdit.valueText(entry.value) : entry.from ?? "";
      const transform = el("input", { type: "text", class: "mono", placeholder: "transform, e.g. *.name", "aria-label": `${name}: transform`,
        onchange: () => {
          if (transform.value.trim()) entry.transform = transform.value.trim(); else delete entry.transform;
          commit();
        } });
      transform.value = entry.transform ?? "";
      const optional = el("input", { type: "checkbox", onchange: () => {
        if (optional.checked) entry.optional = true; else delete entry.optional;
        commit();
      } });
      optional.checked = entry.optional === true;
      return el("div", { class: "mapping-row" }, label, kind, input,
        el("div", { class: "mapping-more" }, transform, el("label", { class: "check" }, optional, " optional"), type,
          el("button", { type: "button", class: "link", title: `Remove input ${name}`, onclick: () => {
            delete mapping[name];
            commit({ redraw: true });
          } }, icon("bin"))));
    };
    return el("fieldset", { class: "field" }, el("legend", {}, "Inputs (input_mapping)"), nameList, pathList,
      Object.entries(mapping).map(row),
      el("div", {}, el("button", { type: "button", class: "link", onclick: () => {
        let name = unused[0] || "input";
        for (let number = 2; name in mapping; number += 1) name = `input_${number}`;
        node.input_mapping = { ...mapping, [name]: { from: "workflow_input" } };
        commit({ redraw: true });
      } }, "Add an input")));
  };

  // Checkboxes choosing among the other nodes (dependencies, container members)
  const listField = (label, node, selected, set) => {
    const others = ids.filter((id) => id !== node.node_id);
    if (!others.length) return el("div", { class: "field" }, el("span", { class: "muted" }, `${label}: no other steps`));
    const boxes = others.map((id) => {
      const box = el("input", { type: "checkbox", onchange: () => {
        set(others.filter((other, i) => boxes[i].checked));
        commit();
      } });
      box.checked = (selected || []).includes(id);
      return box;
    });
    return el("fieldset", { class: "field" }, el("legend", {}, label),
      others.map((id, i) => el("label", { class: "check" }, boxes[i], " ", id)));
  };

  // The chosen dependencies, and the steps that can be added: not those that depend on this one
  const dependenciesField = (node) => {
    const chosen = Array.isArray(node.dependencies) ? node.dependencies : [];
    const possible = window.studioLib.possibleDependencies(nodes, node.node_id);
    const choose = (next) => { node.dependencies = next; commit({ redraw: true }); };
    const add = el("select", { "aria-label": `Add a dependency of ${node.node_id}`, onchange: () => choose([...chosen, add.value]) },
      el("option", { value: "" }, "Add a step it waits for…"), possible.map((id) => el("option", { value: id }, id)));
    return el("fieldset", { class: "field" }, el("legend", {}, "Dependencies"),
      chosen.length
        ? el("ul", { class: "chosen" }, chosen.map((id) => el("li", {}, el("span", { class: "mono" }, id),
          el("button", { type: "button", class: "link", "aria-label": `Remove the dependency on ${id}`, onclick: () => choose(chosen.filter((other) => other !== id)) }, icon("close")))))
        : el("p", { class: "muted" }, "None: it starts at once."),
      possible.length ? add
        : nodes.some((other) => other.node_id !== node.node_id && !chosen.includes(other.node_id))
          ? el("p", { class: "muted small" }, "The other steps depend on it.") : null);
  };

  const text = (label, value, onchange, attrs = {}) => {
    const input = el("input", { type: "text", class: "mono", size: "32", ...attrs });
    input.value = value ?? "";
    input.addEventListener("change", () => onchange(input.value.trim(), input));
    return el("label", { class: "field" }, el("span", {}, label), input);
  };

  // A task node's model (model_requirements.selected_model), offered from the model lists;
  // empty: the default model. Notes a model that neither list has (it may be served elsewhere).
  const modelField = (component) => {
    const label = "Model (selected_model)";
    const requirements = component.model_requirements;
    if (!requirements || typeof requirements !== "object") {
      return el("div", { class: "field" }, el("span", {}, label),
        el("span", { class: "muted" }, "Add model_requirements in the JSON to choose a model"));
    }
    const input = el("input", { type: "text", class: "mono", size: "32", placeholder: "the default model" });
    input.value = requirements.selected_model ?? "";
    const picker = modelPicker(input, (listed) => {
      if (listed.default_model) input.placeholder = `default: ${listed.default_model}`;
      const value = input.value.trim();
      const known = listed.models.some((model) => model.model_id === value);
      return value && !value.includes("${") && listed.models.length && !known
        ? el("span", { class: "muted" }, "Neither the model registry nor the server lists this model.")
        : null;
    });
    input.addEventListener("change", () => {
      const value = input.value.trim();
      if (value) requirements.selected_model = value; else delete requirements.selected_model;
      commit();
    });
    return el("div", { class: "field" }, el("span", {}, label),
      el("div", { class: "path-input" }, picker.select, input, picker.refresh), picker.status);
  };

  // A schema or prompt reference: inline (JSON or text) or a file in your directories
  const source = (label, owner, key, inlineIsJson) => {
    const value = owner[key] || { source_type: "inline", inline: inlineIsJson ? { type: "object" } : "" };
    if (!["inline", "file"].includes(value.source_type)) {
      return el("div", { class: "field" }, el("span", {}, label),
        el("span", { class: "muted" }, `${value.source_type} source: edit it in the JSON`));
    }
    const kind = el("select", { onchange: () => {
      owner[key] = kind.value === "file"
        ? { source_type: "file", file_path: "" }
        : { source_type: "inline", inline: inlineIsJson ? { type: "object" } : "" };
      commit({ redraw: true });
    } }, el("option", { value: "inline" }, "inline"), el("option", { value: "file" }, "file"));
    kind.value = value.source_type;
    let editor;
    if (value.source_type === "file") {
      editor = el("input", { type: "text", class: "mono", size: "40", placeholder: "path in your directories" });
      editor.value = value.file_path || "";
      editor.addEventListener("change", () => { owner[key] = { ...value, file_path: editor.value.trim() }; commit(); });
    } else {
      editor = el("textarea", { class: "draft", rows: inlineIsJson ? "5" : "3", spellcheck: "false" });
      editor.value = inlineIsJson ? JSON.stringify(value.inline, null, 2) : value.inline ?? "";
      editor.addEventListener("change", () => {
        if (!inlineIsJson) {
          owner[key] = { ...value, inline: editor.value };
          commit();
          return;
        }
        try {
          owner[key] = { ...value, inline: JSON.parse(editor.value) };
          editor.classList.remove("invalid");
          commit();
        } catch (error) {
          editor.classList.add("invalid");
          message.textContent = `${label}: not JSON (${error.message}); not applied`;
        }
      });
    }
    const name = inlineIsJson && value.source_type === "file" && /\.json$/.test(value.file_path || "")
      ? value.file_path.replace(/^\.\//, "").replace(/\.json$/, "") : null;
    return el("div", { class: "field" }, el("span", {}, label),
      el("div", { class: "source" }, kind, editor, name ? schemaLink(name, "open") : null));
  };

  const card = (node) => {
    const type = node.node_type || "task";
    const move = (offset) => {
      const list = definition.nodes;
      const at = list.indexOf(node);
      const to = at + offset;
      if (to < 0 || to >= list.length) return;
      [list[at], list[to]] = [list[to], list[at]];
      commit({ redraw: true });
    };
    const fields = [
      text("Step ID", node.node_id, (value, input) => {
        if (!value || value === node.node_id) { input.value = node.node_id; return; }
        if (ids.includes(value)) {
          message.textContent = `There is already a step '${value}'`;
          input.value = node.node_id;
          return;
        }
        if (openCards.delete(node.node_id)) openCards.add(value);
        WorkflowEdit.renameNode(definition, node.node_id, value);
        commit({ redraw: true });
      }),
      text("Name", node.name, (value) => { node.name = value; commit(); }),
      dependenciesField(node),
    ];
    if (["task", "human", "function", "tool", "workflow"].includes(type)) fields.push(inputsField(node));
    const output = el("input", { type: "checkbox", onchange: () => {
      node.output_mapping = { ...(node.output_mapping || {}), is_workflow_output: output.checked };
      if (!output.checked) delete node.output_mapping.is_workflow_output;
      if (!Object.keys(node.output_mapping).length) delete node.output_mapping;
      commit();
    } });
    output.checked = node.output_mapping?.is_workflow_output === true;
    fields.push(el("label", { class: "check field" }, output, " Workflow output (output_mapping.is_workflow_output)"));
    if (type === "task") {
      const component = node.agent_component || (node.agent_component = {});
      fields.push(
        modelField(component),
        source("System prompt", component, "system_prompt", false),
        source("Input schema", component, "input_schema", true),
        source("Output schema", component, "output_schema", true),
        tokenField("Max tokens per request (max_tokens)", component.execution_config?.max_tokens, { min: "100", max: "100000" }, (tokens) => {
          const config = component.execution_config ?? (component.execution_config = {});
          if (tokens) config.max_tokens = tokens; else delete config.max_tokens;
          if (!Object.keys(config).length) delete component.execution_config;
          commit();
        }));
    } else if (WorkflowEdit.MEMBER_LISTS[type]) {
      const members = WorkflowEdit.MEMBER_LISTS[type];
      fields.push(listField(members.label, node, members.get(node), (chosen) => members.set(node, chosen)));
      if (type === "group") {
        const mode = el("select", { onchange: () => { node.group_execution = mode.value; commit(); } },
          el("option", { value: "parallel" }, "parallel"), el("option", { value: "sequential" }, "sequential"));
        mode.value = node.group_execution || "sequential";
        fields.push(el("label", { class: "field" }, el("span", {}, "Execution"), mode));
      }
    }
    // A human node's own limit is human_config.timeout_seconds: waiting doesn't count here
    if (type !== "human") {
      fields.push(timeoutField(type === "task" ? "Timeout per attempt (timeout)" : "Timeout per attempt, all its steps (timeout)",
        node.timeout, type === "task", (timeout) => {
          if (timeout) node.timeout = timeout; else delete node.timeout;
          commit();
        }));
    }
    if (type === "human") {
      fields.push(el("p", { class: "muted" },
        "Question and actions (human_config): edit them in the JSON."));
    }
    if (type === "conditional" || type === "switch") {
      fields.push(el("p", { class: "muted" },
        `Branches (${type}_config): edit the condition and targets in the JSON.`));
    }
    const details = el("details", {
      class: "node-card", "data-node": node.node_id, ...(openCards.has(node.node_id) ? { open: "" } : {}),
    },
      el("summary", {},
        el("span", { class: "mono" }, node.node_id), " ", el("span", { class: "muted" }, type),
        el("span", { class: "card-actions" },
          el("button", { class: "link", title: "Move up", onclick: (e) => { e.preventDefault(); move(-1); } }, icon("up")),
          el("button", { class: "link", title: "Move down", onclick: (e) => { e.preventDefault(); move(1); } }, icon("down")),
          el("button", { class: "link", title: "Duplicate", onclick: (e) => {
            e.preventDefault();
            openCards.add(WorkflowEdit.duplicateNode(definition, node.node_id));
            commit({ redraw: true });
          } }, icon("duplicate")),
          el("button", { class: "link", title: "Remove", onclick: (e) => {
            e.preventDefault();
            if (!confirm(`Remove step '${node.node_id}'?`)) return;
            WorkflowEdit.removeNode(definition, node.node_id);
            commit({ redraw: true });
          } }, icon("bin")))),
      fields);
    details.addEventListener("toggle", () => {
      if (details.open) openCards.add(node.node_id); else openCards.delete(node.node_id);
    });
    return details;
  };

  // Nodes are added from the editor's toolbar, which also says how the forms work
  return el("div", { class: "node-forms" }, nodes.map(card), message);
}

// A small menu at a pointer event's position: choices are [label, action]; Escape, a click
// elsewhere or a choice closes it
function dropMenu(event, choices) {
  view.querySelector(".drop-menu")?.remove();
  const close = () => {
    menu.remove();
    document.removeEventListener("pointerdown", outside, true);
  };
  const outside = (e) => { if (!menu.contains(e.target)) close(); };
  const menu = el("div", {
    class: "drop-menu", role: "menu", style: `left: ${event.clientX}px; top: ${event.clientY}px`,
    onkeydown: (e) => { if (e.key === "Escape") close(); },
  }, choices.map(([label, action, symbol]) => el("button", {
    type: "button", role: "menuitem", onclick: () => { close(); action(); },
  }, symbol ? icon(symbol) : null, label)));
  view.append(menu);
  document.addEventListener("pointerdown", outside, true);
  menu.querySelector("button").focus();
}

function renderCreate(data) {
  const result = el("div", { class: "create-result" });
  const forms = el("div", {});
  const canvas = el("div", {}, el("p", { class: "muted" }, "The canvas appears once the JSON is checked."));
  const canvasMessage = el("p", { class: "error", role: "status" });
  const openCards = new Set(); // node IDs whose form is open
  const memoryCard = { open: false }; // whether the Memory card is open
  const textarea = el("textarea", {
    class: "draft",
    rows: "16",
    spellcheck: "false",
    "aria-label": "Workflow definition (JSON)",
    placeholder: "Start a New workflow, paste a workflow definition (JSON) here, upload a file, or drop a .json file on this box.",
  });
  textarea.value = draft.text;

  let timer = null;
  const changed = () => {
    draft.text = textarea.value;
    storeDraft();
    clearTimeout(timer);
    timer = setTimeout(check, 500); // live check while typing
  };
  textarea.addEventListener("input", () => { changed(); });

  // The forms edit the parsed definition; commit() writes it back into the JSON box
  function drawForms() {
    let definition;
    try {
      definition = JSON.parse(textarea.value);
    } catch {
      fill(forms, textarea.value.trim()
        ? el("p", { class: "muted" }, "The step forms appear once the JSON above parses.") : null);
      return;
    }
    if (!definition || typeof definition !== "object" || !Array.isArray(definition.nodes)) {
      fill(forms);
      return;
    }
    const commit = ({ redraw = false } = {}) => {
      textarea.value = JSON.stringify(definition, null, 2);
      draft.text = textarea.value;
      storeDraft();
      if (redraw) drawForms();
      check({ forms: false });
    };
    fill(forms, workflowCard(definition, commit), nodeForms(definition, commit, openCards),
      memoryForm(definition, commit, memoryCard));
    if (document.activeElement !== nameInput) nameInput.value = definition.workflow_name ?? "";
    showInspector();
  }

  const draftActions = jsonActions("Draft JSON", {
    text: () => textarea.value,
    filename: () => `${definitionNow()?.workflow_id || "workflow"}.json`,
    set: (text) => {
      textarea.value = draft.text = text;
      storeDraft();
      check();
    },
    box: textarea,
  });

  async function post(url) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: textarea.value,
    });
    return { response, body: await response.json() };
  }

  // Undo and redo: the JSON text at each check (typing, a form or canvas edit)
  const history = { past: [], future: [], last: textarea.value };
  const undoButton = el("button", { title: "Undo (Ctrl+Z)", "aria-label": "Undo", onclick: () => travel(history.past, history.future) }, icon("undo"));
  const redoButton = el("button", { title: "Redo (Ctrl+Shift+Z)", "aria-label": "Redo", onclick: () => travel(history.future, history.past) }, icon("redo"));
  const record = () => {
    if (textarea.value !== history.last) {
      history.past.push(history.last);
      history.future = [];
      history.last = textarea.value;
    }
    undoButton.disabled = !history.past.length;
    redoButton.disabled = !history.future.length;
  };
  function travel(from, to) {
    record();
    if (!from.length) return;
    to.push(history.last);
    textarea.value = history.last = from.pop();
    changed();
    check();
  }
  const page = generation;
  const keys = (event) => {
    if (generation !== page) {
      document.removeEventListener("keydown", keys);
      return;
    }
    if (!(event.ctrlKey || event.metaKey) || event.target.closest("textarea, input")) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    if (key === "z" && !event.shiftKey) travel(history.past, history.future);
    else travel(history.future, history.past);
  };
  document.addEventListener("keydown", keys);

  // A canvas edit: change(definition) edits the parsed JSON in place, or returns why it can't
  function edit(change) {
    let definition;
    try {
      definition = JSON.parse(textarea.value);
    } catch {
      return;
    }
    const problem = change(definition);
    canvasMessage.textContent = typeof problem === "string" ? problem : "";
    if (typeof problem === "string") return;
    textarea.value = JSON.stringify(definition, null, 2);
    changed();
    check();
  }
  const definitionNow = () => {
    try {
      return JSON.parse(textarea.value);
    } catch {
      return null;
    }
  };
  const palette = el("div", { class: "palette", role: "toolbar", "aria-label": "Add a step" },
    el("span", { class: "muted palette-label" }, "Add"),
    NODE_TYPES.map((type) => el("button", {
      type: "button",
      title: `Add a ${type} step (after the selected step, if one is selected)`,
      onclick: async () => {
        nodeTemplates ??= await fetchJson("node_templates.json");
        edit((definition) => {
          const after = selectedNode !== null && definition.nodes.some((n) => n?.node_id === selectedNode) ? selectedNode : null;
          const id = WorkflowEdit.addNode(definition, type, nodeTemplates[type], after);
          openCards.add(id);
          selectedNode = id;
        });
      },
    }, type)));
  // Copy node from: a saved, prebuilt or example workflow, then one of its nodes (copied after the selected node)
  const fromWorkflow = el("select", { "aria-label": "Workflow to copy a step from" },
    el("option", { value: "" }, "Copy a step from…"));
  const fromNode = el("select", { "aria-label": "Step to copy", disabled: "" });
  const copyNodeButton = el("button", { type: "button", disabled: "" }, icon("duplicate"), "Copy");
  let sourceNodes = [];
  fetchJson("api/workflows").then((list) => {
    for (const workflow of list.workflows) {
      const name = workflow.workflow_name || workflow.workflow_id || workflow.file;
      fromWorkflow.append(el("option", { value: workflow.file },
        `${name} (${workflow.file.replace(/^prebuilt:/, `${studioLib.workflowKind(workflow)}: `)})`));
    }
  }).catch(() => { /* no list: nothing to copy from */ });
  fromWorkflow.addEventListener("change", async () => {
    sourceNodes = [];
    fill(fromNode);
    fromNode.disabled = copyNodeButton.disabled = true;
    if (!fromWorkflow.value) return;
    const detail = await fetchJson(`api/workflows/${workflowPath(fromWorkflow.value)}`);
    sourceNodes = (detail.definition?.nodes || []).filter((n) => n && typeof n === "object" && n.node_id);
    fill(fromNode, sourceNodes.map((n, i) => el("option", { value: String(i) },
      [n.node_id, n.node_type || "task", n.name && n.name !== n.node_id ? n.name : null].filter(Boolean).join(" · "))));
    fromNode.disabled = copyNodeButton.disabled = !sourceNodes.length;
  });
  copyNodeButton.addEventListener("click", () => {
    const source = sourceNodes[Number(fromNode.value)];
    if (!source) return;
    let id = null;
    edit((definition) => {
      const after = selectedNode !== null && definition.nodes.some((n) => n?.node_id === selectedNode) ? selectedNode : null;
      id = WorkflowEdit.copyNode(definition, source, after);
      openCards.add(id);
      selectedNode = id;
    });
    // Its input mapping is copied as it was: validation doesn't check workflow input fields
    const reads = Object.entries(source.input_mapping || {}).map(([field, mapping]) =>
      `${field} ← ${WorkflowEdit.mappingText(mapping)}`);
    copyNote.textContent = id && reads.length
      ? `Copied ${id}. Its input mapping reads ${reads.join(", ")}: check that this workflow has these.`
      : "";
  });
  const copyNote = el("p", { class: "muted", role: "status" });
  const copyFrom = el("div", { class: "palette copy-from", title: "Copies the step: later changes to the original don't follow" },
    fromWorkflow, fromNode, copyNodeButton);

  const canvasOptions = (body) => {
    const definition = body.definition;
    const ids = definition.nodes.filter((n) => n && typeof n === "object").map((n) => n.node_id);
    return {
      key: JSON.stringify(body.errors),
      diagram: body.diagram,
      edit: {
        problems: WorkflowEdit.problems(body.errors, ids),
        dependency: (graphEdge) => {
          const now = definitionNow();
          return now && Array.isArray(now.nodes) ? WorkflowEdit.dependencyOf(body.graph, now, graphEdge) : null;
        },
        // Onto a node: it depends on from; onto a group or loop: a choice (move into it, or depend);
        // onto the empty canvas: from leaves its container
        drop: (from, to, event) => {
          const now = definitionNow();
          if (from === to || !now || !Array.isArray(now.nodes)) return;
          if (to === null) {
            if (WorkflowEdit.containerOf(now, from) !== null) edit((d) => { WorkflowEdit.moveOut(d, from); });
            return;
          }
          const target = now.nodes.find((n) => n?.node_id === to);
          const members = WorkflowEdit.CONTAINERS.includes(target?.node_type)
            ? WorkflowEdit.MEMBER_LISTS[target.node_type].get(target) : null;
          if (Array.isArray(members) && members.includes(from)) return; // dropped inside its own box
          const connect = () => edit((d) => WorkflowEdit.connect(d, from, to));
          if (!WorkflowEdit.CONTAINERS.includes(target?.node_type)) {
            connect();
            return;
          }
          dropMenu(event, [
            [`Move ${from} into ${to}`, () => edit((d) => WorkflowEdit.moveInto(d, from, to)), "move"],
            [`${to} depends on ${from}`, connect, "link"],
          ]);
        },
        disconnect: (from, to) => edit((d) => { WorkflowEdit.disconnect(d, from, to); }),
        remove: (id) => {
          if (!confirm(`Remove step '${id}'?`)) return;
          if (selectedNode === id) selectedNode = null;
          edit((d) => { WorkflowEdit.removeNode(d, id); });
        },
      },
    };
  };

  let checks = 0; // only the latest check's result is shown
  async function check({ forms: redrawForms = true } = {}) {
    clearTimeout(timer);
    draft.text = textarea.value;
    record();
    if (redrawForms) drawForms();
    const current = ++checks;
    if (!textarea.value.trim()) {
      lastBody = null;
      showStatus(null, "The draft is empty.");
      fill(result);
      fill(canvas);
      return;
    }
    const { response, body } = await post("api/validate");
    if (current !== checks) return;
    if (!response.ok) {
      lastBody = null;
      showStatus(null, body.error);
      fill(result);
      fill(canvas, el("p", { class: "muted canvas-empty" }, "The canvas appears once the JSON parses: open the JSON to fix it."));
      return;
    }
    fill(canvas, Array.isArray(body.definition?.nodes)
      ? graphElement(body.graph, "This draft can't be drawn as a workflow graph.", canvasOptions(body))
      : el("p", { class: "muted" }, "The canvas needs a definition with a list of nodes."));
    showSelection();
    const workflowId = body.definition?.workflow_id;
    if (body.valid && !draft.name && workflowId) {
      draft.name = `${workflowId}.json`;
      storeDraft();
    }
    lastBody = body;
    showStatus(body);
    const sections = await workflowSections(body);
    if (current !== checks) return;
    fill(result, sections);
  }

  function saveForm() {
    if (!data.directory && !data.store) {
      return el("p", { class: "muted" },
        "Start the studio with --workflows DIR to save workflows into a folder.");
    }
    const name = el("input", { class: "mono", type: "text", size: "40", "aria-label": "File name" });
    name.value = draft.name;
    name.addEventListener("input", () => { draft.name = name.value; storeDraft(); });
    const message = el("div", {});
    const save = async () => {
      let id = null;
      try { id = JSON.parse(draft.text).workflow_id; } catch { /* the save says so */ }
      const changes = id ? await promptChanges(id) : [];
      const { response, body } = await post(`api/workflows/${workflowPath(name.value.trim())}`);
      if (response.status === 201) {
        fill(message, el("p", {}, "Saved as ",
          el("a", { href: `#/workflows/${workflowPath(body.file)}` }, body.file), "."));
        const { applies } = draft;
        const saved = JSON.parse(draft.text).workflow_id;
        draft.name = "";
        draft.applies = undefined;
        storeDraft();
        await acceptPromptChanges(changes);
        const decided = applies?.shared || changes.some((r) => r.id === applies?.id && r.workflow_id === applies.workflow_id);
        if (applies && saved === applies.workflow_id && !decided) await decideOn(applies.workflow_id, applies, "mark-applied");
      } else {
        fill(message, el("p", { class: "error" }, body.error),
          body.errors ? el("ul", { class: "errors" }, body.errors.map((e) => el("li", {}, e))) : null);
      }
    };
    return el("div", { class: "save" },
      el("label", {}, data.store ? "Save to the store as " : `Save into ${data.directory} as `, name),
      " ",
      el("button", { needs: "creator", class: "primary", onclick: save }, icon("save"), "Save"),
      el("p", { class: "muted" }, data.store
        ? "Saves only a valid workflow; saving an existing name adds a new revision."
        : "Saves only a valid workflow, as a new file; existing files are never overwritten."),
      message);
  }

  // A canvas-first editor. A top bar (name, problems, history, JSON, Dry run, Save as);
  // the palette, the canvas (with the JSON in a drawer over it) and an inspector showing the
  // selected node's form (none: the workflow's) above the problems; the plan, schemas and
  // all checks fold away below.
  let lastBody = null; // the latest check's result (POST /api/validate)
  const nameInput = el("input", { class: "draft-name", type: "text", "aria-label": "Workflow name", placeholder: "Untitled workflow" });
  nameInput.addEventListener("change", () => edit((d) => { d.workflow_name = nameInput.value.trim(); }));
  const status = el("span", { class: "draft-status" });
  const problemList = el("div", { class: "problem-list" });
  const inspectorHead = el("div", { class: "inspector-head" });
  const dryRunButton = el("button", { needs: "runner", type: "button", onclick: () => dialog("Dry run", runPanel(lastBody, new URLSearchParams())) },
    icon("flask"), "Dry run");
  const saveButton = el("button", { needs: "creator", type: "button", class: "primary", onclick: () => dialog("Save as", saveForm()) },
    icon("save"), "Save as…");
  const jsonButton = el("button", { type: "button", "aria-pressed": String(createJsonOpen), title: "Show the definition as JSON" },
    icon("braces"), "JSON");
  const drawer = el("section", { class: "json-drawer", "aria-label": "Definition (JSON)" },
    el("div", { class: "drawer-head" }, el("h3", {}, "Definition"), draftActions,
      el("button", { type: "button", class: "icon", "aria-label": "Close the JSON", title: "Close",
        onclick: () => jsonButton.click() }, icon("close"))), textarea);
  drawer.hidden = !createJsonOpen;
  jsonButton.addEventListener("click", () => {
    createJsonOpen = !createJsonOpen;
    drawer.hidden = !createJsonOpen;
    jsonButton.setAttribute("aria-pressed", String(createJsonOpen));
    if (createJsonOpen) textarea.focus();
  });

  // The check's verdict: in the top bar, and as a list whose node problems select the node
  function showStatus(body, error = null) {
    const errors = body ? body.errors || [] : [error];
    const count = errors.length;
    fill(status, body?.valid ? badge("succeeded", "valid") : badge("failed", body ? `${count} problem${count === 1 ? "" : "s"}` : "not checked"));
    dryRunButton.disabled = saveButton.disabled = !body?.valid;
    dryRunButton.title = saveButton.title = body?.valid ? "" : "Fix the problems first";
    const ids = (body?.definition?.nodes || []).filter((n) => n && typeof n === "object").map((n) => n.node_id);
    const where = body ? WorkflowEdit.problems(errors, ids).nodes : new Map();
    const nodeOf = (problem) => [...where].find(([, list]) => list.includes(problem))?.[0] ?? null;
    fill(problemList,
      el("h3", {}, count ? `Problems (${count})` : "Problems"),
      count
        ? errors.map((problem) => {
          const id = nodeOf(problem);
          return id === null
            ? el("p", { class: "problem" }, problem)
            : el("button", { type: "button", class: "problem", title: `Select ${id}`, onclick: () => selectNode(id) }, problem);
        })
        : el("p", { class: "muted small" }, "None: the engine's validation passes."));
  }

  // The inspector shows the selected node's card, or the workflow's when none is selected
  function showInspector() {
    const cards = [...forms.querySelectorAll(".node-card[data-node]")];
    const shown = cards.find((card) => card.dataset.node === selectedNode) || null;
    for (const card of cards) {
      card.hidden = card !== shown;
      if (card === shown) card.open = true;
    }
    for (const card of forms.querySelectorAll(".workflow-card, .memory-card")) card.hidden = Boolean(shown);
    // On phones the form is a bottom sheet: opening it brings the canvas up above it
    const editor = forms.closest(".studio-editor");
    if (editor && shown && !editor.classList.contains("node-open") && matchMedia("(max-width: 640px)").matches) {
      editor.querySelector(".editor-canvas")?.scrollIntoView({ block: "start" });
    }
    editor?.classList.toggle("node-open", Boolean(shown));
    const type = shown?.querySelector("summary .muted")?.textContent;
    fill(inspectorHead, shown
      ? [el("span", { class: "eyebrow" }, `${type || "task"} step`),
        el("button", { type: "button", class: "link", onclick: () => selectNode(null) }, "Workflow settings"),
        el("button", { type: "button", class: "icon sheet-close", "aria-label": "Close", title: "Close",
          onclick: () => selectNode(null) }, icon("close"))]
      : [el("span", { class: "eyebrow" }, "Workflow"),
        el("span", { class: "muted small" }, "Select a step on the canvas to edit it.")]);
  }
  selectionListener = showInspector;

  // A modal for the Dry run and Save forms
  function dialog(title, content) {
    const box = el("dialog", { class: "picker create-dialog" },
      el("div", { class: "dialog-head" }, el("h3", {}, title),
        el("button", { type: "button", class: "icon", "aria-label": "Close", title: "Close", onclick: () => box.close() }, icon("close"))),
      content);
    box.addEventListener("close", () => box.remove());
    window.addEventListener("hashchange", () => box.close(), { once: true }); // a started run or a saved file's link
    document.body.append(box);
    box.showModal();
  }

  const nodeLabels = { task: "Task (LLM)", group: "Group", loop: "Loop", conditional: "Conditional", switch: "Switch",
    aggregator: "Aggregator", human: "Human", function: "Function", tool: "Tool call", workflow: "Workflow" };
  for (const button of palette.querySelectorAll("button")) {
    const type = button.textContent;
    fill(button, icon(type), nodeLabels[type] || type);
  }

  show(
    el("div", { class: "editor-bar" },
      el("a", { class: "button icon", href: "#/create?start", title: "Start over: a template, a blank canvas or JSON", "aria-label": "Back to the start" }, icon("back")),
      nameInput,
      status,
      el("span", { class: "muted small draft-note" }, "Draft · kept in this browser"),
      el("span", { class: "spacer" }),
      el("div", { class: "editor-history" }, undoButton, redoButton),
      el("div", { class: "editor-actions" }, jsonButton, dryRunButton, saveButton)),
    el("div", { class: "studio-editor" },
      el("nav", { class: "editor-palette", "aria-label": "Add a step" },
        el("span", { class: "eyebrow" }, "Add a step"),
        palette,
        el("span", { class: "eyebrow" }, "Reuse"),
        copyFrom,
        copyNote,
        el("details", { class: "editor-help" }, el("summary", {}, "How to edit"),
          el("p", { class: "muted small" },
            "A step is added after the selected one. Drag from one step onto another to make the second depend on the first; " +
            "onto a group or loop to move it in, onto the empty canvas to take it out. " +
            "Click a line or a step and press Delete to remove it. Renaming a step updates the references to it; " +
            "branch targets and mappings are edited in the forms or the JSON. Ctrl+Z undoes."))),
      el("section", { class: "editor-canvas", "aria-label": "Canvas" }, canvas, canvasMessage, drawer),
      el("aside", { class: "inspector", "aria-label": "Inspector" }, inspectorHead, forms, problemList)),
    el("details", { class: "create-details" }, el("summary", {}, "Plan, schemas and all checks"), result));
  if (draft.text.trim()) check(); else drawForms();
}

// Import BPMN: reads a file, shows what it becomes and what can't be converted, and builds it
function renderImportBpmn() {
  const box = el("textarea", { class: "draft", rows: "10", spellcheck: "false", "aria-label": "Process (BPMN XML)",
    placeholder: "Upload a .bpmn file, drop it here, or paste its XML." });
  const outcome = el("div", { role: "status" });
  const refused = el("div", { role: "status" });
  const withoutModel = el("input", { type: "checkbox" });
  let calls = {}; // the workflow chosen for each call activity, by its ID (null: left out)
  const list = (title, items, attrs = {}) => (items.length
    ? [el("h4", {}, title), el("ul", { class: "rows", ...attrs }, items.map((item) => el("li", {}, item)))] : null);
  // Rows on the page's columns: each item is its cells, the last one takes the columns left
  const rows = (title, items, attrs = {}) => list(title, items, { ...attrs, class: `rows on-columns ${attrs.class ?? ""}` });
  const build = async (event, xml, leaveOut, clarify) => {
    const button = event.currentTarget;
    button.disabled = true;
    const { response, body } = await postJson("api/bpmn/builds", { xml, calls, leave_out: leaveOut, clarify, without_model: withoutModel.checked });
    if (response.ok) location.hash = `#/runs/${encodeURIComponent(body.run_id)}`;
    else {
      button.disabled = false;
      fill(refused, problems(body));
    }
  };
  // A call of another process, with the workflows it may run (the setting builder_workflows)
  const callRow = (call, workflows) => {
    const options = [["", "Leave out"], ...workflows.map((w) => [w.file, w.workflow_name === w.file ? w.file : `${w.workflow_name} (${w.file})`])];
    const select = el("select", { "data-call": call.id, "aria-label": `Workflow for ${call.name || call.id}`,
      onchange: () => { calls[call.id] = select.value || null; read(); } },
      options.map(([value, text]) => el("option", { value, ...(value === (call.workflow ?? "") ? { selected: "" } : {}) }, text)));
    return [el("strong", {}, call.name || call.id), select, el("span", { class: "muted small" }, call.problem ? `${call.problem}.` : "")];
  };
  const read = async () => {
    const xml = box.value;
    const { response, body } = await postJson("api/bpmn", { xml, calls });
    if (!response.ok) return fill(outcome, problems(body));
    if (body.workflow) {
      return fill(outcome,
        rows(`${body.name}: an exported workflow`, body.steps.map((step) => [el("strong", {}, step.id), el("span", {}, step.type), el("span", {}, step.description)])),
        el("p", { class: "muted small" }, "The file has the whole workflow in it, with its instructions and models. Nothing has to be built."),
        el("div", { class: "create-actions" },
          el("button", { type: "button", class: "primary", onclick: () => openDraft(body.workflow, "") }, "Open in the editor")));
    }
    const lacking = body.unsupported.length > 0;
    fill(refused);
    fill(outcome,
      rows(`${body.name || "The process"}: ${body.steps.length} ${body.steps.length === 1 ? "step" : "steps"}`,
        body.steps.map((step) => [el("strong", {}, step.id), el("span", { class: "muted" }, studioLib.stepType(step.type)), el("span", {}, step.description)])),
      body.calls.length ? [rows("Calls of other processes", body.calls.map((call) => callRow(call, body.workflows)), { class: "bpmn-calls" }),
        el("p", { class: "muted small" }, "A call can run any workflow that is switched on under ",
          el("a", { needs: "admin", href: "#/settings/project" }, "Settings → Workflow builder"), ".")] : null,
      list("The workflow will not have", body.unsupported, { class: "rows warnings" }),
      list("Good to know", body.warnings),
      list("Left open", body.questions),
      el("p", { class: "muted small" }, "The workflow builder adds the instructions, the data passed between the steps and the models."),
      el("label", { class: "check field", title: "Every step must be one tool call, done by a person or control flow. The build fails if one needs a model, and says why." },
        withoutModel, " Must run without a model"),
      el("div", { class: "create-actions" },
        el("button", { type: "button", class: "primary", onclick: (event) => build(event, xml, lacking, true) },
          lacking ? "Clarify and build without them" : "Clarify and build"),
        el("button", { type: "button", title: "What is left open is up to the workflow builder", onclick: (event) => build(event, xml, lacking, false) },
          "Build without questions")),
      refused);
  };
  box.addEventListener("input", () => { calls = {}; fill(outcome); });
  const set = (text) => { typed = true; box.value = text; calls = {}; read(); };
  show(
    crumbs(["#/create?start", "New workflow"], "Import BPMN"),
    pageHead("Import BPMN", "Turn a process drawn in bpmn.io or another BPMN tool into a workflow. Its steps, their order and its branches stay as they are."),
    el("div", { class: "start-more", "data-unsaved": "" },
      jsonActions("Process", { text: () => box.value, filename: "process.bpmn", set, box,
        format: { name: "XML", extension: ".bpmn", type: "application/xml" } }),
      box, el("div", { class: "create-actions" }, el("button", { type: "button", onclick: read }, "Read the process")), outcome));
  box.focus();
}

// Start from a template: a copy of one of your workflows or of an example opens in the editor
function renderTemplates(data) {
  const templates = studioLib.templates(data.workflows || []);
  const use = async (file) => duplicate(await fetchJson(`api/workflows/${workflowPath(file)}`));
  show(
    crumbs(["#/create?start", "New workflow"], "Start from a template"),
    pageHead("Start from a template", "A copy with a new workflow_id opens in the editor; the original stays as it is."),
    templates.length
      ? el("div", { class: "template-list" }, templates.map((w) => el("button", { type: "button", class: "template", title: w.description || "", onclick: () => use(w.file) },
        el("strong", {}, w.workflow_name || w.workflow_id || w.file),
        el("span", { class: "muted small" }, `${w.level ? `${w.level} · ` : ""}${w.node_count ?? "?"} ${w.node_count === 1 ? "node" : "nodes"}${w.prebuilt ? " · example" : ""}`),
        w.description ? el("span", { class: "muted small template-text" }, w.description) : null)))
      : el("p", { class: "empty" }, "No workflows to start from yet."));
}

// Import JSON: opens a definition in the editor
function renderImportJson() {
  const box = el("textarea", { class: "draft", rows: "10", spellcheck: "false", "aria-label": "Workflow definition (JSON)",
    placeholder: "Paste a workflow definition (JSON), upload a file, or drop a .json file here." });
  const message = el("div", { role: "status" });
  const open = () => {
    try {
      openDraft(JSON.parse(box.value), "");
    } catch (error) {
      fill(message, el("p", { class: "error" }, `That is not JSON: ${error.message}`));
    }
  };
  box.addEventListener("input", () => fill(message));
  show(
    crumbs(["#/create?start", "New workflow"], "Import JSON"),
    pageHead("Import JSON", "Open a workflow definition in the editor, for example one that someone sent you. Nothing is saved until you save it there."),
    el("div", { class: "start-more", "data-unsaved": "" },
      jsonActions("Definition", { text: () => box.value, filename: "workflow.json", set: (text) => { box.value = text; typed = true; fill(message); }, box }),
      box, message, el("div", { class: "create-actions" }, el("button", { type: "button", class: "primary", onclick: open }, "Open in the editor"))));
  box.focus();
}

// How to start a workflow: describe it to the builder, a template, a blank canvas, JSON or BPMN;
// an unsaved draft can be resumed (or discarded)
const BUILDER = "prebuilt:clarify_and_build.json";
// Whether runs that need a model can start (null: can't tell)
const modelAvailable = () => fetchJson(`api/workflows/${workflowPath(BUILDER)}`).then((w) => Boolean(w.run?.available), () => null);

// The first steps in a Studio without runs, which tick themselves off; null once dismissed
function firstSteps() {
  if (prefs().firstStepsDone || !mayDo("runner")) return null;
  const step = (done, title, text) => el("li", { class: done ? "done" : "" },
    el("span", { class: "step-mark" }, done ? icon("check") : null, el("span", { class: "sr-only" }, done ? "Done:" : "To do:")),
    el("div", {}, el("strong", {}, title), el("p", { class: "muted" }, text)));
  const model = step(false, "Set up a model", "Checking…");
  const run = step(false, "Start a first run", "Checking…");
  const text = (item, ...children) => fill(item.querySelector("p"), ...children);
  Promise.all([modelAvailable(), listedModels().catch((error) => ({ models: [], discovery_error: error.message }))]).then(([available, listed]) => {
    const settings = el("a", { needs: "super_admin", href: "#/settings/project" }, "Settings");
    if (!available) return text(model, "Steps done by an AI need one. Give the address of its server in ", settings, ".");
    if (listed.discovery_error) return text(model, el("span", { class: "error" }, `The server doesn't answer as expected: ${listed.discovery_error} `), "Check its address in ", settings, ".");
    model.replaceWith(step(true, "Set up a model", `${listed.models.length} listed${listed.discovered_from ? ` by ${listed.discovered_from}` : ""}.`));
  });
  fetchJson("api/workflows").then(({ workflows }) => {
    const first = workflows.find((w) => w.workflow_id === "expense_approval");
    text(run, first ? [el("a", { href: `#/workflows/${workflowPath(first.file)}` }, first.workflow_name), " needs no model and asks you a question. "] : null,
      el("a", { href: "#/workflows" }, first ? "All workflows" : "Choose a workflow"));
  }, (error) => text(run, error.message));
  const card = el("section", { class: "first-steps", "aria-label": "First steps" },
    el("div", { class: "payload-head" }, el("h3", {}, "First steps"),
      el("button", { type: "button", class: "link", onclick: () => { setPref("firstStepsDone", true); route(); } }, "Dismiss")),
    el("ol", {},
      step(Boolean(responder()), "Say who you are", responder() ? `You answer as ${responder()}.`
        : [el("a", { href: "#/settings" }, "Set your name"), ": it is recorded with what you answer."]),
      model, run));
  return card;
}

function renderCreateStart(data) {
  const workflows = data.workflows || [];
  const builder = workflows.find((w) => w.file === BUILDER);
  const templates = studioLib.templates(workflows);
  // One way to start: its icon, its title (the recommended one with a badge) and a line on it
  const card = (attrs, iconName, title, text) => el(attrs.href ? "a" : "button",
    { class: attrs.recommended ? "start-card recommended" : "start-card", ...(attrs.href ? {} : { type: "button" }),
      ...Object.fromEntries(Object.entries(attrs).filter(([k]) => k !== "recommended")) },
    el("span", { class: "start-icon" }, icon(iconName)),
    el("span", { class: "start-title" }, title, attrs.recommended ? badge("recommended", "Recommended") : null),
    el("span", { class: "start-text" }, text));

  let resume = null;
  if (draft.text.trim()) {
    let definition = null;
    try { definition = JSON.parse(draft.text); } catch { /* shown as unreadable */ }
    const name = definition?.workflow_name || definition?.workflow_id || draft.name || "Untitled workflow";
    const nodes = Array.isArray(definition?.nodes) ? `${definition.nodes.length} steps` : "JSON that doesn't parse";
    resume = el("div", { class: "resume" },
      el("span", {}, "Unsaved draft: ", el("strong", {}, name), el("span", { class: "muted" }, ` (${nodes})`)),
      el("span", { class: "page-actions" },
        el("button", { type: "button", onclick: () => {
          if (!confirm("Discard the draft? It is not saved.")) return;
          draft.text = draft.name = "";
          draft.applies = undefined;
          storeDraft();
          route();
        } }, "Discard"),
        linkButton("#/create", "Resume draft", { primary: true, iconName: "play" })));
  }

  const describe = card({ href: `#/workflows/${workflowPath(BUILDER)}`, recommended: true }, "sparkles", "Describe it",
    "Chat with the workflow builder: it asks what it needs, proposes the task and builds a validated workflow.");
  if (builder) modelAvailable().then((available) => {
    if (available !== false) return;
    describe.replaceWith(card({ needs: "super_admin", href: "#/settings/project", recommended: true }, "sparkles", "Describe it",
      "The workflow builder needs a model, and none is set up yet: set one up in Settings first."));
  });
  show(
    pageHead("New workflow", "Every change is checked with the engine's validation as you go; you can switch to the JSON at any time."),
    resume,
    el("div", { class: "start-grid" },
      builder
        ? describe
        : null,
      card({ href: "#/create/templates" }, "template", "Start from a template",
        `Copy one of ${templates.length} workflows, yours and the examples, and adapt it.`),
      card({ onclick: async () => openDraft(await fetchJson("new_workflow.json"), "") }, "plus", "Blank canvas",
        "One task step to build on, with its input and output schemas set up."),
      card({ href: "#/create/json" }, "file", "Import JSON", "Paste a definition, upload a file or drop one."),
      card({ href: "#/create/bpmn" }, "workflow", "Import BPMN", "Turn a process drawn in bpmn.io or another BPMN tool into a workflow.")));
}

// ------------------------------------------------------------ Inbox (escalations, #173)

const RESPONDER_KEY = "workflow-studio.responder";
const ACTIVE_ESCALATION_STATUSES = ["open", "claimed"];
// Inbox filters: the API query of each
const INBOX_FILTERS = {
  open: { label: "Open", query: () => ({ status: "open,claimed" }) },
  mine: { label: "Mine", query: () => ({ status: "claimed", claimed_by: responder() || "-" }) },
  unassigned: { label: "Unassigned", query: () => ({ status: "open" }) },
  resolved: { label: "Resolved", query: () => ({ status: "resolved,expired,cancelled" }) },
};
const SEVERITIES = ["critical", "high", "medium", "low"];
const responseDrafts = new KeptMap("responses"); // "<escalation>:<action>" -> response being edited

// Who acts (claims, resolves, cancels): who is logged in, else the name set in Settings, kept in this browser
function responder() {
  return session.name ?? (localStorage.getItem(RESPONDER_KEY) || "").trim();
}

// Asks for the name where it is needed first; the same as Settings → Your name
function nameForm() {
  const input = el("input", { type: "text", autocomplete: "name", maxlength: "80", required: "" });
  return el("form", { class: "name-form", onsubmit: (event) => {
    event.preventDefault();
    if (!input.value.trim()) return;
    localStorage.setItem(RESPONDER_KEY, input.value.trim());
    route();
  } },
  el("label", {}, "Your name, to answer: it is recorded with what you do", input),
  el("button", { type: "submit", class: "primary" }, icon("check"), "Save name"));
}

function needName(message) {
  if (responder()) return false;
  fill(message, el("p", { class: "error" }, "Set your name in ", el("a", { href: "#/settings" }, "Settings"),
    " first: it is recorded with what you do."));
  return true;
}

async function postJson(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return { response, body: await response.json() };
}

// Shows a refused request's validation errors at the fields of the form in container, the first
// with the focus; what belongs to no field, and the original messages, go into message
function showProblems(message, body, container) {
  for (const field of container.querySelectorAll("[aria-invalid]")) {
    field.removeAttribute("aria-invalid");
    field.removeAttribute("aria-describedby");
  }
  for (const note of container.querySelectorAll(".field-error")) note.remove();
  const rest = [];
  const originals = [];
  let first = null;
  for (const error of body.errors || []) {
    const found = window.studioLib.fieldError(error);
    const field = found && container.querySelector(`[data-field="${CSS.escape(found.field)}"]`);
    if (!field) { rest.push(found ? `${found.field || "Input"}: ${found.text}` : error); if (found) originals.push(error); continue; }
    originals.push(error);
    const id = `field-error-${++schemaFields}`;
    const control = field.querySelector("input, select, textarea");
    control?.setAttribute("aria-invalid", "true");
    control?.setAttribute("aria-describedby", id);
    field.append(el("p", { class: "error small field-error", id }, found.text));
    first ??= control;
  }
  fill(message, first && !rest.length ? el("p", { class: "error" }, "Some fields need another look: see above.")
    : [el("p", { class: "error" }, body.error), rest.length ? el("ul", { class: "errors" }, rest.map((e) => el("li", {}, e))) : null],
  originals.length ? el("details", { class: "muted small" }, el("summary", {}, "Details"),
    el("ul", { class: "errors" }, originals.map((e) => el("li", {}, e)))) : null);
  first?.focus();
}

function problems(body) {
  return [el("p", { class: "error" }, body.error),
    body.errors ? el("ul", { class: "errors" }, body.errors.map((e) => el("li", {}, e))) : null];
}

function waited(iso) {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  if (seconds < 86400) return `${(seconds / 3600).toFixed(1)} h`;
  return `${(seconds / 86400).toFixed(1)} d`;
}

// The runs that finished since they were last marked as read, as Settings lists them in the Inbox
async function finishedRuns() {
  const seen = finishedSeen();
  const since = [seen.failed, seen.succeeded].filter(Boolean).sort()[0];
  if (!since) return [];
  const { runs } = await fetchJson(`api/runs?${new URLSearchParams({ finished_after: since })}`);
  return window.studioLib.unreadRuns(runs, seen);
}

let shownOpenCount = null; // to notify of new items only
async function updateInboxCount() {
  const count = document.getElementById("inbox-count");
  if (!count || (session.login && !session.role)) return;
  try {
    const data = await fetchJson("api/escalations?status=open,claimed&limit=1");
    // Open recommendations items, lessons to review and unread finished runs count as Inbox items too
    data.open_count += (await fetchJson("api/recommendations?status=open")).open_count;
    data.open_count += (await fetchJson("api/lessons?status=waiting")).waiting_count;
    data.open_count += (await finishedRuns()).length;
    count.textContent = data.open_count ? String(data.open_count) : "";
    if (prefs().notify && shownOpenCount !== null && data.open_count > shownOpenCount
      && "Notification" in window && Notification.permission === "granted") {
      new Notification("Workflow Studio", { body: `${data.open_count - shownOpenCount} new Inbox item(s)` })
        .onclick = () => { window.focus(); location.hash = "#/inbox"; };
    }
    shownOpenCount = data.open_count;
  } catch { /* shown again on the next refresh */ }
}

// The workflows' recommendations Inbox items: open ones under Open, the others under Resolved
async function recommendationItems(filter) {
  const statuses = { open: "open", resolved: "acknowledged,closed" }[filter];
  if (!statuses) return null;
  let items;
  try {
    items = (await fetchJson(`api/recommendations?status=${statuses}`)).items;
  } catch (error) {
    return el("p", { class: "error" }, `Can't load the recommendations: ${error.message}`);
  }
  if (!items.length) return null;
  const message = el("span", {});
  const rows = items.map((item) => {
    const open = () => { location.hash = `#/analytics/${encodeURIComponent(item.workflow_id)}`; };
    const acknowledge = async (event) => {
      event.stopPropagation();
      if (needName(message)) return;
      const { response, body } = await postJson(`api/recommendations/${encodeURIComponent(item.workflow_id)}/acknowledge`, { responder: responder() });
      if (!response.ok) return fill(message, el("span", { class: "error" }, body.error || "Not acknowledged"));
      route();
    };
    const count = item.recommendations.length;
    return el("tr", { class: "clickable", tabindex: "0", onclick: open, onkeydown: (event) => { if (event.key === "Enter") open(); } },
      el("td", {}, item.workflow_id,
        el("div", { class: "muted" }, item.recommendations.slice(0, 3).map((r) => r.title).join(" · ") || "nothing left")),
      el("td", { class: "num" }, `${count}`),
      el("td", {}, badge(item.status === "open" ? "open" : item.status === "acknowledged" ? "resolved" : "unset", item.status)),
      el("td", {}, time(item.updated_at)),
      el("td", { class: "row-action" }, item.status === "open"
        ? el("button", { needs: "creator", onclick: acknowledge }, icon("check"), "Acknowledge")
        : el("span", { class: "muted" }, item.acknowledged_by ?? "")));
  });
  return [
    el("div", { class: "log-heading" }, el("h3", {}, "Workflow recommendations"), message),
    el("div", { class: "table-scroll" }, el("table", { class: "runs" },
      gridColumns([1.5, 0.5, 0.5, 0.5], 1),
      el("thead", {}, el("tr", {},
        el("th", {}, "Workflow"), el("th", { class: "num" }, "Recommendations"), el("th", {}, "Status"),
        el("th", {}, "Updated"), el("th", {}, filter === "open" ? "" : "By"))),
      el("tbody", {}, rows))),
  ];
}

// The Inbox's finished runs, each a link to its page; null without any
function finishedItems(runs) {
  if (!runs.length) return null;
  const markRead = () => {
    const seen = finishedSeen();
    const read = (since) => since && runs[0].finished_at; // the latest shown: later ones stay unread
    setPref(groupKey("finishedSeen"), { failed: read(seen.failed), succeeded: read(seen.succeeded) });
    route();
  };
  const rows = runs.map((run) => {
    const open = () => { location.hash = `#/runs/${encodeURIComponent(run.run_id)}`; };
    return el("tr", { class: "clickable", tabindex: "0", onclick: open, onkeydown: (event) => { if (event.key === "Enter") open(); } },
      el("td", {}, run.workflow_name || run.workflow_id, run.error ? el("div", { class: "muted", title: run.error }, window.studioLib.errorCause(run.error)) : null),
      el("td", {}, badge(window.studioLib.shownStatus(run))),
      el("td", {}, duration(run.duration_ms)),
      el("td", {}, time(run.finished_at)));
  });
  return [
    el("div", { class: "log-heading" }, el("h3", {}, "Finished runs"),
      el("button", { onclick: markRead }, icon("check"), "Mark all as read")),
    el("div", { class: "table-scroll" }, el("table", { class: "runs" },
      gridColumns([1.5, 0.5, 0.5], 1),
      el("thead", {}, el("tr", {},
        el("th", {}, "Workflow"), el("th", {}, "Status"), el("th", {}, "Duration"), el("th", {}, "Finished"))),
      el("tbody", {}, rows))),
  ];
}

// The Inbox last seen: after an answer, the next request comes from there
let inboxShown = { filter: "open", severity: "" };

// When a request decides itself soon, and how
function deadline(e) {
  const soon = window.studioLib.requestDeadline(e);
  return soon ? el("div", { class: soon.urgent ? "error small" : "small deadline" }, soon.text) : null;
}

// After an answer: the way to the next open request, or back to the Inbox
function nextRequest(e) {
  const place = el("p", { class: "next-request" });
  const { filter, severity } = inboxShown;
  const query = INBOX_FILTERS[filter === "resolved" ? "open" : filter].query();
  fetchJson(`api/escalations?${new URLSearchParams(query)}`).then(({ escalations }) => {
    const left = escalations.filter((other) => other.escalation_id !== e.escalation_id && (!severity || other.severity === severity));
    fill(place, left.length
      ? linkButton(`#/escalations/${encodeURIComponent(left[0].escalation_id)}`, `Next request (${left.length} left)`, { primary: true, iconName: "arrow" })
      : ["No more open requests. ", el("a", { href: "#/inbox" }, "Back to the Inbox")]);
  }, () => fill(place, el("a", { href: "#/inbox" }, "Back to the Inbox")));
  return place;
}

async function renderInbox(data, filter, severity) {
  const address = (name, level) => `#/inbox?filter=${name}${level ? `&severity=${level}` : ""}`;
  const [recommended, proposed] = await Promise.all([recommendationItems(filter), waitingLessons(filter)]);
  const finished = finishedItems(data.finished);
  const tabs = el("nav", { class: "chips", "aria-label": "Which requests" },
    Object.entries(INBOX_FILTERS).map(([name, { label }]) =>
      el("a", { href: address(name, severity), class: name === filter ? "chip on" : "chip",
        ...(name === filter ? { "aria-current": "page" } : {}) }, label)));
  // At most one severity: a click on the one shown shows all again
  const severities = el("nav", { class: "chips", "aria-label": "Severity" },
    SEVERITIES.map((level) =>
      el("a", { href: address(filter, level === severity ? "" : level), class: level === severity ? "chip on" : "chip",
        ...(level === severity ? { "aria-current": "true", title: "Show all severities" } : {}) }, `${level[0].toUpperCase()}${level.slice(1)}`)));
  const lib = window.studioLib;
  const line = (e) => lib.requestLine(e);
  const open = (e) => { location.hash = `#/escalations/${encodeURIComponent(e.escalation_id)}`; };
  inboxShown = { filter, severity };
  const rows = data.escalations.filter((e) => !severity || e.severity === severity).map((e) =>
    el("tr", {
      class: "clickable",
      "data-id": e.escalation_id, // two may look the same
      tabindex: "0",
      onclick: () => open(e),
      onkeydown: (event) => { if (event.key === "Enter") open(e); },
    },
    el("td", {}, e.title,
      line(e) ? el("div", { class: "request-line" }, line(e)) : null,
      el("div", { class: "muted" }, lib.requestKind(e.kind))),
    el("td", {}, badge(`severity-${e.severity}`, e.severity)),
    el("td", {}, e.workflow_id ?? "", el("div", { class: "muted" }, e.node_id ?? "")),
    el("td", {}, badge(e.status)),
    el("td", {}, ACTIVE_ESCALATION_STATUSES.includes(e.status) ? [waited(e.created_at), deadline(e)] : time(e.resolution?.resolved_at)),
    el("td", {}, e.claimed_by ?? e.resolution?.responder ?? "")));
  const name = responder();
  // Empty states say what would show up here, and how to get there
  const empty = {
    open: "Nothing is waiting. When a run needs a person (a human step's question, a failed step to decide on, " +
      "or a tool call to approve), it shows up here.",
    mine: name ? "You have nothing claimed. Claim an open request to answer it." : null,
    unassigned: "Nothing is waiting without someone on it.",
    resolved: "Nothing resolved yet.",
  }[filter] ?? "Nothing here.";
  show(
    pageHead("Inbox", ["Runs waiting for a person, finished runs, workflows with new recommendations from their analytics, and lessons to review.",
      name ? [" You answer as ", el("a", { href: "#/settings", title: "Change your name in Settings" }, name), "."] : null]),
    name ? null : el("p", { class: "notice warning" }, "To claim and answer requests, ",
      el("a", { href: "#/settings" }, "set your name in Settings"), "."),
    onlyMine(),
    el("div", { class: "toolbar" }, tabs, severities),
    finished,
    recommended,
    proposed,
    finished || recommended || proposed ? el("h3", {}, "Requests") : null,
    rows.length
      ? el("div", { class: "table-scroll" }, el("table", { class: "runs" },
        gridColumns([1.5, 0.5, 1], 3),
        el("thead", {}, el("tr", {},
          el("th", {}, "Request"), el("th", {}, "Severity"), el("th", {}, "Workflow / step"),
          el("th", {}, "Status"), el("th", {}, filter === "resolved" ? "Done" : "Waiting"),
          el("th", {}, filter === "resolved" ? "By" : "Claimed by"))),
        el("tbody", {}, rows)))
      : el("p", { class: "empty" }, data.escalations.length ? `Nothing here with ${severity} severity.` : empty ?? ["Set your name in ", el("a", { href: "#/settings" }, "Settings"), " to claim requests."]));
}

// The Studio's one form for JSON: of a workflow's input, a run's and its nodes' inputs and outputs, and
// the Inbox's questions and answers. A form for a JSON Schema (objects, strings, enums, numbers, booleans, lists of
// scalars); anything else is edited as JSON. Reads and writes state.value.
// A field with choices (an enum, or "x-available": the available models, tools or workflows)
// is a select; a list of such values, or of objects keyed by one, is a set of
// checkboxes (at most maxItems), each chosen object with a form for its other fields.
// A "readOnly" property, which the Studio fills in, has no field.
// Every field has Copy and Paste, a text field also Upload and a long text Download; what they put in fires "input".
// With readKey the form only shows the value (readKey identifies it across refreshes, as in
// jsonTree): the fields it has, also those the schema doesn't name, each with Copy. What is
// nested deeper than FORM_DEPTH, or longer than FORM_ITEMS, is a JSON tree.
const FORM_DEPTH = 3;
const FORM_ITEMS = 50;
let schemaFields = 0; // numbers the fields, for their labels
function schemaForm(schema, state, readKey = null) {
  const reading = readKey !== null;
  const { schemaType: type, longText, fieldText, fieldValue } = window.studioLib;
  // The values a field may take: its enum (now) or its available IDs (once listed)
  const choices = (s) => (s?.enum ? Promise.resolve(s.enum) : availableSpec(s) ? availableIds(availableSpec(s)) : null);
  // The property that keys a list's objects (one marked "x-available"), or undefined
  const keyOf = (items) => Object.keys(items?.properties || {}).find((k) => availableSpec(items.properties[k]));
  const checkboxes = (values, chosen, toggle, max, extra) => {
    const box = el("div", { class: "choices" }, el("span", { class: "muted" }, "Loading the choices…"));
    values.then((available) => {
      const picked = chosen();
      // Chosen values no longer available stay listed, so they can be unchecked
      const list = [...available, ...picked.filter((v) => !available.includes(v))];
      fill(box, list.length ? list.map((v) => {
        const on = picked.includes(v);
        const check = el("input", { type: "checkbox", onchange: () => toggle(v, check.checked) });
        check.checked = on;
        if (!on && max !== undefined && picked.length >= max) check.disabled = true;
        return el("div", { class: "choice" }, el("label", { class: "check" }, check, String(v)), on && extra ? extra(v) : null);
      }) : el("span", { class: "muted" }, "Nothing to choose from."));
    });
    return box;
  };
  // A value to read that has no fields of its own to show
  const shown = (value, path, plain) => {
    if (value === null || value === "" || (typeof value === "object" && !Object.keys(value).length)) {
      return el("div", { class: "value muted" }, "—");
    }
    if (typeof value !== "object") return el("div", { class: "value" }, String(value));
    return plain ? el("ul", { class: "value" }, value.map((item) => el("li", {}, String(item))))
      : el("div", { class: "value" }, jsonTree(value, path, 0, null, 0));
  };
  const field = (s, get, set, label, required, path = readKey, depth = 0) => {
    const t = reading ? undefined : type(s);
    let input;
    const options = reading ? null : choices(s);
    const itemKey = t === "array" && !choices(s.items) ? keyOf(s.items) : undefined;
    const [note, say] = fieldNote();
    // Where its value is, as validation errors name it ("a.b"), to show them here
    const place = reading || depth === 0 ? {} : { "data-field": String(path).split("/").slice(1).join(".") };
    let node; // the field, drawn anew with a pasted value
    const use = async (text) => {
      const allowed = await (t === "array" ? choices(itemKey ? s.items.properties[itemKey] : s.items) : options);
      set(fieldValue(s, text, allowed, itemKey));
      const next = field(s, get, set, label, required, path, depth);
      node.replaceWith(next);
      next.dispatchEvent(new Event("input", { bubbles: true }));
      next.querySelector("input, select, textarea")?.focus();
    };
    const paste = async () => {
      let text;
      try { text = await navigator.clipboard.readText(); } catch { throw new Error("Paste failed: use Ctrl+V"); }
      await use(text);
    };
    const open = () => pickFile(".txt,.md,.csv,.json,.xml,.html,.log,text/*", async (file) => {
      try {
        const text = await file.text();
        if (/[\0\uFFFD]/.test(text)) throw new Error(`${file.name} is not a text file (UTF-8)`);
        await use(text);
      } catch (error) { say(error.message); }
    });
    const actions = label ? el("div", { class: "field-actions" },
      copyAction(label, () => fieldText(get()), say),
      reading ? null : iconAction("paste", `Paste into ${label}`, paste, say),
      // Reading, a text is long by its value; filling in, by what its schema allows
      (reading ? typeof get() === "string" && (get().length > LONG_STRING || get().includes("\n")) : t === "string" && !options && longText(s))
        ? downloadAction(label, get, say) : null,
      t === "string" && !options
        ? el("button", { type: "button", class: "icon field-action", title: `Upload a text file into ${label}`,
          "aria-label": `Upload a text file into ${label}`, onclick: () => { say(""); open(); } }, icon("upload")) : null) : null;
    // The label names the control beside the buttons; a set of checkboxes has none
    const framed = (control, id = null) => {
      if (id) control.id = id;
      node = el("div", { class: "field", ...place },
        el("div", { class: "field-head" },
          el(id ? "label" : "div", id ? { for: id } : {}, label, required ? " *" : "",
            s.description ? el("div", { class: "muted" }, s.description) : null),
          actions),
        note, control);
      return node;
    };
    // An object's fields, each part of its value
    const fieldset = (names) => {
      const properties = s.properties || {};
      const value = () => (get() && typeof get() === "object" ? get() : {});
      node = el("fieldset", { class: "schema-object", ...place },
        label ? el("legend", { class: "field-head" }, label, actions) : null, note,
        names.map((name) => field(properties[name] ?? {},
          () => value()[name],
          (v) => { const next = { ...value() }; if (v === undefined) delete next[name]; else next[name] = v; set(next); },
          properties[name]?.title || name, !reading && (s.required || []).includes(name), `${path}/${name}`, depth + 1)));
      return node;
    };
    if (reading) {
      const value = get();
      const small = depth < FORM_DEPTH && value !== null && typeof value === "object" && Object.keys(value).length <= FORM_ITEMS;
      if (small && hasFields(value)) { // in the schema's order, then the others
        return fieldset([...new Set([...Object.keys(s.properties || {}), ...Object.keys(value)])].filter((name) => Object.hasOwn(value, name)));
      }
      const plain = Array.isArray(value) && value.every((item) => item === null || typeof item !== "object");
      return framed(small && Array.isArray(value) && value.length && !plain
        ? el("div", {}, value.map((item, i) => field(s.items ?? {}, () => item, null, `${label} ${i + 1}`, false, `${path}/${i}`, depth + 1)))
        : shown(value, path, plain));
    }
    if (options) {
      let values = [];
      input = el("select", { onchange: () => set(values[input.selectedIndex - 1]) }, el("option", { value: "" }, "—"));
      options.then((list) => {
        values = get() !== undefined && !list.includes(get()) ? [...list, get()] : list;
        input.append(...values.map((v) => el("option", {}, String(v))));
        input.selectedIndex = values.indexOf(get()) + 1;
      });
    } else if (t === "array" && (choices(s.items) || keyOf(s.items))) {
      const list = () => (Array.isArray(get()) ? get() : []);
      const key = itemKey ?? null;
      const idOf = (item) => (key ? item?.[key] : item);
      const box = el("div", {});
      const render = () => fill(box, checkboxes(choices(key ? s.items.properties[key] : s.items),
        () => list().map(idOf),
        (v, on) => {
          set(on ? [...list(), key ? { [key]: v } : v] : list().filter((item) => idOf(item) !== v));
          render();
        },
        s.maxItems,
        key ? (v) => {
          const others = Object.fromEntries(Object.entries(s.items.properties).filter(([k]) => k !== key));
          const item = () => list().find((i) => idOf(i) === v) || { [key]: v };
          return field({ type: "object", properties: others, required: s.items.required }, () => item(),
            (next) => set(list().map((i) => (idOf(i) === v ? { ...next, [key]: v } : i))), "", false);
        } : null));
      render();
      return framed(box);
    } else if (t === "boolean") {
      input = el("input", { type: "checkbox", onchange: () => set(input.checked) });
      input.checked = get() === true;
    } else if (t === "number" || t === "integer") {
      input = el("input", { type: "number", step: t === "integer" ? "1" : "any",
        oninput: () => set(input.value === "" ? undefined : Number(input.value)) });
      input.value = get() ?? "";
    } else if (t === "string") {
      const long = longText(s);
      input = el(long ? "textarea" : "input", { rows: "3", class: long ? "draft" : "",
        oninput: () => set(input.value === "" ? undefined : input.value) });
      input.value = get() ?? "";
    } else if (t === "array" && ["string", "number", "integer"].includes(type(s.items))) {
      input = el("textarea", { class: "draft", rows: "3", placeholder: "One per line",
        oninput: () => {
          const items = input.value.split("\n").map((v) => v.trim()).filter(Boolean);
          set(type(s.items) === "string" ? items : items.map(Number));
        } });
      input.value = (get() || []).join("\n");
    } else if (t === "object" && s.properties) {
      return fieldset(Object.keys(s.properties).filter((name) => !s.properties[name].readOnly));
    } else {
      input = el("textarea", { class: "draft", rows: "4", spellcheck: "false", placeholder: "JSON",
        oninput: () => { try { set(JSON.parse(input.value)); input.classList.remove("invalid"); } catch { input.classList.add("invalid"); } } });
      input.value = get() === undefined ? "" : JSON.stringify(get(), null, 2);
    }
    return framed(input, `schema-field-${++schemaFields}`);
  };
  return field(schema, () => state.value, (v) => { state.value = v; }, "", false);
}

// claim, release or resolve an escalation as the name in the header; problems go into message
function escalationAction(e, message) {
  return async (verb, body = {}) => {
    if (needName(message)) return false;
    const { response, body: result } = await postJson(
      `api/escalations/${encodeURIComponent(e.escalation_id)}/${verb}`, { responder: responder(), ...body });
    if (response.ok) {
      if (verb === "resolve") for (const key of [...responseDrafts.keys()]) if (key.startsWith(`${e.escalation_id}:`)) responseDrafts.delete(key);
      updateInboxCount();
      route();
      return true;
    }
    showProblems(message, result, view);
    return false;
  };
}

// What the page says about a request that somebody else holds: what was typed here before they took
// it, and for creators a way to take it over
function heldNote(e, act) {
  const typed = e.actions.map((a) => [a, responseDrafts.get(`${e.escalation_id}:${a.id}`)]).filter(([, draft]) => draft?.open);
  return el("div", { class: "held" },
    el("p", { class: "muted" }, `Claimed by ${e.claimed_by}: only they can answer, until they release it.`),
    typed.map(([action, draft]) => el("div", {}, el("p", {}, `What you typed for ${action.label} wasn't sent. It is still here:`),
      valueView(draft.value, `draft:${e.escalation_id}`))),
    session.name && mayDo("creator")
      ? el("button", { type: "button", onclick: () => act("take-over", { holder: e.claimed_by }) }, icon("claim"), "Take over") : null);
}

// An answer that fails the node can't be taken back: ask first
function confirmAnswer(e, action) {
  return action.outcome !== "fail"
    || confirm(`${action.label}? This fails the step ${e.node_id}, and the run with it unless the workflow handles the error. It can't be undone.`);
}

// An escalation's action buttons (the main one first, those that fail the node set apart)
// and the area where an action's response form opens
function answerControls(e, act, enabled) {
  const actionArea = el("div", {});
  // The form of an action with a response schema; its state (and whether it is open)
  // survives the page's live refreshes
  const openForm = (action) => {
    const key = `${e.escalation_id}:${action.id}`;
    // A failed node's context describes the failure, not a response
    const start = () => (e.kind === "human_task" ? window.studioLib.prefill(action.response_schema, e.context) : undefined);
    const state = responseDrafts.get(key) || { value: start(), prefilled: Object.keys(start() || {}), key: crypto.randomUUID() };
    for (const [other, draft] of responseDrafts) if (other.startsWith(`${e.escalation_id}:`)) draft.open = false;
    state.open = true;
    responseDrafts.set(key, state);
    const kept = () => responseDrafts.keep(); // the form changes the state's value
    fill(actionArea, el("div", { class: "response-form", oninput: kept, onchange: kept, onclick: kept },
      el("h4", {}, action.label),
      action.description ? el("p", { class: "muted" }, action.description) : null,
      state.prefilled.length ? el("p", { class: "muted small" }, `Filled in from the context: ${state.prefilled.join(", ")}`) : null,
      schemaForm(action.response_schema, state),
      el("div", { class: "create-actions" },
        el("button", { class: action.outcome === "fail" ? "danger" : "primary", onclick: () => { if (confirmAnswer(e, action)) act("resolve", { action: action.id, response: state.value ?? null, idempotency_key: state.key }); } }, icon("send"), `Submit: ${action.label}`),
        el("button", { onclick: () => { state.open = false; responseDrafts.keep(); fill(actionArea); } }, icon("close"), "Cancel"))));
  };
  const main = e.actions.find((action) => action.outcome !== "fail");
  const ordered = [...e.actions].sort((a, b) => (a.outcome === "fail") - (b.outcome === "fail"));
  const buttons = ordered.map((action) => el("button", {
    needs: "runner",
    class: action === main ? "primary" : action.outcome === "fail" ? "danger" : "",
    ...(enabled ? {} : { disabled: "" }),
    title: action.description || "",
    onclick: () => {
      if (action.response_schema) openForm(action);
      else if (confirmAnswer(e, action)) act("resolve", { action: action.id, idempotency_key: crypto.randomUUID() });
    },
  }, actionIcon(action), action.label));
  if (enabled) {
    const reopen = e.actions.find((a) => a.response_schema && responseDrafts.get(`${e.escalation_id}:${a.id}`)?.open);
    if (reopen) openForm(reopen);
  }
  return { buttons, area: actionArea };
}

// The tool calls that an escalation's actions approve, as the tools will get them
function approvedCalls(e) {
  const label = (call) => e.actions.filter((a) => (a.approves || []).includes(call.node_id)).map((a) => a.label).join(" / ");
  return e.calls?.length ? el("div", { class: "approved-calls" }, e.calls.map((call) =>
    el("p", {}, el("strong", {}, label(call)), " also approves: ",
      el("code", {}, `${call.server}.${call.tool}(${call.arguments
        ? Object.entries(call.arguments).map(([name, value]) => `${name}=${JSON.stringify(value)}`).join(", ") : "…"})`),
      call.used_at ? el("span", { class: "muted" }, ` Used ${time(call.used_at)}.`)
        : call.arguments ? null : el("span", { class: "muted" }, " Its values aren't known yet, so it will ask again.")))) : null;
}

// Why a tool call with side effects could run: who approved it, where, or the setting
function callApproval(call) {
  if (call.unattended) return el("span", { class: "muted", title: "Allowed in Settings → MCP servers" }, "not asked (setting)");
  if (!call.escalation_id) return "";
  return el("a", { href: `#/escalations/${encodeURIComponent(call.escalation_id)}` }, call.approved_by || "not approved");
}

// Why somebody can't act on a run that others started: the group's setting
const notMine = () => el("p", { class: "muted" }, "Somebody else started this run. In this group, only creators and admins act on it.");
const onlyMine = () => (session.runs_of_others === "hidden"
  ? el("p", { class: "muted" }, "You see the runs that you started, and scheduled ones.") : null);

// An escalation's question: its message, its context and, while it is open, its answers;
// ended: what shows instead of the answers
function questionCard(e, message, title, ended) {
  const active = ACTIVE_ESCALATION_STATUSES.includes(e.status);
  const heldByOther = e.status === "claimed" && e.claimed_by !== responder();
  const { buttons, area } = answerControls(e, escalationAction(e, message), active && !heldByOther && e.may_act !== false && Boolean(responder()));
  return el("section", { class: "answer" },
    title,
    e.message ? el("p", { class: "escalation-message" }, e.message) : null,
    e.control ? el("p", { class: "muted" }, "Picked at random: cases like this one normally don't need a person. Your answer shows whether that is right.") : null,
    !e.control && e.checked_field ? el("p", { class: "muted" }, `Picked at random: cases like this one, in which ${e.checked_field} is empty, are rejected without asking. Your answer shows whether that is right.`) : null,
    e.context !== null && e.context !== undefined
      ? valueView(e.context, `escalation:${e.escalation_id}`) : null,
    approvedCalls(e),
    active
      ? [e.may_act === false ? notMine() : heldByOther ? heldNote(e, escalationAction(e, message)) : null,
        responder() ? null : nameForm(),
        el("div", { class: "answer-actions", role: "group", "aria-label": "Answer" }, buttons), area]
      : ended,
    message);
}

function renderEscalation(e) {
  const active = ACTIVE_ESCALATION_STATUSES.includes(e.status);
  const name = responder();
  const message = el("div", {});
  const mine = e.claimed_by && e.claimed_by === name;
  const act = escalationAction(e, message);

  const claim = active && e.may_act !== false
    ? (e.status === "claimed"
      ? (mine ? el("button", { needs: "runner", onclick: () => act("release") }, icon("release"), "Release") : null)
      : el("button", { needs: "runner", onclick: () => act("claim") }, icon("claim"), "Claim"))
    : null;
  const graph = graphElement(e.graph, "No definition of this run's workflow version in the workflows directory.", { diagram: e.diagram });
  const run = e.run;
  show(
    crumbs(["#/inbox", "Inbox"], e.title),
    pageHead(e.title, null),
    el("div", { class: "run-layout question-layout" },
      el("div", { class: "run-main" },
        questionCard(e, message, null, e.resolution
          ? [el("p", {}, `${e.resolution.responder} chose `, el("strong", {}, e.resolution.action), ` (${e.resolution.outcome}).`),
            e.resolution.response !== null && e.resolution.response !== undefined
              ? valueView(e.resolution.response, `resolution:${e.escalation_id}`,
                e.actions.find((action) => action.id === e.resolution.action)?.response_schema)
              : null]
          : el("p", { class: "muted" }, `This request was ${window.studioLib.word(e.status)}.`)),
        active ? null : nextRequest(e)),
      el("div", { class: "panel-slot" }, el("aside", { class: "node-panel", "aria-label": "About this escalation" },
        el("dl", { class: "panel-facts" }, [
          ["Status", badge(e.status)],
          ["Severity", badge(`severity-${e.severity}`, e.severity)],
          active ? ["Waiting", waited(e.created_at)] : null,
          ["Kind", window.studioLib.requestKind(e.kind)],
          ["Workflow", e.workflow_file
            ? el("a", { href: `#/workflows/${workflowPath(e.workflow_file)}` }, e.workflow_id) : e.workflow_id],
          ["Step", e.node_id],
          ["Run", run
            ? [el("a", { class: "mono", href: `#/runs/${encodeURIComponent(e.run_id)}`, title: e.run_id }, e.run_id.slice(0, 8)), " ", badge(window.studioLib.shownStatus(run))]
            : e.run_id, "wide"],
          ["Created", time(e.created_at), "wide"],
          active ? null : ["Resolved", time(e.resolution?.resolved_at), "wide"],
          active && e.timeout_at ? ["Times out", [`${time(e.timeout_at)} (then: ${e.on_timeout})`, deadline(e)], "wide"] : null,
          ["Claimed by", e.claimed_by, "wide"],
        ].filter((fact) => fact?.[1]).map(([term, value, wide]) => el("div", { class: wide || "" }, el("dt", {}, term), el("dd", {}, value)))),
        claim))),
    el("h3", {}, "Run"),
    graph,
    el("h3", {}, "History"),
    el("div", { class: "table-scroll" }, el("table", { class: "history" },
      gridColumns([1, 1, 1], 1),
      el("thead", {}, el("tr", {}, ["Time", "Event", "By", "Answer"].map((name) => el("th", {}, name)))),
      el("tbody", {}, e.events.map((event) => el("tr", {},
        el("td", { class: "log-time" }, time(event.at)), el("td", {}, event.event), el("td", {}, event.by ?? ""),
        el("td", {}, event.data?.action ?? "")))))));
  if (e.node_id) selectNode(e.node_id);
}

// The question answered on the run page: the first open one, a chat's before others
function shownQuestion(run) {
  for (const e of run.escalations || []) e.may_act = run.may_act;
  const open = (run.escalations || []).filter((e) => ACTIVE_ESCALATION_STATUSES.includes(e.status));
  return run.escalations?.some((e) => e.presentation === "chat") ? open.find((e) => e.presentation === "chat") : open[0];
}

// What to do with a run: its buttons (Cancel, or Resume), and below the headline what else it
// waits for, what a resume may repeat, the choices of Resume from… and problems
function runActions(run) {
  const waiting = (run.escalations || []).filter((e) => ACTIVE_ESCALATION_STATUSES.includes(e.status));
  const message = el("div", {});
  const cancel = ACTIVE_RUN_STATUSES.includes(run.status) && run.may_act !== false
    ? el("button", {
      needs: "runner",
      onclick: async () => {
        if (needName(message)) return;
        if (!confirm(`Cancel this run? It stops at its next step${waiting.length ? " and its open requests are cancelled" : ""}.`)) return;
        const { response, body } = await postJson(`api/runs/${encodeURIComponent(run.run_id)}/cancel`, { responder: responder() });
        if (response.ok) route(); else fill(message, problems(body));
      },
    }, icon("stop"), "Cancel run")
    : null;
  const versions = el("div", { class: "resume-versions" });
  const resume = run.resumable && run.may_act !== false
    ? [el("button", {
      needs: "runner",
      class: "primary",
      title: "Start a new run that goes on where this one ended: its finished steps don't run again",
      onclick: (event) => resumeRun(run, {}, event.currentTarget, message),
    }, icon("play"), "Resume"),
    el("button", {
      needs: "runner",
      title: "Choose an earlier step or a changed version of the workflow; see first which steps run again",
      onclick: () => (versions.childElementCount ? fill(versions) : resumeVersions(run, versions)),
    }, icon("play"), "Resume from…")]
    : null;
  const others = waiting.filter((e) => e !== shownQuestion(run));
  return {
    buttons: [cancel, resume],
    details: [
      others.length || run.resume_warnings?.length
        ? el("div", { class: "banner" },
          others.length
            ? el("p", {}, "Also waiting for a person: ",
              others.map((e, i) => [i ? ", " : "",
                el("a", { href: `#/escalations/${encodeURIComponent(e.escalation_id)}` }, e.title)]))
            : null,
          (run.resume_warnings || []).map((warning) => el("p", {}, warning)))
        : null,
      versions, message],
  };
}

async function resumeRun(run, options, button, message) {
  button.disabled = true;
  const { response, body } = await postJson(`api/runs/${encodeURIComponent(run.run_id)}/resume`, options);
  if (response.ok) location.hash = `#/runs/${encodeURIComponent(body.run_id)}`;
  else { button.disabled = false; fill(message, problems(body)); }
}

const RESUME_ACTIONS = { reuse: "Reused", continue: "Goes on", run: "Runs" };

// Choose the node to resume from and a file of the run's workflow, see what that reuses, then resume
async function resumeVersions(run, target) {
  const preview = el("div", {});
  const fromNode = el("select", { "aria-label": "Resume from", onchange: () => show() });
  const file = el("select", { "aria-label": "Workflow version", onchange: () => show() });
  let shown = 0;
  const show = async () => {
    const current = ++shown;
    const options = Object.fromEntries(
      [["file", file.value], ["from_node", fromNode.value]].filter(([, value]) => value));
    const response = await fetch(
      `api/runs/${encodeURIComponent(run.run_id)}/resume?${new URLSearchParams(options)}`);
    const plan = await response.json();
    if (current !== shown) return; // something else was chosen meanwhile
    if (!response.ok) { fill(preview, problems(plan)); return; }
    // The files don't depend on the choices; the nodes do on the file
    if (!file.options.length) {
      fill(file, el("option", { value: "" }, `The one it ran (${plan.version ?? "?"})`),
        plan.files.map((f) => el("option", { value: f.file }, `${f.file} (${f.version ?? "?"})`)));
    }
    fill(fromNode, el("option", { value: "" }, "Where it ended"),
      plan.from_nodes.map((path) => el("option", { value: path }, nodePathLabel(path))));
    fromNode.value = plan.from_node ?? "";
    const message = el("div", {});
    fill(preview,
      el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Step"), el("th", {}, "On resume"), el("th", {}, "Why"))),
        el("tbody", {}, resumeRows(plan.nodes, 0))),
      plan.warnings.map((warning) => el("p", {}, warning)),
      el("button", { needs: "runner", class: "primary", onclick: (event) => resumeRun(run, options, event.currentTarget, message) },
        icon("play"), `Resume with version ${plan.version ?? "?"}`),
      message);
  };
  fill(target,
    el("p", {}, el("label", {}, "Resume from ", fromNode), " ", el("label", {}, "with version ", file)),
    preview);
  await show();
}

// "review/1/draft" -> "review [iteration 1] › draft"
function nodePathLabel(path) {
  return path.replace(/\/(\d+)(?=\/)/g, " [iteration $1]").replaceAll("/", " › ");
}

// Table rows of a resume plan: nodes in a container or child run are indented below it
function resumeRows(nodes, depth) {
  const depths = new Map();
  return nodes.flatMap((node) => {
    const level = node.parent ? (depths.get(node.parent) ?? depth) + 1 : depth;
    depths.set(node.node_id, level);
    const kept = node.iterations ? `, keeps ${node.iterations} finished iteration${node.iterations > 1 ? "s" : ""}` : "";
    return [
      el("tr", {},
        el("td", { style: `padding-left: ${level * 20 + 16}px` }, node.node_id),
        el("td", {}, RESUME_ACTIONS[node.action] + kept),
        el("td", { class: "muted" }, node.reason)),
      ...resumeRows(node.nodes || [], level + 1),
    ];
  });
}

// ------------------------------------------------------------ answering on the run page (#186)

const BUILD_PENDING = ["building"];
let chatSentIn = null; // the run a message was just sent in: its next message box takes the focus
const chatDrafts = new Map(); // escalation ID -> the message being typed (kept across redraws)

// The run's open question, answered right here in one step (no claim): as a chat for a
// human node with presentation "chat", else with its action buttons and response forms
function answerPanel(run) {
  const chat = (run.escalations || []).filter((e) => e.presentation === "chat");
  const open = shownQuestion(run);
  if (chat.length) return chatPanel(run, chat, open || null);
  if (!open) return null;
  return questionCard(open, el("div", {}), el("div", { class: "answer-head" }, el("h3", {}, open.title),
    el("a", { href: `#/escalations/${encodeURIComponent(open.escalation_id)}` }, "Open in Inbox")));
}

// What the assistant said when it asked e: its latest open question, else the escalation's message
function chatQuestion(e) {
  const history = Array.isArray(e.context?.history) ? e.context.history : [];
  const last = history[history.length - 1];
  return last && !last.answer && last.question ? last.question : e.message || e.title;
}

// The action answered with a message: one whose response schema needs exactly one string
function messageAction(e) {
  for (const action of e.actions) {
    const schema = action.response_schema;
    const required = schema?.required || [];
    if (required.length === 1 && schema.properties?.[required[0]]?.type === "string") {
      return { action, field: required[0] };
    }
  }
  return null;
}

// Three moving dots: something is at work, not frozen
function movingDots() {
  return el("span", { class: "dots", "aria-hidden": "true" }, el("i", {}), el("i", {}), el("i", {}));
}

// The assistant at work: its text, moving dots and the time since iso (kept up to date by
// tickElapsed; hidden from screen readers, which would read out each second)
function thinkingBubble(since, ...text) {
  return el("div", { class: "bubble assistant thinking" }, ...text,
    movingDots(),
    since ? el("span", { class: "elapsed", "data-since": since, "aria-hidden": "true" }, window.studioLib.elapsed(since)) : null);
}

function tickElapsed() {
  for (const e of view.querySelectorAll(".elapsed")) e.textContent = window.studioLib.elapsed(e.dataset.since);
}

// A conversation: each chat escalation of the run is the assistant's turn, its resolution
// the person's; the context's history, progress, ready and proposal shape the open turn
function chatPanel(run, chat, open) {
  const ordered = [...chat].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const bubbles = [];
  for (const e of ordered) {
    if (e.context?.ready && e.context?.proposal) bubbles.push(proposalBubble(e.context.proposal));
    else bubbles.push(el("div", { class: "bubble assistant" }, chatQuestion(e)));
    const resolution = e.resolution;
    if (!resolution) continue;
    const text = Object.values(resolution.response || {}).find((v) => typeof v === "string");
    const label = e.actions.find((a) => a.id === resolution.action)?.label || resolution.action;
    bubbles.push(el("div", { class: "bubble user" }, text ?? label,
      el("span", { class: "by" }, resolution.responder)));
  }
  // While it builds, the build panel says so
  const thinking = ACTIVE_RUN_STATUSES.includes(run.status) && !open && run.build?.status !== "building";
  if (thinking) bubbles.push(thinkingBubble(ordered[ordered.length - 1].resolution?.resolved_at || run.started_at, "Thinking"));

  const message = el("div", {});
  let composer = null;
  if (open) {
    const act = escalationAction(open, message);
    const heldByOther = run.may_act === false || (open.status === "claimed" && open.claimed_by !== responder());
    const send = messageAction(open);
    const started = Array.isArray(open.context?.history) && open.context.history.length > 0;
    // Before the first turn there is nothing to act on but a message
    const others = started ? open.actions.filter((a) => a !== send?.action) : [];
    const box = el("textarea", {
      rows: 3,
      placeholder: open.context?.ready ? "Or tell me what to change…" : "Your message",
      ...(heldByOther ? { disabled: "" } : {}),
      oninput: (event) => chatDrafts.set(open.escalation_id, event.target.value),
      onkeydown: (event) => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) submit();
      },
    });
    box.dataset.escalation = open.escalation_id;
    box.value = chatDrafts.get(open.escalation_id) || "";
    const submit = async () => {
      const text = box.value.trim();
      if (!text || !send) return;
      if (await act("resolve", {
        action: send.action.id, response: { [send.field]: text }, idempotency_key: crypto.randomUUID(),
      })) {
        chatDrafts.delete(open.escalation_id);
        chatSentIn = run.run_id;
        const thread = view.querySelector(".thread");
        if (thread) thread.scrollTop = thread.scrollHeight; // follow your own message
      }
    };
    const progress = typeof open.context?.progress === "number"
      ? el("div", { class: "progress", title: "How clear the task is" },
        el("meter", { min: 0, max: 100, value: open.context.progress }), ` ${open.context.progress}/100`)
      : null;
    composer = el("div", { class: "composer" },
      approvedCalls(open),
      responder() ? null : nameForm(),
      run.may_act === false ? notMine() : heldByOther ? heldNote(open, act) : null,
      !mayDo("runner") ? el("p", { class: "muted" }, `${needsRole("runner")}.`) : send ? box : null,
      el("div", { class: "create-actions" },
        send ? el("button", { needs: "runner", ...(heldByOther ? { disabled: "" } : {}), onclick: submit }, icon("send"), send.action.label) : null,
        others.map((action) => el("button", {
          needs: "runner",
          class: open.context?.ready ? "primary" : "",
          title: action.description || "",
          ...(heldByOther ? { disabled: "" } : {}),
          onclick: () => confirmAnswer(open, action) && act("resolve", { action: action.id, idempotency_key: crypto.randomUUID() }),
        }, actionIcon(action), action.label)),
        progress),
      message);
  }
  return el("section", { class: "chat" },
    el("h3", {}, "Conversation"),
    el("div", { class: "thread", "data-run": run.run_id }, bubbles),
    composer);
}

// Call before a redraw of the run page; the returned function, called after it, puts the
// chat back as it was: the thread's scroll position (at its end if it was there, or for
// another run) and, while the same question is open, the message box's focus and selection.
// The question after a message you sent takes the focus, unless you focused something else
function keepChat() {
  const thread = view.querySelector(".thread");
  const top = thread && thread.scrollHeight - thread.scrollTop - thread.clientHeight > 8 ? thread.scrollTop : null;
  const box = document.activeElement?.closest(".composer textarea");
  const boxTop = box?.scrollTop;
  return () => {
    const newThread = view.querySelector(".thread");
    if (newThread) {
      const keep = top !== null && newThread.dataset.run === thread.dataset.run;
      newThread.scrollTop = keep ? top : newThread.scrollHeight;
    }
    const newBox = view.querySelector(".composer textarea");
    if (!newBox) return;
    const sent = chatSentIn === newThread.dataset.run;
    chatSentIn = null;
    if (newBox.dataset.escalation !== box?.dataset.escalation) {
      if (sent && document.activeElement === document.body) newBox.focus({ preventScroll: true });
      return;
    }
    newBox.focus({ preventScroll: true });
    newBox.setSelectionRange(box.selectionStart, box.selectionEnd, box.selectionDirection);
    newBox.scrollTop = boxTop;
  };
}

// The task the assistant proposes: its name and description (a task specification)
function proposalBubble(proposal) {
  return el("div", { class: "bubble assistant proposal" },
    el("p", {}, "This is the task I understood:"),
    el("strong", {}, proposal.task_name ?? ""),
    proposal.task_description ? el("p", {}, proposal.task_description) : null);
}

// For a run that builds a workflow (the workflow builder, Clarify and build a workflow):
// its progress, then the built workflow
function buildPanel(run) {
  const build = run.build;
  if (!build) return null;
  const buildRun = build.build_run_id
    ? el("a", { href: `#/runs/${encodeURIComponent(build.build_run_id)}` }, "the builder's run") : "the builder's run";
  if (build.status === "building") {
    return el("section", { class: "build" }, el("h3", {}, "Your workflow"),
      thinkingBubble(build.started_at, "Building your workflow (see ", buildRun, ")"));
  }
  if (build.status !== "succeeded") {
    return el("section", { class: "build" }, el("h3", {}, "Your workflow"),
      el("p", { class: "error" }, build.error || `The build ${build.status}.`),
      build.build_run_id ? el("p", {}, "Details: ", buildRun, ".") : null);
  }
  const definition = build.workflow_definition;
  const drawing = el("div", { class: "diagram" });
  try {
    if (build.graph) {
      const svg = WorkflowGraph.render(build.graph, {});
      svg.style.maxWidth = `${svg.viewBox.baseVal.width}px`; // never larger than 1:1
      drawing.append(svg);
    }
  } catch (error) {
    drawing.append(el("p", { class: "error" }, `The graph can't be drawn: ${error.message}`));
  }
  return el("section", { class: "build" },
    el("h3", {}, "Your workflow"),
    el("p", {}, el("strong", {}, definition.workflow_name || definition.workflow_id), " ",
      validity(build.validation?.is_valid, build.validation?.errors?.length || 0),
      ` · ${(definition.nodes || []).length} steps · built in `, buildRun),
    build.validation?.warnings?.length
      ? el("ul", { class: "warnings" }, build.validation.warnings.map((w) => el("li", {}, w))) : null,
    drawing,
    el("div", { class: "create-actions" },
      el("button", {
        needs: "creator",
        class: "primary",
        title: "Open it on the Create page, to review and save it as a new file",
        onclick: () => openDraft(definition, `${definition.workflow_id}.json`),
      }, icon("sparkles"), "Create as new workflow")));
}

// Shows the page for the current hash and keeps it up to date: refetches its
// data at the page's interval and redraws only when the data changed.
// The browser's title: status first, if the page has one, else its heading's text
function nameThePage(title) {
  const heading = view.querySelector("h1")?.cloneNode(true);
  for (const extra of heading?.querySelectorAll(".badge, .status, button:not(.link)") ?? []) extra.remove();
  setTitle(title ?? heading?.textContent.trim().replace(/\s+/g, " "));
}
const runName = (run) => run.workflow_name || run.workflow_id;
const runNews = { one: "run", name: runName, state: (run) => window.studioLib.word(window.studioLib.shownStatus(run)) };

document.getElementById("skip").addEventListener("click", () => {
  focusTitle(view);
  if (!view.contains(document.activeElement)) view.focus();
});

async function route() {
  const current = ++generation;
  typed = false;
  clearTimeout(timer);
  closeStream();
  selectedNode = null;
  selectionListener = null;
  shownGraph = null;
  const hash = location.hash.replace(/^#/, "") || "/";
  if (hash !== "/users") shownToken = null;
  const match = hash.match(/^\/runs\/([^?]+)(?:\?(.*))?$/);
  const workflowMatch = hash.match(/^\/workflows\/(.+)$/);
  const escalationMatch = hash.match(/^\/escalations\/(.+)$/);
  const schemaMatch = hash.match(/^\/schemas\/(.+)$/);
  const helpMatch = hash.match(/^\/help(?:\/([\w-]+))?(?:\?(.*))?$/);
  const scheduleMatch = hash.match(/^\/schedules\/(.+)$/);
  const analyticsMatch = hash.match(/^\/analytics\/([^?]+)(?:\?(.*))?$/);
  const section = hash.startsWith("/workflows") ? "workflows" : hash.startsWith("/create") ? "create"
    : hash.startsWith("/analytics") ? "analytics" : helpMatch ? "help"
    : hash.startsWith("/schemas") ? "schemas" : hash.startsWith("/settings") ? "settings"
    : hash.startsWith("/schedules") ? "schedules" : hash === "/logs" ? "logs" : hash.startsWith("/learning") ? "learning"
      : hash.startsWith("/inbox") || escalationMatch ? "inbox" : /^\/(users|members)/.test(hash) ? "me" : "runs";
  const help = document.getElementById("help");
  help.href = helpFor(hash);
  updateInboxCount();
  for (const link of document.querySelectorAll("header a[data-section]")) {
    link.classList.toggle("active", link.dataset.section === section);
  }
  for (const menu of document.querySelectorAll("header details.menu[open]")) menu.open = false;
  const more = document.querySelector("nav details.more");
  if (more) {
    more.classList.toggle("active", Boolean(more.querySelector("a.active")));
    more.open = false;
  }
  let page;
  if (/^\/login(\/|$)/.test(hash) || (session.login && !session.name)) { // any page asks for the login first
    const code = hash.startsWith("/login/") ? decodeURIComponent(hash.split("/")[2]) : "";
    page = { url: hash, load: async () => null, render: () => renderLogin(code), title: () => "Log in", interval: () => null };
  } else if (session.name && !session.role && !helpMatch && hash !== "/settings") {
    if (ownGroup()) return;
    page = { url: hash, load: async () => null, render: renderNoGroup, interval: () => null };
  } else if (pageRole(hash)) {
    page = { url: hash, load: async () => null, render: () => renderDenied(pageRole(hash)), interval: () => null };
  } else if (hash === "/members") {
    page = { url: "api/members", render: renderMembers, interval: () => null }; // a form: rendered after changes
  } else if (hash === "/users") {
    page = { url: "api/users", load: loadUsers, render: renderUsers, interval: () => null };
  } else if (helpMatch) {
    const name = helpMatch[1] ?? HELP_PAGES[0][0];
    const at = new URLSearchParams(helpMatch[2] || "").get("section");
    page = { url: `guide/${name}.md`, load: fetchGuide, render: (text) => renderHelp(text, name, at), interval: () => null };
  } else if (analyticsMatch) {
    const workflowId = decodeURIComponent(analyticsMatch[1]);
    const asked = new URLSearchParams(analyticsMatch[2] || "").get("last");
    const last = ANALYTICS_RANGES.some(([value]) => value === asked) ? asked : "200";
    page = {
      url: `api/analytics/workflows/${encodeURIComponent(workflowId)}/history?last=${last}`,
      render: (history) => renderWorkflowAnalytics(history, workflowId, last),
      interval: () => null, // charts of many runs: drawn once per visit
    };
  } else if (hash === "/analytics") {
    page = { url: "api/analytics/workflows", render: renderAnalyticsOverview, interval: () => listRefreshMs() };
  } else if (workflowMatch) {
    const [path, query] = workflowMatch[1].split("?");
    const file = path.split("/").map(decodeURIComponent).join("/");
    const params = new URLSearchParams(query || "");
    page = {
      url: `api/workflows/${workflowPath(file)}`,
      render: (detail) => renderWorkflow(detail, params),
      interval: () => listRefreshMs(),
    };
  } else if (schemaMatch) {
    const name = schemaMatch[1].split("/").map(decodeURIComponent).join("/");
    page = { url: `api/schemas/${workflowPath(name)}`, render: renderSchema, interval: () => listRefreshMs() };
  } else if (hash === "/schemas") {
    page = { url: "api/schemas", render: renderSchemas, interval: () => listRefreshMs() };
  } else if (escalationMatch) {
    page = {
      url: `api/escalations/${encodeURIComponent(decodeURIComponent(escalationMatch[1]))}`,
      render: renderEscalation,
      title: (e) => `${e.title} · Inbox`,
      news: (old, e) => (old.status === e.status ? null : `Request ${window.studioLib.word(e.status)}`),
      // After the answer too, until its run has ended
      interval: (e) => (ACTIVE_ESCALATION_STATUSES.includes(e.status) || ACTIVE_RUN_STATUSES.includes(e.run?.status)
        ? RUN_REFRESH_MS : null),
    };
  } else if (hash.startsWith("/inbox")) {
    const params = new URLSearchParams(hash.split("?")[1] || "");
    const filter = INBOX_FILTERS[params.get("filter")] ? params.get("filter")
      : INBOX_FILTERS[prefs().inboxFilter] ? prefs().inboxFilter : "open";
    const severity = SEVERITIES.find((level) => level === params.get("severity")) ?? "";
    page = {
      url: `api/escalations?${new URLSearchParams(INBOX_FILTERS[filter].query())}`,
      // The finished runs with them, so that a new one redraws the page
      load: async (url) => ({ ...await fetchJson(url), finished: filter === "open" ? await finishedRuns() : [] }),
      events: "api/events",
      render: (data) => renderInbox(data, filter, severity),
      title: (data) => (data.open_count ? `Inbox (${data.open_count})` : "Inbox"),
      news: (old, data) => whatChanged(old.escalations, data.escalations, "escalation_id",
        { one: "request", name: (e) => e.title, state: (e) => window.studioLib.word(e.status) }),
      interval: () => listRefreshMs(),
    };
  } else if (scheduleMatch) {
    const id = scheduleMatch[1] === "new" ? null : decodeURIComponent(scheduleMatch[1]);
    page = { url: "api/schedules", render: (data) => renderSchedule(data, id), interval: () => null }; // a form: rendered once
  } else if (/^\/learning(\/|\?|$)/.test(hash)) {
    page = learningPage(hash);
  } else if (hash === "/schedules") {
    page = { url: "api/schedules", render: renderSchedules, interval: () => null }; // rendered after changes
  } else if (hash === "/logs") {
    page = { url: logsUrl(), render: renderLogs, interval: () => null }; // it follows the log itself
  } else if (hash === "/settings" || hash === "/settings/project") {
    const project = hash === "/settings/project";
    page = { url: "api/settings", render: (data) => renderSettings(data, project), interval: () => null }; // a form: rendered once
  } else if (hash === "/create/templates") {
    page = { url: "api/workflows", render: renderTemplates, interval: () => null };
  } else if (hash === "/create/json") {
    page = { url: "api/workflows", render: renderImportJson, interval: () => null }; // a form: rendered once
  } else if (hash === "/create/bpmn") {
    page = { url: "api/workflows", render: renderImportBpmn, interval: () => null }; // a form: rendered once
  } else if (hash === "/create" || hash === "/create?start") {
    // Rendered once (the draft is the user's); the workflows list says where saves go.
    // The start chooser first, unless there is a draft to edit
    const start = hash === "/create?start" || !draft.text.trim();
    page = { url: "api/workflows", render: start ? renderCreateStart : renderCreate, interval: () => null };
  } else if (hash === "/workflows") {
    page = { url: "api/workflows", render: renderWorkflows, interval: () => listRefreshMs() };
  } else if (match) {
    const tab = new URLSearchParams(match[2] || "").get("tab");
    if (tab) runTab = tab; // an unknown one falls back to the first tab
    else if (runTab !== "graph") history.replaceState(null, "", `#/runs/${match[1]}?tab=${runTab}`); // kept from the last run
    page = {
      url: `api/runs/${encodeURIComponent(decodeURIComponent(match[1]))}`,
      events: `api/runs/${encodeURIComponent(decodeURIComponent(match[1]))}/events`,
      render: renderRun,
      title: (run) => `${window.studioLib.headline(run).title} · ${runName(run)}`,
      news: (old, run) => {
        const [was, now] = [old, run].map((r) => window.studioLib.headline(r).title);
        return was === now ? null : `Run: ${now}`;
      },
      interval: (run) => (ACTIVE_RUN_STATUSES.includes(run.status) || BUILD_PENDING.includes(run.build?.status)
        ? RUN_REFRESH_MS : null),
    };
  } else if (!/^\/(\?|$)/.test(hash)) {
    page = { url: hash, load: async () => null, interval: () => null,
      render: () => show(pageHead("Page not found"),
        el("p", {}, "There is no page at ", el("code", {}, `#${hash}`), ". The link may be mistyped or from another version."),
        el("p", {}, "Go to ", el("a", { href: "#/" }, "Runs"), ", ", el("a", { href: "#/workflows" }, "Workflows"), " or the ",
          el("a", { href: "#/inbox" }, "Inbox"), ".")) };
  } else {
    const params = new URLSearchParams(hash.split("?")[1] || "");
    const query = new URLSearchParams({ route: "true", overview: "true" });
    const statuses = window.studioLib.STATUS_GROUPS[params.get("status")];
    if (params.get("workflow_id")) query.set("workflow_id", params.get("workflow_id"));
    if (statuses) query.set("status", statuses.join(","));
    if (params.get("hide_dry") === "1") query.set("dry_runs", "false");
    if (params.get("q")) query.set("search", params.get("q"));
    // Whole hours, so that the address stays the same between refreshes
    if (Number(params.get("days"))) query.set("since", new Date(Math.floor(Date.now() / 3600e3 - params.get("days") * 24) * 3600e3).toISOString());
    query.set("limit", Math.max(pageSize(), Number(params.get("show")) || 0));
    page = {
      url: `api/runs?${query}`,
      events: "api/events",
      render: (data) => renderList(data, params),
      news: (old, data) => whatChanged(old.runs, data.runs, "run_id", runNews),
      interval: () => listRefreshMs(),
    };
  }

  // A filter or tab of the same page keeps the focus; a new page starts at its title
  const path = hash.split("?")[0];
  const samePage = shownPath === path;
  const firstPage = shownPath === null;
  shownPath = path;
  let shown = null; // the fingerprint of the data on screen
  let before = null; // that data
  const refresh = async () => {
    clearTimeout(timer);
    if (current !== generation || document.hidden || (shown !== null && typed)) return; // resumed on visibilitychange; not over a form
    let interval;
    try {
      const data = await (page.load ?? fetchJson)(page.url);
      if (current !== generation) return;
      help.href = helpFor(hash, data);
      const text = window.studioLib.fingerprint(data);
      if (text !== shown) {
        const restore = keepFocus(view);
        await page.render(data);
        showSelection();
        watchTables(view);
        if (shown !== null || samePage) restore();
        else if (!firstPage && (document.activeElement === document.body || document.activeElement.closest("header"))) focusTitle(view);
        if (shown !== null) announce(page.news?.(before, data));
        nameThePage(page.title?.(data));
        shown = text;
        before = data;
      }
      interval = page.interval(data);
      setLive(interval === null ? null : "on");
    } catch (error) {
      if (current !== generation) return;
      if (shown === null) {
        setLive(null);
        const home = document.querySelector(`header a[data-section="${section}"]`);
        show(crumbs([home ? home.getAttribute("href") : "#/",
          home ? home.getAttribute("aria-label") ?? [...home.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join("").trim() : "Runs"]),
        pageHead("This page can't be shown"),
        el("p", { class: "error" }, error.message),
        error.status === 404 ? el("p", {}, "It may have been deleted, or be in another store or project than this Studio's.") : null);
        nameThePage();
        return;
      }
      interval = listRefreshMs(); // keep what is shown, retry (e.g. the server restarts)
      setLive("offline");
    }
    if (interval === null) closeStream();
    else if (page.events && !stream && shown !== null) openStream(page.events, refresh);
    if (interval !== null && !streaming) timer = setTimeout(refresh, interval);
  };
  resume = refresh;
  await refresh();
}

// Refreshes the page when its event stream reports a change; polling takes over
// while the stream is down (EventSource reconnects by itself, resuming after the
// last event ID). Without EventSource the page only polls.
function openStream(url, refresh) {
  if (!window.EventSource) return;
  let pending = null;
  const changed = () => { clearTimeout(pending); pending = setTimeout(refresh, 100); };
  stream = new EventSource(inGroup(url));
  stream.onopen = () => { streaming = true; clearTimeout(timer); changed(); };
  stream.onerror = () => {
    if (stream?.readyState === EventSource.CLOSED) stream = null; // refused, e.g. the session ended: the next refresh opens another
    streaming = false; clearTimeout(timer); timer = setTimeout(refresh, RUN_REFRESH_MS);
  };
  for (const kind of ["run", "node", "escalation"]) stream.addEventListener(kind, changed);
}

function closeStream() {
  if (stream) stream.close();
  stream = null;
  streaming = false;
}

let staying = false; // the address goes back to the page that wasn't left
window.addEventListener("hashchange", (event) => {
  if (staying) { staying = false; return; }
  if (unsavedSettings() && !confirm("Leave without saving the project's settings?")) {
    staying = true;
    location.hash = new URL(event.oldURL).hash;
    return;
  }
  unsavedSettings = () => false;
  window.scrollTo(0, 0); // a new page starts at its top (refreshes and redraws keep the position)
  route();
});
// The menus close on a click elsewhere or Escape
document.addEventListener("click", (event) => {
  for (const menu of document.querySelectorAll("nav details.more[open], details.menu[open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
document.addEventListener("keydown", (event) => {
  const menu = document.querySelector("nav details.more[open], details.menu[open]");
  if (event.key === "Escape" && menu) { menu.open = false; menu.querySelector("summary").focus(); }
});
setInterval(() => { if (prefs().notify || !document.hidden) updateInboxCount(); if (session.name && !document.hidden) loadSession(); }, 15000); // hidden: only to notify
setInterval(() => { if (session.name && !document.hidden) loadActivity().then(showSession); }, 300000);
setInterval(tickElapsed, 1000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && resume) resume();
});
Promise.all(["13px Overpass", "12px Overpass Mono"].map((font) => document.fonts.load(font))).catch(() => {}).then(loadSession).then(loadTokens).then(showSession).then(route); // a graph measures its labels in it
