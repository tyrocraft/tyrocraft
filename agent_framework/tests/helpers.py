"""Helpers that several test files share. Put new ones here, not in a test file."""

import os
import shutil
import subprocess
from functools import cache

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
