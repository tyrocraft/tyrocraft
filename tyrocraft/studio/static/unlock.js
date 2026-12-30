// The page before the Studio starts: asks for the key of the encrypted data, or shows a new one and
// asks for it again. Then the Studio itself answers at this address, and the page goes on to it.
"use strict";

(function () {
  const $ = (id) => document.getElementById(id);
  // The link in the terminal is that of the login, which the Studio takes once it runs
  const code = location.hash.match(/^#\/login\/([\w-]+)$/)?.[1] ?? "";
  let made = null; // the new key
  let other = null; // another key that was entered instead, which has to be entered twice

  const ask = async (body) => {
    const response = await fetch("api/unlock", {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ code, ...body }),
    });
    const answer = await response.json();
    if (!response.ok) throw new Error(answer.error);
    return answer;
  };
  const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

  async function goOn(next) {
    $("unlock").hidden = true;
    $("title").textContent = "The Studio starts";
    $("state").textContent = "One moment …";
    for (let tries = 0; ; tries += 1) {
      await sleep(300);
      const answers = await fetch("api/session", { cache: "no-store" }).then((r) => r.status !== 503, () => false);
      if (answers) break;
      if (tries === 60) $("state").textContent = "This takes long. The terminal in which you started the Studio says why.";
    }
    if (next) history.replaceState(null, "", next);
    location.reload();
  }

  function wrong(text) {
    $("error").textContent = text;
    $("key").focus();
    $("key").select();
  }

  $("copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(made);
      $("copy").textContent = "Copied";
    } catch { getSelection().selectAllChildren($("made")); } // not over plain HTTP: ready for Ctrl+C
  });

  $("unlock").addEventListener("submit", async (event) => {
    event.preventDefault();
    const key = $("key").value.trim();
    $("error").textContent = "";
    if (made && key !== made && key !== other && /^[0-9a-f]{64}$/i.test(key)) {
      other = key;
      $("key").value = "";
      wrong("This isn't the new key above. To use this other key, enter it once more.");
      return;
    }
    $("send").disabled = true;
    try {
      const { next } = await ask({ key });
      $("key").value = $("made").textContent = "";
      await goOn(next);
    } catch (problem) {
      wrong(problem instanceof TypeError ? "The Studio doesn't answer. Is it still running?" : problem.message);
    } finally { $("send").disabled = false; }
  });

  async function start() {
    let wanted;
    try { wanted = await ask({}); } catch { location.reload(); return; }
    if (wanted.new && !wanted.known) {
      $("title").textContent = "The Studio isn't set up yet";
      $("state").textContent = "Whoever starts it finds a link in the terminal, which makes the key of its data.";
      return;
    }
    if (wanted.new) {
      made = [...crypto.getRandomValues(new Uint8Array(32))].map((b) => b.toString(16).padStart(2, "0")).join("");
      $("title").textContent = "The key of your data";
      $("made").textContent = made;
      $("label").textContent = "Enter the key again, from your password manager";
      $("send").textContent = "Create the project";
      $("why").hidden = true;
      $("new").hidden = false;
    }
    $("hint").textContent = wanted.hint ? `${wanted.hint}.` : "";
    $("hint").hidden = !wanted.hint;
    $("unlock").hidden = false;
    $("key").focus();
  }
  start();
}());
