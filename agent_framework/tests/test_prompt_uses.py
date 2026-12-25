"""Tests for the list of nodes that still have the prompt a recommendation replaces."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from agent_framework.application import analytics as uc
from agent_framework.application.context import AppContext
from agent_framework.core import open_store
from agent_framework.core.records import Recommendation
from agent_framework.tests.test_analytics import Recorder
from agent_framework.tests.test_analytics import _task as _ran
from agent_framework.tests.test_mcp_tools import _task as _node
from agent_framework.tests.test_mcp_tools import _workflow
from agent_framework.tests.test_studio import _has_playwright

OLD = "You answer the question of the user."
NEW = "You answer the question of the user with yes or no."
IN_FILE = {"source_type": "file", "file_path": "shared/system.md"}
OTHER_SCHEMA = {"source_type": "inline", "inline": {"type": "object", "title": "Other"}}


def _save(root: Path, workflow_id: str, prompt: Any, version: str = "1.0.0", **more: Any) -> None:
    source = {"source_type": "inline", "inline": prompt} if isinstance(prompt, str) else prompt
    definition = {
        **_workflow(_node("answer", [], system_prompt=source, **more)),
        "workflow_id": workflow_id,
        "version": version,
    }
    (root / "workflows" / f"{workflow_id}_v{version}.json").write_text(json.dumps(definition))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Four workflows with the old prompt, one with another; "flow" ran."""
    for folder in ("workflows", "prompts/shared"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "prompts/shared/system.md").write_text(OLD)
    _save(tmp_path, "flow", OLD)
    _save(tmp_path, "filed", IN_FILE)
    _save(tmp_path, "extra", OLD, output_schema=OTHER_SCHEMA)
    _save(tmp_path, "other", "Something else")
    _save(tmp_path, "broken", {"source_type": "file", "file_path": "missing/system.md"})
    with open_store(str(tmp_path / "store.sqlite")) as store:
        Recorder(store).run([_ran(node_id="answer")], workflow_id="flow")
    return tmp_path


@pytest.fixture
def ctx(root: Path) -> Iterator[AppContext]:
    ctx = AppContext.from_settings(
        root / "store.sqlite", root / "workflows", prompt_dirs=[root / "prompts"]
    )
    yield ctx
    ctx.close()


def _propose(ctx: AppContext, kind: str = "prompt") -> None:
    prompt = NEW if kind == "prompt" else None
    uc.propose_recommendation(ctx, "flow", "answer", kind, "Be clear", "Why", "mcp", prompt)


def _shown(ctx: AppContext) -> Recommendation:
    """The recommendation, the same on the workflow's page and in the Inbox."""
    [shown] = uc.workflow_recommendations(ctx, "flow", None).recommendations
    [item] = uc.list_recommendations(ctx).items
    assert item.recommendations == [shown]
    return shown


def _uses(ctx: AppContext) -> List[Tuple[str, Any, bool]]:
    uses = _shown(ctx).uses
    assert uses is not None
    return [(u.workflow_id, u.prompt_file, u.same_schema) for u in uses]


def test_lists_every_node_with_the_old_prompt(ctx: AppContext) -> None:
    _propose(ctx)
    assert _uses(ctx) == [
        ("extra", None, False),
        ("filed", "shared/system.md", True),
        ("flow", None, True),
    ]
    assert [u.file for u in _shown(ctx).uses or []][-1] == "flow_v1.0.0.json"


def test_nodes_changed_since_drop_off(root: Path, ctx: AppContext) -> None:
    _propose(ctx)
    _save(root, "flow", NEW, "1.0.10")  # the newest version counts, by number
    _save(root, "flow", OLD, "1.0.9")
    assert [name for name, *_ in _uses(ctx)] == ["extra", "filed"]
    (root / "prompts/shared/system.md").write_text(NEW)
    _save(root, "extra", IN_FILE, "1.0.1")
    assert _uses(ctx) == []


def test_only_for_prompts(ctx: AppContext) -> None:
    _propose(ctx, "schema")
    assert _shown(ctx).uses is None


_SAVE_SCRIPT = """
const { chromium } = require("playwright");
const [url, steps] = [process.argv[1], JSON.parse(process.argv[2])];
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  page.on("dialog", (dialog) => dialog.accept());
  const card = async () => {
    await page.goto("about:blank");
    await page.goto(`${url}/#/analytics/flow`);
    await page.locator(".recommendations .log-heading").waitFor();
    return page.locator(".recommendation.prompt");
  };
  const seen = [];
  const look = async () => {
    const shown = await card();
    seen.push(await shown.count() ? await shown.locator(".prompt-uses li").allInnerTexts() : "closed");
  };
  await look();
  const link = await (await card()).locator(".prompt-uses a").first().getAttribute("href");
  if (process.env.STUDIO_SHOTS) await (await card()).screenshot({ path: `${process.env.STUDIO_SHOTS}/uses.png` });
  await page.getByRole("button", { name: "Try this prompt" }).click();
  await page.waitForURL(/create/);
  for (const [name, definition] of steps) {
    if (definition) {
      await page.goto("about:blank");
      await page.goto(`${url}/#/runs`);
      await page.evaluate(([n, d]) => localStorage.setItem("workflow-studio.draft", JSON.stringify({ text: JSON.stringify(d), name: n })), [name, definition]);
      await page.goto("about:blank");
      await page.goto(`${url}/#/create`);
    }
    await page.getByRole("button", { name: "Save as" }).click();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await page.getByText("Saved as").waitFor();
    await page.waitForLoadState("networkidle"); // what the save closes
    await look();
  }
  process.stdout.write(JSON.stringify({ seen, link }));
  await browser.close();
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(not _has_playwright(), reason="needs Node.js with Playwright and a Chromium")
def test_the_studio_closes_it_with_the_last_node(root: Path, ctx: AppContext) -> None:
    pytest.importorskip("fastapi")
    from agent_framework.studio import create_app
    from agent_framework.tests.test_studio_ui import _serving

    _propose(ctx)
    steps: List[Tuple[str, Any]] = [("", None)]  # the copy that "Try this prompt" opens
    for workflow_id in ("extra", "filed"):
        path = root / "workflows" / f"{workflow_id}_v1.0.0.json"
        definition: Dict[str, Any] = {**json.loads(path.read_text()), "version": "1.0.1"}
        prompt = {"source_type": "inline", "inline": NEW}
        definition["nodes"][0]["agent_component"]["system_prompt"] = prompt
        steps.append((f"{workflow_id}_v1.0.1.json", definition))
    app = create_app(root / "store.sqlite", root / "workflows", prompt_dirs=[root / "prompts"])
    with _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _SAVE_SCRIPT, url, json.dumps(steps)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    extra, filed = "extra / answer inline, other output schema", "filed / answer shared/system.md"
    assert json.loads(done.stdout) == {
        "seen": [[extra, filed, "flow / answer inline"], [extra, filed], [filed], "closed"],
        "link": "#/workflows/extra_v1.0.0.json?tab=nodes",
    }
    [decision] = uc.list_decisions(ctx, "flow").decisions
    assert (decision.kind, decision.accepted) == ("prompt", True)
