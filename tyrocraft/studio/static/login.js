// Who is logged in, the login page, and the login that a page asks for when the session ends: what
// was typed stays, and the request that was refused is sent again. Uses el, fill, icon, show,
// pageHead, route and announce from app.js and access.js.
"use strict";

const session = { name: null, login: false }; // login: whether the Studio asks for one

async function loadSession() {
  try { Object.assign(session, await (await plainFetch("api/session")).json()); } catch { /* offline: the page says so */ }
  showSession();
}

function showSession() {
  const me = document.getElementById("me");
  me.hidden = !session.name;
  fill(me);
  if (session.name) {
    fill(me, el("details", { class: "menu" },
      el("summary", { class: "button icon", "aria-label": `Logged in as ${session.name}`, title: `Logged in as ${session.name}` }, icon("human")),
      el("div", { class: "menu-items" },
        el("p", {}, "You are logged in as ", el("strong", {}, session.name)),
        session.by_proxy ? null : el("button", { type: "button", onclick: logOut }, "Log out"))));
  }
}

async function sendSession(method, body) {
  const response = await plainFetch("api/session", {
    method, headers: { "content-type": "application/json" }, ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.error);
  Object.assign(session, answer);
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
    ". You got it when you were added as a user. Without one, ask who runs this Studio for a login link (",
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

// One dialog for all requests that were refused at the same time; resolves once somebody logged in
let asking = null;
function askForLogin() {
  asking ??= new Promise((resolve) => {
    const done = () => { window.removeEventListener("focus", elsewhere); dialog.remove(); asking = null; resolve(); };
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
  return asking;
}

// A change that starts programs, writes files or sends secrets needs the token again: asks for it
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
        el("p", { class: "muted", id: "confirm-hint" }, "This change can start programs, write files or send secrets. On the Studio's computer, ",
          el("code", {}, `tyrocraft tokens create NAME --user ${session.name}`), " makes a token."),
        el("div", { class: "create-actions" }, el("button", { type: "submit", class: "primary" }, "Confirm"),
          el("button", { type: "button", onclick: () => close(null) }, "Cancel"))));
    dialog.addEventListener("cancel", () => close(null));
    document.body.append(dialog);
    dialog.showModal();
  });
}

const plainFetch = window.fetch.bind(window);
window.fetch = async (url, options) => {
  const response = await plainFetch(url, options);
  if (response.status === 403) return confirmed(response, url, options);
  if (response.status !== 401 || !(asking || session.name)) return response; // else the page is the login
  const before = session.name;
  await askForLogin();
  // Somebody else doesn't send what the last person did
  if (before && before !== session.name) { announce(`You are logged in as ${session.name} now`); return response; }
  return plainFetch(url, options);
};
