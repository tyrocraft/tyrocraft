"""Settings of a project with ``assets: store``: kept in its store, apart from the server's."""

import json
import time
from dataclasses import fields
from pathlib import Path
from typing import Any, Dict

import pytest

from tyrocraft.application import settings as uc
from tyrocraft.application.access import add_user
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Conflict, Forbidden, Invalid
from tyrocraft.application.project_settings import (
    ADMIN_SETTINGS,
    SERVER_SETTINGS,
    SettingsError,
    StudioSettings,
    load_settings,
    save_settings,
)
from tyrocraft.application.roles import acting_as
from tyrocraft.core.nosql_engine import copy_store, open_store

MCP = {"mcpServers": {"files": {"command": "files-server", "env": {"API_TOKEN": "${FILES}"}}}}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project of an earlier version, with everything in its file."""
    (tmp_path / "mcp.json").write_text(json.dumps(MCP))
    path = tmp_path / "studio.json"
    save_settings(
        path,
        StudioSettings(
            store="s.sqlite", assets="store", mcp="mcp.json", max_jobs=3, base_url="http://llm/v1"
        ),
    )
    return path


def _open(path: Path, **options: Any) -> AppContext:
    return AppContext.from_settings(settings_path=path, **options)


def test_every_setting_has_an_owner() -> None:
    """A new one is a super admin's until somebody adds it to ADMIN_SETTINGS."""
    names = {f.name for f in fields(StudioSettings)}
    assert names - ADMIN_SETTINGS - set(SERVER_SETTINGS) == {
        *("mcp", "model_registry", "base_url", "api_key_env", "unattended_tools")
    }
    assert names >= ADMIN_SETTINGS


def test_an_earlier_projects_settings_move_once(project: Path) -> None:
    before = load_settings(project)
    ctx = _open(project, reads=True)
    assert ctx.settings == before and load_settings(project) == before  # a reader moves nothing
    ctx.close()
    for _ in range(2):
        ctx = _open(project)
        assert ctx.settings.max_jobs == 3 and ctx.settings.base_url == "http://llm/v1"
        assert set(ctx.mcp_config()) == {"tyrocraft", "basic-tools", "files"}
        (project.parent / "mcp.json").unlink(missing_ok=True)
        ctx.close()
    left = json.loads(project.read_text())
    assert set(left) == {"note", "store", "assets"} and "in the store" in left["note"]


def test_a_project_with_files_keeps_its_file(project: Path) -> None:
    save_settings(project, StudioSettings(store="s.sqlite", mcp="mcp.json", max_jobs=3))
    ctx = _open(project)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "max_jobs": 4})
    assert load_settings(project).max_jobs == 4 and load_settings(project).mcp == "mcp.json"
    with pytest.raises(Invalid, match="names a file"):
        uc.save_settings(ctx, {**ctx.settings.to_dict(), "mcp": json.dumps(MCP)})
    ctx.close()


def test_the_assets_flag_alone_moves_nothing(project: Path) -> None:
    save_settings(project, StudioSettings(store="s.sqlite", max_jobs=3))
    ctx = _open(project, assets="store")
    assert ctx.settings.max_jobs == 3 and load_settings(project).max_jobs == 3
    ctx.close()


def test_a_flag_wins_over_a_stored_setting(project: Path) -> None:
    _open(project).close()
    ctx = _open(project, base_url="http://flag/v1")
    assert ctx.settings.base_url == "http://flag/v1" and ctx.overridden == ["base_url"]
    other = _open(project)
    uc.save_settings(other, {**other.settings.to_dict(), "max_jobs": 9})
    ctx._settings_checked = 0
    ctx.refresh_settings()
    assert (ctx.settings.max_jobs, ctx.settings.base_url) == (9, "http://flag/v1")
    for each in (ctx, other):
        each.close()


def test_other_processes_notice_a_change(project: Path) -> None:
    first, second = _open(project), _open(project)
    view = uc.get_settings(second)
    changed = json.dumps({"mcpServers": {"other": {"command": "x"}}})
    uc.save_settings(first, {**first.settings.to_dict(), "max_jobs": 5, "mcp": changed})
    time.sleep(1.1)
    with pytest.raises(Conflict):  # what they saw isn't there any more
        uc.save_settings(second, second.settings.to_dict(), replaces=view.version)
    assert second.settings.max_jobs == 5 and "other" in second.mcp_config()
    first.close()
    second.close()


def test_a_worker_of_its_own_uses_the_new_settings(project: Path) -> None:
    from tyrocraft.application import runs
    from tyrocraft.tests.test_run_starters import SUMMARY

    studio, worker = _open(project), _open(project)
    studio.run_worker = False
    worker.worker()
    uc.save_settings(studio, {**studio.settings.to_dict(), "max_jobs": 1})
    time.sleep(1.1)
    file = "prebuilt:templates/single_task_summary.json"
    run_id = runs.start_run(studio, file, SUMMARY, dry_run=True)
    deadline = time.monotonic() + 30
    while runs.get_run(studio, run_id).status in ("queued", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert worker.settings.max_jobs == 1 and worker.worker().max_jobs == 1
    worker.close()
    studio.close()


def test_the_mcp_configuration_is_a_document(project: Path) -> None:
    ctx = _open(project)

    def save(**changes: Any) -> Any:
        return uc.save_settings(ctx, {**ctx.settings.to_dict(), **changes})

    literal: Dict[str, Any] = {
        "mcpServers": {"s": {"url": "http://s/mcp", "headers": {"Authorization": "Bearer abc"}}}
    }
    view = save(mcp=json.dumps(literal))
    assert "looks like a secret" in view.warnings["mcp"] and "abc" not in view.warnings["mcp"]
    assert save(mcp=json.dumps(MCP)).warnings == {}
    (project.parent / "new.json").write_text(json.dumps(literal))
    assert "Authorization" in (save(mcp="new.json").settings.mcp or "")  # read once
    for wrong in ('{"mcpServers": {"s": {}}}', "{not json", "missing.json"):
        with pytest.raises(Invalid) as raised:
            save(mcp=wrong)
        assert set(raised.value.errors or {}) == {"mcp"}
    ctx.close()


def test_an_admin_never_sees_nor_names_a_path(project: Path) -> None:
    ctx = _open(project)
    add_user(ctx, "ann", "admin")
    ann = ctx.access.person(ctx.access.user("ann")["user_id"])
    with acting_as(ann):
        view = uc.get_settings(ctx)
        shown = view.model_dump_json()
        assert "llm" not in shown and "files-server" not in shown
        assert str(project.parent) not in shown
        uc.save_settings(ctx, {**view.model_dump()["settings"], "max_jobs": 8})
        for name, value in (("store", "/etc/x.sqlite"), ("workflows", "/etc"), ("mcp", "/x")):
            with pytest.raises(Forbidden, match=name):
                uc.save_settings(ctx, {name: value})
    assert ctx.settings.max_jobs == 8 and ctx.settings.base_url == "http://llm/v1"
    assert "files" in ctx.mcp_config()
    ctx.close()


def test_from_files_to_the_store_and_back(project: Path) -> None:
    save_settings(project, StudioSettings(store="s.sqlite", mcp="mcp.json", max_jobs=3))
    ctx = _open(project)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": "store"})
    assert "max_jobs" not in json.loads(project.read_text())
    ctx.close()
    ctx = _open(project)
    assert ctx.settings.max_jobs == 3 and "files" in ctx.mcp_config()
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": None, "mcp": "mcp.json"})
    assert load_settings(project).max_jobs == 3
    ctx.close()
    ctx = _open(project)
    assert ctx.settings.mcp == "mcp.json" and ctx.settings.max_jobs == 3
    ctx.close()


def test_another_store_has_the_settings_too(project: Path) -> None:
    ctx = _open(project)
    ctx.run_store().insert("runs", {"n": 1})
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "store": "new.sqlite"})
    with open_store(project.parent / "new.sqlite") as new:
        copy_store(ctx.run_store(), new)  # it still counts as empty
    ctx.close()
    ctx = _open(project)
    assert ctx.store.endswith("new.sqlite") and ctx.settings.max_jobs == 3
    ctx.close()


def test_export_and_import(project: Path, tmp_path: Path) -> None:
    files = tmp_path / "files"
    files.mkdir()
    (files / "mcp.json").write_text(json.dumps(MCP))
    save_settings(
        files / "studio.json", StudioSettings(store="f.sqlite", mcp="mcp.json", max_jobs=6)
    )
    source, target = _open(files / "studio.json"), _open(project)
    exported = uc.export_settings(source).model_dump()
    uc.import_settings(target, exported)
    assert target.settings.max_jobs == 6 and "files" in target.mcp_config()
    assert target.settings.store == "s.sqlite"
    source.close()
    target.close()


def test_stored_settings_of_a_newer_version_are_refused(project: Path) -> None:
    ctx = _open(project)
    ctx.run_store().update("project_settings", {}, {"settings": '{"brand_new": 1}'})
    ctx.close()
    with pytest.raises(SettingsError, match="newer"):
        _open(project)
