"use strict";
// Workflow Studio: schedules (#/schedules). Lists the schedules (GET api/schedules) and
// creates, changes and deletes them (POST, PUT, DELETE api/schedules[/<id>]); the form's
// hint compares the cron interval with the p95 duration of the workflow's runs
// (GET api/schedules/check). Uses el, fill, show, icon, badge, problems, fetchJson,
// workflowPath and time from app.js, and settingRow from settings.js (loaded after this file, called later).

const OVERLAP_LABELS = { skip: "Skip while the last run is active", allow: "Allow overlapping runs" };

// 90 -> "1.5 min", 86400 -> "1 d"
function interval(seconds) {
  const [unit, size] = [["d", 86400], ["h", 3600], ["min", 60]].find(([, n]) => seconds >= n) ?? ["s", 1];
  return `${Number((seconds / size).toFixed(1))} ${unit}`;
}

// A toggle switch: a checkbox with role="switch"
function toggle(checked, label, onchange) {
  return el("input", {
    type: "checkbox", role: "switch", class: "toggle", "aria-label": label,
    ...(checked ? { checked: "" } : {}), ...(onchange ? { onchange } : {}),
  });
}

async function sendSchedule(method, url, body) {
  const response = await fetch(url, {
    method,
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { response, body: await response.json() };
}

function lastRun(schedule) {
  if (!schedule.last_outcome) return el("span", { class: "muted" }, "–");
  const status = { started: "succeeded", skipped: "skipped", failed: "failed" }[schedule.last_outcome];
  return el("span", {},
    badge(status, schedule.last_outcome), " ", time(schedule.last_run_at),
    schedule.last_run_id && schedule.last_outcome === "started"
      ? el("div", {}, el("a", { href: `#/runs/${encodeURIComponent(schedule.last_run_id)}`, class: "mono" }, "Run ›"))
      : null,
    schedule.last_error ? el("div", { class: "muted" }, schedule.last_error) : null);
}

async function renderSchedules(data) {
  const workflows = (await fetchJson("../api/workflows")).workflows;
  const message = el("div", {});
  const form = el("div", {});
  const act = async (method, schedule, body) => {
    const { response, body: answer } = await sendSchedule(method, `../api/schedules/${encodeURIComponent(schedule.schedule_id)}`, body);
    if (response.ok) route(); else fill(message, ...problems(answer));
  };
  const rows = data.schedules.map((s) => el("tr", {},
    el("td", {}, el("a", { href: `#/workflows/${workflowPath(s.workflow_file)}` }, s.workflow_file),
      el("div", { class: "muted" }, s.workflow_id || "")),
    el("td", {}, el("code", { class: "nowrap" }, s.cron), el("div", { class: "muted" }, s.timezone)),
    el("td", {}, s.enabled ? time(s.next_run_at) : el("span", { class: "muted" }, "paused")),
    el("td", {}, lastRun(s)),
    el("td", {}, OVERLAP_LABELS[s.overlap] || s.overlap),
    el("td", {},
      el("label", { class: "toggle-label" },
        toggle(s.enabled, `Enabled: ${s.workflow_file} (${s.cron})`, (event) => act("PUT", s, { enabled: event.target.checked })),
        s.enabled ? "On" : el("span", { class: "muted" }, "Off"))),
    el("td", { class: "nowrap" },
      el("button", { onclick: () => fill(form, scheduleForm(workflows, data.timezone, s)) }, "Edit"), " ",
      el("button", {
        onclick: () => { if (confirm(`Delete the schedule of ${s.workflow_file} (${s.cron})?`)) act("DELETE", s); },
      }, "Delete"))));
  fill(form, scheduleForm(workflows, data.timezone));
  show(
    el("h2", {}, "Schedules"),
    el("p", { class: "muted" },
      "Each schedule runs a workflow with the studio's model whenever its cron expression comes due, ",
      "while the studio is running: runs missed while it was stopped are skipped. ",
      "Scheduled runs are tagged “scheduled”."),
    rows.length
      ? el("table", {},
        el("thead", {}, el("tr", {},
          el("th", {}, "Workflow"), el("th", {}, "Cron"), el("th", {}, "Next run"), el("th", {}, "Last run"),
          el("th", {}, "Overlap"), el("th", {}, "Enabled"), el("th", {}, ""))),
        el("tbody", {}, rows))
      : el("p", { class: "empty" }, "No schedules yet."),
    message,
    form);
}

// Create (no schedule) or edit form
function scheduleForm(workflows, defaultTimezone, schedule = null) {
  const file = el("select", {}, workflows.map((w) => el("option", {
    value: w.file, ...(schedule?.workflow_file === w.file ? { selected: "" } : {}),
  }, w.name ? `${w.name} (${w.file})` : w.file)));
  const cron = el("input", { type: "text", class: "mono", placeholder: "0 9 * * 1-5", value: schedule?.cron ?? "" });
  const timezone = el("input", { type: "text", placeholder: defaultTimezone, value: schedule?.timezone ?? "" });
  const overlap = el("select", {}, Object.entries(OVERLAP_LABELS).map(([value, text]) =>
    el("option", { value, ...((schedule?.overlap ?? "skip") === value ? { selected: "" } : {}) }, text)));
  const enabled = toggle(schedule?.enabled ?? true, "Enabled");
  const input = el("textarea", { class: "draft run-input", rows: "6", spellcheck: "false", "aria-label": "Workflow input (JSON)" });
  const hint = el("span", { class: "schedule-check" });
  const message = el("div", {});

  const fillInput = async () => { // the workflow's example input, as on its Run form
    try {
      input.value = JSON.stringify((await fetchJson(`../api/workflows/${workflowPath(file.value)}`)).run?.input ?? {}, null, 2);
    } catch { input.value = "{}"; }
  };
  const check = async () => {
    if (!cron.value.trim()) { fill(hint); return; }
    const params = new URLSearchParams({ file: file.value, cron: cron.value, timezone: timezone.value });
    const result = await fetchJson(`../api/schedules/check?${params}`);
    if (result.interval_seconds === null) {
      fill(hint, "Enter a valid 5-field cron expression: minute hour day-of-month month day-of-week.");
      return;
    }
    const p95 = result.p95_seconds === null ? "too few runs for a p95 yet"
      : `its runs take up to ${interval(result.p95_seconds)} (p95)`;
    fill(hint, el("span", { class: result.too_often ? "error" : "" },
      `Runs at most every ${interval(result.interval_seconds)}; ${p95}.`,
      result.too_often ? " Choose a longer interval, or allow overlapping runs." : ""));
  };
  file.addEventListener("change", () => { fillInput(); check(); });
  for (const control of [cron, timezone]) control.addEventListener("change", check);
  if (schedule) input.value = JSON.stringify(schedule.input, null, 2); else fillInput();
  if (schedule) check();

  const save = async () => {
    let workflowInput;
    try {
      workflowInput = JSON.parse(input.value);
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
      ? await sendSchedule("PUT", `../api/schedules/${encodeURIComponent(schedule.schedule_id)}`, body)
      : await sendSchedule("POST", "../api/schedules", body);
    if (response.ok) route(); else fill(message, ...problems(answer));
  };
  return el("details", { class: "run-form", open: "" },
    el("summary", {}, schedule ? `Edit schedule of ${schedule.workflow_file}` : "New schedule"),
    settingRow("Workflow", file),
    settingRow("Cron", cron, el("span", {},
      "minute hour day-of-month month day-of-week, e.g. 0 9 * * 1-5 (weekdays at 9:00)", hint)),
    settingRow("Time zone", timezone, `IANA name, e.g. Europe/Berlin; empty: ${defaultTimezone}`),
    settingRow("Overlap", overlap, "When a run comes due while the last one is still running or waiting"),
    settingRow("Input", input, "The workflow input of every run (JSON)"),
    settingRow("Enabled", enabled),
    el("div", { class: "create-actions setting-actions" },
      el("button", { onclick: save }, icon("play"), schedule ? "Save" : "Create schedule"),
      schedule ? el("button", { onclick: () => route() }, "Cancel") : null),
    message);
}
