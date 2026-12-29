"""Helpers that several test files share. Put new ones here, not in a test file."""

import json
import os
import shutil
import subprocess
from functools import cache
from typing import Any

import pytest


@cache
def has_playwright() -> bool:
    """Whether the tests in a real browser can run: Node.js with Playwright and a Chromium.

    With ``REQUIRE_BROWSER`` set (CI's browser job) they have to: a missing one is an error.
    """
    found = shutil.which("node") is not None and (
        subprocess.run(
            ["node", "-e", "require('playwright')"], capture_output=True, check=False
        ).returncode
        == 0
    )
    if not found and os.environ.get("REQUIRE_BROWSER"):
        raise RuntimeError("REQUIRE_BROWSER is set, but Node.js or Playwright is missing")
    return found


def needs_browser(test):  # type: ignore[no-untyped-def]
    """Marks a test in a real browser (``-m browser``); skipped where there is none."""
    reason = "needs Node.js with Playwright and a Chromium"
    return pytest.mark.browser(pytest.mark.skipif(not has_playwright(), reason=reason)(test))


def in_browser(url: str, steps: str) -> Any:
    """What the JavaScript ``steps`` return, run with Playwright against the Studio at ``url``.

    They get ``page`` (1280 x 900), its ``context``, ``open(hash)`` to go to an address of the
    Studio, ``until(function)`` to wait until it gives something true, and ``errors``, the
    page's uncaught errors, which fail the test. Dialogs are accepted, and their texts kept in
    ``dialogs``; set ``answer.dialogs = false`` to dismiss them.
    """
    script = """
const { chromium } = require("playwright");
(async () => {
  const [url] = process.argv.slice(1);
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  context.setDefaultTimeout(20000);
  const errors = [], dialogs = [], answer = { dialogs: true };
  const watch = (page) => {
    page.on("pageerror", (error) => errors.push(String(error)));
    page.on("dialog", (dialog) => { dialogs.push(dialog.message()); 
      // The page may be gone by then, and its dialog with it
      return (answer.dialogs ? dialog.accept() : dialog.dismiss()).catch((error) => {
        if (!/Not attached to an active page|has been closed/.test(String(error))) throw error;
      });
    });
  };
  context.on("page", watch);
  const page = await context.newPage();
  const open = (hash, tab = page) => tab.goto(`${url}/${hash}`);
  const until = async (check) => {
    const end = Date.now() + 20000;
    for (;;) {
      const value = await check();
      if (value) return value;
      if (Date.now() > end) throw new Error(`timed out: ${check}`);
      await new Promise((done) => setTimeout(done, 50));
    }
  };
  const result = await (async () => { STEPS })();
  await browser.close();
  if (errors.length) throw new Error(errors.join("\\n"));
  process.stdout.write(JSON.stringify(result ?? null));
})().catch((error) => { console.error(error); process.exit(1); });
""".replace("STEPS", steps)
    done = subprocess.run(
        ["node", "-e", script, url], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)
