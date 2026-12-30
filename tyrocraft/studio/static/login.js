// Who is logged in, the login page, and the login that a page asks for when the session ends: what
// was typed stays, and the request that was refused is sent again. Uses el, fill, icon, show,
// pageHead, route and announce from app.js and access.js, and users.js.
"use strict";

const session = { name: null, login: false }; // login: whether the Studio asks for one

async function loadSession() {
  try {
    const before = session.name && { ...session };
    let answer = await (await plainFetch("api/session")).json();
    // Without a role in the page's group, only the address without it says who it is
    if (GROUP && !answer.name) answer = { ...await (await plainFetch("api/session", {}, false)).json(), role: null };
    if (answer.error) { session.error = answer.error; showSession(); return; } // e.g. the proxy's user isn't one here
    if (before && !answer.name) { // the session ended: what was typed stays
      session.name = null;
      if (!asking) askForLogin().then(() => { if (session.name !== before.name) personChanged(); });
      return;
    }
    Object.assign(session, answer, { error: null });
    if (before && before.name !== session.name) personChanged();
    else if (before && before.role !== session.role) roleChanged();
  } catch { /* offline: the page says so */ }
  showSession();
}

// Somebody else logged in, in another tab: nothing of the person before stays on screen
function personChanged() {
  ownTokens = [];
  tokenLimits = {};
  activity = null;
  shownToken = null;
  fill(document.getElementById("notice"));
  loadTokens().then(showSession);
  route();
  announce(`You are logged in as ${session.name} now`);
}

// Somebody changed the role while the page is open. What is typed there stays; without a role,
// the group's data goes
function roleChanged() {
  if (!session.role) { route(); return; }
  fill(document.getElementById("notice"), el("div", { class: "notice" },
    `Your role in this group is ${roleName(session.role)} now. `,
    el("button", { type: "button", onclick: () => { fill(document.getElementById("notice")); route(); } }, "Show the page for it")));
}

// Where somebody without a role in the default group works
function ownGroup() {
  const groups = Object.keys(session.groups ?? {});
  if (GROUP || !session.name || session.role || !groups.length || location.hash.startsWith("#/login")) return false;
  location.replace(groupLink(groups[0], location.hash || "#/"));
  return true;
}

// Whoever loses the key of the encrypted store loses the data: a super admin sees this until they have a copy
let keyShown = null; // the place that the notice names: it isn't drawn again while somebody uses it
function showKeyNotice() {
  const place = session.name ? session.back_up_key ?? null : null;
  if (place === keyShown) return;
  keyShown = place;
  const notice = document.getElementById("key-notice");
  if (!place) return void fill(notice);
  const error = el("p", { class: "error", role: "alert" });
  fill(notice, el("div", { class: "notice warning" },
    el("p", {}, el("strong", {}, "Keep a copy of the key to your data. "), "This project is encrypted, and its key is in ", el("code", {}, place),
      ". Without the key, nobody can read the data any more or restore it. ", el("code", {}, "tyrocraft store key --show"),
      " prints it in a terminal: put it into a password manager, not next to the project."),
    el("p", {}, "The key isn't for logging in. For that, from another browser or a program, make a ", el("a", { href: "#/settings" }, "personal token"), "."),
    error,
    el("button", { type: "button", onclick: async () => {
      try {
        await sendSession("PUT", { key_backed_up: true });
        document.getElementById("view").focus();
      } catch (problem) { fill(error, problem.message); }
    } }, "I have a copy")));
}

function showSession() {
  showKeyNotice();
  const me = document.getElementById("me");
  me.hidden = !session.name;
  document.querySelector('header [data-section="logs"]').hidden = Boolean(session.name) && !mayDo("creator");
  showGroups();
  const open = Boolean(me.querySelector("details[open]"));
  const restore = keepFocus(me);
  if (!session.name) return void fill(me);
  const ending = ownTokens.filter(endsSoon);
  const warnings = activity?.warnings ?? [];
  const item = (href, label) => el("a", { href }, label);
  fill(me, el("details", { class: "menu", ...(open ? { open: "" } : {}) },
    el("summary", { class: "button icon", "aria-label": `Logged in as ${session.name}${ending.length ? ", a token expires soon" : ""}${warnings.length ? ", look at your logins" : ""}`, title: `Logged in as ${session.name}` },
      icon("human"), ending.length || warnings.length ? el("span", { class: "mark-dot" }) : null),
    el("div", { class: "menu-items" },
      el("p", {}, "You are logged in as ", el("strong", {}, session.name), session.role ? `, ${roleName(session.role)}` : null),
      ending.map((t) => el("p", { class: "error" }, `Your token ${t.name} expires on ${new Date(t.expires_at).toLocaleDateString()}.`)),
      warnings.length ? el("p", { class: "error" }, `${warnings[0].text}.${warnings.length > 1 ? ` There ${warnings.length === 2 ? "is 1 more warning" : `are ${warnings.length - 1} more warnings`}.` : ""}`) : null,
      item("#/settings", "Your roles and tokens"),
      mayDo("admin") ? item("#/members", "Members of the group") : null,
      mayDo("super_admin") ? item("#/users", "Users and groups") : null,
      session.by_proxy ? null : el("button", { type: "button", onclick: logOut }, "Log out"))));
  restore();
}

let sending = null; // the login or logout on its way
async function sendSession(method, body) {
  sending = plainFetch("api/session", {
    method, headers: { "content-type": "application/json" }, ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const response = await sending;
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  Object.assign(session, answer);
  if (method === "POST") {
    if (GROUP) await loadSession(); // in the page's group
    loadTokens().then(showSession);
  }
  showSession();
}

async function logOut() {
  await sendSession("DELETE");
  location.hash = "#/login";
}

function loginForm(done) {
  const input = el("input", { type: "password", autocomplete: "off", required: "", spellcheck: "false", "aria-describedby": "login-hint login-error" });
  const error = el("p", { class: "error", id: "login-error", role: "alert" });
  return el("form", { class: "login-form", onsubmit: async (event) => {
    event.preventDefault();
    fill(error);
    try {
      await sendSession("POST", { token: input.value });
      done();
    } catch (problem) {
      fill(error, problem.message);
      input.focus();
      input.select();
    }
  } },
  el("label", {}, "Personal token", input),
  el("p", { class: "muted", id: "login-hint" }, "It starts with ", el("code", {}, "tyro_"),
    ". You got it when you were added as a user. Without one: if you run this Studio yourself, start it again, which logs you in; else ask who does for a login link (",
    el("code", {}, "tyrocraft users link NAME"), ") and open it in another tab."),
  error,
  el("button", { type: "submit", class: "primary" }, "Log in"));
}

// #/login, or #/login/CODE: the one-time link that tyrocraft studio opens
async function renderLogin(code) {
  let problem = null;
  if (code) {
    history.replaceState(null, "", "#/login"); // the code works once: not in the history
    try {
      await sendSession("POST", { code });
      location.replace("#/");
      return;
    } catch (error) { problem = error.message; }
  }
  show(pageHead("Log in"),
    problem ? el("p", { class: "error", role: "alert" }, problem) : null,
    session.error ? el("p", { class: "error", role: "alert" }, session.error) : null, // the proxy's user isn't one here
    session.name ? el("p", {}, `You are logged in as ${session.name}.`) : null,
    loginForm(() => { if (location.hash.startsWith("#/login")) location.hash = "#/"; else route(); }));
}

// A login ends the browser's session before, so what was sent just then is refused although
// somebody is logged in: here (the link that tyrocraft studio opens), or in another tab, whose
// answer with the new cookie may take a moment
async function loggedInAnew() {
  await sending?.catch(() => {});
  await loadSession();
  if (session.name) return true;
  await new Promise((resolve) => { setTimeout(resolve, 500); });
  await loadSession();
  return Boolean(session.name);
}

// One dialog for all requests that were refused at the same time; resolves once somebody logged in
let asking = null;
function askForLogin() {
  asking ??= loggedInAnew().then((anew) => { if (anew) asking = null; else return loginDialog(); });
  return asking;
}

function loginDialog() {
  return new Promise((resolve) => {
    const done = () => { window.removeEventListener("focus", elsewhere); dialog.remove(); asking = null; resolve(); checkLimits(); };
    // Somebody may have logged in in another tab
    const elsewhere = async () => { await loadSession(); if (session.name) done(); };
    const dialog = el("dialog", { class: "login-dialog", "aria-labelledby": "login-title" },
      el("h2", { id: "login-title" }, "Your session has ended"),
      el("p", {}, "Log in again to go on. What you typed on this page is still there."),
      loginForm(done));
    dialog.addEventListener("cancel", (event) => event.preventDefault());
    dialog.addEventListener("close", () => { if (dialog.isConnected) dialog.showModal(); }); // Escape twice
    window.addEventListener("focus", elsewhere);
    document.body.append(dialog);
    dialog.showModal();
  });
}

// A change that lets somebody in, starts programs, writes files or sends secrets needs the token again: asks for it
// and sends the request once more, with the token
async function confirmed(response, url, options = {}) {
  let answer = await response.clone().json().catch(() => ({}));
  while (answer.confirm) {
    const token = await askForToken(answer.error);
    if (!token) return response;
    response = await plainFetch(url, { ...options, headers: { ...options.headers, "x-confirm-token": token } });
    answer = response.status === 403 ? await response.clone().json() : {};
  }
  return response;
}

function askForToken(reason) {
  return new Promise((resolve) => {
    const input = el("input", { type: "password", autocomplete: "off", required: "", "aria-describedby": "confirm-hint" });
    const close = (token) => { dialog.remove(); resolve(token); };
    const dialog = el("dialog", { class: "login-dialog", "aria-labelledby": "confirm-title" },
      el("h2", { id: "confirm-title" }, "Confirm that it is you"),
      el("p", { role: "alert" }, reason),
      el("form", { class: "login-form", onsubmit: (event) => { event.preventDefault(); close(input.value); } },
        el("label", {}, "Personal token", input),
        el("p", { class: "muted", id: "confirm-hint" }, "An open browser isn't enough for this: it can let somebody in for longer, start programs, write files or send secrets. On the Studio's computer, ",
          // The proxy's login goes before that of a link
          ...(session.by_proxy ? [el("code", {}, `tyrocraft tokens create NAME --user ${session.name}`), " makes a token."]
            : [el("code", {}, `tyrocraft users link ${session.name}`), " makes a login link: for 15 minutes after it, nothing asks for a token."])),
        el("div", { class: "create-actions" }, el("button", { type: "submit", class: "primary" }, "Confirm"),
          el("button", { type: "button", onclick: () => close(null) }, "Cancel"))));
    dialog.addEventListener("cancel", () => close(null));
    document.body.append(dialog);
    dialog.showModal();
  });
}

const browserFetch = window.fetch.bind(window);
const plainFetch = (url, options, grouped = true) => browserFetch(grouped && typeof url === "string" ? inGroup(url) : url, options);
window.fetch = async (url, options) => {
  const response = await plainFetch(url, options);
  if (response.status === 403) { loadSession(); return confirmed(response, url, options); } // the role may have changed
  if (response.status !== 401 || !(asking || session.name)) return response; // else the page is the login
  const before = session.name;
  await askForLogin();
  // Somebody else doesn't send what the last person did
  if (before && before !== session.name) { announce(`You are logged in as ${session.name} now`); return response; }
  return plainFetch(url, options);
};
