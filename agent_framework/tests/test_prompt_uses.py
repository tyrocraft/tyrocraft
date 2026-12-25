"""Tests for the list of nodes that still have the prompt a recommendation replaces."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from agent_framework.application import analytics as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import BadRequest, Conflict, Invalid, NotFound
from agent_framework.application.models import PromptApplied
from agent_framework.core import AssetCatalog, open_store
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


INLINE = {"source_type": "inline", "inline": OLD}


@pytest.fixture
def stored(root: Path) -> Iterator[AppContext]:
    """The workflows "flow", "twin" (inline) and "extra" (other output schema) in the store."""
    ctx = AppContext.from_settings(root / "store.sqlite", None, assets="store")
    _store(ctx, "flow", INLINE)
    _store(ctx, "twin", INLINE)
    _store(ctx, "extra", INLINE, output_schema=OTHER_SCHEMA)
    yield ctx
    ctx.close()


def _assets(ctx: AppContext) -> AssetCatalog:
    catalog = ctx.catalog()
    assert catalog is not None
    return catalog


def _store(ctx: AppContext, workflow_id: str, prompt: Any, **more: Any) -> None:
    node = _node("answer", [], system_prompt=prompt, **more)
    definition = {**_workflow(node), "workflow_id": workflow_id, "version": "1.0.0"}
    _assets(ctx).save("workflow", f"{workflow_id}.json", json.dumps(definition))


def _apply(ctx: AppContext, prompt_file: str = "answer/system.md", **more: Any) -> PromptApplied:
    return uc.apply_prompt(ctx, "flow", _shown(ctx).id, prompt_file, "ann", **more)


def _nodes(*workflow_ids: str) -> List[Dict[str, str]]:
    return [{"workflow_id": w, "node_id": "answer"} for w in workflow_ids]


def _revisions(ctx: AppContext) -> Dict[str, Any]:
    return {a.path: a.revision for kind in ("workflow", "prompt") for a in _saved(ctx, kind)}


def _saved(ctx: AppContext, kind: str) -> List[Any]:
    return _assets(ctx).backend.list(kind)


def test_apply_points_the_nodes_to_one_stored_prompt(stored: AppContext) -> None:
    _propose(stored)
    assert _shown(stored).save_as == "answer/system.md"
    done = _apply(stored)
    assert (done.prompt_file, done.revision, done.applied) == ("answer/system.md", 1, False)
    assert done.workflows == ["flow.json", "twin.json"]
    flow = _assets(stored).get("workflow", "flow.json")
    assert (flow.revision, flow.created_by, flow.json()["version"]) == (2, "ann", "1.0.1")
    source = flow.json()["nodes"][0]["agent_component"]["system_prompt"]
    assert source == {"source_type": "file", "file_path": "answer/system.md"}
    assert _uses(stored) == [("extra", None, False)]  # left out: another output schema

    done = _apply(stored, nodes=_nodes("extra"))  # the same text: nothing to confirm
    assert (done.revision, done.workflows, done.applied) == (1, ["extra.json"], True)
    [decision] = uc.list_decisions(stored, "flow").decisions
    assert (decision.kind, decision.accepted, decision.by) == ("prompt", True, "ann")
    with pytest.raises(NotFound):
        uc.apply_prompt(stored, "flow", decision.item_id, "a/b.md", "ann")


def test_apply_to_a_shared_prompt_is_one_revision(stored: AppContext) -> None:
    _assets(stored).save("prompt", "shared/system.md", OLD)
    for workflow_id in ("flow", "twin", "extra"):
        _store(stored, workflow_id, IN_FILE)
    _propose(stored)
    before = _revisions(stored)
    assert _shown(stored).save_as == "shared/system.md"
    with pytest.raises(Conflict) as refused:
        _apply(stored, "shared/system.md")
    assert refused.value.details == {"used_by": ["extra.json", "flow.json", "twin.json"]}
    with pytest.raises(Conflict, match="also the prompt of extra / answer"):
        _apply(stored, "shared/system.md", nodes=_nodes("flow", "twin"), overwrite=True)
    assert _revisions(stored) == before
    done = _apply(stored, "shared/system.md", overwrite=True)
    assert (done.revision, done.workflows, done.applied) == (2, [], True)
    assert _revisions(stored) == {**before, "shared/system.md": 2}


@pytest.mark.parametrize(
    ("prompt_file", "why"),
    [
        ("task_clarifier/system.md", "of the package"),
        ("task_clarifier/system.txt", "hides it"),
        ("answer.md", "needs a folder"),
        ("../answer/system.md", "Invalid prompt path"),
        ("answer/system.json", "must end in"),
    ],
)
def test_apply_refuses_paths_that_would_not_work(
    stored: AppContext, prompt_file: str, why: str
) -> None:
    _propose(stored)
    before = _revisions(stored)
    with pytest.raises(BadRequest, match=why):
        _apply(stored, prompt_file)
    assert _revisions(stored) == before


def test_apply_saves_all_or_nothing(stored: AppContext) -> None:
    _propose(stored)
    child = {"workflow": "twin.json", "version": "1.0.0"}
    parent = {
        "node_id": "child",
        "node_type": "workflow",
        "dependencies": [],
        "workflow_config": child,
    }
    parent_definition = {**_workflow(parent), "workflow_id": "parent"}
    _assets(stored).save("workflow", "parent.json", json.dumps(parent_definition))
    broken = {**_workflow(_node("answer", ["nope"], system_prompt=INLINE)), "workflow_id": "bad"}
    _assets(stored).save("workflow", "bad.json", json.dumps(broken))
    before = _revisions(stored)
    with pytest.raises(Conflict, match="'parent.json' pins version 1.0.0 of 'twin.json'"):
        _apply(stored, nodes=_nodes("flow", "twin"))
    with pytest.raises(Invalid, match="'bad.json' is not a valid workflow"):
        _apply(stored, nodes=_nodes("flow", "bad"))
    with pytest.raises(Conflict, match="reload"):
        _apply(stored, nodes=_nodes("flow", "gone"))
    with pytest.raises(Invalid, match="at least one"):
        _apply(stored, nodes=[])
    assert _revisions(stored) == before
    assert _apply(stored, nodes=_nodes("flow")).workflows == ["flow.json"]


def test_apply_a_prompt_too_short_to_be_inline(stored: AppContext) -> None:
    uc.propose_recommendation(stored, "flow", "answer", "prompt", "Be brief", "Why", "mcp", "Go.")
    assert _apply(stored).workflows == ["flow.json", "twin.json"]


def test_apply_needs_the_store(ctx: AppContext) -> None:
    _propose(ctx)
    assert _shown(ctx).save_as is None
    with pytest.raises(BadRequest, match="asset store"):
        _apply(ctx)


_APPLY_SCRIPT = """
const { chromium } = require("playwright");
const url = process.argv[1];
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ deviceScaleFactor: 2 });
  const asked = [];
  page.on("dialog", (dialog) => { asked.push(dialog.message()); dialog.accept(); });
  await page.goto(url);
  await page.evaluate(() => localStorage.setItem("workflow-studio.responder", "ann"));
  await page.goto("about:blank");
  await page.goto(`${url}/#/analytics/flow`);
  const form = page.locator(".recommendation.prompt .prompt-uses");
  await form.waitFor();
  if (process.env.STUDIO_SHOTS) await page.locator(".recommendation.prompt").screenshot({ path: `${process.env.STUDIO_SHOTS}/apply.png` });
  const ticked = await form.locator("input[type=checkbox]").evaluateAll((boxes) => boxes.map((b) => b.checked));
  const name = await form.getByLabel("Prompt name").inputValue();
  await form.getByLabel("Prompt name").fill("taken/system.md");
  await form.getByLabel("Use the new prompt in extra / answer").check();
  await form.getByRole("button", { name: "Use in the ticked nodes" }).click();
  await form.waitFor({ state: "detached" });
  process.stdout.write(JSON.stringify({ ticked, name, asked: asked.length, used: asked[1].includes("user.json") }));
  await browser.close();
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(not _has_playwright(), reason="needs Node.js with Playwright and a Chromium")
def test_the_studio_applies_it_to_the_ticked_nodes(root: Path, stored: AppContext) -> None:
    pytest.importorskip("fastapi")
    from agent_framework.studio import create_app
    from agent_framework.tests.test_studio_ui import _serving

    _assets(stored).save("prompt", "taken/system.md", "Another prompt")
    _store(stored, "user", {"source_type": "file", "file_path": "taken/system.md"})
    _propose(stored)
    with _serving(create_app(root / "store.sqlite", None, assets="store")) as url:
        done = subprocess.run(
            ["node", "-e", _APPLY_SCRIPT, url],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "ticked": [False, True, True],
        "name": "answer/system.md",
        "asked": 2,
        "used": True,
    }
    assert _assets(stored).get("prompt", "taken/system.md").content == NEW
    assert uc.workflow_recommendations(stored, "flow", None).recommendations == []
