"use strict";
// Workflow Studio: the log (#/logs) of the Studio, its workers and their runs, as one stream
// (GET api/logs). The page follows the newest records while its list is at the bottom;
// scrolling up, opening a record or selecting text stops that, and older records load on the
// way up. Uses el, fill, show, pageHead, choice, copyButton, fetchJson, setLive, prefs,
// setPref, generation, treeState, jsonTree and jsonBox from app.js and settings.js (called after both are loaded).

const LOG_PAGE = 100; // records per request
const LOG_POLL_MS = 2000;
const LOG_ROWS = 2000; // while following, older rows above these are dropped (they load again)
const LOG_EDGE = 24; // px from the bottom that count as "at the bottom"
const LOG_LINE = 500; // characters of a message its line holds, more than fit in one
const logFilter = { source: "", q: "" }; // kept while the page is open; the level is a preference
let logPage = null; // the page on screen: { generation, catchUp }

function logsUrl(cursor = {}) {
  const [source, workflow] = logFilter.source.startsWith("workflow:")
    ? ["", logFilter.source.slice("workflow:".length)] : [logFilter.source, ""];
  const query = { level: prefs().logsLevel, source, workflow_id: workflow, q: logFilter.q, limit: LOG_PAGE, ...cursor };
  return `api/logs?${new URLSearchParams(Object.entries(query).filter(([, value]) => value !== ""))}`;
}

function logRow(record, onopen) {
  const lib = window.studioLib;
  const origin = record.run_id
    ? el("a", { href: `#/runs/${encodeURIComponent(record.run_id)}`, title: `Open run ${record.run_id}` },
      record.workflow_name || record.workflow_id || record.run_id.slice(0, 8))
    : el("span", { class: "muted" }, lib.logOrigin(record.logger));
  return el("tr", { "data-seq": record.seq, "data-level": record.level },
    el("td", { class: "mono log-time", title: new Date(record.logged_at).toLocaleString() }, lib.logTime(record.logged_at, Date.now())),
    el("td", {}, el("span", { class: `log-level ${record.level.toLowerCase()}` }, record.level)),
    el("td", { class: "log-origin" }, origin),
    el("td", { class: "mono log-node" }, record.node_id || ""),
    logMessage(record, onopen));
}

// A record's cell with its message on one line; a click opens it in full, the JSON in it as
// trees, with its details. What is open stays open when the page is drawn again (treeState).
function logMessage(record, onopen = () => {}) {
  const key = `log:${record.run_id}:${record.seq ?? record.logged_at}`;
  const details = el("div", { class: "log-details" });
  const message = el("button", { type: "button", class: "link log-message" });
  let parts = null; // read once it opens
  const draw = () => {
    const open = treeState.get(key) === true;
    if (open && !parts) {
      parts = window.studioLib.messageParts(record.message);
      const [first, ...rest] = parts;
      fill(details, (first.text === undefined ? parts : rest).map((part, i) => logPart(part, `${key}/${i}`)), logDetails(record));
    }
    message.textContent = open ? parts[0].text ?? "JSON" : record.message.slice(0, LOG_LINE);
    message.setAttribute("aria-expanded", String(open));
    details.hidden = !open;
  };
  message.addEventListener("click", () => {
    if (!document.getSelection().isCollapsed) return; // selected its text, e.g. to copy it
    treeState.set(key, treeState.get(key) !== true);
    draw();
    onopen();
  });
  draw();
  return el("td", { class: "log-cell" }, message, details);
}

// A part of an open message: text, or JSON with its nested objects and arrays folded
function logPart(part, key) {
  return part.text === undefined
    ? jsonBox(part.value, key, "JSON", "log", 1)
    : part.text.trim() ? el("p", { class: "mono log-text" }, part.text.trim()) : null;
}

function logDetails(record) {
  const fact = (name, value) => (value ? [el("dt", {}, name), el("dd", { class: "mono" }, value)] : []);
  return [
    record.exception ? el("p", { class: "log-error" }, window.studioLib.errorLine(record.exception)) : null,
    el("dl", {}, fact("Logger", record.logger), fact("Written at", record.module && `${record.module}:${record.line}`),
      fact("Step", record.node_id), fact("Run", record.run_id)),
    record.exception ? el("details", {}, el("summary", {}, "Technical details"),
      el("pre", { class: "mono" }, record.exception), copyButton("Copy", record.exception, "Copy the traceback")) : null,
  ];
}

async function renderLogs(first) {
  if (logPage?.generation === generation) return logPage.catchUp(); // the tab is visible again
  const mine = generation;
  const current = () => mine === generation;
  let after, before; // cursors: what is logged next, and older records (null: none)
  let following = true;
  let unseen = 0;
  let request = 0; // bumped when the filters change: drops answers to the previous ones
  let loadingOlder = false;
  let polling = false;
  let pollTimer = null;

  const body = el("tbody", {});
  const empty = el("p", { class: "log-empty muted" });
  const older = el("p", { class: "log-older muted" });
  const box = el("div", { class: "log-box", tabindex: "0", role: "region", "aria-label": "Log records, newest last", "aria-live": "off" },
    older,
    el("table", {}, gridColumns([0.5, 0.5, 0.5, 0.5], 0), el("thead", {}, el("tr", {}, ["Time", "Level", "Source", "Step", "Message"].map((name, i) =>
      el("th", { scope: "col", class: ["", "", "log-origin", "log-node", ""][i] }, name)))), body),
    empty);
  const jump = el("button", { type: "button", class: "primary log-jump", hidden: "" });
  const state = el("span", { class: "muted", role: "status" });
  const off = el("p", { class: "muted", hidden: "" }, "New records are not stored: the log level is off. ",
    el("a", { needs: "admin", href: "#/settings/project" }, "Change it in Settings"));

  const toEnd = () => { box.scrollTop = box.scrollHeight; };
  const describe = () => {
    jump.hidden = following;
    jump.textContent = unseen ? `${unseen} new ${unseen === 1 ? "record" : "records"} ↓` : "Jump to latest ↓";
    state.textContent = following ? "Following new records" : "Not following: scroll down or jump to the latest";
    older.textContent = before === null ? (body.rows.length ? "No older records" : "") : loadingOlder ? "Loading older records…" : "Scroll up for older records";
    older.hidden = !older.textContent;
    empty.hidden = Boolean(body.rows.length) || before !== null;
    empty.textContent = logFilter.q || logFilter.source || prefs().logsLevel ? "No records match these filters." : "Nothing logged yet.";
  };
  const stopFollowing = () => { if (following) { following = false; unseen = 0; describe(); } };
  const follow = () => { following = true; unseen = 0; trim(); describe(); toEnd(); };
  const trim = () => {
    if (body.rows.length <= LOG_ROWS) return;
    while (body.rows.length > LOG_ROWS) body.rows[0].remove();
    before = Number(body.rows[0].dataset.seq);
  };
  const rows = (records) => records.map((record) => logRow(record, stopFollowing));
  const selecting = () => {
    const selection = document.getSelection();
    return Boolean(selection && !selection.isCollapsed && box.contains(selection.anchorNode));
  };

  const start = (page) => {
    request++; // drops a poll still on its way from the previous cursor
    fill(body, rows(page.records));
    after = page.next_after;
    before = page.next_before;
    off.hidden = page.stored_level !== null;
    follow();
    loadOlder();
  };

  // Loads older records while the list's top is near: also until the first screen is full,
  // and on through pages in which the filters match nothing
  async function loadOlder() {
    if (loadingOlder) return;
    loadingOlder = true;
    const asked = request;
    try {
      while (current() && asked === request && before !== null && box.scrollTop < 200) {
        describe();
        const page = await fetchJson(logsUrl({ before }));
        if (!current() || asked !== request) break;
        const fromEnd = box.scrollHeight - box.scrollTop;
        body.prepend(...rows(page.records));
        before = page.next_before;
        if (following) toEnd(); else box.scrollTop = box.scrollHeight - fromEnd; // what is read stays in place
      }
    } catch { /* the next scroll or poll tries again */ }
    loadingOlder = false;
    if (current()) { describe(); if (asked !== request) loadOlder(); }
  }

  async function catchUp() {
    clearTimeout(pollTimer);
    if (!current() || polling) return;
    if (document.hidden) { pollTimer = setTimeout(catchUp, LOG_POLL_MS); return; }
    polling = true;
    const asked = request;
    try {
      let page;
      do {
        page = await fetchJson(logsUrl({ after }));
        if (!current() || asked !== request) break;
        const caughtUp = page.next_after === after;
        after = page.next_after;
        off.hidden = page.stored_level !== null;
        if (selecting()) stopFollowing();
        body.append(...rows(page.records));
        if (!following) unseen += page.records.length;
        if (page.records.length) { if (following) follow(); else describe(); }
        if (caughtUp) break;
      } while (page.records.length === LOG_PAGE);
      if (current()) setLive("on");
    } catch {
      if (current()) setLive("offline");
    }
    polling = false;
    if (current()) pollTimer = setTimeout(catchUp, LOG_POLL_MS);
  }

  async function filter() {
    const asked = ++request;
    try {
      const page = await fetchJson(logsUrl());
      if (current() && asked === request) start(page);
    } catch (error) {
      if (current() && asked === request) { fill(body); before = null; describe(); empty.hidden = false; empty.textContent = error.message; }
    }
  }

  box.addEventListener("scroll", () => {
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < LOG_EDGE;
    if (atEnd && !following) follow(); else if (!atEnd) stopFollowing();
    if (box.scrollTop < 200) loadOlder();
  });
  jump.addEventListener("click", () => { follow(); box.focus({ preventScroll: true }); });

  const level = choice(prefs().logsLevel, [["", "All levels"], ["INFO", "INFO and above"], ["WARNING", "WARNING and above"], ["ERROR", "ERROR and above"]],
    (value) => { setPref("logsLevel", value); filter(); });
  level.setAttribute("aria-label", "Lowest level shown");
  const sources = [["", "All sources"], ["runs", "Runs"], ["process", "Studio and workers"]];
  const { workflow_ids: workflows } = await fetchJson("api/runs?limit=1").catch(() => ({ workflow_ids: [] }));
  if (!current()) return;
  const source = choice(logFilter.source, [...sources, ...workflows.map((id) => [`workflow:${id}`, id])],
    (value) => { logFilter.source = value; filter(); });
  source.setAttribute("aria-label", "Source");
  let typing = null;
  const search = el("input", { type: "search", class: "list-search", value: logFilter.q, "aria-label": "Search the log",
    placeholder: "Search message, logger or run ID" });
  search.addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(() => { logFilter.q = search.value.trim(); filter(); }, 250);
  });

  show(pageHead("Logs", "What the Studio, its workers and their runs log"), off,
    el("div", { class: "toolbar" }, level, source, search),
    el("div", { class: "log-frame" }, box, jump), el("p", { class: "log-state" }, state));
  logPage = { generation: mine, catchUp };
  start(first);
  pollTimer = setTimeout(catchUp, 0);
}
