"use strict";
// Workflow Studio: does learning work? (#/learning, #/learning/<evaluation>[?compare=<another>]), for admins. Two
// parts that are never added up: the project's own runs (GET api/analytics/learning), and evaluations of the
// bundled cases (api/analytics/evaluations: GET, POST, DELETE, and POST …/<id>/cancel and …/<id>/continue).
// Uses el, fill, show, pageHead, crumbs, tile, badge, problems, postJson, fetchJson, saveFile and time from app.js,
// sendJson from schedules.js, and parseGuide and guideBlock from help.js (called once all are loaded).

const EVALUATION_ACTIVE = ["queued", "running"];

// The page of a location hash (route())
function learningPage(hash) {
  const [, id, query] = hash.match(/^\/learning(?:\/([^?]+))?(?:\?(.*))?$/) ?? [];
  const active = (e) => EVALUATION_ACTIVE.includes(e.status);
  if (id) {
    const compare = new URLSearchParams(query || "").get("compare");
    const own = decodeURIComponent(id);
    return {
      url: `api/analytics/evaluations/${encodeURIComponent(own)}${compare ? `?compare=${encodeURIComponent(compare)}` : ""}`,
      load: async (url) => ({ evaluation: await fetchJson(url), all: (await fetchJson("api/analytics/evaluations")).evaluations }),
      render: (data) => renderEvaluation(data, compare),
      news: (old, data) => evaluationNews(old.evaluation, data.evaluation),
      interval: (data) => (active(data.evaluation) ? RUN_REFRESH_MS : null),
    };
  }
  let real = null; // read once per visit: it goes through all runs
  return {
    url: "api/analytics/evaluations",
    load: async (url) => {
      const [evaluations, report] = await Promise.all([fetchJson(url), real ?? fetchJson("api/analytics/learning?names=true")]);
      real = report;
      return { ...evaluations, real };
    },
    render: renderLearning,
    news: (old, data) => evaluationNews(old.evaluations[0], data.evaluations[0]),
    interval: (data) => (data.evaluations.some(active) ? RUN_REFRESH_MS : null),
  };
}

function evaluationNews(old, now) {
  return now && old?.status !== now.status ? `Evaluation ${now.status}` : null;
}

function renderLearning(data) {
  show(
    pageHead("Does learning work?", "Two separate answers: what your own workflows show, and what the same test cases show with and without learning. They are never added up."),
    realLearning(data.real),
    evaluationPart(data));
}

// `columns`: on the page's grid, so that the tables under each other line up
function learningTable(head, columns, rows) {
  return el("div", { class: "table-scroll" }, el("table", {}, columns,
    el("thead", {}, el("tr", {}, head.map((title) => el("th", {}, title)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map((cell, i) => el("td", { "data-label": head[i] }, cell)))))));
}

// Part 1: the project's own runs and decisions
function realLearning(report) {
  const { usage, lessons, improvements } = report;
  const message = el("p", { class: "error", role: "status" });
  const download = async () => {
    try { // without the workflows' names, as it is to share
      saveFile(new Blob([(await fetchJson("api/analytics/learning")).markdown], { type: "text/markdown" }), "learning-report.md");
      message.textContent = "";
    } catch (error) { message.textContent = error.message; }
  };
  return el("section", { "aria-labelledby": "real-learning" },
    el("h2", { id: "real-learning" }, "Your real workflows"),
    el("p", { class: "muted" }, usage.executions
      ? `Weeks with learning: ${usage.weeks}. Steps that ran with it: ${usage.executions}, in ${usage.runs} runs of ${usage.workflows} workflows. Dry runs and evaluations don't count.`
      : "No step has run with learning yet. Switch on agent memory in a workflow, and run it."),
    el("h3", {}, "Do lessons help?"),
    el("p", {}, el("strong", {}, `${lessons.title}.`), " ", lessons.text),
    el("h3", {}, "Do applied improvements help?"),
    improvements.applied
      ? [el("p", {}, `Of ${improvements.applied} applied improvements, first answers were valid more often after ${improvements.better}, less often after ${improvements.worse}, and about as often after ${improvements.similar}. ` +
          `Too early to tell: ${improvements.too_early}. About something else: ${improvements.other}.`),
        el("p", { class: "muted" }, "This compares before with after, so other changes at the same time count too. It is weaker evidence than that on lessons, where runs with and without them happen at the same time.")]
      : el("p", {}, "No improvement was applied yet."),
    el("h3", {}, "Do people accept suggestions?"),
    report.decisions.length
      ? learningTable(["Suggested by", "Decisions", "Accepted"], gridColumns([2, 1], 1), report.decisions.map((d) => [d.title, String(d.decisions), d.rate === null ? "–" : `${d.accepted} (${percent(d.rate)})`]))
      : el("p", {}, "Nobody has decided on a suggestion yet."),
    el("h3", {}, "Is it proven?"),
    learningTable(["Criterion", "Now", "Met"], gridColumns([2, 1], 1), report.criteria.map((c) => [c.text, c.value, c.met === null ? "Can't tell from one project" : c.met ? "Yes" : "Not yet"])),
    report.workflows?.length
      ? el("details", {}, el("summary", {}, `Workflow by workflow (${report.workflows.length})`),
        learningTable(["Workflow", "Weeks", "Do lessons help?", "Decisions"], gridColumns([1.5, 0.5, 1], 1), report.workflows.map((w) => [
          el("a", { href: `#/analytics/${encodeURIComponent(w.workflow_id)}` }, w.workflow_id), String(w.weeks), w.lessons.title, String(w.decisions)])))
      : null,
    el("p", {}, el("button", { type: "button", onclick: download }, icon("download"), "Download to share"), " ",
      el("span", { class: "muted" }, "Without names, prompts or data")),
    message);
}

// Part 2: evaluations of the bundled cases
function evaluationPart(data) {
  const running = data.evaluations.find((e) => EVALUATION_ACTIVE.includes(e.status));
  const message = el("div", { role: "status" });
  return el("section", { "aria-labelledby": "evaluations" },
    el("h2", { id: "evaluations" }, "Evaluation"),
    el("p", {}, "Runs the test cases that come with the Studio, on your model, with and without what was learned from other cases: lessons, or the improvements that the scheduled improvement suggests. " +
      "Its runs and lessons are kept apart: they show up in no list, in no numbers and not in the Inbox."),
    el("p", { class: "muted" }, "The answer holds for these cases and this model. It says how often answers are valid and match the expected values, not how good a free text is, and nothing about your own workflows."),
    running ? el("p", {}, "Another one can start once ", el("a", { href: evaluationHref(running) }, "the one in progress"), " has ended.") : startForm(data, message),
    message,
    data.evaluations.length
      ? [el("h3", {}, "Evaluations so far"), learningTable(["Started", "Question", "Answer", "Model", "Cases", "Runs", "State"], gridColumns([0.5, 1, 0.5, 0.5, 0.5], 2), data.evaluations.map((e) => [
        el("a", { href: evaluationHref(e) }, time(e.created_at)), EVALUATION_KINDS[e.kind], e.title ?? "–", e.model, e.cases.join(", "), `${e.done} of ${e.total}`, evaluationBadge(e)]))]
      : el("p", { class: "muted" }, "No evaluation yet."));
}

function evaluationHref(evaluation) {
  return `#/learning/${encodeURIComponent(evaluation.evaluation_id)}`;
}

function evaluationBadge(evaluation) {
  return evaluation.cancelling ? badge("cancelled", "stopping") : badge(evaluation.status);
}

const EVALUATION_KINDS = { lessons: "Do lessons help?", improvements: "Do the suggestions of the scheduled improvement help?" };

// The most runs of a choice: what the server asks to confirm
function evaluationRuns(cases, repeat, kind = "lessons") {
  return cases.reduce((sum, c) => sum + c.training + (kind === "improvements" ? 1 : 0) + 2 * repeat * c.test, 0);
}

function startForm(data, message) {
  if (!data.model) {
    return el("p", {}, "An evaluation needs a model: ", el("a", { href: "#/settings/project" }, "set one up"), " first.");
  }
  const boxes = data.cases.map((c) => el("input", { type: "checkbox", name: c.name, checked: "" }));
  const model = el("input", { type: "text", name: "model", value: data.model, required: "" });
  const repeat = el("input", { type: "number", name: "repeat", min: "1", max: String(data.max_repeat), value: String(data.repeat), required: "" });
  const kind = el("select", { name: "kind" }, Object.entries(EVALUATION_KINDS).map(([value, label]) => el("option", { value }, label)));
  const total = el("strong", {});
  const chosen = () => data.cases.filter((_, i) => boxes[i].checked);
  const runs = () => evaluationRuns(chosen(), Number(repeat.value), kind.value);
  const count = () => { total.textContent = `Up to ${runs()} runs`; };
  count();
  const start = async (event) => {
    event.preventDefault();
    if (!chosen().length) { fill(message, el("p", { class: "error" }, "Choose at least one kind of cases.")); return; }
    const most = runs();
    if (!confirm(`Start up to ${most} runs with the model ${model.value}? Each asks the model at least once, which can cost money.`)) return;
    const button = event.target.querySelector("button");
    button.disabled = true;
    try {
      const { response, body } = await postJson("api/analytics/evaluations",
        { runs: most, cases: chosen().map((c) => c.name), model: model.value, repeat: Number(repeat.value), kind: kind.value });
      if (response.ok) { location.hash = evaluationHref(body); return; }
      fill(message, ...problems(body));
    } catch (error) { fill(message, el("p", { class: "error" }, error.message)); }
    button.disabled = false;
  };
  return el("form", { class: "value-form", onsubmit: start, oninput: count },
    el("div", { class: "field" }, el("label", {}, "Question ", kind)),
    el("fieldset", { class: "schema-object" }, el("legend", {}, "Cases"), data.cases.map((c, i) =>
      el("div", {}, el("label", { class: "check" }, boxes[i], ` ${c.title} `, el("span", { class: "muted" }, `(${c.training} to learn from, ${c.test} to compare)`))))),
    el("div", { class: "field" }, el("label", {}, "Model ", model)),
    el("div", { class: "field" }, el("label", {}, "Times that each case is compared ", repeat)),
    el("p", {}, total, el("span", { class: "muted" }, ". The model is asked at least once in each.")),
    el("button", { type: "submit", class: "primary" }, icon("play"), "Start evaluation"));
}

// One evaluation: how far it is, then its report
function renderEvaluation({ evaluation: e, all }, compare) {
  const message = el("div", { role: "status" });
  const path = `api/analytics/evaluations/${encodeURIComponent(e.evaluation_id)}`;
  const act = async (method, url, sent, done = route) => {
    try {
      const { response, body } = await sendJson(method, url, sent);
      if (response.ok) done(); else fill(message, ...problems(body));
    } catch (error) { fill(message, el("p", { class: "error" }, error.message)); }
  };
  const active = EVALUATION_ACTIVE.includes(e.status);
  const left = e.total - e.done;
  const button = (label, iconName, onclick) => el("button", { type: "button", onclick }, icon(iconName), label);
  const others = all.filter((o) => o.title && o.evaluation_id !== e.evaluation_id);
  show(
    crumbs(["#/learning", "Does learning work?"], "Evaluation"),
    pageHead(e.title ?? "Evaluation", `${EVALUATION_KINDS[e.kind]} Started ${time(e.created_at)} by ${e.started_by}, with the model ${e.model}`,
      active && !e.cancelling ? button("Cancel", "stop", () => act("POST", `${path}/cancel`, {})) : null,
      ["failed", "cancelled"].includes(e.status) ? button("Continue", "play", () => {
        if (confirm(`Go on with up to ${left} runs with the model ${e.model}?`)) act("POST", `${path}/continue`, { runs: left });
      }) : null,
      e.markdown ? button("Download", "download", () => saveFile(new Blob([e.markdown], { type: "text/markdown" }), `${e.evaluation_id}.md`)) : null,
      active ? null : button("Delete", "bin", () => {
        if (confirm("Delete this evaluation with its report?")) act("DELETE", path, undefined, () => { location.hash = "#/learning"; });
      })),
    el("p", {}, evaluationBadge(e), ` ${e.done} of up to ${e.total} runs`, e.doing ? ` · ${e.doing}` : null),
    active ? el("progress", { max: String(e.total), value: String(e.done), "aria-label": "Runs done" }) : null,
    e.error ? el("p", { class: "error" }, e.error) : null,
    message,
    e.markdown && others.length ? el("p", {}, el("label", {}, "Compare with ", el("select", {
      name: "compare",
      onchange: (event) => { location.hash = `${evaluationHref(e)}${event.target.value ? `?compare=${encodeURIComponent(event.target.value)}` : ""}`; },
    }, el("option", { value: "" }, "no other"), others.map((o) =>
      el("option", { value: o.evaluation_id, ...(o.evaluation_id === compare ? { selected: "" } : {}) }, `${time(o.created_at)}, ${o.model}: ${o.title}`))))) : null,
    e.markdown
      ? el("article", { class: "help-page" }, parseGuide(e.markdown).filter((b) => b.level !== 1).map(guideBlock))
      : active ? el("p", { class: "muted" }, "The report comes when it has ended. You can leave this page: it goes on.") : null);
}

if (typeof module !== "undefined" && module.exports) module.exports = { evaluationRuns };
