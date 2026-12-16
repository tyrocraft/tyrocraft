"""The workflow catalog use cases: workflows, schemas, saves and stored versions."""

import json
from pathlib import Path
from typing import Iterator

import pytest

from agent_framework.application import workflows as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import BadRequest, Conflict, Invalid, NotFound

EXAMPLE = (
    Path(__file__).resolve().parent.parent / "examples" / "workflows" / "single_task_summary.json"
).read_bytes()


@pytest.fixture
def files(tmp_path: Path) -> Iterator[AppContext]:
    (tmp_path / "workflows").mkdir()
    ctx = AppContext.from_settings(tmp_path / "store.json", workflows_dir=tmp_path / "workflows")
    yield ctx
    ctx.close()


@pytest.fixture
def stored(tmp_path: Path) -> Iterator[AppContext]:
    ctx = AppContext.from_settings(tmp_path / "store.sqlite", assets="store")
    yield ctx
    ctx.close()


def test_save_never_overwrites_a_file(files: AppContext, tmp_path: Path) -> None:
    saved = uc.save_workflow(files, "drafts/a.json", EXAMPLE)
    assert saved["file"] == "drafts/a.json" and saved["valid"] is True
    assert (tmp_path / "workflows" / "drafts" / "a.json").read_bytes() == EXAMPLE
    with pytest.raises(Conflict):
        uc.save_workflow(files, "drafts/a.json", EXAMPLE)
    listed = [w["file"] for w in uc.list_workflows(files)["workflows"] if not w["prebuilt"]]
    assert listed == ["drafts/a.json"]


@pytest.mark.parametrize("file", ["../a.json", "a.txt", ".hidden/a.json", "prebuilt:a.json"])
def test_save_refuses_unusable_names(files: AppContext, file: str) -> None:
    with pytest.raises(BadRequest):
        uc.check_save_target(files, file)


def test_prebuilt_workflows_are_listed_and_read_only(files: AppContext, stored: AppContext) -> None:
    prebuilt = [w for w in uc.list_workflows(files)["workflows"] if w["prebuilt"]]
    assert prebuilt and all(w["file"].startswith(uc.PREBUILT_PREFIX) for w in prebuilt)
    assert uc.get_workflow(files, prebuilt[0]["file"])["prebuilt"] is True
    for ctx in (files, stored):
        with pytest.raises(BadRequest):
            uc.save_workflow(ctx, prebuilt[0]["file"], EXAMPLE)


def test_store_saves_add_revisions(stored: AppContext) -> None:
    assert uc.save_workflow(stored, "a.json", EXAMPLE)["revision"] == 1
    changed = json.loads(EXAMPLE)
    changed["workflow_name"] = "Changed"
    assert uc.save_workflow(stored, "a.json", json.dumps(changed).encode())["revision"] == 2
    listing = uc.list_workflows(stored)
    assert listing["store"] is True and listing["directory"] is None
    assert uc.get_workflow(stored, "a.json")["revision"] == 2
    history = uc.asset_history(stored, "workflow", "a.json")
    assert [v["revision"] for v in history["versions"]] == [1, 2]
    with pytest.raises(NotFound):
        uc.asset_history(stored, "workflow", "missing.json")


def test_invalid_definitions_raise_invalid(files: AppContext) -> None:
    with pytest.raises(Invalid) as e:
        uc.save_workflow(files, "bad.json", b'{"workflow_id": "x"}')
    assert e.value.message == "Only a valid workflow can be saved" and e.value.errors
    detail = uc.validate_workflow(files, [1])
    assert detail["valid"] is False and detail["errors"] == ["Not a JSON object"]


def test_not_found(files: AppContext) -> None:
    with pytest.raises(NotFound):
        uc.get_workflow(files, "missing.json")
    with pytest.raises(NotFound):
        uc.get_schema(files, "missing")
    with pytest.raises(NotFound):  # files: no stored versions
        uc.asset_history(files, "workflow", "a.json")


def test_schemas_list_and_detail(files: AppContext) -> None:
    listing = uc.list_schemas(files)
    name = listing["schemas"][0]["name"]
    detail = uc.get_schema(files, name + ".json")
    assert detail["name"] == name and "used_by" in detail
