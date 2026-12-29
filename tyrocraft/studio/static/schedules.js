"use strict";
// Workflow Studio: schedules (#/schedules, #/schedules/new, #/schedules/<id>). Lists the schedules (GET api/schedules) and
// creates, changes and deletes them (POST, PUT, DELETE api/schedules[/<id>]); the form's
// hint compares the cron interval with the p95 duration of the workflow's runs
// (GET api/schedules/check). Uses el, fill, show, crumbs, pageHead, linkButton, badge, problems,
// fetchJson, workflowPath and time from app.js, and settingRow from settings.js (loaded after this file, called later).

const OVERLAP_LABELS = { skip: "Skip while the last run is active", allow: "Allow overlapping runs" };

// 90 -> "1.5 min", 86400 -> "1 d"
function interval(seconds) {
  const [unit, size] = [["d", 86400], ["h", 3600], ["min", 60]].find(([, n]) => seconds >= n) ?? ["s", 1];
  return `${Number((seconds / size).toFixed(1))} ${unit}`;
}

// A toggle switch: a checkbox with role="switch"
function toggle(checked, label, onchange, needs = null) {
  return el("input", {
    ...(needs ? { needs } : {}),
    type: "checkbox", role: "switch", class: "toggle", "aria-label": label,
    ...(checked ? { checked: "" } : {}), ...(onchange ? { onchange } : {}),
  });
}

async function sendJson(method, url, body) {
  const response = await fetch(url, {
    method,
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { response, body: await response.json() };
}

function lastRun(schedule) {
  if (!schedule.last_outcome) return el("span", { class: "muted" }, "–");
  const status = { started: "succeeded", skipped: "skipped", failed: "failed", waiting: "waiting" }[schedule.last_outcome];
  return el("span", {},
    badge(status, schedule.last_outcome), " ",
    schedule.last_run_at ? el("span", { title: time(schedule.last_run_at) }, window.studioLib.ago(schedule.last_run_at)) : null,
    schedule.last_run_id && schedule.last_outcome === "started"
      ? el("div", {}, el("a", { href: `#/runs/${encodeURIComponent(schedule.last_run_id)}`, class: "mono" }, "Run"))
      : null,
    schedule.last_error ? el("div", { class: "muted" }, schedule.last_error) : null);
}

async function renderSchedules(data) {
  const workflows = (await fetchJson("api/workflows")).workflows;
  const message = el("div", {});
  const act = async (method, schedule, body) => {
    const { response, body: answer } = await sendJson(method, `api/schedules/${encodeURIComponent(schedule.schedule_id)}`, body);
    if (response.ok) route(); else fill(message, ...problems(answer));
  };
  // Each schedule's workflow as in the other lists: its name in bold, its file below
  const names = new Map(workflows.map((w) => [w.file, w.workflow_name || w.workflow_id]));
  const rows = data.schedules.map((s) => el("tr", {},
    el("td", { class: "workflow-cell" },
      el("div", { class: "run-name" }, el("a", { href: `#/workflows/${workflowPath(s.workflow_file)}` },
        names.get(s.workflow_file) || s.workflow_id || s.workflow_file)),
      el("div", { class: "run-meta mono" }, s.workflow_file.replace(/^prebuilt:/, "")),
      s.bundled ? el("div", { class: "muted" }, "Comes with the Studio") : null),
    el("td", {}, window.studioLib.cronText(s.cron) ?? el("code", { class: "nowrap" }, s.cron),
      el("div", { class: "muted" }, window.studioLib.cronText(s.cron) ? el("code", {}, s.cron) : null, " ", s.timezone)),
    el("td", { "data-label": "Next run" }, s.enabled && s.last_outcome === "waiting" ? "once it can" : s.enabled ? new Date(s.next_run_at).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : el("span", { class: "muted" }, "paused"),
      el("div", { class: "muted", title: OVERLAP_LABELS[s.overlap] || s.overlap }, s.overlap === "skip" ? "skips overlaps" : "may overlap")),
    el("td", { "data-label": "Last run" }, lastRun(s)),
    el("td", {},
      el("label", { class: "toggle-label" },
        toggle(s.enabled, `Enabled: ${s.workflow_file} (${s.cron})`, (event) => act("PUT", s, { enabled: event.target.checked }), "creator"),
        s.enabled ? "On" : el("span", { class: "muted" }, "Off"))),
    el("td", { class: "row-action" }, group("This schedule",
      linkButton(`#/schedules/${encodeURIComponent(s.schedule_id)}`, "Edit", { needs: "creator", iconName: "edit" }),
      el("button", {
        needs: "creator",
        onclick: () => { if (confirm(`Delete the schedule of ${s.workflow_file} (${s.cron})?`)) act("DELETE", s); },
      }, icon("bin"), "Delete")))));
  show(
    pageHead("Schedules",
      "Each schedule runs a workflow with the studio's model whenever its cron expression comes due, " +
      "while the studio is running: runs missed while it was stopped are skipped, except those of the schedules that come with it. Scheduled runs are tagged “scheduled”.",
      linkButton("#/schedules/new", "New schedule", { needs: "creator", primary: true, iconName: "plus" })),
    rows.length
      ? el("div", { class: "table-scroll" }, el("table", { class: "runs" },
        gridColumns([1, 0.5, 0.5, 0.5, 0.5], 1),
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", {}, "Cron"), el("th", {}, "Next run"), el("th", {}, "Last run"),
          el("th", {}, "Enabled"), el("th", {}, el("span", { class: "sr-only" }, "Actions")))),
        el("tbody", {}, rows)))
      : el("p", { class: "empty" }, "No schedules yet: create one to run a workflow every day, hour or week."),
    message);
}

// The page of one schedule's form: a new one (no id) or a change
async function renderSchedule(data, id) {
  const schedule = id === null ? null : data.schedules.find((s) => s.schedule_id === id);
  if (schedule === undefined) throw Object.assign(new Error("There is no such schedule."), { status: 404 });
  const { workflows } = await fetchJson("api/workflows");
  const title = schedule ? "Edit schedule" : "New schedule";
  show(crumbs(["#/schedules", "Schedules"], title),
    pageHead(title, schedule ? schedule.workflow_file : null),
    scheduleForm(workflows, data.timezone, schedule));
}

// Create (no schedule) or edit form
function scheduleForm(workflows, defaultTimezone, schedule) {
  const file = el("select", { "aria-label": "Workflow" }, schedule ? null : el("option", { value: "" }, "Choose a workflow…"), workflows.map((w) => el("option", {
    value: w.file, ...(schedule?.workflow_file === w.file ? { selected: "" } : {}),
    ...(w.valid === false && schedule?.workflow_file !== w.file ? { disabled: "" } : {}),
  }, `${w.workflow_name ? `${w.workflow_name} (${w.file})` : w.file}${w.valid === false ? " – not valid" : ""}`)));
  const cron = el("input", { type: "text", class: "mono", placeholder: "0 9 * * 1-5", "aria-label": "Cron expression", value: schedule?.cron ?? "" });
  // The usual times without cron: they fill in the expression, which is what is stored
  const lib = window.studioLib;
  const first = schedule ? lib.scheduleChoice(schedule.cron) : { every: "day", time: "09:00", day: "1" };
  if (!schedule) cron.value = lib.cronOf(first);
  const select = (label, options, value) => el("select", { "aria-label": label }, options.map(([key, text]) =>
    el("option", { value: key, ...(key === value ? { selected: "" } : {}) }, text)));
  const every = select("How often", [["hour", "Every hour"], ["day", "Every day"], ["weekdays", "Weekdays"], ["week", "Every week"], ["custom", "Custom (cron)"]], first.every);
  const day = select("Day of the week", ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"].map((name, i) => [String(i), name]), first.day);
  const at = el("input", { type: "time", "aria-label": "Time", value: first.time });
  let lastTime = first.time;
  let lastMinute = Number(first.time.split(":")[1]);
  const minute = el("input", { type: "number", min: "0", max: "59", "aria-label": "Minute of the hour", value: String(Number(first.time.split(":")[1])) });
  const offer = () => {
    day.hidden = every.value !== "week";
    at.hidden = ["hour", "custom"].includes(every.value);
    minute.hidden = every.value !== "hour";
    cron.hidden = every.value !== "custom";
  };
  offer();
  for (const control of [every, day, at, minute]) control.addEventListener("change", () => {
    offer();
    if (at.value) lastTime = at.value; else at.value = lastTime; // cleared: not another time unasked
    if (minute.value !== "") lastMinute = Math.min(59, Math.max(0, Math.round(Number(minute.value))));
    minute.value = lastMinute;
    const time = every.value === "hour" ? `0:${lastMinute}` : at.value;
    if (every.value !== "custom") cron.value = lib.cronOf({ every: every.value, time, day: day.value });
    say();
    check();
  });
  const zones = el("datalist", { id: "time-zones" }, (Intl.supportedValuesOf?.("timeZone") ?? []).map((zone) => el("option", { value: zone })));
  const timezone = el("input", { type: "text", list: "time-zones", placeholder: defaultTimezone, value: schedule?.timezone ?? "" });
  const overlap = el("select", {}, Object.entries(OVERLAP_LABELS).map(([value, text]) =>
    el("option", { value, ...((schedule?.overlap ?? "skip") === value ? { selected: "" } : {}) }, text)));
  const enabled = toggle(schedule?.enabled ?? true, "Enabled");
  let inputText = schedule ? JSON.stringify(schedule.input, null, 2) : "{}";
  let input = el("div", { class: "input-editor" }); // drawn once its workflow is loaded
  const hint = el("span", { class: "schedule-check" });
  const words = el("strong", { class: "cron-words", "aria-live": "polite" }); // the expression in words
  const say = () => { words.textContent = window.studioLib.cronText(cron.value) ?? ""; };
  cron.addEventListener("input", say);
  say();
  const message = el("div", {});

  // The input's editor as on the workflow's Run form; example: start from the workflow's
  const loadInput = async (example) => {
    const chosen = file.value;
    const detail = await fetchJson(`api/workflows/${workflowPath(chosen)}`).catch(() => null);
    if (file.value !== chosen) return; // another was chosen meanwhile
    if (!chosen) return;
    if (example) inputText = JSON.stringify(detail?.run?.input ?? {}, null, 2);
    const editor = inputEditor({
      schema: detail?.input_schema, key: chosen, text: () => inputText, set: (text) => { inputText = text; },
      filename: `${detail?.definition?.workflow_id || "workflow"}_input.json`,
    });
    input.replaceWith(editor);
    input = editor;
  };
  const check = async () => {
    if (!cron.value.trim()) { fill(hint); return; }
    const params = new URLSearchParams({ file: file.value, cron: cron.value, timezone: timezone.value });
    const result = await fetchJson(`api/schedules/check?${params}`);
    if (result.problem) {
      fill(hint, el("span", { class: "error" }, result.problem));
      return;
    }
    const next = result.next_runs.map((time) => new Date(time).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }));
    if (result.interval_seconds === null) {
      fill(hint, next.length ? `Runs once: ${next[0]}.` : "It never runs: there is no such day.");
      return;
    }
    const p95 = result.p95_seconds === null ? "too few runs for a p95 yet"
      : `its runs take up to ${interval(result.p95_seconds)} (p95)`;
    fill(hint, el("span", { class: result.too_often ? "error" : "" },
      `Next: ${next.join(", ")}${timezone.value.trim() ? " (your time)" : ""}. Runs at most every ${interval(result.interval_seconds)}; ${p95}.`,
      result.too_often ? " Choose a longer interval, or allow overlapping runs." : ""));
  };
  file.addEventListener("change", () => { loadInput(true); check(); });
  for (const control of [cron, timezone]) control.addEventListener("change", check);
  loadInput(!schedule);
  if (schedule) check(); else setTimeout(check);

  const save = async () => {
    if (!file.value) {
      fill(message, el("p", { class: "error" }, "Choose the workflow to run."));
      file.focus();
      return;
    }
    let workflowInput;
    try {
      workflowInput = JSON.parse(inputText);
    } catch (error) {
      fill(message, el("p", { class: "error" }, `The input is not JSON: ${error.message}`));
      return;
    }
    const body = {
      workflow_file: file.value, cron: cron.value, input: workflowInput,
      overlap: overlap.value, enabled: enabled.checked,
      ...(timezone.value.trim() ? { timezone: timezone.value.trim() } : {}),
    };
    const { response, body: answer } = schedule
      ? await sendJson("PUT", `api/schedules/${encodeURIComponent(schedule.schedule_id)}`, body)
      : await sendJson("POST", "api/schedules", body);
    if (response.ok) location.hash = "#/schedules"; else showProblems(message, answer, view);
  };
  return el("div", { class: "settings", "data-unsaved": "" }, el("section", { class: "settings-card" },
    settingRow("Workflow", file),
    settingRow("When", el("div", { class: "schedule-when" }, every, day, at, minute, cron), el("span", {},
      words, " ", hint), "div"),
    settingRow("Time zone", el("div", {}, timezone, zones), `IANA name, e.g. Europe/Berlin; empty: ${defaultTimezone}`),
    settingRow("Overlap", overlap, "When a run comes due while the last one is still running or waiting"),
    settingRow("Input", input, "The workflow input of every run", "div"),
    settingRow("Enabled", enabled),
    el("div", { class: "create-actions setting-actions" },
      el("button", { class: "primary", onclick: save }, icon(schedule ? "save" : "plus"), schedule ? "Save" : "Create schedule"),
      linkButton("#/schedules", "Cancel", { iconName: "close" })),
    message));
}
