"""The copy use cases: assets between store and folders, and a store to another."""

from pathlib import Path
from typing import Iterator

import pytest

from agent_framework import cli
from agent_framework.application import assets as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import BadRequest, Invalid
from agent_framework.core.assets import StoreAssets
from agent_framework.core.nosql_engine import open_store


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[AppContext]:
    monkeypatch.chdir(tmp_path)
    context = AppContext.from_store(tmp_path / "store.sqlite")
    yield context
    context.close()


def _files(root: Path) -> None:
    for kind, name in (("workflows", "a.json"), ("schemas", "s.json"), ("prompts", "p.md")):
        (root / kind).mkdir(parents=True, exist_ok=True)
        (root / kind / name).write_text(f"{kind} content")


def test_import_saves_the_folders_in_the_store(ctx: AppContext, tmp_path: Path) -> None:
    _files(tmp_path)
    result = uc.copy_assets(ctx, "import", author="ann")
    assert result["copied"] == {"workflow": 1, "schema": 1, "prompt": 1}
    assert result["direction"] == "import" and not result["dry_run"]
    assert result["folders"]["workflows"] == [str(tmp_path / "workflows")]
    stored = StoreAssets(ctx.run_store()).get("workflow", "a.json")
    assert stored is not None and stored.created_by == "ann"


def test_import_only_the_kinds_given(ctx: AppContext, tmp_path: Path) -> None:
    (tmp_path / "wf").mkdir()
    (tmp_path / "wf" / "a.json").write_text("{}")
    result = uc.copy_assets(ctx, "import", workflows="wf", kinds=["workflow"])
    assert result["copied"] == {"workflow": 1}


def test_import_reports_missing_folders(ctx: AppContext) -> None:
    with pytest.raises(Invalid) as e:
        uc.copy_assets(ctx, "import", schemas=["nope"])
    assert e.value.message == "Missing folders"
    assert e.value.errors is not None and set(e.value.errors) == {"workflows", "schemas", "prompts"}


@pytest.mark.parametrize(
    "kwargs", [{"direction": "sideways"}, {"direction": "export", "workflows": 3}]
)
def test_bad_arguments(ctx: AppContext, kwargs: dict) -> None:
    with pytest.raises(BadRequest):
        uc.copy_assets(ctx, **kwargs)


def test_export_dry_run_and_replaced_files(ctx: AppContext, tmp_path: Path) -> None:
    StoreAssets(ctx.run_store()).put("workflow", "a.json", "new")
    dry = uc.copy_assets(ctx, "export", workflows="out", dry_run=True)
    assert dry["copied"]["workflow"] == 1 and dry["replaced"] == []
    assert not (tmp_path / "out").exists()  # nothing written
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.json").write_text("old")
    dry = uc.copy_assets(ctx, "export", workflows="out", dry_run=True)
    assert dry["replaced"] == [str(tmp_path / "out" / "a.json")]
    uc.copy_assets(ctx, "export", workflows="out")
    assert (tmp_path / "out" / "a.json").read_text() == "new"
    assert (tmp_path / "schemas").is_dir()  # every folder, so the settings can name it


def test_copy_store_and_dry_run(ctx: AppContext, tmp_path: Path) -> None:
    StoreAssets(ctx.run_store()).put("workflow", "a.json", "{}")
    dry = uc.copy_store(ctx, "new.json", dry_run=True)
    assert dry["copied"] and dry["dry_run"] and not (tmp_path / "new.json").exists()
    result = uc.copy_store(ctx, "new.json")
    assert result["target"] == str(tmp_path / "new.json") and result["source"] == ctx.store
    with open_store(result["target"]) as new:
        assert StoreAssets(new).get("workflow", "a.json") is not None


def test_copy_store_refuses_a_store_that_is_not_empty(ctx: AppContext) -> None:
    StoreAssets(ctx.run_store()).put("workflow", "a.json", "{}")
    uc.copy_store(ctx, "new.json")
    for dry_run in (True, False):
        with pytest.raises(Invalid, match="not empty"):
            uc.copy_store(ctx, "new.json", dry_run=dry_run)


def test_copy_store_refuses_the_same_store(ctx: AppContext) -> None:
    with pytest.raises(Invalid, match="it is the store in use"):
        uc.copy_store(ctx, "store.sqlite")
    with pytest.raises(BadRequest):
        uc.copy_store(ctx, " ")


def test_cli_dry_run_and_author(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.chdir(tmp_path)
    _files(tmp_path)
    store = str(tmp_path / "s.sqlite")
    cli.main(["assets", "import", store, "--workflows", "workflows", "--dry-run"])
    assert capsys.readouterr().out.strip() == "Would import 1 workflows"
    cli.main(["assets", "import", store, "--workflows", "workflows", "--author", "bo"])
    assert capsys.readouterr().out.strip() == "Imported 1 workflows"
    with open_store(store) as engine:
        asset = StoreAssets(engine).get("workflow", "a.json")
        assert asset is not None and asset.created_by == "bo"
    cli.main(["assets", "export", store, str(tmp_path), "--dry-run"])
    assert capsys.readouterr().out.splitlines() == [
        "Would export 1 workflows, 0 schemas, 0 prompts"
    ]
    cli.main(["store", "copy", store, str(tmp_path / "n.json"), "--dry-run"])
    assert capsys.readouterr().out.startswith(f"Would copy 1 documents to {tmp_path / 'n.json'}")
    assert not (tmp_path / "n.json").exists()
