"use strict";
// Workflow Studio: the lessons of the agent memory (GET api/lessons). A workflow's analytics page
// lists its lessons, to reword, pin or delete (PUT, DELETE api/lessons/<id>); the Inbox asks to
// approve those proposed by people or over MCP (POST api/lessons/<id>/approve|reject). Uses el,
// fill, icon, badge, time, route, fetchJson, needName, responder and updateInboxCount from app.js,
// and sendJson from schedules.js.

// What became of a lesson: [badge status, label, explanation]
function lessonState(lesson) {
  if (lesson.status === "proposed") return ["open", "waits for approval", "Not used until a person approves it"];
  if (lesson.status === "rejected") return ["unset", "rejected", "Never used, and not proposed again"];
  if (lesson.pinned) return ["succeeded", "pinned", "Always used, also after the step's prompt or schema changes"];
  if (lesson.approved) return ["running", "approved", "Used until you delete it. A few executions run without it, to tell whether lessons help"];
  // A person's lesson belongs to no prompt or schema: one that was unpinned by an earlier version is off
  if (lesson.fingerprint === "") return ["skipped", "switched off", "Pin it to use it again"];
  if (!lesson.current) return ["skipped", "outdated", "Learned with another system prompt or output schema: used again once they are back"];
  return ["running", "learned", "Used while the mistake is recent"];
}

// Who a lesson or its change is from; "mcp" and "mcp:<name>" are what the MCP server's tools give as theirs
const proposer = (lesson) => ({ mcp: "an AI assistant (MCP)", "mcp:improvement": "the improvement workflows" }[lesson.proposed_by]
  ?? (lesson.proposed_by?.startsWith("mcp:") ? `${lesson.proposed_by.slice(4)} (MCP)` : lesson.proposed_by || "a person"));

const times = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// What is known about a lesson's use and effect
function lessonFacts(lesson) {
  const run = el("a", { href: `#/runs/${encodeURIComponent(lesson.last_run_id)}` }, time(lesson.last_seen));
  if (lesson.status !== "active") {
    return ["From ", proposer(lesson), " in the run of ", run,
      lesson.reviewed_by ? `, rejected by ${lesson.reviewed_by}` : ""];
  }
  const effect = lesson.injected
    ? ` In the prompt of ${times(lesson.injected, "execution")}, ${lesson.recurred || "none"} of which made the mistake again.`
    : " Not in a prompt yet.";
  if (lesson.proposed_by || lesson.reviewed_by) {
    return ["From ", proposer(lesson), `, approved by ${lesson.reviewed_by}. Last seen `, run, ".",
      lesson.injected ? ` In the prompt of ${times(lesson.injected, "execution")}.` : " Not in a prompt yet."];
  }
  return [`Mistake made in ${times(lesson.count, "run")}, last `, run,
    lesson.clean_runs ? `, not in the ${times(lesson.clean_runs, "run")} since.` : ".", effect];
}

const CHANGES = {
  reword: "tell the step this instead", merge: "merge these lessons into this one", delete: "delete this lesson",
  approve: "approve this lesson", reject: "reject this lesson",
};

// An open change of a lesson, to accept (in other words, if it has any) or decline
function lessonChangeBox(lesson, url, send, message) {
  const change = lesson.proposed_change;
  const input = change.text === null || change.text === undefined ? null
    : el("textarea", { rows: "3", maxlength: "1000", "aria-label": "The proposed words" });
  if (input) input.value = change.text;
  const decide = (verb) => {
    if (needName(message)) return;
    const reworded = verb === "accept" && input && input.value.trim() !== change.text ? { text: input.value } : {};
    send("POST", `${url}/changes/${encodeURIComponent(change.change_id)}/${verb}`, { responder: responder(), ...reworded });
  };
  return el("div", { class: "lesson-change" },
    el("p", {}, el("strong", {}, `Lesson change: ${CHANGES[change.action] ?? change.action}`)),
    input && !mayDo("creator") ? el("p", {}, change.text) : input,
    change.duplicates.length
      ? [el("p", {}, "Accepting deletes:"), el("ul", {}, change.duplicates.map((d) => el("li", {}, d.text)))] : null,
    el("p", {}, `Why: ${change.reason}`),
    el("p", { class: "muted" }, `From ${proposer(change)}, ${time(change.proposed_at)}`),
    el("div", { class: "recommendation-actions" },
      el("button", { needs: "creator", class: "primary", onclick: () => decide("accept") }, icon("check"), "Accept"),
      el("button", { needs: "creator", onclick: () => decide("decline") }, icon("close"), "Decline")));
}

// One lesson with what can be done about it; refresh() after a change
function lessonCard(lesson, refresh, { workflow = false } = {}) {
  const message = el("span", {});
  const url = `api/lessons/${encodeURIComponent(lesson.lesson_id)}`;
  const shownText = lesson.text || lesson.lesson;
  const proposed = lesson.status === "proposed";
  const send = async (method, path, body) => {
    const { response, body: answer } = await sendJson(method, path, body);
    if (!response.ok) return fill(message, el("span", { class: "error" }, answer.error || "Not saved"));
    updateInboxCount();
    refresh();
  };
  const input = el("textarea", { rows: "3", maxlength: "1000", "aria-label": "The lesson" });
  input.value = shownText;
  const text = el("p", {}, shownText);
  const actions = el("div", { class: "recommendation-actions" });
  const review = (verb) => {
    if (needName(message)) return;
    const reworded = verb === "approve" && input.value.trim() !== shownText ? { text: input.value } : {};
    send("POST", `${url}/${verb}`, { responder: responder(), ...reworded });
  };
  const remove = el("button", { needs: "creator", onclick: () => {
    if (confirm("Delete this lesson? It can't be undone. A mistake made again is learned again.")) send("DELETE", url);
  } }, icon("bin"), "Delete");
  const edit = () => {
    text.replaceWith(input);
    fill(actions,
      el("button", { class: "primary", onclick: () => send("PUT", url, { text: input.value }) }, icon("save"), "Save"),
      el("button", { onclick: refresh }, "Cancel"), message);
    input.focus();
  };
  if (proposed) {
    fill(actions,
      el("button", { needs: "creator", class: "primary", onclick: () => review("approve") }, icon("check"), "Approve"),
      el("button", { needs: "creator", onclick: () => review("reject") }, icon("reject"), "Reject"), message);
  } else if (lesson.status === "active") {
    fill(actions,
      el("button", { needs: "creator", onclick: edit }, icon("edit"), "Reword"),
      el("button", { needs: "creator", title: lesson.pinned ? "Leave it out for a few executions, to tell whether lessons help" : "Always use it, before other lessons",
        onclick: () => send("PUT", url, { pinned: !lesson.pinned }) }, lesson.pinned ? "Unpin" : "Pin"),
      remove, message);
  } else fill(actions, remove, message);
  const [status, label, title] = lessonState(lesson);
  const state = badge(status, label);
  state.title = title;
  return el("div", { class: "recommendation lesson" },
    el("div", { class: "recommendation-head" }, state,
      el("strong", {}, workflow ? `${lesson.workflow_id} / ${lesson.node_id}` : lesson.node_id)),
    proposed && mayDo("creator") ? input : text,
    el("p", { class: "muted" }, lessonFacts(lesson)),
    lesson.proposed_change?.status === "open" ? lessonChangeBox(lesson, url, send, message) : null,
    actions);
}

// A workflow's lessons, on its analytics page
function lessonsSection(workflowId) {
  const section = el("section", { class: "lessons-list", "aria-label": "Lessons" });
  const query = `workflow_id=${encodeURIComponent(workflowId)}`;
  const refresh = async () => {
    let data;
    try {
      data = await fetchJson(`api/lessons?${query}`);
    } catch (error) {
      return fill(section, el("p", { class: "error" }, `Can't load the lessons: ${error.message}`));
    }
    const deleteOld = async () => {
      if (!confirm(`Delete ${times(data.old_count, "old lesson")}? It can't be undone.`)) return;
      await sendJson("DELETE", `api/lessons/old?${query}`);
      refresh();
    };
    fill(section,
      el("h3", {}, "Lessons"),
      el("p", { class: "muted" }, "What the steps learned from earlier runs. The most relevant are added to their prompts."),
      data.old_count ? el("p", { class: "notice warning" },
        `${times(data.old_count, "lesson")} from an earlier version of the Studio may quote data of your runs. They are not used any more. `,
        el("button", { needs: "creator", onclick: deleteOld }, icon("bin"), "Delete them")) : null,
      data.lessons.length
        ? data.lessons.map((lesson) => lessonCard(lesson, refresh))
        : el("p", { class: "empty" }, "No lessons yet: no answer of a model broke its output schema."));
  };
  refresh();
  return section;
}

// The Inbox's lessons that wait for a person; null without any
async function waitingLessons(filter) {
  if (filter !== "open") return null;
  let data;
  try {
    data = await fetchJson("api/lessons?status=waiting");
  } catch (error) {
    return el("p", { class: "error" }, `Can't load the lessons: ${error.message}`);
  }
  if (!data.lessons.length) return null;
  return [
    el("h3", {}, "Lessons to review"),
    el("p", { class: "muted" }, "Proposed lessons, from people who helped a failed step or corrected a draft or from an AI assistant, and lesson changes. Approve what the steps " +
      "should always be told, in other words if you like. Check for personal or confidential data: it would be sent with every run."),
    data.lessons.map((lesson) => lessonCard(lesson, route, { workflow: true })),
  ];
}
