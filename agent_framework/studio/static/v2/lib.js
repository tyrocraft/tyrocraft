"use strict";
// Studio v2: helpers without the DOM, loaded before app.js (window.studioLib) and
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

  // The run list's status chips: each groups the run statuses it shows
  const STATUS_GROUPS = {
    running: ["queued", "running"],
    waiting: ["suspended"],
    failed: ["failed", "abandoned"],
    succeeded: ["succeeded"],
    cancelled: ["cancelled"],
  };

  function statusGroup(status) {
    return Object.keys(STATUS_GROUPS).find((group) => STATUS_GROUPS[group].includes(status)) || null;
  }

  function isDryRun(run) {
    return (run.tags || []).includes("dry-run");
  }

  // How a run was started, from its tags
  function trigger(run) {
    const tags = run.tags || [];
    if (tags.includes("dry-run")) return tags.includes("draft") ? "dry run · draft" : "dry run";
    if (tags.includes("scheduled")) return "scheduled";
    return "manual";
  }

  // Runs of a status group ("all": every run), without dry runs if hideDry
  function filterRuns(runs, group = "all", hideDry = false) {
    return runs.filter((run) => (!hideDry || !isDryRun(run)) && (group === "all" || statusGroup(run.status) === group));
  }

  // How many runs each chip shows: {all, running, waiting, failed, succeeded, cancelled}
  function statusCounts(runs) {
    const counts = { all: runs.length };
    for (const group of Object.keys(STATUS_GROUPS)) counts[group] = filterRuns(runs, group).length;
    return counts;
  }

  // Nearest-rank percentile of numbers (null for none)
  function percentile(values, p) {
    if (!values.length) return null;
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1))];
  }

  // The run list's overview of the last 24 hours, dry runs left out: how many runs started,
  // the share of finished ones (succeeded or failed) that succeeded, the p95 duration of
  // finished ones, and how many runs wait for a person (any age)
  function overview(runs, now = Date.now()) {
    const real = runs.filter((run) => !isDryRun(run));
    const recent = real.filter((run) => run.started_at && now - new Date(run.started_at).getTime() < DAY);
    const finished = recent.filter((run) => ["succeeded", "failed"].includes(run.status));
    const succeeded = finished.filter((run) => run.status === "succeeded").length;
    const durations = finished.map((run) => run.duration_ms).filter((ms) => typeof ms === "number");
    return {
      runs: recent.length,
      success_rate: finished.length ? succeeded / finished.length : null,
      p95_ms: percentile(durations, 95),
      waiting: real.filter((run) => run.status === "suspended").length,
    };
  }

  const api = { ago, STATUS_GROUPS, statusGroup, isDryRun, trigger, filterRuns, statusCounts, percentile, overview };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.studioLib = api;
})(this);
