"use strict";
// Helpers without the DOM, loaded before app.js (window.studioLib) and
// tested with Node (module.exports)
(function (root) {
  const MINUTE = 60 * 1000;
  const HOUR = 60 * MINUTE;
  const DAY = 24 * HOUR;

  // "just now", "5 min ago", "3 h ago", "yesterday", "4 d ago", then the date
  function ago(iso, now = Date.now()) {
    if (!iso) return "";
    const then = new Date(iso).getTime();
    const elapsed = Math.max(0, now - then);
    if (elapsed < MINUTE) return "just now";
    if (elapsed < HOUR) return `${Math.floor(elapsed / MINUTE)} min ago`;
    if (elapsed < DAY) return `${Math.floor(elapsed / HOUR)} h ago`;
    if (elapsed < 2 * DAY) return "yesterday";
    if (elapsed < 7 * DAY) return `${Math.floor(elapsed / DAY)} d ago`;
    return new Date(then).toLocaleDateString();
  }

  // Whole seconds since iso, for a counter: "42 s", "1 min 5 s"
  function elapsed(iso, now = Date.now()) {
    const seconds = Math.max(0, Math.floor((now - new Date(iso).getTime()) / 1000));
    return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
  }

  // A definition's timeout ({value, unit}, unit default seconds; a workflow's may be
  // {timeout_seconds}, which wins as in the engine) as {value, unit}; null if it sets none
  function timeoutOf(spec) {
    if (spec?.timeout_seconds) return { value: spec.timeout_seconds, unit: "seconds" };
    return spec?.value ? { value: spec.value, unit: spec.unit || "seconds" } : null;
  }

  // A page's data as text, to redraw only when it changed: without heartbeat_at, which a
  // waiting run renews every few seconds and no page shows
  function fingerprint(data) {
    return JSON.stringify(data, (key, value) => (key === "heartbeat_at" ? undefined : value));
  }

  // The run list's status chips: each groups the run statuses it shows
  const STATUS_GROUPS = {
    running: ["queued", "running"],
    waiting: ["suspended"],
    failed: ["failed", "abandoned"],
    rejected: ["rejected"],
    succeeded: ["succeeded"],
    cancelled: ["cancelled"],
  };

  function statusGroup(status) {
    return Object.keys(STATUS_GROUPS).find((group) => STATUS_GROUPS[group].includes(status)) || null;
  }

  // A run's (or node execution's) status as it is shown: a person's rejection is stored as a
  // failure, but nothing broke
  function shownStatus(run) {
    return run.status === "failed" && (run.rejected || run.error_cause === "RejectedError") ? "rejected" : run.status;
  }

  // The words people see for stored values (docs/guide/studio.md): a run that waits is "waiting"
  // everywhere, what it asks is a request
  const WORDS = { suspended: "waiting", not_run: "not run", expired: "timed out" };
  const REQUEST_KINDS = { human_task: "question", node_failure: "failed step", tool_approval: "tool call to approve" };
  const word = (status) => WORDS[status] ?? status;
  const requestKind = (kind) => REQUEST_KINDS[kind] ?? String(kind ?? "").replace(/_/g, " ");

  // What tells a request from others of the same step: the values of its context, one line
  function requestLine(request, length = 140) {
    const values = (value) => (value === null || value === undefined || typeof value === "boolean" ? []
      : typeof value === "object" ? Object.values(value).flatMap(values) : [String(value).replace(/\s+/g, " ").trim()]);
    const line = values(request.context).filter(Boolean).slice(0, 4).join(" · ");
    return line.length > length ? `${line.slice(0, length - 1)}…` : line;
  }

  // When a waiting request decides itself within a day: { text, urgent }, else null
  function requestDeadline(request, now = Date.now()) {
    if (!request.timeout_at) return null;
    const left = new Date(request.timeout_at).getTime() - now;
    if (left > DAY) return null;
    const time = left < MINUTE ? "in less than a minute" : left < HOUR ? `in ${Math.floor(left / MINUTE)} min` : `in ${Math.floor(left / HOUR)} h`;
    const action = (request.actions || []).find((a) => a.id === request.on_timeout);
    return { text: `times out ${time}${request.on_timeout ? `: ${action?.label ?? request.on_timeout}` : ""}`, urgent: left < HOUR };
  }

  function isDryRun(run) {
    return (run.tags || []).includes("dry-run");
  }

  // How a run was started, from its tags
  function trigger(run) {
    const tags = run.tags || [];
    if (tags.includes("dry-run")) return tags.includes("draft") ? "dry run · draft" : "dry run";
    if (tags.includes("scheduled")) return "scheduled";
    if (tags.includes("mcp")) return "MCP client";
    return "manual";
  }

  // Runs of a status group ("all": every run), without dry runs if hideDry
  function filterRuns(runs, group = "all", hideDry = false) {
    return runs.filter((run) => (!hideDry || !isDryRun(run)) && (group === "all" || statusGroup(shownStatus(run)) === group));
  }

  // How many runs each chip stands for, from the server's counts by status: {all, running, ...}
  function statusCounts(byStatus) {
    const counts = { all: byStatus.all };
    for (const [group, statuses] of Object.entries(STATUS_GROUPS)) {
      counts[group] = statuses.reduce((sum, status) => sum + byStatus[status], 0);
    }
    return counts;
  }

  // The finished runs the Inbox lists, latest first. seen: {failed, succeeded}, each the time
  // up to which those runs are read (null: not listed). Dry runs and child runs are left out.
  function unreadRuns(runs, seen) {
    return runs
      .filter((run) => !isDryRun(run) && !run.parent_run_id && seen[statusGroup(run.status)]
        && new Date(run.finished_at) > new Date(seen[statusGroup(run.status)]))
      .sort((a, b) => new Date(b.finished_at) - new Date(a.finished_at));
  }

  // Nearest-rank percentile of numbers (null for none)
  function percentile(values, p) {
    if (!values.length) return null;
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1))];
  }

  // Node executions as a tree, each under the container that ran it (in start order): a
  // container run several times lists its children once. [[node, level], ...]
  function nodeTree(nodes) {
    const ids = new Set(nodes.map((node) => node.node_id));
    const childrenOf = {};
    for (const node of nodes) (childrenOf[ids.has(node.parent_node_id) ? node.parent_node_id : ""] ||= []).push(node);
    const ordered = [];
    const expanded = new Set();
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
    return ordered;
  }

  // The run's node executions on one time axis (the tree's order): where each starts and
  // how long it takes, as fractions of the run (unfinished ones end now), and the run's span
  function timeline(run, now = Date.now()) {
    const ms = (iso) => (iso ? new Date(iso).getTime() : null);
    const start = ms(run.started_at) ?? Math.min(...run.nodes.map((node) => ms(node.started_at)).filter((t) => t !== null));
    const ends = run.nodes.map((node) => ms(node.finished_at) ?? now);
    const end = Math.max(ms(run.finished_at) ?? now, ...ends, start + 1);
    const span = end - start;
    return {
      span_ms: span,
      rows: nodeTree(run.nodes).map(([node, level]) => {
        const from = (ms(node.started_at) ?? start) - start;
        const to = (ms(node.finished_at) ?? now) - start;
        return { node_run_id: node.node_run_id, node_id: node.node_id, level, status: node.status,
          offset: Math.max(0, from / span), width: Math.max(0, (to - from) / span), running: !node.finished_at };
      }),
    };
  }

  // Node executions without those lost with their worker whose node ran again (as node_status
  // in visualization.py)
  function currentExecutions(nodes) {
    return nodes.filter((node, i) => node.error_cause !== "WorkerStopped"
      || !nodes.slice(i + 1).some((later) => later.node_id === node.node_id));
  }

  // Where a failed run failed: its first failed node execution that no failed one ran under
  function failedNode(run) {
    const failed = currentExecutions(run.nodes || []).filter((node) => node.status === "failed");
    const parents = new Set(failed.map((node) => node.parent_node_id).filter(Boolean));
    return failed.find((node) => !parents.has(node.node_id)) || null;
  }

  // The fields of an answer's form that a question's context has under the same name, with a
  // value of the field's type (and enum): an object to start the response from, or undefined
  function prefill(schema, context) {
    const typeOf = (value) => (Array.isArray(value) ? "array" : value === null ? "null" : typeof value);
    const fits = (field, value) => [field?.type].flat().some((type) =>
      type !== "null" && (type === "integer" ? Number.isInteger(value) : type === typeOf(value)))
      && (!field.enum || field.enum.includes(value));
    if (typeOf(context) !== "object") return undefined;
    const found = Object.entries(schema?.properties || {})
      .filter(([key, field]) => Object.hasOwn(context, key) && fits(field, context[key]));
    return found.length ? Object.fromEntries(found.map(([key]) => [key, context[key]])) : undefined;
  }

  // A JSON Schema's type, the one besides null if it may be null
  function schemaType(schema) {
    const type = Array.isArray(schema?.type) ? schema.type.find((t) => t !== "null") : schema?.type;
    return type ?? (schema?.properties ? "object" : undefined);
  }

  // Whether a string field is a text of several lines
  function longText(schema) {
    return !schema.maxLength || schema.maxLength > 120;
  }

  // A form field's value as the text Copy gives: a list of plain values one per line, else JSON
  function fieldText(value) {
    if (value === undefined || value === null) return "";
    if (typeof value !== "object") return String(value);
    const lines = Array.isArray(value) && value.length > 0
      && value.every((v) => v !== null && typeof v !== "object" && !String(v).includes("\n"));
    return lines ? value.join("\n") : JSON.stringify(value, null, 2);
  }

  // The value a field of this schema gets from pasted text (what fieldText gives, or JSON); throws
  // what is wrong with it. allowed: the values to choose from, if any; key: the property of a
  // list's objects that holds one
  function fieldValue(schema, text, allowed = null, key = null) {
    const type = schemaType(schema);
    const trimmed = text.trim();
    const choose = (value) => {
      const found = allowed.find((v) => String(v) === String(value));
      if (found === undefined) throw new Error(`Not one of the choices: ${fieldText(value).slice(0, 40)}`);
      return found;
    };
    if (!trimmed) throw new Error("There is no text to use");
    if (type !== "array" && allowed) return choose(trimmed);
    if (type === "string") return longText(schema) ? text : trimmed.replace(/\s*\n\s*/g, " ");
    if (type === "boolean") {
      if (!/^(true|false)$/i.test(trimmed)) throw new Error("Not true or false");
      return trimmed.toLowerCase() === "true";
    }
    if (type === "number" || type === "integer") {
      const number = Number(trimmed);
      if (!Number.isFinite(number)) throw new Error("Not a number");
      if (type === "integer" && !Number.isInteger(number)) throw new Error("Not a whole number");
      return number;
    }
    let value;
    let problem = null;
    try { value = JSON.parse(trimmed); } catch (error) { problem = error; }
    if (type === "array" && ["string", "number", "integer"].includes(schemaType(schema.items))) {
      const items = Array.isArray(value) ? value : trimmed.split("\n").map((v) => v.trim()).filter(Boolean);
      if (items.some((v) => v === null || typeof v === "object")) throw new Error("Not a list of plain values");
      value = items.map((v) => fieldValue(schema.items, String(v), allowed));
    } else if (problem) {
      throw new Error(`Not JSON: ${problem.message}`);
    } else if (type === "array") {
      if (!Array.isArray(value)) throw new Error("Not a JSON list");
      if (allowed) value.forEach((item) => choose(key ? item?.[key] : item));
    } else if (type === "object" && (value === null || typeof value !== "object" || Array.isArray(value))) {
      throw new Error("Not a JSON object");
    }
    if (type === "array" && value.length > schema.maxItems) throw new Error(`More than ${schema.maxItems} items`);
    return value;
  }

  // What wrapping errors put before the one that caused them
  const ERROR_PREFIX = /^(?:[\w-]+: (?=Node '))?(?:Node '[^']*'(?: \(\w+\) execution)? failed|Group execution failed|LLM call failed): /;

  // An error in a line: its cause without the nodes it went through; of a model
  // endpoint's error (openai's "Error code: 503 - {...}") its message and code
  function errorCause(error) {
    let cause = error;
    while (ERROR_PREFIX.test(cause)) cause = cause.replace(ERROR_PREFIX, "");
    const response = /^Error code: (\d{3}) - .*?['"]message['"]: (['"])((?:\\.|(?!\2).)+)\2/s.exec(cause);
    if (response) cause = `${response[3].replace(/\\n/g, " ").replace(/\\(.)/g, "$1")} (${response[1]})`;
    const line = cause.trim().split("\n")[0];
    if (!line) return error;
    return line.length > 240 ? `${line.slice(0, 239)}…` : line;
  }

  // A validation error of a value by its schema ("At 'root': 'message' is a required property
  // (schema path: required)"), for whoever fills in the form: { field: "a.b", text, original }.
  // The message itself stays as it is: models and analytics read its form. null: another error
  function fieldError(message) {
    const match = /At '([^']*)': ([\s\S]*) \(schema path: ([^)]*)\)/.exec(message);
    if (!match) return null;
    const [, at, detail, schemaPath] = match;
    const parts = at === "root" ? [] : at.split(".");
    const rule = schemaPath.split(".").pop();
    const missing = /^'(.+)' is a required property$/.exec(detail);
    if (missing) parts.push(missing[1]);
    const name = (parts.filter((part) => !/^\d+$/.test(part)).pop() || "input").replace(/_/g, " ");
    const limit = /(-?[\d.]+)$/.exec(detail)?.[1];
    const types = { string: "a text", number: "a number", integer: "a whole number", boolean: "yes or no", array: "a list", object: "a group of fields", null: "nothing" };
    const wanted = [...detail.matchAll(/'(\w+)'/g)].map((m) => types[m[1]]).filter(Boolean);
    const options = /is not one of (\[.*\])$/s.exec(detail)?.[1];
    const text = missing ? `Enter ${/^[aeiou]/i.test(name) ? "an" : "a"} ${name}.`
      : rule === "type" && wanted.length ? `This has to be ${wanted.slice(-1)[0]}.`
      : rule === "minLength" || rule === "minItems" ? (/^('{2}|"{2}|\[\])/.test(detail) ? "This can't be empty." : "This is too short.")
      : rule === "maxLength" || rule === "maxItems" ? "This is too long."
      : rule === "minimum" && limit ? `This has to be at least ${limit}.`
      : rule === "maximum" && limit ? `This can be at most ${limit}.`
      : rule === "enum" && options ? `Choose one of: ${options.slice(1, -1).replace(/'/g, "")}.`
      : null;
    return { field: parts.join("."), text: text ?? detail, original: message };
  }

  // The cause of a run's error: its failed node's own error, if that is what ended the run
  function runErrorCause(run) {
    const own = failedNode(run)?.error;
    return errorCause(own && run.error.includes(own) ? own : run.error);
  }

  // The run page's headline: a tone (the status colour) and a title
  function headline(run) {
    const titles = { succeeded: "Succeeded", running: "Running", queued: "Queued", suspended: "Waiting for a person",
      cancelled: "Cancelled", abandoned: "Abandoned" };
    if (shownStatus(run) === "rejected") {
      const node = failedNode(run);
      const person = (run.escalations || []).filter((e) => e.resolution?.outcome === "fail").pop()?.resolution?.responder;
      const lead = (run.error || "").includes("' was taken without asking a person") ? "Rejected without asking" : person ? `Rejected by ${person}` : "Rejected";
      return { tone: "rejected", lead, title: lead, node_id: node ? node.node_id : null };
    }
    if (run.status === "failed") {
      const node = failedNode(run);
      return { tone: "failed", lead: "Failed", title: node ? `Failed at ${node.node_id}` : "Failed", node_id: node ? node.node_id : null };
    }
    return { tone: run.status, title: titles[run.status] || run.status, node_id: null };
  }

  // The token total of a run's node executions (null if none reported any)
  function tokens(run) {
    const counted = (run.nodes || []).map((node) => node.total_tokens).filter((n) => typeof n === "number");
    return counted.length ? counted.reduce((a, b) => a + b, 0) : null;
  }

  // A workflow's recent runs (newest first), dry runs left out: the last one, how many of
  // them finished (succeeded or failed), the share that succeeded and their p95 duration
  function workflowStats(runs) {
    const real = runs.filter((run) => !isDryRun(run));
    const finished = real.filter((run) => ["succeeded", "failed"].includes(shownStatus(run)));
    const durations = finished.map((run) => run.duration_ms).filter((ms) => typeof ms === "number");
    return {
      last: real[0] || null,
      finished: finished.length,
      success_rate: finished.length ? finished.filter((run) => run.status === "succeeded").length / finished.length : null,
      p95_ms: percentile(durations, 95),
    };
  }

  // Whose a listed workflow is: "yours", or the package's: an "example" (its templates) or
  // "prebuilt" (its builders)
  function workflowKind(workflow) {
    if (!workflow.prebuilt) return "yours";
    return workflow.file.startsWith("prebuilt:templates/") ? "example" : "prebuilt";
  }

  // The Workflows list: kind "all" or a workflowKind, then a search in names, IDs, files
  // and descriptions (case ignored; every word must match)
  function filterWorkflows(workflows, query = "", kind = "all") {
    const words = String(query).toLowerCase().split(/\s+/).filter(Boolean);
    return workflows.filter((w) => {
      if (kind !== "all" && workflowKind(w) !== kind) return false;
      const text = [w.workflow_name, w.workflow_id, w.file, w.description].filter(Boolean).join(" ").toLowerCase();
      return words.every((word) => text.includes(word));
    });
  }

  // The workflows to start a new one from: yours and the package's examples (not its builders),
  // the simplest first; an example has its level, by its number of nodes
  function templates(workflows) {
    const level = (nodes) => (nodes <= 2 ? "Starter" : nodes <= 6 ? "Intermediate" : "Advanced");
    return workflows.filter((w) => workflowKind(w) !== "prebuilt")
      .map((w) => (w.prebuilt ? { ...w, level: level(w.node_count) } : w))
      .sort((a, b) => (a.node_count ?? Infinity) - (b.node_count ?? Infinity));
  }

  // workflowStats of each workflow_id among runs (newest first): {workflow_id: stats}
  function statsByWorkflow(runs) {
    const groups = new Map();
    for (const run of runs) {
      if (!groups.has(run.workflow_id)) groups.set(run.workflow_id, []);
      groups.get(run.workflow_id).push(run);
    }
    return Object.fromEntries([...groups].map(([id, list]) => [id, workflowStats(list)]));
  }

  // A 5-field cron expression in words ("At 09:00 on weekdays"), for the common shapes;
  // null for one it can't put in words (or that isn't 5 fields)
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function cronText(expression) {
    const fields = String(expression ?? "").trim().split(/\s+/);
    if (fields.length !== 5) return null;
    const [minute, hour, dom, month, dow] = fields;
    const num = (text, max) => /^\d+$/.test(text) && Number(text) <= max;
    const list = (text, max) => text.split(",").every((part) => num(part, max)) ? text.split(",").map(Number) : null;
    const every = (text) => /^\*\/(\d+)$/.exec(text)?.[1];
    const pad = (n) => String(n).padStart(2, "0");
    let time = null;
    if (minute === "*" && hour === "*") time = "Every minute";
    else if (every(minute) && hour === "*") time = `Every ${every(minute)} minutes`;
    else if (num(minute, 59) && hour === "*") time = `Every hour at :${pad(minute)}`;
    else if (num(minute, 59) && every(hour)) time = `Every ${every(hour)} hours at :${pad(minute)}`;
    else if (num(minute, 59) && list(hour, 23)) time = `At ${list(hour, 23).map((h) => `${pad(h)}:${pad(minute)}`).join(", ")}`;
    if (time === null) return null;

    const days = (() => {
      if (dow === "*") return null;
      if (dow === "1-5") return "on weekdays";
      if (["0,6", "6,0", "6,7", "6-7"].includes(dow)) return "on weekends";
      const range = /^(\d)-(\d)$/.exec(dow);
      if (range && Number(range[1]) < Number(range[2]) && Number(range[2]) <= 7) {
        return `${DAYS[Number(range[1]) % 7]}–${DAYS[Number(range[2]) % 7]}`.replace(/^/, "on ");
      }
      const each = list(dow, 7);
      return each ? `on ${each.map((d) => DAYS[d % 7]).join(", ")}` : undefined;
    })();
    const dates = dom === "*" ? null : list(dom, 31) ? `on day ${list(dom, 31).join(", ")} of the month` : undefined;
    const months = month === "*" ? null : list(month, 12)?.every((m) => m >= 1)
      ? `in ${list(month, 12).map((m) => MONTHS[m - 1]).join(", ")}` : undefined;
    if ([days, dates, months].includes(undefined)) return null;
    const when = [dates, days && dates ? days.replace(/^on /, "or on ") : days, months].filter(Boolean);
    return [time, ...(when.length ? when : time.startsWith("At") ? ["every day"] : [])].join(" ");
  }

  // A log record's local time to the millisecond, with the date if it isn't today's
  function logTime(iso, now = Date.now()) {
    const at = new Date(iso);
    const two = (n) => String(n).padStart(2, "0");
    const clock = `${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}.${String(at.getMilliseconds()).padStart(3, "0")}`;
    if (at.toDateString() === new Date(now).toDateString()) return clock;
    return `${at.toLocaleDateString("en-GB", { day: "numeric", month: "short" })} ${clock}`;
  }

  // The part of the process that wrote a record outside a run, by its logger
  function logOrigin(logger) {
    if (/^tyrocraft\.runtime\.worker/.test(logger)) return "Worker";
    // core.schedules: the scheduler's logger in records of older versions
    if (/^tyrocraft\.(runtime\.scheduler|core\.schedules)/.test(logger)) return "Scheduler";
    if (/^tyrocraft(\.|$)/.test(logger)) return "Studio";
    return /^uvicorn/.test(logger) ? "Server" : String(logger || "").split(".")[0];
  }

  // A traceback's error: the first line after its last stack
  function errorLine(traceback) {
    const lines = traceback.trimEnd().split("\n");
    const stack = lines.map((line) => line.startsWith("Traceback ")).lastIndexOf(true);
    return lines.slice(stack + 1).find((line) => /^\S/.test(line)) ?? lines[lines.length - 1];
  }

  // A log message split into its text and the JSON objects and arrays in it, in order:
  // [{ text } | { value }]. Python's notation counts too (dicts, tuples, bytes, None), as
  // libraries log their requests; what has none in JSON (<object at …>) becomes its text.
  function messageParts(message) {
    const parts = [];
    const start = /[{[(]\s*(?:b?["']|[{[(])/g;
    let from = 0;
    let match;
    for (let tries = 0; tries < 20 && (match = start.exec(message)); tries++) {
      const found = readLiteral(message, match.index);
      if (found.cut) break; // the message ends within it: its pieces stay text
      if (!found.end) { start.lastIndex = match.index + 1; continue; }
      if (match.index > from) parts.push({ text: message.slice(from, match.index) });
      parts.push({ value: found.value });
      from = start.lastIndex = found.end;
    }
    if (from < message.length || !parts.length) parts.push({ text: message.slice(from) });
    return parts;
  }

  // The object, array or tuple at text[at]: { value, end }, or {} if it isn't one ({ cut: true }: not closed)
  function readLiteral(text, at) {
    const CLOSING = { "{": "}", "[": "]", "(": ")" };
    const ESCAPES = { n: "\n", t: "\t", r: "\r", b: "\b", f: "\f", "\n": "" };
    const WORDS = { None: null, null: null, True: true, true: true, False: false, false: false };
    let i = at;
    const fail = () => { throw new SyntaxError(i >= text.length ? "cut" : "not a literal"); };
    const space = () => { while (/\s/.test(text[i] ?? "")) i++; };

    function string() {
      const quote = text[i++];
      let value = "";
      for (;;) {
        if (i >= text.length) fail();
        const c = text[i++];
        if (c === quote) return value;
        if (c !== "\\") { value += c; continue; }
        const code = /^(?:x[\da-f]{2}|u[\da-f]{4}|U[\da-f]{8})/i.exec(text.slice(i, i + 9))?.[0];
        const point = code ? parseInt(code.slice(1), 16) : NaN;
        if (point <= 0x10ffff) { value += String.fromCodePoint(point); i += code.length; continue; }
        const escaped = text[i++] ?? "";
        value += ESCAPES[escaped] ?? (/["'\\/]/.test(escaped) ? escaped : `\\${escaped}`);
      }
    }

    // A number, a constant or any other expression, up to the next separator outside its brackets
    function word(isKey) {
      const begin = i;
      const angled = text[i] === "<";
      let depth = 0;
      for (; ; i++) {
        if (i >= text.length) fail();
        const c = text[i];
        if (depth === 0 && (/[,}\])]/.test(c) || (isKey && c === ":"))) break;
        if (/["']/.test(c)) { string(); i--; }
        else if (/[{[(]/.test(c) || (angled && c === "<")) depth++;
        else if (/[}\])]/.test(c) || (angled && c === ">")) depth--;
      }
      const raw = text.slice(begin, i).trim();
      if (!raw) fail();
      if (Object.hasOwn(WORDS, raw)) return WORDS[raw];
      const number = /^-?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw) ? Number(raw) : NaN;
      return Number.isFinite(number) && (!Number.isInteger(number) || Number.isSafeInteger(number)) ? number : raw;
    }

    function value(depth, isKey = false) {
      space();
      if (/^b?["']/.test(text.slice(i, i + 2))) {
        if (text[i] === "b") i++;
        return string();
      }
      return CLOSING[text[i]] && !isKey ? collection(depth + 1) : word(isKey);
    }

    function collection(depth) {
      if (depth > 100) fail();
      const open = text[i++];
      const items = [];
      let pairs = open === "{";
      let commas = 0;
      for (;;) {
        space();
        if (text[i] === CLOSING[open]) break;
        const item = value(depth, pairs);
        space();
        if (pairs && text[i] === ":") { i++; items.push([String(item), value(depth)]); space(); }
        else if (pairs && items.length) fail();
        else { pairs = false; items.push(item); } // a list, a tuple or a set
        if (text[i] === ",") { i++; commas++; }
        else if (text[i] !== CLOSING[open]) fail();
      }
      i++;
      if (open === "(" && items.length === 1 && !commas) fail(); // only in brackets
      return pairs ? Object.fromEntries(items) : items;
    }

    try {
      return { value: collection(0), end: i };
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      return { cut: error.message === "cut" };
    }
  }

  // A metric's newest measured value in a history's points, or null
  function latestValue(points, key) {
    return [...points].reverse().find((point) => (point[key] ?? null) !== null)?.[key] ?? null;
  }

  // The nodes of a workflow's history, those to look at first: rates that got worse in the
  // newest runs (kpis: its nodes' KPIs, or null), then the higher failure and the lower
  // first-pass rate now; else in the workflow's order
  function worstFirst(nodes, kpis) {
    const rank = (node) => [
      (kpis?.[node.node_id]?.trend || []).some((t) => t.direction === "worse") ? 0 : 1,
      -(latestValue(node.points, "failure_rate") ?? 0),
      latestValue(node.points, "first_pass_rate") ?? 1,
    ];
    return nodes.map((node) => [rank(node), node])
      .sort(([a], [b]) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]).map(([, node]) => node);
  }

  // How a node runs the nodes inside it (count of them), in words
  function insideNote(type, count) {
    if (type === "loop") return `repeats ${count} step${count === 1 ? "" : "s"}`;
    if (type === "group") return `runs all ${count}`;
    if (type === "conditional" || type === "switch") return count > 1 ? `one of ${count}` : "if needed";
    return "has a fallback";
  }

  // What the Plan tab shows of a valid definition and its execution_plan(): one item per node, in
  // the order they run, the nodes inside a container following it (parent, depth). Stages are the
  // plan's parallel groups; a sequential workflow runs one node at a time, so each is a step of its own.
  // before / after: the nodes beside it (same parent) that it waits for / that wait for it
  function planItems(definition, plan) {
    const nodes = Object.fromEntries(definition.nodes.map((node) => [node.node_id, node]));
    const oneByOne = ["sequential", "single_task"].includes(plan.execution_strategy ?? "sequential");
    const stages = oneByOne ? plan.execution_order.map((id) => [id]) : plan.parallel_groups;
    const within = (id, found = new Set()) => {
      for (const child of plan.contained_nodes[id] || []) if (!found.has(child)) within(child, found.add(child));
      return found;
    };
    // A loop's body also lists the nodes its own containers run: those belong to the inner one
    const children = (id) => (plan.contained_nodes[id] || []).filter((child, _, all) =>
      child !== id && !all.some((other) => other !== child && within(other).has(child) && !within(child).has(other)));
    const items = [];
    const add = (ids, siblings, stage, parent, depth) => {
      for (const id of ids) {
        const inside = children(id);
        const fallback = nodes[id]?.error_handling?.fallback_node;
        const before = [...new Set((nodes[id]?.dependencies || [])
          .map((dep) => siblings.find((other) => other === dep || within(other).has(dep))))].filter((dep) => dep && dep !== id);
        const own = inside.filter((child) => child !== fallback).length;
        items.push({
          node_id: id, type: nodes[id]?.node_type ?? "task", stage, parent, depth, before, after: [],
          beside: parent ? [] : ids.filter((other) => other !== id),
          inside: within(id).size, note: inside.length ? insideNote(own ? nodes[id]?.node_type : null, own) : null,
          fallback: Boolean(parent) && nodes[parent]?.error_handling?.fallback_node === id,
          returns: plan.output_nodes.includes(id),
        });
        add(inside, inside, stage, id, depth + 1);
      }
    };
    stages.forEach((ids, index) => add(ids, stages.flat(), index + 1, null, 0));
    for (const item of items) {
      for (const dep of item.before) items.find((other) => other.node_id === dep && other.parent === item.parent)?.after.push(item.node_id);
    }
    return { oneByOne, stages: stages.length, widest: Math.max(0, ...stages.map((ids) => ids.length)), items };
  }

  // The steps that node_id can wait for: not those it waits for already, nor those that wait for it
  function possibleDependencies(nodes, nodeId) {
    const waits = (node) => (Array.isArray(node?.dependencies) ? node.dependencies : []);
    const later = new Set([nodeId]);
    for (let grew = true; grew;) {
      grew = false;
      for (const node of nodes) {
        if (!later.has(node.node_id) && waits(node).some((id) => later.has(id))) grew = Boolean(later.add(node.node_id));
      }
    }
    const chosen = waits(nodes.find((node) => node.node_id === nodeId));
    return nodes.map((node) => node.node_id).filter((id) => id && !later.has(id) && !chosen.includes(id));
  }

  // A cron expression as the choices of the schedule form: { every: hour | day | weekdays | week |
  // custom, time: "HH:MM", day: "0"–"6" (Sunday first) }, and back
  function scheduleChoice(expression) {
    const [, minute, hour, dow] = /^(\d{1,2}) (\*|\d{1,2}) \* \* (\*|1-5|[0-7])$/.exec(String(expression ?? "").trim().replace(/\s+/g, " ")) ?? [];
    const custom = { every: "custom", time: "09:00", day: "1" };
    if (minute === undefined || Number(minute) > 59 || Number(hour) > 23) return custom;
    const time = `${(hour === "*" ? "00" : hour).padStart(2, "0")}:${minute.padStart(2, "0")}`;
    if (hour === "*") return dow === "*" ? { ...custom, every: "hour", time } : custom;
    return { every: dow === "*" ? "day" : dow === "1-5" ? "weekdays" : "week", time, day: /^\d$/.test(dow) ? String(dow % 7) : "1" };
  }
  function cronOf({ every, time, day }) {
    const [hour, minute] = String(time || "09:00").split(":").map(Number);
    const at = `${minute} ${hour} * *`;
    return { hour: `${minute} * * * *`, day: `${at} *`, weekdays: `${at} 1-5`, week: `${at} ${day}` }[every];
  }

  // The nodes reached from one along key ("before" or "after"), directly or through others
  function planReach(items, item, key, found = new Set()) {
    for (const id of item[key]) {
      const next = items.find((other) => other.node_id === id && other.parent === item.parent);
      if (next && !found.has(id)) planReach(items, next, key, found.add(id));
    }
    return found;
  }

  // A step of a process to build (its type in the builder's plan) in plain words
  const STEP_TYPES = { task: "task", workflow: "runs an existing workflow", condition: "yes or no", switch: "one of several ways", approval: "a person decides", input: "a person does it", for_each: "for each item", merge: "puts results together", pick_best: "takes the best" };
  const stepType = (type) => STEP_TYPES[type] || type;

  const api = { shownStatus, word, requestKind, requestLine, requestDeadline, possibleDependencies, scheduleChoice, cronOf, stepType, planItems, planReach, latestValue, worstFirst, logTime, logOrigin, errorLine, messageParts, cronText, workflowKind, filterWorkflows, templates, statsByWorkflow, ago, elapsed, timeoutOf, STATUS_GROUPS, statusGroup, isDryRun, trigger, filterRuns, statusCounts, unreadRuns, percentile,
    nodeTree, timeline, currentExecutions, failedNode, prefill, schemaType, longText, fieldText, fieldValue, errorCause, runErrorCause, fieldError, headline, tokens, workflowStats, fingerprint };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.studioLib = api;
})(this);
