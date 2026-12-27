"""The Studio by keyboard and screen reader: every page checked with axe, and what live updates do."""

import json
import os
from pathlib import Path
from typing import Any, List

import pytest

pytest.importorskip("fastapi")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework.tests.helpers import in_browser, needs_browser  # noqa: E402
from agent_framework.tests.studio_helpers import _wait_for  # noqa: E402
from agent_framework.tests.test_studio_actions import (  # noqa: E402
    _asked,
    _record,
    studio,  # noqa: F401 - the fixture
)
from agent_framework.tests.test_studio_ui import _serving  # noqa: E402

#: Installed by scripts/check_js.sh
AXE = Path(__file__).parents[2] / ".eslint" / "node_modules" / "axe-core" / "axe.min.js"
SUMMARY = "single_task_summary.json"


def _pages(studio: TestClient) -> List[str]:  # noqa: F811
    """An address of every page, with something on it."""
    waiting = _asked(studio)
    given = studio.get(f"/api/workflows/{SUMMARY}").json()["run"]["input"]
    body = {"file": SUMMARY, "input": given, "dry_run": True}
    run_id = studio.post("/api/runs", json=body).json()["run_id"]
    _wait_for(lambda: studio.get(f"/api/runs/{run_id}").json()["status"] == "succeeded")
    _record(studio.app.state.ctx.run_store(), "failed", 2, error="Boom")  # type: ignore[attr-defined]
    schema = studio.get("/api/schemas").json()["schemas"][0]["name"]
    schedule = {"workflow_file": SUMMARY, "input": given, "cron": "0 6 * * *"}
    made = studio.post("/api/schedules", json=schedule)
    assert made.status_code in (200, 201), made.text
    return [
        "/",
        "/?status=failed",
        *(f"/runs/{run_id}?tab={tab}" for tab in ("graph", "timeline", "nodes", "io", "log")),
        f"/runs/{waiting['run_id']}",
        "/runs/nope",
        "/workflows",
        *(f"/workflows/{SUMMARY}?tab={tab}" for tab in ("overview", "nodes", "plan", "definition")),
        "/workflows/reply_approval.json",
        "/create?start",
        "/create",
        "/create/templates",
        "/create/json",
        "/create/bpmn",
        "/inbox",
        f"/escalations/{waiting['escalation_id']}",
        "/analytics",
        "/analytics/single_task_summary",
        "/schedules",
        "/schedules/new",
        "/schemas",
        f"/schemas/{schema}",
        "/settings",
        "/settings/project",
        "/nowhere",
        "/logs",
        "/help",
        "/help/run-workflows",
    ]


@needs_browser
@pytest.mark.parametrize("theme, width", [("light", 1440), ("dark", 1440), ("light", 390)])
def test_every_page_is_accessible(
    studio: TestClient,  # noqa: F811
    theme: str,
    width: int,
) -> None:
    if not AXE.exists() and not os.environ.get("REQUIRE_BROWSER"):
        pytest.skip("needs axe-core: scripts/check_js.sh installs it")
    with _serving(studio.app) as url:
        found: Any = in_browser(
            url,
            f"""
            await page.setViewportSize({{ width: {width}, height: 900 }});
            await open("");
            await page.evaluate(() => localStorage.setItem("studio-theme", "{theme}"));
            const found = {{ problems: [], titles: {{}} }};
            for (const hash of {json.dumps(_pages(studio))}) {{
                const name = hash.replace(/[0-9a-f-]{{32,}}/, "ID");
                await open(`#${{hash}}`);
                await page.reload(); // each page as it opens, not as the last one left it
                await page.locator("main h1").first().waitFor();
                await page.waitForLoadState("networkidle").catch(() => {{}});
                await page.addScriptTag({{ path: {json.dumps(str(AXE))} }});
                const [problems, title, headings, over, wide] = await page.evaluate(async () => {{
                    const {{ violations }} = await axe.run(document, {{ runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"],
                        rules: {{ region: {{ enabled: false }}, "heading-order": {{ enabled: false }} }} }});
                    return [violations.map((v) => `${{v.id}}: ${{v.nodes.slice(0, 2).map((n) => n.html.slice(0, 160)).join(" / ")}}`),
                        document.title, document.querySelectorAll("h1").length,
                        document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        [...document.querySelectorAll("main *")].filter((e) => e.getBoundingClientRect().right > innerWidth + 1
                            && !e.closest(".subtabs, .chips, .table-scroll:has(> table), .graph-view")).slice(0, 4).map((e) => e.outerHTML.slice(0, 90))];
                }});
                for (const problem of problems) found.problems.push(`${{name}} ${{problem}}`);
                if (headings !== 1) found.problems.push(`${{name}} has ${{headings}} h1`);
                if (over > 0) found.problems.push(`${{name}} scrolls sideways by ${{over}} px: ${{wide.join(" / ")}}`);
                found.titles[name] = title;
            }}
            return found;
            """,
        )
    assert not found["problems"], "\n".join(found["problems"])
    titles = found["titles"]
    assert all(title.endswith(" · Workflow Studio") for title in titles.values()), titles
    assert titles["/inbox"].startswith("Inbox (1)")
    assert titles["/runs/ID"].startswith("Waiting for a person · ")
    # The tabs of a page share its title, other pages don't
    assert len(set(titles.values())) >= 20, titles


@needs_browser
def test_a_live_update_keeps_the_focus_and_says_what_is_new(
    studio: TestClient,  # noqa: F811
) -> None:
    store = studio.app.state.ctx.run_store()  # type: ignore[attr-defined]
    _record(store, "succeeded", 5)
    given = studio.get(f"/api/workflows/{SUMMARY}").json()["run"]["input"]
    body = {"file": SUMMARY, "input": given, "dry_run": True}
    with _serving(studio.app) as url:
        found = in_browser(
            url,
            f"""
            await open("#/");
            const rows = page.locator("table.runs tbody tr");
            await until(async () => await rows.count() === 5);
            const run = () => page.evaluate((body) => fetch("api/runs", {{ method: "POST", headers: {{ "content-type": "application/json" }},
                body: JSON.stringify(body) }}).then((r) => r.status), {json.dumps(body)});
            const focused = () => page.evaluate(() => document.activeElement.querySelector?.("a[href]")?.getAttribute("href")
                ?? document.activeElement.localName);
            await rows.nth(3).focus();
            const before = await focused();
            await page.evaluate(() => {{
                window.said = [];
                new MutationObserver(() => window.said.push(document.getElementById("announce").textContent))
                    .observe(document.getElementById("announce"), {{ childList: true }});
            }});
            await run();
            await until(async () => await rows.count() === 6);
            const after = await focused();
            const said = await page.evaluate(() => window.said);
            // What the row's link leads to starts at its title; a filter keeps its focus
            await page.keyboard.press("Enter");
            await page.locator(".run-hero").waitFor();
            const title = await focused();
            await open("#/");
            await page.locator(".chips button", {{ hasText: "Succeeded" }}).click();
            await page.waitForURL(/status=succeeded/);
            await page.waitForTimeout(300);
            const chip = await page.evaluate(() => document.activeElement.textContent);
            await page.reload();
            await page.locator("main h1").waitFor();
            await page.keyboard.press("Tab");
            const first = await page.evaluate(() => document.activeElement.textContent);
            await page.keyboard.press("Enter");
            return [before === after, before.startsWith("#/runs/"), said[0], title, chip.startsWith("Succeeded"), first, await focused()];
            """,
        )
    assert found == [True, True, "1 new run", "h1", True, "Skip to content", "h1"]
