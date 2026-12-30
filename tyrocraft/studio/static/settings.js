"use strict";
// Settings pages: #/settings, your preferences, kept in this browser, and #/settings/project, the
// project settings, kept in studio.json on the server (GET/PUT api/settings).
// Uses icon from icons.js, and el, fill and show from app.js (loaded after this file, called later).

const LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
const PREFS_KEY = "workflow-studio.prefs";
const PREF_DEFAULTS = { refreshSeconds: 5, runsLimit: 50, dryRunFirst: false, inboxFilter: "open", notify: false, logLevel: "DEBUG", logsLevel: "" };

function prefs() {
  try {
    return { ...PREF_DEFAULTS, ...JSON.parse(localStorage.getItem(PREFS_KEY)) };
  } catch {
    return { ...PREF_DEFAULTS };
  }
}

function setPref(name, value) {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify({ ...prefs(), [name]: value })); } catch { /* storage off */ }
}

// Which finished runs the Inbox lists: {failed, succeeded}, each the time up to which they are
// read, or null (off). Failed ones are on from the first visit; earlier runs are never listed.
function finishedSeen() {
  const key = groupKey("finishedSeen"); // each group has runs of its own
  if (!prefs()[key]) setPref(key, { failed: new Date().toISOString(), succeeded: null });
  return prefs()[key] ?? { failed: null, succeeded: null }; // storage off
}

// A labelled form row; hint below the control
// tag: "div" for a control with labels and buttons of its own
function settingRow(label, control, hint, tag = "label") {
  return el(tag, { class: "setting" },
    el("span", { class: "setting-label" }, label),
    control,
    hint ? el("span", { class: "muted setting-hint" }, hint) : null);
}

function choice(value, options, onchange) {
  const select = el("select", { onchange: () => onchange(select.value) },
    options.map(([v, text]) => el("option", { value: String(v), ...(String(v) === String(value) ? { selected: "" } : {}) }, text)));
  return select;
}

function preferencesSection() {
  const p = prefs();
  const name = el("input", { type: "text", autocomplete: "name", placeholder: "e.g. Ada" });
  name.value = responder();
  if (session.name) name.disabled = true; // the login says who it is
  name.addEventListener("change", () => {
    localStorage.setItem(RESPONDER_KEY, name.value.trim());
  });
  const notify = el("input", { type: "checkbox", ...(p.notify ? { checked: "" } : {}) });
  const notifyHint = el("span", {});
  notify.addEventListener("change", async () => {
    if (notify.checked && "Notification" in window && Notification.permission !== "granted") {
      if ((await Notification.requestPermission()) !== "granted") {
        notify.checked = false;
        fill(notifyHint, "The browser refused notifications for this page.");
      }
    }
    setPref("notify", notify.checked);
  });
  const claims = el("input", { type: "checkbox", ...(session.claim_requests ? { checked: "" } : {}), onchange: async () => {
    try { await sendSession("PUT", { claim_requests: claims.checked }); } catch (error) { claims.checked = !claims.checked; fill(claimsHint, ` ${error.message}`); }
  } });
  const claimsHint = el("span", { class: "error" });
  const dryRunFirst = el("input", { type: "checkbox", ...(p.dryRunFirst ? { checked: "" } : {}),
    onchange: () => setPref("dryRunFirst", dryRunFirst.checked) });
  // Switched on, it lists the runs that finish from now on
  const listFinished = (group) => {
    const box = el("input", { type: "checkbox", ...(finishedSeen()[group] ? { checked: "" } : {}),
      onchange: () => setPref(groupKey("finishedSeen"), { ...finishedSeen(), [group]: box.checked ? new Date().toISOString() : null }) });
    return el("label", { class: "setting check" }, box, `List ${group === "failed" ? "failed" : "successful"} runs in the Inbox`);
  };
  return el("section", { class: "settings-card" },
    el("h3", {}, "You"),
    el("p", { class: "muted" }, "Kept in this browser only."),
    settingRow("Your name", name, "Recorded with what you claim, answer or cancel."),
    settingRow("Theme",
      choice(document.documentElement.dataset.themeChoice || "system",
        [["system", "System"], ["light", "Light"], ["dark", "Dark"]], (v) => window.studioTheme?.set(v))),
    settingRow("Refresh lists every",
      choice(p.refreshSeconds, [[2, "2 s"], [5, "5 s"], [10, "10 s"], [30, "30 s"], [60, "1 min"]],
        (v) => setPref("refreshSeconds", Number(v)))),
    settingRow("Runs per page",
      choice(p.runsLimit, [[25, "25"], [50, "50"], [100, "100"], [200, "200"]], (v) => setPref("runsLimit", Number(v)))),
    settingRow("Inbox opens on",
      choice(p.inboxFilter, Object.entries(INBOX_FILTERS).map(([k, { label }]) => [k, label]),
        (v) => setPref("inboxFilter", v))),
    el("label", { class: "setting check" }, dryRunFirst, "Offer a dry run first on workflow pages"),
    session.name ? el("label", { class: "setting check" }, claims, "Claim the requests of runs I start (kept with your user)", claimsHint) : null,
    listFinished("failed"),
    listFinished("succeeded"),
    el("label", { class: "setting check" }, notify, "Notify me of new Inbox items", notifyHint));
}

// The MCP servers with their tools (GET api/mcp-servers), each with a switch. Its .off is a Set
// of what is off, as the setting mcp_disabled has it: "<server>" and "<server>/<tool>"; its
// .unattended one of the tools that tool nodes call without asking (unattended_tools)
function mcpSwitches(disabled, unattended, editable, mayApprove) {
  const asks = mayDo("creator");
  const list = el("div", { class: "mcp-servers" }, el("span", { class: "muted" }, asks ? "Asking the servers…" : needsRole("creator")));
  list.off = new Set(disabled);
  list.unattended = new Set(unattended);
  const unattendedSwitch = (name) => {
    const box = el("input", { type: "checkbox", "data-unattended": name,
      ...(list.unattended.has(name) ? { checked: "" } : {}), ...(mayApprove ? {} : { disabled: "" }),
      onchange: () => list.unattended[box.checked ? "add" : "delete"](name) });
    return el("label", { class: "setting check unattended" }, box,
      el("span", { class: "muted small" }, "Run without approval in tool steps (a model's calls still ask)"));
  };
  const toggle = (name, label, onchange = () => {}) => {
    const box = el("input", { type: "checkbox", "data-name": name,
      ...(list.off.has(name) ? {} : { checked: "" }), ...(editable ? {} : { disabled: "" }),
      onchange: () => { list.off[box.checked ? "delete" : "add"](name); onchange(); } });
    return el("label", { class: "setting check" }, box, label);
  };
  const serverItem = (server) => {
    const summary = el("summary", {});
    const count = () => {
      const on = server.tools.filter((t) => !list.off.has(`${server.server}/${t.tool}`)).length;
      fill(summary, `${on} of ${server.tools.length} tools on`);
    };
    count();
    return el("div", { class: "mcp-server" },
      toggle(server.server, [el("code", {}, server.server), " ",
        el("span", { class: "muted small" }, server.source === "bundled" ? "bundled" : "yours",
          server.builder ? "" : " · not offered to the workflow builder",
          ` · a call may take ${server.timeout_seconds} s`)]),
      server.error ? el("p", { class: "error small" }, server.error) : null,
      !server.enabled ? el("p", { class: "muted small" }, "Off. Switch it on and save to see its tools.") : null,
      server.tools.length ? el("details", {}, summary, server.tools.map((tool) =>
        [toggle(`${server.server}/${tool.tool}`, el("span", {}, el("code", {}, tool.tool), " ",
          el("span", { class: "muted small" }, tool.description.split("\n")[0], tool.side_effects ? " Needs approval." : tool.classified ? "" : " Runs without approval: neither mcp.json nor the server says whether it changes anything.")), count),
        tool.side_effects ? unattendedSwitch(`${server.server}/${tool.tool}`) : null])) : null);
  };
  if (asks) fetchJson("api/mcp-servers").then((result) => fill(list,
    result.error ? el("span", { class: "error" }, result.error) : null,
    result.servers.map(serverItem),
    result.error || result.servers.length ? null : el("span", { class: "muted" }, "No servers.")))
    .catch((error) => fill(list, el("span", { class: "error" }, error.message)));
  return list;
}

// The workflows the workflow builder may use as steps (GET api/builder-workflows), each with a
// switch; one that can't be offered says why. Its .chosen is the setting builder_workflows
function workflowSwitches(chosen, editable) {
  const list = el("div", { class: "workflow-switches" }, el("span", { class: "muted" }, "Checking the workflows…"));
  list.chosen = new Set(chosen);
  const item = ({ file, workflow_name, problem }) => {
    // One that is on can always be switched off
    const locked = !editable || (problem && !list.chosen.has(file));
    const box = el("input", { type: "checkbox", "data-workflow": file,
      ...(list.chosen.has(file) ? { checked: "" } : {}), ...(locked ? { disabled: "" } : {}),
      onchange: () => list.chosen[box.checked ? "add" : "delete"](file) });
    return el("div", { class: "workflow-switch" },
      el("label", { class: "setting check" }, box, el("span", {}, workflow_name ?? file, " ", el("code", { class: "muted small" }, file))),
      problem ? el("p", { class: `${list.chosen.has(file) ? "error" : "muted"} small` }, `Can't be offered: ${problem}`) : null);
  };
  fetchJson("api/builder-workflows").then(({ workflows }) => fill(list,
    workflows.length ? workflows.map(item) : el("span", { class: "muted" }, "No workflows.")))
    .catch((error) => fill(list, el("span", { class: "error" }, error.message)));
  return list;
}

// How many questions the extra checks would add a week (GET api/extra-checks), as the two numbers
// on the page say
function extraChecksEstimate(share, most) {
  const box = el("div", { class: "setting-estimate muted", role: "status" });
  const about = (n) => n < 1 ? "less than 1" : `about ${Math.round(n)}`;
  fetchJson("api/extra-checks").then(({ days, cases_per_week: cases, steps }) => {
    const text = el("p", {});
    const show = () => {
      const percent = share.disabled ? 0 : Number(share.value);
      const limit = Number(most.value || most.placeholder);
      const wanted = cases * percent / 100;
      const usable = (share.disabled || (Number.isInteger(percent) && percent >= 1 && percent <= 100)) && Number.isInteger(limit) && limit >= 1;
      fill(text, !usable ? "" : !steps.length ? `In the last ${days} days, no step had cases that these checks could pick from.`
        : !percent ? `Off. In the last ${days} days, there were ${about(cases)} cases a week to pick from.`
        : wanted > limit ? `At ${percent}%: ${about(wanted)} more questions a week, but at most ${limit}, going by the last ${days} days.`
        : `At ${percent}%: ${about(wanted)} more question${wanted < 1.5 ? "" : "s"} a week, going by the last ${days} days.`);
    };
    share.addEventListener("input", show);
    most.addEventListener("input", show);
    show();
    fill(box, text, steps.length ? el("details", {}, el("summary", {}, `From ${steps.length} step${steps.length === 1 ? "" : "s"}`),
      el("ul", {}, steps.map((s) => el("li", {}, `${s.workflow_name ?? s.workflow_id}: `, el("code", {}, s.node_id), `, ${about(s.cases_per_week)} case${s.cases_per_week < 1.5 ? "" : "s"} a week`)))) : null);
  }).catch((error) => fill(box, el("span", { class: "error" }, error.message)));
  return box;
}

// off: a number that can be off, with a switch; what to show then if it never had a value. The
// names are SWITCHABLE_SETTINGS of project_settings.py (test_studio_settings.py compares them)
// most: its largest value
// switches: the control is workflowSwitches
// estimate: extraChecksEstimate follows the row
// servers: the control is mcpSwitches, which also has the setting that servers names
const PROJECT_FIELDS = [
  { group: "Storage", name: "store", browse: "file", label: "Status store", hint: "Where runs and Inbox items are kept: a SQLite file (or sqlite:///path), or a TinyDB file if a new one ends in .json; created if missing. Use one per project: projects that share one mix the lessons and numbers of workflows with the same ID. Read at start: a new store applies after a restart." },
  { group: "Storage", name: "assets", label: "Project assets", options: [["", "Files in the directories below"], ["store", "In the status store, versioned"]], hint: "Where your workflows, schemas and prompts live. Copy them between files and a store with tyrocraft assets import / export." },
  { group: "Directories", name: "workflows", browse: "dir", label: "Workflows", hint: "Workflow definitions; new workflows are saved here." },
  { group: "Directories", name: "prompts", browse: "dir", label: "Prompt directories", list: true, hint: "One per line, searched in order before the bundled prompts." },
  { group: "Directories", name: "schemas", browse: "dir", label: "Schema directories", list: true, hint: "One per line, searched in order before the bundled schemas." },
  { group: "Directories", name: "mcp", browse: "file", label: "MCP configuration", hint: "mcp.json with the servers runs may use, beside the bundled ones." },
  { group: "MCP servers", name: "mcp_server", label: "Serve at /mcp", options: [["", "On"], ["off", "Off"]], hint: "Offers this Studio to AI assistants and to the workflows that improve others: they can read and run workflows, and propose lessons and changes for a person to decide on. Applies at once." },
  { group: "MCP servers", name: "mcp_tools", list: true, label: "Tools it offers", hint: "One per line: run, author, improve, and read-only to leave out what changes something. Empty: all. Not a login; the scheduled improvement keeps all." },
  { group: "MCP servers", name: "mcp_workflows", list: true, label: "Workflows as its tools", hint: "One file per line, as the workflow list shows it: an AI assistant can call each directly, with its input as arguments." },
  { group: "MCP servers", name: "mcp_disabled", servers: { name: "unattended_tools" }, label: "Tools for workflows", hint: "What is off can't be used by any workflow, and the workflow builder doesn't choose it. A workflow that names it doesn't start." },
  { group: "Workflow builder", name: "builder_workflows", switches: true, label: "Workflows as steps", hint: "What is on, the workflow builder may use as a step of a new workflow, instead of building the step anew. Its name and description tell the builder what it is for." },
  { group: "Workflow builder", name: "max_builder_workflows", number: true, placeholder: "100", label: "At most", hint: "The most workflows to offer. Each one makes the request to the model longer: lower it for a small model." },
  { group: "Directories", name: "model_registry", browse: "file", label: "Model registry", hint: "The models the workflow builder (Clarify and build a workflow) chooses from." },
  { group: "Model", name: "base_url", label: "Base URL", hint: "OpenAI-compatible endpoint. Without it only dry runs can start." },
  { group: "Model", name: "model", label: "Default model", models: true, hint: "For task steps that choose none. Choose one the model registry or the server at the saved base URL lists, or type its ID." },
  { group: "Runs", name: "runs_of_others", label: "Runs of others", options: [["", "Act on them, as the role allows"], ["view", "See them, but don't act"], ["hidden", "Don't see them"]], hint: "What viewers and runners may do with runs that others started; creators and admins may always act. If somebody else should approve a step, that takes a creator or admin then. Don't see them is a filter within one store: what has to be strictly apart belongs in a group of its own. Applies at once, also to earlier runs." },
  { group: "Runs", name: "log_level", label: "Log level", options: [["", "Default (INFO and above)"], ...LOG_LEVELS.map((l) => [l, `${l} and above`]), ["OFF", "Don't store logs"]], hint: "What the Studio and workers log from this level up is stored, and shown in their terminal; each run's page has its part. Libraries log warnings and errors only, except at DEBUG. A separate worker reads this when it starts." },
  { group: "Advanced", name: "log_retention_days", number: true, placeholder: "30", label: "Log retention (days)", hint: "Stored log records older than this are deleted, also those of runs still going." },
  { group: "Advanced", name: "event_retention_days", number: true, placeholder: "30", label: "Event retention (days)", hint: "The event log (live updates, runs events) drops events older than this, except those of runs still going." },
  { group: "Runs", name: "max_jobs", number: true, off: "no limit", label: "Runs at a time", hint: "The most runs a worker executes at a time; the others stay queued. Runs waiting for a person don't count. Lower it if a local model server gets too many requests. Applies at once to the Studio's own worker; a separate worker reads it when it starts, unless it has --max-jobs." },
  { group: "Timeouts", name: "workflow_timeout_seconds", number: true, placeholder: "1800", label: "Workflow default (s)", hint: "For workflows that set no timeout. Covers the whole run, e.g. all turns of a conversation; time spent waiting for a person doesn't count." },
  { group: "Timeouts", name: "node_timeout_seconds", number: true, off: "no limit", label: "Task step default (s)", hint: "For task steps (LLM steps) that set no timeout: how long each attempt may take." },
  { group: "Advanced", name: "workflow_timeout_override_seconds", number: true, off: "off", label: "Workflow override (s)", hint: "Replaces the timeout of every workflow, prebuilt ones included. Off: each keeps its own." },
  { group: "Advanced", name: "node_timeout_override_seconds", number: true, off: "off", label: "Task step override (s)", hint: "Replaces the timeout of every task step. With a slow local model, raise it so the workflow builder's 60 to 180 s steps can finish." },
  { group: "Token limits", name: "default_max_tokens", number: true, placeholder: "server decides", label: "Per request default", hint: "max_tokens of task steps (LLM steps) that end up with none: how long an answer may be, a reasoning model's thinking included." },
  { group: "Token limits", name: "default_token_budget", number: true, off: "no limit", label: "Per run default", hint: "Token budget of workflows that set no number (a label such as \"tight\" isn't one): what all LLM steps of a run may use together. A run that uses it up fails." },
  { group: "Advanced", name: "max_tokens_override", number: true, off: "off", label: "Per request override", hint: "Replaces max_tokens of every task step, prebuilt workflows included. With a local reasoning model, raise it so its thinking doesn't cut off the answer. Lowered to the model's output limit where the model registry or the server gives one." },
  { group: "Advanced", name: "token_budget_override", number: true, off: "off", label: "Per run override", hint: "Replaces the token budget of every workflow. Each sub-workflow is a run with its own budget." },
  { group: "Advanced", name: "checkpoint_retention_days", number: true, placeholder: "30", label: "Resumable for (days)", hint: "A failed, cancelled or abandoned run can be resumed this long: then its checkpoints are deleted." },
  { group: "Analytics", name: "analytics_last_runs", number: true, placeholder: "50", label: "Baseline runs", hint: "A run's page compares it with the workflow's last N finished runs (all versions; dry, cancelled and running runs don't count)." },
  // Placeholders are the defaults of project_settings.py (test_studio_settings.py compares them)
  { group: "Recommendations", name: "degradation_delta", number: true, placeholder: "10", label: "Difference (percentage points)", hint: "How much a failure or first-pass rate must differ. For a trend (↑ or ↓): between the newest 10 runs and the earlier ones. For a recommendation: between two models, versions or prompts, for example." },
  { group: "Recommendations", name: "degradation_min_executions", number: true, placeholder: "10", label: "Executions to compare", hint: "How many executions (runs, for the workflow) each side of such a comparison needs, or how many must have got the same error, of a model's answer or a tool." },
  { group: "Recommendations", name: "recommendation_certainty", number: true, placeholder: "95", label: "Certainty (%, up to 99)", hint: "How certain it must be that a difference between two models, versions or prompts, for example, or with and without lessons isn't chance. Higher: fewer false alarms, but it takes more runs to notice a real difference. Not for trends (↑ or ↓)." },
  { group: "Recommendations", name: "recommendation_error_share", number: true, placeholder: "20", label: "Same error (% of executions)", hint: "From validation errors and failed tool calls: when this percentage of a step's executions got the same error, a change of its prompt or schema, or of what a tool step does then, is recommended." },
  { group: "Recommendations", name: "recommendation_limit_cases", number: true, placeholder: "10", label: "Decisions to stop asking", hint: "From people's decisions: when a step asks a person about amounts over 100, for example, and nearly all up to 150 are approved, 150 is recommended as the new limit. It needs this many decisions. So does the recommendation to stop asking about a category, such as travel." },
  { group: "Recommendations", name: "recommendation_limit_share", number: true, placeholder: "90", label: "Approved (% of decisions)", hint: "From people's decisions: the percentage of these decisions that must be approvals, the first answer of the request. One with an edit or a note doesn't count as an approval, and decisions by timeout don't count at all." },
  { group: "Recommendations", name: "recommendation_check_share", number: true, placeholder: "20", label: "Random checks (% of cases)", hint: "From people's decisions: when you apply a recommendation that spares people cases (a new limit, a category that nobody is asked about, or rejecting without asking), this percentage of them still goes to a person, so that a mistake is noticed. It applies to changes from now on; a workflow keeps the share it has." },
  { group: "Recommendations", name: "recommendation_extra_check_share", number: true, off: "off", label: "Extra checks (% of other cases)", hint: "From people's decisions: nobody is asked about amounts up to a limit of 100, for example, so nobody notices if it should be 70. This percentage of these cases goes to a person all the same, picked at random, in all workflows from their next run. If people often don't approve them, a stricter limit is recommended. The run waits for the answer.", most: 100 },
  { group: "Recommendations", name: "recommendation_extra_checks_per_week", number: true, placeholder: "10", label: "Extra checks a week (at most)", hint: "The most of these extra questions in seven days, in all workflows together.", estimate: true },
  { group: "Recommendations", name: "recommendation_reason_cases", number: true, placeholder: "10", label: "Rejections for the same reason", hint: "From people's decisions: when people reject for the same reason, such as a missing receipt, this many times, it is recommended to check that before a person is asked. Also how many rejections it takes to suggest a list of reasons." },
  { group: "Recommendations", name: "recommendation_reason_share", number: true, placeholder: "20", label: "Same reason (% of decisions)", hint: "From people's decisions: the percentage of all decisions at the step that these rejections must be." },
  { group: "Recommendations", name: "hold_back_decisions", number: true, placeholder: "10", label: "Hold back after (decisions)", hint: "When people declined nearly all of the last N suggestions of one kind from the same source in a workflow, its next ones are kept but not shown in the Inbox. The workflow's analytics page says so and can show them again. People's own suggestions are always shown." },
  { group: "Recommendations", name: "hold_back_below", number: true, placeholder: "10", label: "Hold back below (% accepted)", hint: "Hold back when less than this percentage of them was accepted." },
  { group: "Users", name: "max_token_days", number: true, off: "no limit", label: "Tokens are valid for (days, at most)", hint: "For new personal tokens, in all groups. When on, none can be made that never expires. Those that exist keep their end: revoke what is too long." },
  { group: "Model", name: "api_key_env", label: "API key variable", hint: "The environment variable the key is read from. The key itself is never stored." },
];

// The fields Project assets "In the status store" leaves unused (kept for switching back)
const ASSET_DIRECTORY_FIELDS = ["workflows", "prompts", "schemas"];

// The scheme and host of an address, which decide who gets the API key
function serverOf(url) {
  try { return new URL(url).origin; } catch { return url; }
}

// Whether the project's settings on the page differ from what is saved (route() asks before it leaves them)
let unsavedSettings = () => false;
window.addEventListener("beforeunload", (event) => { if (unsavedSettings()) event.preventDefault(); });

function projectSection(data) {
  const editable = data.editable;
  const inputs = {};
  const browseButtons = {};
  const rows = {};
  const notes = {};  // explanations that follow the choices made on the page
  const errors = {};
  const boxes = {};  // the switches of the numbers that can be off
  const message = el("div", {});
  const groups = {};
  const wholeNumber = (field) => {
    const number = Number(inputs[field.name].value);
    return Number.isSafeInteger(number) && number >= 1 && number <= (field.most ?? Infinity) ? number : null;
  };
  const inStoreAlready = data.settings.assets === "store";
  for (const listed of PROJECT_FIELDS) {
    // The store keeps the MCP configuration itself, not where it is
    const field = listed.name === "mcp" && inStoreAlready
      ? { ...listed, browse: null, text: true, hint: "The servers runs may use, beside the bundled ones, as in mcp.json. Write secrets as ${VARIABLE}. The path of a file on the server is read once, when you save." } : listed;
    const value = data.settings[field.name];
    const locked = data.locked.includes(field.name);
    const control = field.servers
      ? mcpSwitches(value || [], data.settings[field.servers.name] || [], editable, editable && !data.locked.includes(field.servers.name))
      : field.switches
      ? workflowSwitches(value || [], editable)
      : field.options
      ? choice(value === "files" || value === "on" || value === "act" ? "" : value ?? "", field.options, () => {})
      : field.text
      ? el("textarea", { rows: "6", spellcheck: "false", class: "mono" })
      : field.list
      ? el("textarea", { rows: "2", spellcheck: "false", class: "mono" })
      : field.number
      ? el("input", { type: "number", min: "1", ...(field.most ? { max: String(field.most) } : {}), step: "1", placeholder: field.placeholder ?? "", class: "mono" })
      : el("input", { type: "text", spellcheck: "false", class: "mono" });
    if (!field.options && !field.servers && !field.switches) control.value = field.list ? (value || []).join("\n") : value ?? "";
    if ((!editable || locked) && !field.servers && !field.switches) control.setAttribute(field.options ? "disabled" : "readonly", "");
    inputs[field.name] = control;
    let switched = null;
    if (field.off) {
      const placeholder = () => { control.placeholder = boxes[field.name].checked ? "" : field.off; };
      switched = switchedNumber(field.label, control, Boolean(value), (on) => {
        placeholder();
        // What can't be a value isn't shown as the last one
        if (!on && !wholeNumber(field)) control.value = data.settings[field.name] || data.settings.switched_off[field.name] || "";
        control.dispatchEvent(new Event("input", { bubbles: true })); // for the estimate
      });
      boxes[field.name] = switched.box;
      if (!value) control.value = data.settings.switched_off[field.name] ?? "";
      if (!editable || locked) switched.box.disabled = true;
      placeholder();
    }
    const pick = (chosen) => {
      control.value = field.list ? [...control.value.split("\n").filter((s) => s.trim()), chosen].join("\n") : chosen;
      control.dispatchEvent(new Event("input", { bubbles: true })); // as if it were typed
    };
    const start = () => (field.list ? control.value.split("\n").filter(Boolean).pop() : control.value) || "";
    const browseButton = editable && !locked && field.browse
      ? el("button", { type: "button", title: field.list ? "Add a folder" : "Choose", onclick: () => openPicker(field, start(), pick) },
        field.list ? "Add…" : "Browse…")
      : null;
    browseButtons[field.name] = browseButton;
    const picker = field.models ? modelPicker(control, (listed) => el("span", { class: listed.discovery_error ? "error" : "muted" }, " ",
      listed.discovery_error ?? `${listed.models.length} listed${listed.discovered_from ? ` (server: ${listed.discovered_from})` : ""}.`)) : null;
    const row = browseButton ? el("div", { class: "path-input" }, control, browseButton)
      : picker ? el("div", { class: "path-input" }, picker.select, control, editable ? picker.refresh : null)
      : switched ? switched.row
      : control;
    errors[field.name] = el("span", { class: "error setting-error" }, data.problems[field.name] || "");
    let hint = field.hint;
    if (data.overridden.includes(field.name)) hint += " Set by a command-line flag for this launch; saving here replaces it.";
    if (data.warnings[field.name]) hint += ` Warning: ${data.warnings[field.name]}`;
    if (field.name === "base_url" && data.api_key_withheld) hint += " This server doesn't get the API key yet: save again and confirm it, or restart the Studio.";
    if (picker) hint = [hint, picker.status];
    if (field.name === "api_key_env") {
      hint = [hint, " ", data.api_key_set ? badge("succeeded", "set") : badge("unset", "not set"), " ", el("span", {}, "Fine for servers that need no key, such as most local ones.")];
    }
    if (field.name === "store" || field.name === "assets" || ASSET_DIRECTORY_FIELDS.includes(field.name)) {
      notes[field.name] = el("span", { class: "setting-note" });
      hint = [hint, notes[field.name]];
    }
    rows[field.name] = settingRow(field.label, row, hint, field.servers || field.switches || field.off ? "div" : "label");
    if (locked && editable) rows[field.name].hidden = true; // not theirs to see or change
    else (groups[field.group] ||= []).push(rows[field.name], errors[field.name]);
    if (field.estimate) groups[field.group].push(extraChecksEstimate(inputs.recommendation_extra_check_share, control));
    if (field.servers) {
      const { name } = field.servers;
      errors[name] = el("span", { class: "error setting-error" }, data.problems[name] || "");
      groups[field.group].push(errors[name]);
    }
  }
  const fromStore = data.settings.assets === "store";
  const postJSON = async (url, body) => {
    const response = await fetch(url, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    });
    return [response.ok, await response.json()];
  };
  const showError = (target, result) => fill(target, el("span", { class: "error" }, " ",
    [result.error, ...Object.values(result.errors || {})].join(": ")));
  // Copies everything in the store in use to the new one in the form (POST api/store/copy)
  const storeResult = el("span", {});
  const copyStore = async () => {
    const target = inputs.store.value.trim();
    const [planned, plan] = await postJSON("api/store/copy", { target, dry_run: true });
    if (!planned) return showError(storeResult, plan);
    const total = Object.values(plan.copied).reduce((a, b) => a + b, 0);
    if (!total) return fill(storeResult, el("span", { class: "muted" }, " Nothing to copy: the store in use is empty."));
    const lines = Object.entries(plan.copied).map(([collection, n]) => `${n} ${collection}`).join("\n");
    if (!confirm(`Copy all ${total} documents from\n${plan.source}\nto\n${plan.target}?\n\n${lines}\n\nThe store in use is left as it is.`)) return;
    const [done, result] = await postJSON("api/store/copy", { target });
    if (!done) return showError(storeResult, result);
    fill(storeResult, el("span", { class: "muted" }, ` Copied ${total} documents. Save, then restart the studio to use the new store.`));
  };
  const storeButton = el("button", { type: "button", onclick: copyStore }, "Copy all data to the new store");
  inputs.store.addEventListener("input", () => fill(storeResult));
  // Copies the assets between the store and the folders in the form (POST api/assets/copy):
  // a dry run first, for the confirmation, then the copy itself
  const copyResult = el("span", {});
  const copyAssets = async () => {
    const direction = inputs.assets.value === "store" ? "import" : "export";
    const body = { direction, author: responder() || null };
    for (const name of ASSET_DIRECTORY_FIELDS) {
      body[name] = inputs[name].value.split("\n").map((s) => s.trim()).filter(Boolean);
    }
    const post = (extra) => postJSON("api/assets/copy", { ...body, ...extra });
    const failed = (result) => showError(copyResult, result);
    const [planned, plan] = await post({ dry_run: true });
    if (!planned) return failed(plan);
    const total = Object.values(plan.copied).reduce((a, b) => a + b, 0);
    if (!total) return fill(copyResult, el("span", { class: "muted" }, " Nothing to copy."));
    const counts = Object.entries(plan.copied).filter(([, n]) => n)
      .map(([kind, n]) => `${n} ${kind}${n === 1 ? "" : "s"}`).join(", ");
    let question = direction === "export"
      ? `Copy ${counts} from the store into:\n${Object.values(plan.folders).map((f) => f[0]).join("\n")}`
      : `Copy ${counts} from:\n${Object.values(plan.folders).flat().join("\n")}\ninto the store? Changed files add a revision, nothing is lost.`;
    if (plan.replaced.length) question += `\n\nThese files will be overwritten:\n${plan.replaced.join("\n")}`;
    if (!confirm(question)) return;
    const [done, result] = await post({});
    if (!done) return failed(result);
    fill(copyResult, el("span", { class: "muted" }, ` Copied ${counts}.`));
  };
  const copyButton = el("button", { type: "button", onclick: copyAssets });
  const explain = () => {
    const store = inputs.store.value.trim();
    fill(notes.store, store && store !== (data.settings.store ?? "")
      ? [" ", el("strong", {}, "Runs, Inbox items, logs and stored assets are not moved by saving."),
        editable ? [" Copy them first; the new store must be empty or new:",
          el("span", { class: "setting-copy" }, storeButton, storeResult)] : null]
      : null);
    const inStore = inputs.assets.value === "store";
    for (const name of ASSET_DIRECTORY_FIELDS) {
      rows[name].classList.toggle("unused", inStore);
      if (editable) {
        inputs[name].disabled = inStore;
        if (browseButtons[name]) browseButtons[name].disabled = inStore;
      }
      const empty = !inputs[name].value.trim();
      fill(notes[name], inStore
        ? [" ", el("strong", {}, "Not used while assets are in the store;"), " kept for switching back."]
        : fromStore && empty
        ? [" Empty: ", el("code", {}, name), " beside the settings file, created when you save."]
        : null);
    }
    const switching = editable && inStore !== fromStore;
    copyButton.textContent = inStore ? "Copy the folders' files into the store" : "Copy stored assets into these folders";
    if (!switching) fill(copyResult);
    const copy = switching ? [" ", el("span", { class: "setting-copy" }, copyButton, copyResult)] : null;
    fill(notes.assets, inStore
      ? [" ", el("strong", {}, "Kept in the status store"), ` (${data.store}): every save is a new revision, and earlier ones stay readable. The directories below are not used.`,
        switching ? " Your files are not in the store yet:" : null, copy]
      : fromStore
      ? [" ", el("strong", {}, "Assets saved in the store stay there."), " Copy them into the folders below to keep working with them as files:", copy]
      : null);
  };
  for (const name of ["store", "assets", ...ASSET_DIRECTORY_FIELDS]) {
    inputs[name].addEventListener(inputs[name].tagName === "SELECT" ? "change" : "input", explain);
  }
  explain();
  const collect = () => {
    const body = { switched_off: {} };
    for (const field of PROJECT_FIELDS) {
      if (data.locked.includes(field.name)) continue;
      if (field.servers) {
        body[field.name] = [...inputs[field.name].off];
        if (!data.locked.includes(field.servers.name)) body[field.servers.name] = [...inputs[field.name].unattended];
        continue;
      }
      if (field.switches) {
        body[field.name] = [...inputs[field.name].chosen];
        continue;
      }
      if (field.off) {
        const number = wholeNumber(field);
        const on = boxes[field.name].checked;
        body[field.name] = on ? number ?? "" : null; // "": save() asks for a number
        if (!on && number) body.switched_off[field.name] = number;
        continue;
      }
      const raw = inputs[field.name].value;
      body[field.name] = field.list ? raw.split("\n").map((s) => s.trim()).filter(Boolean)
        : field.number ? (raw.trim() ? Number(raw) : null)
        : raw.trim() || null;
    }
    return body;
  };
  let redraw = null;
  const save = async () => {
    const body = collect();
    for (const span of Object.values(errors)) fill(span);
    const missing = PROJECT_FIELDS.filter((field) => body[field.name] === "");
    if (missing.length) {
      for (const field of missing) {
        fill(errors[field.name], `Enter a whole number from 1${field.most ? ` to ${field.most}` : ""}, or switch it off.`);
        inputs[field.name].closest("details")?.setAttribute("open", "");
      }
      return fill(message, el("p", { class: "error" }, "Not saved: fix the fields marked above."));
    }
    // The API key goes to a new server only when a super admin says so
    const newServer = body.base_url && (data.api_key_withheld || serverOf(body.base_url) !== serverOf(data.settings.base_url));
    const sendKey = newServer && data.api_key_set && !data.locked.includes("base_url")
      && confirm(`Send the API key in ${data.settings.api_key_env} to ${serverOf(body.base_url)}?\n\nWithout it, the address is saved, but the server gets no key until the Studio is restarted.`);
    clearTimeout(redraw); // of an earlier save: it would show what that one stored
    fill(message, el("p", { class: "muted" }, "Saving…"));
    const response = await fetch(`api/settings?replaces=${data.version}${sendKey ? "&send_key=1" : ""}`, {
      method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    });
    const result = await response.json();
    if (!response.ok) {
      for (const [name, why] of Object.entries(result.errors || {})) if (errors[name]) fill(errors[name], why);
      fill(message, el("p", { class: "error" }, result.errors ? "Not saved: fix the fields marked above." : `Not saved: ${result.error}`));
      return;
    }
    saved = JSON.stringify(body);
    data = result;
    showUnsaved();
    forgetModels();  // the base URL may have changed
    forgetTools();
    fill(message, el("p", { class: "muted" }, `Saved${result.settings.assets === "store" ? "" : result.file ? ` to ${result.file}` : ""}. In effect from the next request.`));
    // Drawn anew with what was saved, unless another page is open by then or something was changed
    redraw = setTimeout(() => { if (section.isConnected && !unsavedSettings()) show(...settingsSections(result, true)); }, 1200);
  };
  // The Save bar sticks to the bottom of the window and says when there are unsaved changes
  const dirty = el("span", { class: "muted small", role: "status" });
  const discard = el("button", { type: "button", hidden: "", onclick: () => { unsavedSettings = () => false; route(); } }, "Discard");
  let saved = JSON.stringify(collect());
  unsavedSettings = () => section.isConnected && JSON.stringify(collect()) !== saved;
  const bar = el("div", { class: "create-actions settings-save" }, el("button", { class: "primary", onclick: save }, icon("save"), "Save"), discard, dirty, message);
  const section = el("section", { class: "settings-card" },
    el("h3", {}, "Project"),
    el("p", { class: "muted" },
      editable ? [data.file ? ["Shared settings in ", inStoreAlready ? "the store; what the server needs to start is in " : null, el("code", {}, data.file),
        ". Relative paths are relative to ", el("code", {}, data.root), ". "] : null, "Changes here apply once you save them."]
        : "Read-only: the studio was started without a settings file."),
    Object.entries(groups).filter(([name]) => name !== "Advanced")
      .map(([name, rows]) => el("fieldset", { class: "settings-group" }, el("legend", {}, name), rows)),
    // Rarely changed: folded, unless something in it is wrong
    el("details", { class: "settings-group advanced", ...(groups.Advanced.some((e) => e.matches(".setting-error") && e.textContent) ? { open: "" } : {}) },
      el("summary", {}, "Advanced"), groups.Advanced),
    editable ? bar : message);
  const showUnsaved = () => {
    const changed = unsavedSettings();
    dirty.textContent = changed ? "Unsaved changes" : "";
    discard.hidden = !changed;
    bar.classList.toggle("unsaved", changed);
  };
  for (const kind of ["input", "change"]) {
    section.addEventListener(kind, (event) => {
      if (event.target.closest(".settings-group")) showUnsaved();
    });
  }
  return section;
}

function serverSection(data) {
  if (!data.store) return null; // only super admins see it
  return el("section", { class: "settings-card" },
    el("h3", {}, "Server"),
    el("p", { class: "muted" }, "Set when the studio starts; restart it to change these."),
    el("dl", { class: "settings-facts" },
      el("dt", {}, "Status store"), el("dd", { class: "mono" }, data.store,
        data.store_after_restart !== data.store
          ? el("div", { class: "muted" }, "After a restart: ", el("code", {}, data.store_after_restart))
          : null),
      el("dt", {}, "Settings file"), el("dd", { class: "mono" }, data.file || "none"),
      el("dt", {}, "Address"), el("dd", { class: "mono" }, location.host)));
}

// A side nav of the cards and the Project card's groups (buttons that scroll: the hash is the route)
function settingsSections(data, project) {
  const changes = accessChanges();
  const cards = project ? [projectSection(data), serverSection(data)].filter(Boolean) : [preferencesSection(), ...(session.name ? [rolesSection(), tokensSection(changes), changes.place, ...(session.limited ? [] : [activitySection()])] : [])];
  const anchors = [];
  for (const card of cards) {
    anchors.push([card, card.querySelector("h3")?.textContent || "", false]);
    for (const legend of card.querySelectorAll(".settings-group > :is(legend, summary)")) anchors.push([legend.parentElement, legend.textContent, true]);
  }
  const nav = el("nav", { class: "settings-nav", "aria-label": "Settings sections" },
    anchors.map(([target, label, sub]) => el("button", {
      type: "button", class: sub ? "link sub" : "link",
      onclick: () => { if (target.localName === "details") target.open = true; target.scrollIntoView({ behavior: "smooth", block: "start" }); },
    }, label)));
  const tab = (href, label, on, needs = null) => el("a", { ...(needs ? { needs } : {}), href, class: on ? "tab active" : "tab", ...(on ? { "aria-current": "page" } : {}) }, label);
  return [pageHead(project ? "Project settings" : "Your settings", project ? "Shared by everyone who uses this Studio." : session.name ? "Your preferences, roles and tokens." : "Your preferences, kept in this browser."),
    el("nav", { class: "subtabs", "aria-label": "Settings" }, tab("#/settings", "You", !project), tab("#/settings/project", "Project", project, "admin")),
    el("div", { class: "settings-layout" }, nav, el("div", { class: "settings" }, cards))];
}

function renderSettings(data, project) {
  show(...settingsSections(data, project));
}

// Folder picker: browses the server's disk (GET api/browse), as the studio reads paths there.
// A browser's own file dialog can't be used: it never tells a page the real path.
// Picks a folder (directory fields) or a file (MCP config, model registry); paths inside
// the settings file's folder are returned relative to it.
async function openPicker(field, start, onPick) {
  const wantFile = field.browse === "file";
  const dialog = el("dialog", { class: "picker" });
  const close = () => { dialog.close(); dialog.remove(); };
  const location_ = el("input", { type: "text", class: "mono", spellcheck: "false", "aria-label": "Folder" });
  const list = el("ul", { class: "picker-list" });
  const message = el("p", { class: "error" });
  const choose = el("button", { type: "button", class: "primary" }, wantFile ? "Choose file" : "Choose this folder");
  let current = null;
  let selectedFile = null;
  const pathOf = (name) => (current.relative === null ? `${current.path}/${name}`
    : current.relative === "." ? name : `${current.relative}/${name}`);
  const load = async (path) => {
    const query = new URLSearchParams({ path: path || "", files: wantFile ? "1" : "0" });
    try {
      current = await fetchJson(`api/browse?${query}`);
    } catch (error) {
      fill(message, error.message);
      return;
    }
    fill(message);
    selectedFile = null;
    location_.value = current.path;
    choose.disabled = wantFile;
    const item = (label, kind, onclick, ondblclick) =>
      el("li", {}, el("button", { type: "button", class: `picker-item ${kind}`, onclick, ...(ondblclick ? { ondblclick } : {}) }, icon(kind), label));
    fill(list,
      current.parent ? item("..", "up", () => load(current.parent)) : null,
      current.folders.map((name) => item(name, "folder", () => load(`${current.path}/${name}`))),
      current.files.map((name) => item(name, "file", (event) => {
        for (const b of list.querySelectorAll(".picker-item.selected")) b.classList.remove("selected");
        event.currentTarget.classList.add("selected");
        selectedFile = name;
        choose.disabled = false;
      }, () => { onPick(pathOf(name)); close(); })),
      current.folders.length || current.files.length ? null : el("li", { class: "muted" }, wantFile ? "Empty folder" : "No subfolders"));
  };
  location_.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); load(location_.value); } });
  choose.addEventListener("click", () => {
    if (wantFile && !selectedFile) return;
    onPick(wantFile ? pathOf(selectedFile) : current.relative ?? current.path);
    close();
  });
  dialog.append(
    el("h3", {}, wantFile ? `Choose ${field.label.toLowerCase()}` : `Choose a folder: ${field.label}`),
    el("div", { class: "picker-bar" }, location_,
      el("button", { type: "button", onclick: () => load(location_.value) }, "Go"),
      el("button", { type: "button", onclick: () => load(current?.home) }, "Home")),
    list, message,
    el("div", { class: "create-actions" }, choose, el("button", { type: "button", onclick: close }, icon("close"), "Cancel")));
  dialog.addEventListener("cancel", close);
  document.body.append(dialog);
  dialog.showModal();
  await load(start);
  if (!current) await load(""); // the start path is gone: begin at the project folder
}
