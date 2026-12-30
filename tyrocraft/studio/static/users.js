"use strict";
// What the login allows (roles and groups), and the pages for it: your tokens on #/settings, the
// members of a group (#/members), and users and groups (#/users). The server decides what somebody
// may do; the pages only don't offer what it would refuse.
// Uses el, fill, show, pageHead, fetchJson, time and copyButton from app.js, session from login.js.

const ROLES = ["viewer", "runner", "creator", "admin", "super_admin"];
const ROLE_WORDS = {
  viewer: "sees everything", runner: "starts runs and answers requests", creator: "changes workflows, schedules and lessons",
  admin: "manages the members and settings of the group", super_admin: "manages the server, with every group",
};
const roleName = (role) => (role === "super_admin" ? "super admin" : role);
const EXPIRES_SOON = 14 * 86400e3;

// The group whose project the page shows: in its address, so that a link and a tab keep theirs
const GROUP = new URLSearchParams(location.search).get("group");
// What the browser keeps for one group; for default as without groups
const groupKey = (name) => (GROUP && GROUP !== "default" ? `${name}.${GROUP}` : name);
const groupLink = (name, hash = "#/") => `?group=${encodeURIComponent(name)}${hash}`;

// An address of the API for the page's group, unless it names one
function inGroup(url) {
  if (!GROUP || !/^api\//.test(url) || /[?&]group=/.test(url)) return url;
  return `${url}${url.includes("?") ? "&" : "?"}group=${encodeURIComponent(GROUP)}`;
}

function mayDo(role) {
  return !session.login || ROLES.indexOf(session.role) >= ROLES.indexOf(role);
}

// Why an action isn't offered
const needsRole = (role) => `This needs the role ${roleName(role)}; yours is ${roleName(session.role) ?? "none"}`;

// Says it for a moment, on top of everything, also of a dialog
let deniedTimer = null;
function sayDenied(role) {
  let hint = document.getElementById("denied-hint");
  if (!hint) {
    hint = el("p", { id: "denied-hint", popover: "manual", "aria-hidden": "true" }); // announce says it to screen readers
    document.body.append(hint);
  }
  fill(hint, needsRole(role));
  hint.hidePopover(); // shown anew, it is above a dialog that opened meanwhile
  hint.showPopover();
  clearTimeout(deniedTimer);
  deniedTimer = setTimeout(() => hint.hidePopover(), 5000);
  announce(needsRole(role));
}

// The pages that take a role, by their address
const PAGE_ROLES = [
  [/^\/create/, "creator"], [/^\/schedules\/./, "creator"], [/^\/settings\/project/, "admin"],
  [/^\/logs/, "creator"], [/^\/members/, "admin"], [/^\/users/, "super_admin"],
  [/^\/learning/, "admin"],
];
function pageRole(hash) {
  const role = PAGE_ROLES.find(([address]) => address.test(hash))?.[1];
  return role && !mayDo(role) ? role : null;
}

function renderDenied(role) {
  show(pageHead("Not for your role"), el("p", {}, `${needsRole(role)}. `, "An admin of the group can change it."));
}

// The page of somebody who has no role in the group that the address names, or in any
function renderNoGroup() {
  const groups = Object.keys(session.groups ?? {});
  if (!GROUP || !groups.length) {
    show(pageHead("No group yet"), el("p", {}, `You are logged in as ${session.name}, without a role in a group. Ask an admin of yours to add you by this name.`));
    return;
  }
  show(pageHead("Nothing found"),
    el("p", {}, "There is nothing here, or it isn't for you. Your groups:"),
    el("ul", {}, groups.map((name) => el("li", {}, el("a", { href: groupLink(name) }, name)))));
}

// ---------------------------------------------------------------- the group switcher

async function showGroups() {
  const place = document.getElementById("groups");
  place.hidden = Object.keys(session.groups ?? {}).length < 2;
  if (place.hidden) return;
  let { groups } = { groups: Object.keys(session.groups).map((name) => ({ name, role: session.groups[name], open_count: 0 })) };
  try { ({ groups } = await fetchJson("api/groups")); } catch { /* without the counts */ }
  if (place.querySelector("details[open]")) return; // somebody is choosing
  const here = GROUP ?? "default";
  const others = groups.filter((g) => g.name !== here && g.open_count).length;
  const focused = place.contains(document.activeElement);
  fill(place, el("details", { class: "menu" },
    el("summary", { "aria-label": `Group ${here}${others ? `, requests wait in ${others} other${others === 1 ? "" : "s"}` : ""}`, title: "Switch the group" },
      icon("package"), el("span", { class: "group-name" }, here), others ? el("span", { class: "count" }, String(others)) : null),
    el("div", { class: "menu-items" }, groups.map((g) => el("a", { href: groupLink(g.name), ...(g.name === here ? { "aria-current": "true" } : {}) },
      el("span", {}, g.name, el("span", { class: "muted small" }, g.problem ? "can't be opened" : roleName(g.role))),
      g.open_count ? el("span", { class: "count", title: `${g.open_count} open` }, String(g.open_count), el("span", { class: "sr-only" }, " open")) : null)))));
  if (focused) place.querySelector("summary").focus();
}

// ---------------------------------------------------------------- tokens

let ownTokens = [];
let tokenLimits = {}; // max_days, login_ends_at: how long a new one can be valid
// In its last quarter, so that a token for a few days isn't announced from the start
const endsSoon = (token) => {
  if (!token.expires_at || token.name.startsWith("commands on the server, for")) return false; // they renew themselves
  const [made, ends] = [new Date(token.created_at), new Date(token.expires_at)];
  return ends > Date.now() && ends - Date.now() < Math.min(EXPIRES_SOON, (ends - made) / 4);
};

let activityLimit = 100;
let activity = null; // where the tokens and logins are used, with warnings; null: not known
async function loadActivity() {
  if (!session.name || session.limited) { activity = null; return; }
  const { name } = session;
  try {
    const found = await fetchJson(`api/logins?limit=${activityLimit}`);
    if (session.name === name) activity = found; // else somebody else logged in meanwhile
  } catch { /* the next time */ }
}

async function loadTokens() {
  if (!session.name) return;
  if (session.limited) { ownTokens = []; tokenLimits = {}; return; } // it may not see them
  loadActivity().then(showSession); // not waited for: the page would be drawn again while somebody types
  try { ({ tokens: ownTokens, ...tokenLimits } = await fetchJson("api/tokens")); } catch { ownTokens = []; tokenLimits = {}; }
}

// Coming back to the page: somebody may have logged in again in another tab, and new tokens end by that login
let limitsChanged = null; // of the form for tokens: draws what the limits change, if they did
async function checkLimits() {
  if (document.hidden || !session.name || !limitsChanged) return;
  await loadSession(); // somebody else gets a page of their own
  const { name, limited } = session;
  if (!name) return; // askForLogin comes back here once somebody logged in
  try {
    const { tokens, ...limits } = limited ? { tokens: [] } : await fetchJson("api/tokens");
    if (session.name !== name) return;
    ownTokens = tokens;
    tokenLimits = limits;
    limitsChanged();
  } catch { /* what is shown stays, until the next time */ }
}
window.addEventListener("focus", checkLimits); // also from another window, while this one was in sight
document.addEventListener("visibilitychange", checkLimits);

function select(options, attrs = {}) {
  return el("select", attrs, options.map(([value, label]) => el("option", { value }, label)));
}

// A control under its label. Named by the label alone: around a select, that would have its options in it
function labelled(text, control) {
  control.setAttribute("aria-label", text);
  return el("label", {}, text, control);
}

// Sends a change; the error goes into message. True if it worked
async function change(message, method, url, body) {
  fill(message);
  try {
    const response = await fetch(url, { method, headers: { "content-type": "application/json" }, ...(body ? { body: JSON.stringify(body) } : {}) });
    const answer = await response.json();
    if (response.ok) return answer;
    fill(message, el("p", { class: "error" }, answer.error));
  } catch (error) { fill(message, el("p", { class: "error" }, error.message)); }
  return null;
}

// A new token: the only time it is shown
function newToken(created, whose = "Your new token") {
  return el("div", { class: "notice new-token", role: "status" },
    el("p", {}, el("strong", {}, `${whose}. Copy it now: it is not shown again.`)),
    el("div", { class: "token-row" }, el("code", { class: "mono" }, created.token), copyButton("Copy", created.token, "Copy the token")),
    el("p", {}, created.expires_at ? ["It works until ", time(created.expires_at), "."] : "It doesn't expire.",
      created.made_with ? " It ends with the token you made it with, at the latest." : null,
      created.only_from ? ` It only works from ${created.only_from.join(", ")}.` : null));
}

const EXPIRY = [["30", "30 days"], ["90", "90 days"], ["365", "1 year"], ["never", "Never"]];

// What the server's longest time for tokens (max_token_days) leaves of these
function expiryChoices(most) {
  if (!most) return EXPIRY;
  const left = EXPIRY.filter(([days]) => Number(days) <= most); // never is no number
  return left.some(([days]) => Number(days) === most) ? left : [...left, [String(most), `${most} day${most === 1 ? "" : "s"}`]];
}

// The tokens that end with this one, as they were made with it, or with one of those
function madeWith(token) {
  const ending = new Set([token.token_id]);
  // A set takes what is added while it is gone through
  for (const id of ending) for (const t of ownTokens) if (t.made_with === id) ending.add(t.token_id);
  return ownTokens.filter((t) => t !== token && ending.has(t.token_id));
}

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

async function stopRuns(message, url) {
  const done = await change(message, "DELETE", `${url}?stop_runs=true`);
  if (done) fill(message, el("p", { class: done.problem || done.runs_active ? "error" : null }, `${plural(done.runs_stopped, "run")} told to stop.${done.runs_active ? ` ${done.runs_active} can't be stopped.` : ""}${done.problem ? ` ${done.problem}.` : ""}`));
}

// Revokes a token. Its runs go on without it, so if there are any, asks whether to stop them, too
async function revoke(message, url) {
  let active = { runs: [], others: 0 };
  try { active = await fetchJson(`${url}/runs`); } catch { /* revoking doesn't wait for this: the answer counts them again */ }
  const count = active.runs.length + active.others;
  const some = active.runs.slice(0, 5).map((r) => `\n- ${r.workflow_name ?? r.run_id} (${r.group})`).join("");
  const stop = count > 0 && confirm(`${plural(count, "run")} started with it ${count === 1 ? "isn't" : "aren't"} finished:${some}${count > 5 ? "\n- …" : ""}\n\nStop ${count === 1 ? "it" : "them"}, too? If you don't know ${count === 1 ? "it" : "them"}, choose OK. With Cancel, only the token is revoked.`);
  const done = await change(message, "DELETE", stop ? `${url}?stop_runs=true` : url);
  if (!done) return;
  const said = [done.runs_stopped ? `${plural(done.runs_stopped, "run")} told to stop.` : null,
    done.runs_active ? `${plural(done.runs_active, "run")} started with it ${done.runs_active === 1 ? "goes" : "go"} on.` : null,
    done.problem ? `${done.problem}.` : null].filter(Boolean);
  if (said.length) fill(message, el("p", { class: done.problem ? "error" : null }, `The token is revoked. ${said.join(" ")}`),
    done.runs_active ? el("button", { type: "button", onclick: () => stopRuns(message, url) }, "Stop them, too") : null);
}

// Who changed the user's own access: so that they notice a token or login link they didn't make
function accessChanges() {
  const place = el("section", { class: "settings-card", "aria-label": "Changes to your access" });
  const shown = el("div", {});
  fill(place, el("h3", {}, "Changes to your access"), shown);
  const load = async (limit = 10) => {
    let found;
    try { found = await fetchJson(`api/tokens/changes?limit=${limit}`); } catch (error) { fill(shown, el("p", { class: "error" }, error.message)); return; }
    fill(shown,
      found.changes.length ? el("table", { class: "runs plain" },
        el("thead", {}, el("tr", {}, ["When", "By", "Change"].map((h) => el("th", {}, h)))),
        el("tbody", {}, found.changes.map((c) => el("tr", {}, el("td", {}, time(c.at)), el("td", {}, c.by), el("td", {}, c.change)))))
        : el("p", { class: "empty" }, "None yet."),
      found.total > found.changes.length ? el("button", { type: "button", onclick: () => load(limit + 50) }, `Show more (${found.changes.length} of ${found.total})`) : null);
  };
  return { place, load };
}

function tokensSection(changes) {
  const section = el("section", { class: "settings-card", "aria-label": "Your tokens" });
  const message = el("div", { role: "alert" });
  const shown = el("div", {});
  const list = el("div", {});
  const name = el("input", { type: "text", required: "", maxlength: "80", placeholder: "e.g. laptop" });
  const expires = el("select", {});
  const limits = el("div", {});
  let drawn = null; // the limits on screen
  const drawLimits = (chosen = expires.value) => {
    drawn = JSON.stringify(tokenLimits);
    const choices = expiryChoices(tokenLimits.max_days);
    fill(expires, choices.map(([value, label]) => el("option", { value }, label)));
    const usual = choices.some(([value]) => value === "90") ? "90" : choices.at(-1)[0];
    expires.value = choices.some(([value]) => value === chosen) ? chosen : usual;
    fill(limits, tokenLimits.login_ends_at ? el("p", { class: "muted" }, "Your login depends on a token that ends ", time(tokenLimits.login_ends_at),
      ". New ones end then too, at the latest. For longer, log in with a new login link, and create them then: ",
      session.super_admin ? ["on the Studio's computer, ", el("code", {}, `tyrocraft users link ${session.name}`), " makes one."] : "ask a super admin for one.") : null);
  };
  const group = select([["", "All my groups"], ...Object.keys(session.groups).map((g) => [g, g])]);
  const role = select([["", "All I may do"], ...ROLES.slice(0, 4).map((r) => [r, `At most ${r}`])]);
  const from = el("input", { type: "text", autocomplete: "off", spellcheck: "false", placeholder: "everywhere" });
  const draw = () => fill(list, ownTokens.length ? el("table", { class: "runs plain" },
    el("thead", {}, el("tr", {}, ["Token", "For", "Last used", "Expires", ""].map((h) => el("th", {}, h || el("span", { class: "sr-only" }, "Actions"))))),
    el("tbody", {}, ownTokens.map((t) => el("tr", { "data-id": t.token_id },
      el("td", {}, t.name, ownTokens.filter((o) => o.token_id === t.made_with).map((o) => el("div", { class: "muted small" }, `made with ${o.name}`))),
      el("td", {}, [t.only_group, t.max_role && `at most ${t.max_role}`, t.only_from && `only from ${t.only_from.join(", ")}`].filter(Boolean).join(", ") || "everything"),
      el("td", {}, t.last_used_at ? time(t.last_used_at) : "never"),
      el("td", {}, t.expires_at ? time(t.expires_at) : "never", endsSoon(t) ? [" ", el("span", { class: "error small" },
        tokenLimits.login_ends_at && tokenLimits.login_ends_at <= t.expires_at ? "Soon: get a login link" : "Soon: make a new one")] : null),
      el("td", { class: "row-action" }, el("button", { type: "button", "aria-label": `Revoke ${t.name}`, onclick: async () => {
        const more = madeWith(t).map((o) => o.name);
        if (!confirm(`Revoke the token ${t.name}? What uses it stops working at once.${more.length ? ` So does what was made with it: ${more.join(", ")}.` : ""}`)) return;
        await revoke(message, `api/tokens/${encodeURIComponent(t.token_id)}`);
        await reload();
      } }, icon("bin"), "Revoke")))))) : el("p", { class: "empty" }, "No tokens."));
  const reload = async () => { const restore = keepFocus(section); await loadTokens(); draw(); drawLimits(); await changes.load(); restore(); showSession(); };
  const form = el("form", { class: "access-form", "data-unsaved": "", onsubmit: async (event) => {
    event.preventDefault();
    const created = await change(message, "POST", "api/tokens", {
      name: name.value, expires: expires.value === "never" ? "never" : Number(expires.value), only_group: group.value || null, max_role: role.value || null,
      ...(from.value.trim() ? { only_from: from.value.trim().split(/[\s,;]+/) } : {}) });
    if (!created) return;
    fill(shown, newToken(created));
    form.reset();
    drawLimits("90");
    typed = false;
    await reload();
  } },
  labelled("What it is for", name), labelled("Expires after", expires),
  labelled("Group", group), labelled("Role", role), labelled("Only from (IP addresses or networks)", from),
  el("button", { type: "submit", class: "primary" }, icon("plus"), "Create token"));
  fill(section, el("h3", {}, "Your tokens"),
    el("p", { class: "muted" }, "For commands, programs and MCP clients, and to log in with. Whoever has one can do what you can, within its limits."),
    shown, limits, form, message, list);
  draw();
  drawLimits("90");
  // Only if they changed: a click that brings somebody back may be on what would be replaced
  limitsChanged = () => {
    if (!section.isConnected || JSON.stringify(tokenLimits) === drawn) return;
    const restore = keepFocus(section);
    draw();
    drawLimits();
    restore();
  };
  loadTokens().then(() => { draw(); drawLimits(); });
  changes.load();
  return section;
}

// Where the tokens and logins are used, and what may be somebody else's doing
function activitySection() {
  const section = el("section", { class: "settings-card", "aria-label": "Where you are logged in" });
  const message = el("div", { role: "alert" });
  const shown = el("div", { tabindex: "-1" });
  let all = false;
  const place = (p) => [p.address ?? (p.more ? "several" : "not known"), p.here ? el("span", { class: "muted small" }, " (you, now)") : null,
    p.new ? [" ", el("strong", {}, "new")] : null];
  const what = (p) => (p.kind === "token" ? `Token ${p.name ?? "that has ended"}` : p.kind === "proxy" ? "Login of your organisation" : "Browser");
  const draw = () => {
    if (!activity) return void fill(shown, el("p", { class: "muted" }, "This can't be shown right now."));
    const { warnings, logins, places, total, until } = activity; // until: of what is shown, not of a later one
    const some = all ? places : places.slice(0, 10);
    fill(shown,
      warnings.length ? el("div", { class: "notice warning" },
        el("ul", {}, warnings.map((w) => el("li", {}, w.text, " (", time(w.at), ")"))),
        el("p", {}, "If that isn't you or a program of yours, revoke the token if it still works, with its runs. If it is, or once you did, it needs no more warning."),
        el("button", { type: "button", onclick: async () => {
          const answer = await change(message, "POST", "api/logins/seen", { until });
          if (answer) { activity = answer; draw(); shown.focus(); showSession(); announce(answer.warnings.length ? "There are new warnings" : "The warnings are gone"); }
        } }, icon("check"), "I know about this")) : null,
      logins.length ? [el("h4", {}, "Browsers you are logged in with"), el("table", { class: "runs plain" },
        el("thead", {}, el("tr", {}, ["Browser", "Since", "Last used", ""].map((h) => el("th", {}, h || el("span", { class: "sr-only" }, "Actions"))))),
        el("tbody", {}, logins.map((l) => el("tr", { "data-id": l.login_id },
          el("td", {}, l.program ?? "not known", l.address ? el("div", { class: "muted small" }, l.address) : null, l.token ? el("div", { class: "muted small" }, `ends with the token ${l.token}`) : null),
          el("td", {}, time(l.created_at)), el("td", {}, time(l.last_used_at)),
          el("td", { class: "row-action" }, l.here ? el("span", { class: "muted" }, "this one") : el("button", { type: "button", "aria-label": `Log out ${l.program ?? "the browser"} of ${new Date(l.created_at).toLocaleString()}`, onclick: async () => {
            if (await change(message, "DELETE", `api/logins/${encodeURIComponent(l.login_id)}`)) await reload();
          } }, "Log out"))))))] : null,
      el("h4", {}, "Used from"),
      places.length ? el("table", { class: "runs plain" },
        el("thead", {}, el("tr", {}, ["Address", "Program", "Login", "Last", "Refused"].map((h) => el("th", {}, h)))),
        el("tbody", {}, some.map((p) => el("tr", {}, el("td", {}, place(p)), el("td", {}, p.program),
          el("td", {}, what(p), p.ended ? el("span", { class: "muted small" }, " (ended)") : null),
          el("td", {}, time(p.last_at), el("div", { class: "muted small" }, "since ", time(p.first_at))), el("td", { class: "num" }, p.refused || ""))))) : el("p", { class: "empty" }, "Nothing yet."),
      some.length < places.length ? el("button", { type: "button", onclick: () => { all = true; draw(); shown.focus(); } }, `Show ${places.length} of ${total}`)
        : places.length < total ? el("button", { type: "button", onclick: async () => { activityLimit = total; await loadActivity(); draw(); shown.focus(); } }, `Show all ${total}`) : null);
  };
  const reload = async () => { const restore = keepFocus(section); await loadActivity(); draw(); restore(); showSession(); };
  fill(section, el("h3", {}, "Where you are logged in"),
    el("p", { class: "muted" }, "From which addresses, and with which programs, your tokens and logins were used in the last 90 days. The programs say themselves what they are."),
    message, shown);
  if (activity) draw();
  loadActivity().then(draw);
  return section;
}

function rolesSection() {
  const message = el("div", { role: "alert" });
  const groups = Object.entries(session.groups);
  return el("section", { class: "settings-card", "aria-label": "Your roles" },
    el("h3", {}, "Your roles"),
    session.super_admin ? el("p", {}, `You are super admin (${ROLE_WORDS.super_admin}).`)
      : groups.length ? el("ul", {}, groups.map(([name, role]) => el("li", {}, el("strong", {}, name), `: ${roleName(role)} (${ROLE_WORDS[role]})`)))
        : el("p", {}, "None yet."),
    session.by_proxy ? null : el("div", { class: "create-actions" }, el("button", { type: "button", onclick: async () => {
      if (!confirm("Log out in every browser, also here? Tokens keep working.")) return;
      if (!await change(message, "DELETE", "api/session?everywhere=1")) return;
      Object.assign(session, { name: null, role: null, groups: {} });
      showSession();
      location.hash = "#/login";
    } }, "Log out everywhere")), message);
}

// ---------------------------------------------------------------- members of the group

const roleSelect = (roles, value, label, onchange) => {
  const box = select(roles.map((r) => [r, roleName(r)]), { "aria-label": label, onchange: () => onchange(box) });
  box.value = value;
  return box;
};

function renderMembers(data) {
  const message = el("div", { role: "alert" });
  const roleOf = (name) => `api/users/${encodeURIComponent(name)}/role`;
  const name = el("input", { type: "text", required: "", autocomplete: "off", spellcheck: "false" });
  const role = select(ROLES.slice(0, 4).map((r) => [r, `${r}: ${ROLE_WORDS[r]}`]));
  role.value = "runner";
  const set = async (who, value, from) => {
    if (who === session.name && !session.super_admin && !confirm(`Change your own role to ${value}? You may not be able to take it back.`)) { from(); return; }
    if (await change(message, "PUT", roleOf(who), { role: value })) { typed = false; if (who === session.name) await loadSession(); route(); } else from();
  };
  show(pageHead("Members", `Who works in the group ${data.group}. Super admins aren't listed: they have every group.`),
    el("form", { class: "access-form", "data-unsaved": "", onsubmit: (event) => { event.preventDefault(); set(name.value.trim(), role.value, () => name.focus()); } },
      labelled("Name, exactly as they log in", name), labelled("Role", role),
      el("button", { type: "submit", class: "primary" }, icon("plus"), "Add")),
    message,
    data.members.length ? el("table", { class: "runs plain" },
      el("thead", {}, el("tr", {}, ["Name", "Role", ""].map((h) => el("th", {}, h || el("span", { class: "sr-only" }, "Actions"))))),
      el("tbody", {}, data.members.map((m) => el("tr", { "data-id": m.name },
        el("td", {}, m.name, m.disabled ? el("span", { class: "muted" }, " (disabled)") : null),
        el("td", {}, roleSelect(ROLES.slice(0, 4), m.role, `Role of ${m.name}`, (box) => set(m.name, box.value, () => { box.value = m.role; }))),
        el("td", { class: "row-action" }, el("button", { type: "button", "aria-label": `Remove ${m.name}`, onclick: () => {
          if (confirm(`Remove ${m.name} from ${data.group}? They lose access at once.`)) set(m.name, "none", () => {});
        } }, icon("bin"), "Remove"))))))
      : el("p", { class: "empty" }, "Nobody yet. Add somebody by the name they log in with."));
}

// ---------------------------------------------------------------- users and groups, for super admins

let shownToken = null; // of the user just made, until route() leaves the page
async function loadUsers() {
  const [{ users }, { groups }] = await Promise.all([fetchJson("api/users"), fetchJson("api/groups")]);
  return { users, groups };
}

function renderUsers({ users, groups }) {
  const message = el("div", { role: "alert" });
  const done = (answer) => { if (answer) { typed = false; route(); } };
  const token = shownToken;
  const name = el("input", { type: "text", required: "", autocomplete: "off", spellcheck: "false" });
  const role = select(ROLES.map((r) => [r, `${roleName(r)}: ${ROLE_WORDS[r]}`]));
  role.value = "runner";
  const group = select(groups.map((g) => [g.name, g.name]));
  group.value = GROUP ?? "default";
  role.addEventListener("change", () => { group.disabled = role.value === "super_admin"; });
  const act = (label, symbol, run) => el("button", { type: "button", onclick: run }, icon(symbol), label);
  const rolesOf = (user) => (user.super_admin ? "super admin, in every group"
    : Object.entries(user.groups).map(([g, r]) => `${g}: ${r}`).join(", ") || "no group yet");
  const userRow = (user) => {
    const url = `api/users/${encodeURIComponent(user.name)}`;
    const own = user.name === session.name;
    return el("tr", { "data-id": `user ${user.name}` },
      el("td", {}, user.name, user.disabled ? el("span", { class: "muted" }, " (disabled)") : null),
      el("td", {}, rolesOf(user)),
      el("td", { class: "row-action" }, own ? el("span", { class: "muted" }, "you") : el("div", { class: "row-buttons", role: "group", "aria-label": user.name },
        user.disabled ? null : act("Login link", "copy", async () => {
          const link = await change(message, "POST", "api/login-links", { name: user.name });
          if (link) {
            const address = new URL(link.path.replace(/^\//, ""), document.baseURI.replace(/[?#].*$/, "")).href;
            fill(message, el("div", { class: "notice", role: "status" }, el("p", {}, `This link logs ${user.name} in once, until ${time(link.expires_at)}:`),
              el("div", { class: "token-row" }, el("code", { class: "mono" }, address), copyButton("Copy", address, "Copy the link"))));
          }
        }),
        act(user.disabled ? "Enable" : "Disable", user.disabled ? "check" : "stop", async () => {
          if (user.disabled || confirm(`Disable ${user.name}? They are logged out at once, and their tokens stop working.`)) done(await change(message, "PUT", `${url}/disabled`, { disabled: !user.disabled }));
        }),
        act("Delete", "bin", async () => {
          if (confirm(`Delete the user ${user.name}, with their tokens? What they did keeps their name.`)) done(await change(message, "DELETE", url));
        }))));
  };
  const groupRow = (g) => {
    const url = `api/groups/${encodeURIComponent(g.name)}`;
    return el("tr", { "data-id": `group ${g.name}` },
      el("td", {}, el("a", { href: groupLink(g.name) }, g.name), g.problem ? el("div", { class: "error small" }, g.problem) : null),
      el("td", {}, el("a", { href: groupLink(g.name, "#/members") }, "Members")),
      el("td", { class: "row-action" }, g.name === "default" ? el("span", { class: "muted" }, "the server's own") : el("div", { class: "row-buttons", role: "group", "aria-label": g.name },
        act("Rename", "edit", async () => {
          const to = prompt(`The new name of ${g.name}:`, g.name);
          if (!to || to === g.name) return;
          const renamed = await change(message, "PUT", url, { name: to });
          if (renamed && g.name === GROUP) location.href = groupLink(renamed.name, "#/users"); else done(renamed);
        }),
        act("Delete", "bin", async () => {
          const typedName = prompt(`This stops the runs of ${g.name} and deletes all of its data for good.\n\nType its name to go on:`);
          if (typedName === null) return;
          const deleted = await change(message, "POST", `${url}/delete`, { confirm: typedName });
          if (deleted && g.name === GROUP) location.href = "?group=default#/users"; else done(deleted);
        }))));
  };
  const newGroup = el("input", { type: "text", required: "", maxlength: "40", autocomplete: "off", spellcheck: "false" });
  const table = (heads, rows) => el("table", { class: "runs plain" },
    el("thead", {}, el("tr", {}, heads.map((h) => el("th", {}, h || el("span", { class: "sr-only" }, "Actions"))))), el("tbody", {}, rows));
  show(pageHead("Users and groups", "Everybody who can log in, and the groups they work in. Each group has its own workflows, runs and settings."),
    message, token ? newToken(token.token, `The token of ${token.user.name}`) : null,
    el("h2", {}, "Users"),
    el("form", { class: "access-form", "data-unsaved": "", onsubmit: async (event) => {
      event.preventDefault();
      const made = await change(message, "POST", `api/users?group=${encodeURIComponent(group.value)}`, { name: name.value, role: role.value });
      if (made) shownToken = made;
      done(made);
    } },
    labelled("Name", name), labelled("Role", role), labelled("Group", group),
    el("button", { type: "submit", class: "primary" }, icon("plus"), "Add user")),
    table(["Name", "Roles", ""], users.map(userRow)),
    el("h2", {}, "Groups"),
    el("form", { class: "access-form", "data-unsaved": "", onsubmit: async (event) => {
      event.preventDefault();
      done(await change(message, "POST", "api/groups", { name: newGroup.value }));
    } }, labelled("Name", newGroup), el("button", { type: "submit", class: "primary" }, icon("plus"), "Add group")),
    table(["Group", "", ""].map((h, i) => (i === 1 ? "Who" : h)), groups.map(groupRow)));
}

// ---------------------------------------------------------------- what was typed

// A form (data-unsaved) that somebody typed in: leaving the page for another group asks first
let typed = false;
document.addEventListener("input", (event) => { if (event.target.closest?.("[data-unsaved]")) typed = true; });
window.addEventListener("beforeunload", (event) => { if (typed) event.preventDefault(); });
