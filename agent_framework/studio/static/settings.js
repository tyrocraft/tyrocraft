"use strict";
// Settings page (#/settings): your preferences, kept in this browser, and the
// project settings, kept in studio.json on the server (GET/PUT api/settings).
// Uses el, fill, show and icon from app.js (loaded after this file, called later).

const PREFS_KEY = "workflow-studio.prefs";
const PREF_DEFAULTS = { refreshSeconds: 5, runsLimit: 0, dryRunFirst: false, inboxFilter: "open", notify: false };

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

// A labelled form row; hint below the control
function settingRow(label, control, hint) {
  return el("label", { class: "setting" },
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
  name.addEventListener("change", () => {
    localStorage.setItem(RESPONDER_KEY, name.value.trim());
    const header = document.getElementById("responder");
    if (header) header.value = name.value.trim();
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
  const dryRunFirst = el("input", { type: "checkbox", ...(p.dryRunFirst ? { checked: "" } : {}),
    onchange: () => setPref("dryRunFirst", dryRunFirst.checked) });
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
      choice(p.runsLimit, [[25, "25"], [50, "50"], [100, "100"], [0, "All"]], (v) => setPref("runsLimit", Number(v)))),
    settingRow("Inbox opens on",
      choice(p.inboxFilter, Object.entries(INBOX_FILTERS).map(([k, { label }]) => [k, label]),
        (v) => setPref("inboxFilter", v))),
    el("label", { class: "setting check" }, dryRunFirst, "Offer a dry run first on workflow pages"),
    el("label", { class: "setting check" }, notify, "Notify me of new Inbox items", notifyHint));
}

const PROJECT_FIELDS = [
  { group: "Storage", name: "store", browse: "file", label: "Status store", hint: "Where runs and Inbox items are kept: a TinyDB .json file, or SQLite (a .sqlite file or sqlite:///path, created if missing). Read at start: a new store applies after a restart." },
  { group: "Storage", name: "assets", label: "Project assets", options: [["", "Files in the directories below"], ["store", "In the status store, versioned"]], hint: "Where your workflows, schemas and prompts live. In the store every save is a new revision; import or export files with agent-framework assets import / export." },
  { group: "Directories", name: "workflows", browse: "dir", label: "Workflows", hint: "Workflow definitions; new workflows are saved here." },
  { group: "Directories", name: "prompts", browse: "dir", label: "Prompt directories", list: true, hint: "One per line, searched in order before the bundled prompts." },
  { group: "Directories", name: "schemas", browse: "dir", label: "Schema directories", list: true, hint: "One per line, searched in order before the bundled schemas." },
  { group: "Directories", name: "mcp", browse: "file", label: "MCP configuration", hint: "mcp.json with the servers runs may use." },
  { group: "Directories", name: "model_registry", browse: "file", label: "Model registry", hint: "The models Build a workflow chooses from." },
  { group: "Model", name: "base_url", label: "Base URL", hint: "OpenAI-compatible endpoint. Without it only dry runs can start." },
  { group: "Model", name: "model", label: "Default model", hint: "For task nodes that choose none." },
  { group: "Model", name: "api_key_env", label: "API key variable", hint: "The environment variable the key is read from. The key itself is never stored." },
];

function projectSection(data) {
  const editable = data.editable;
  const inputs = {};
  const errors = {};
  const message = el("div", {});
  const groups = {};
  for (const field of PROJECT_FIELDS) {
    const value = data.settings[field.name];
    const control = field.options
      ? choice(value === "files" ? "" : value ?? "", field.options, () => {})
      : field.list
      ? el("textarea", { rows: "2", spellcheck: "false", class: "mono" })
      : el("input", { type: "text", spellcheck: "false", class: "mono" });
    if (!field.options) control.value = field.list ? (value || []).join("\n") : value ?? "";
    if (!editable) control.setAttribute(field.options ? "disabled" : "readonly", "");
    inputs[field.name] = control;
    const pick = (chosen) => {
      control.value = field.list ? [...control.value.split("\n").filter((s) => s.trim()), chosen].join("\n") : chosen;
    };
    const start = () => (field.list ? control.value.split("\n").filter(Boolean).pop() : control.value) || "";
    const browseButton = editable && field.browse
      ? el("button", { type: "button", title: field.list ? "Add a folder" : "Choose", onclick: () => openPicker(field, start(), pick) },
        field.list ? "Add…" : "Browse…")
      : null;
    const row = browseButton ? el("div", { class: "path-input" }, control, browseButton) : control;
    errors[field.name] = el("span", { class: "error setting-error" }, data.problems[field.name] || "");
    let hint = field.hint;
    if (data.overridden.includes(field.name)) hint += " Set by a command-line flag for this launch; saving here replaces it.";
    if (field.name === "api_key_env") {
      hint = [hint, " ", data.api_key_set ? badge("succeeded", "set") : badge("unset", "not set"), " ", el("span", {}, "Fine for servers that need no key, such as most local ones.")];
    }
    (groups[field.group] ||= []).push(settingRow(field.label, row, hint), errors[field.name]);
  }
  const save = async () => {
    const body = {};
    for (const field of PROJECT_FIELDS) {
      const raw = inputs[field.name].value;
      body[field.name] = field.list ? raw.split("\n").map((s) => s.trim()).filter(Boolean) : raw.trim() || null;
    }
    for (const span of Object.values(errors)) fill(span);
    fill(message, el("p", { class: "muted" }, "Saving…"));
    const response = await fetch("api/settings", {
      method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    });
    const result = await response.json();
    if (!response.ok) {
      for (const [name, why] of Object.entries(result.errors || {})) if (errors[name]) fill(errors[name], why);
      fill(message, el("p", { class: "error" }, "Not saved: fix the fields marked above."));
      return;
    }
    fill(message, el("p", { class: "muted" }, `Saved to ${result.file}. In effect from the next request.`));
    setTimeout(() => show(...settingsSections(result)), 1200);
  };
  return el("section", { class: "settings-card" },
    el("h3", {}, "Project"),
    el("p", { class: "muted" },
      editable ? ["Shared settings in ", el("code", {}, data.file), ". Relative paths are relative to ",
        el("code", {}, data.root), "."]
        : "Read-only: the studio was started without a settings file."),
    Object.entries(groups).map(([name, rows]) => el("fieldset", { class: "settings-group" }, el("legend", {}, name), rows)),
    editable ? el("div", { class: "create-actions" }, el("button", { class: "primary", onclick: save }, "Save")) : null,
    message);
}

function serverSection(data) {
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

function settingsSections(data) {
  return [el("h2", {}, "Settings"),
    el("div", { class: "settings" }, preferencesSection(), projectSection(data), serverSection(data))];
}

function renderSettings(data) {
  show(...settingsSections(data));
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
    const item = (label, cls, onclick, ondblclick) =>
      el("li", {}, el("button", { type: "button", class: `picker-item ${cls}`, onclick, ...(ondblclick ? { ondblclick } : {}) }, label));
    fill(list,
      current.parent ? item("↑ ..", "up", () => load(current.parent)) : null,
      current.folders.map((name) => item(`📁 ${name}`, "folder", () => load(`${current.path}/${name}`))),
      current.files.map((name) => item(`📄 ${name}`, "file", (event) => {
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
    el("div", { class: "create-actions" }, choose, el("button", { type: "button", onclick: close }, "Cancel")));
  dialog.addEventListener("cancel", close);
  document.body.append(dialog);
  dialog.showModal();
  await load(start);
  if (!current) await load(""); // the start path is gone: begin at the project folder
}
