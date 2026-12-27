"""The Studio's Help: the user guide's pages, shown by static/help.js."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

pytest.importorskip("fastapi")

from agent_framework.scripts.generate_docs import anchors, headings  # noqa: E402
from agent_framework.tests.helpers import needs_browser  # noqa: E402
from agent_framework.tests.studio_helpers import _inbox_app  # noqa: E402
from agent_framework.tests.test_studio_ui import _serving  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parents[1] / "studio" / "static"
GUIDE = STATIC_DIR / "guide"
PAGES = {page.stem: page for page in GUIDE.glob("*.md")}

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")


def _node(script: str, *args: str) -> Any:
    done = subprocess.run(
        ["node", "-e", script, *args], capture_output=True, text=True, timeout=90, check=False
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _help(expression: str) -> Any:
    script = (
        "const help = require(process.argv[1]); const fs = require('fs');"
        f"process.stdout.write(JSON.stringify({expression}));"
    )
    return _node(script, str(STATIC_DIR / "help.js"), str(GUIDE))


def _parts(value: Any) -> Iterator[Any]:
    """Every string and inline element of parsed blocks."""
    if isinstance(value, list):
        for item in value:
            yield from _parts(item)
    elif isinstance(value, dict):
        yield value
        for key in ("items", "children"):
            yield from _parts(value.get(key, []))
    else:
        yield value


@pytest.fixture(scope="module")
def parsed() -> Dict[str, List[Dict[str, Any]]]:
    pages: Dict[str, List[Dict[str, Any]]] = _help(
        "Object.fromEntries(help.HELP_PAGES.map(([name]) => [name,"
        " help.parseGuide(fs.readFileSync(`${process.argv[2]}/${name}.md`, 'utf8'))]))"
    )
    return pages


@needs_node
def test_help_lists_every_page_by_its_title() -> None:
    titles = {
        name: next(headings(page.read_text(encoding="utf-8"), (1,)))[1]
        for name, page in PAGES.items()
    }
    assert dict(_help("help.HELP_PAGES")) == titles


@needs_node
def test_pages_use_only_what_the_parser_knows(parsed: Dict[str, List[Dict[str, Any]]]) -> None:
    for name, blocks in parsed.items():
        text = PAGES[name].read_text(encoding="utf-8")
        assert {b["id"] for b in blocks if b["type"] == "heading"} == anchors(PAGES[name])
        for part in _parts(blocks):  # Markdown left in the text wasn't understood
            if isinstance(part, str):
                assert not re.search(r"\*\*|\]\(|`|<!--|^\s*(\||[-+*] |\d+\. |>|#)", part), part
        # Lines that belong together (wrapped text, nested lists) would show as paragraphs
        assert not re.search(r"^[ \t]+\S|^```", text, re.M), name
        assert not re.search(r"\S\n[A-Za-z*`(]", text), name
        for table in (b["items"] for b in blocks if b["type"] == "table"):
            assert {len(row) for row in table} == {len(table[0])}, name


@needs_node
def test_a_screenshot_shows_without_its_comment() -> None:
    text = "<!-- screenshot: inbox | The Inbox -->\\n![The Inbox](images/inbox.webp)\\n"
    [block] = _help(f"help.parseGuide('{text}')")
    assert block["type"] == "p"
    assert block["children"] == [{"type": "image", "alt": "The Inbox", "src": "images/inbox.webp"}]


@needs_node
def test_every_place_has_its_help() -> None:
    places = {
        "/": "run-workflows#follow-a-run",
        "/?status=failed": "run-workflows#follow-a-run",
        "/runs/r1?tab=nodes": "run-workflows#read-the-result",
        "/workflows/a.json": "run-workflows#start-a-run",
        "/create?start": "create-workflows",
        "/create/templates": "create-workflows",
        "/create/json": "create-workflows",
        "/create/bpmn": "create-workflows#import-a-bpmn-process",
        "/inbox?filter=mine": "answer-requests",
        "/escalations/e1": "answer-requests",
        "/analytics/w": "track-quality",
        "/schedules": "run-workflows#run-on-a-schedule",
        "/settings": "getting-started#set-your-name",
        "/settings/project": "getting-started#set-up-a-model",
        "/logs": "getting-started",
    }
    found = _help(f"{json.dumps(list(places))}.map((hash) => help.helpFor(hash))")
    expected = _help(f"{json.dumps(list(places.values()))}.map((target) => help.helpHref(target))")
    assert found == expected
    assert _help("help.helpFor('/runs/r1', { status: 'failed' })") == "#/help/failed-runs"
    for target in _help("help.HELP_FOR.map(([, target]) => target)"):
        page, _, section = target.partition("#")
        assert not section or section in anchors(PAGES[page]), target


_BROWSER_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const out = {};
  for (const [size, viewport] of Object.entries({ wide: { width: 1400, height: 900 }, phone: { width: 390, height: 800 } })) {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    await page.goto(`${url}/#/schedules`);
    await page.locator("#view h1").waitFor();
    const [help] = await Promise.all([context.waitForEvent("page"), page.getByRole("link", { name: "Help", exact: true }).click()]);
    await help.locator(".help-page h1").waitFor();
    const top = await help.locator("#run-on-a-schedule").evaluate((e) => e.getBoundingClientRect().top);
    if (shots) await help.screenshot({ path: `${shots}/${size}-help.png` });
    const title = await help.locator(".help-page h1").textContent();
    const wide = await help.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    await help.locator(".help-page a", { hasText: "tries the steps" }).click();
    await help.getByRole("heading", { name: "Getting Started with the Studio" }).waitFor();
    await help.evaluate(() => scrollTo(0, 0));
    if (shots) await help.screenshot({ path: `${shots}/${size}-start.png` });
    const [list, text] = [await help.locator(".help-nav").boundingBox(), await help.locator(".help-page").boundingBox()];
    out[size] = { listFirst: list.y < text.y + 1, title, top, wide, linked: new URL(help.url()).hash, current: await help.locator(".help-nav [aria-current]").textContent() };
    await help.goto(`${url}/#/help/nope`);
    out[size].missing = await help.locator("#view .error").textContent();
    await context.close();
  }
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_help_opens_at_the_part_for_the_page(tmp_path: Path) -> None:
    with _inbox_app(tmp_path / "status.json") as client, _serving(client.app) as url:
        found = _node(_BROWSER_SCRIPT, url, os.environ.get("STUDIO_SHOTS", ""))
    for page in found.values():
        assert page["listFirst"]  # the pages' list beside or above the text
        assert page["title"] == "Run a Workflow"
        assert 0 <= page["top"] < 200  # below the header, not hidden by it
        assert page["wide"] <= 0  # nothing makes the page scroll sideways
        assert page["linked"] == "#/help/getting-started?section=try-a-dry-run"
        assert page["current"] == "Getting Started with the Studio"
        assert page["missing"] == "There is no such help page."
