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
        *("mcp", "model_registry", "base_url", "api_key_env", "unattended_tools"),
        "max_token_days",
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


def test_the_last_value_of_a_limit_for_all_is_a_super_admins(project: Path) -> None:
    ctx = _open(project)
    last = {"max_jobs": 4, "max_token_days": 30}
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "max_jobs": None, "switched_off": last})
    exported = uc.export_settings(ctx).model_dump()
    assert exported["settings"]["switched_off"] == {"max_jobs": 4}
    uc.import_settings(ctx, exported)  # what it lacks stays
    assert ctx.settings.switched_off == last
    add_user(ctx, "ann", "admin")
    ann = ctx.access.person(ctx.access.user("ann")["user_id"])
    with acting_as(ann):
        shown = uc.get_settings(ctx).model_dump()["settings"]
        assert shown["switched_off"] == {"max_jobs": 4}
        mine = {"max_jobs": 6, "max_token_days": 1}
        uc.save_settings(ctx, {**shown, "switched_off": mine})
        with pytest.raises(Invalid):
            uc.save_settings(ctx, {**shown, "switched_off": 3})
    assert ctx.settings.switched_off == {"max_jobs": 6, "max_token_days": 30}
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


def test_a_change_of_another_process_a_moment_ago_counts(project: Path) -> None:
    ctx, other = _open(project), _open(project)
    add_user(ctx, "ann", "admin")
    uc.import_settings(ctx, {"unattended_tools": ["files/write"]})
    other.refresh_settings()  # just looked, so it wouldn't look again for a second
    uc.import_settings(ctx, {"unattended_tools": []})
    stale = other.settings.version()
    with acting_as(ctx.access.person(ctx.access.user("ann")["user_id"])):
        uc.save_settings(other, {"max_jobs": 2})
    assert other.settings.unattended_tools == [] and other.settings.base_url
    uc.import_settings(ctx, {"max_jobs": 4})
    with pytest.raises(Conflict):
        uc.save_settings(other, {**other.settings.to_dict()}, replaces=stale)
    ctx.close()
    other.close()


def test_a_process_without_the_key_confirms_nothing(project: Path, monkeypatch: Any) -> None:
    from dataclasses import replace

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ctx, worker = _open(project), _open(project)
    add_user(ctx, "sue", "super_admin")
    sue = replace(ctx.access.person(ctx.access.user("sue")["user_id"]), confirmed=True)
    with acting_as(sue):
        uc.save_settings(ctx, {**ctx.settings.to_dict(), "base_url": "http://new/v1"})
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    worker.refresh_settings(at_once=True)
    assert worker.settings.base_url == "http://new/v1" and worker.key_withheld()
    ctx.close()
    worker.close()


def test_settings_with_a_problem_stay_in_the_file(project: Path) -> None:
    (project.parent / "mcp.json").unlink()
    before = project.read_text()
    with pytest.raises(SettingsError, match="mcp"):
        _open(project)
    assert project.read_text() == before
    (project.parent / "mcp.json").write_text(json.dumps(MCP))
    _open(project).close()


def test_a_problem_in_the_store_can_be_put_right(project: Path) -> None:
    registry = project.parent / "registry.json"
    registry.write_text("{}")
    ctx = _open(project)
    uc.import_settings(ctx, {"model_registry": str(registry)})
    ctx.close()
    registry.unlink()
    ctx = _open(project)
    assert "model_registry" in uc.get_settings(ctx).problems
    uc.import_settings(ctx, {"model_registry": None})
    ctx.close()


def test_an_admin_saves_although_a_flag_names_the_mcp_file(project: Path) -> None:
    ctx = _open(project, mcp_servers=project.parent / "mcp.json")
    add_user(ctx, "ann", "admin")
    with acting_as(ctx.access.person(ctx.access.user("ann")["user_id"])):
        uc.save_settings(ctx, {"max_jobs": 2})
    assert ctx.settings.max_jobs == 2 and "files" in ctx.mcp_config()
    ctx.close()


def test_a_save_that_fails_changes_nothing(project: Path) -> None:
    ctx, other = _open(project), _open(project)
    (project.parent / "bad.sqlite").write_bytes(b"\xff\xfe not a store")
    with pytest.raises(Exception, match="bad.sqlite"):
        uc.import_settings(ctx, {"max_jobs": 9})
        uc.save_settings(ctx, {**ctx.settings.to_dict(), "max_jobs": 5, "store": "bad.sqlite"})
    for each in (ctx, other):
        each.refresh_settings(at_once=True)
        assert each.settings.max_jobs == 9
        each.close()


def test_others_follow_back_to_files(project: Path) -> None:
    ctx, other = _open(project), _open(project)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": None, "mcp": "mcp.json"})
    other.refresh_settings(at_once=True)
    assert other.settings.assets != "store" and other.settings.max_jobs == 3
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": "store", "max_jobs": 6})
    ctx.close()
    other.close()
    ctx = _open(project)
    assert ctx.settings.max_jobs == 6
    ctx.close()


def _file(folder: Path, **settings: Any) -> Path:
    folder.mkdir(exist_ok=True)
    path = folder / "studio.json"
    path.write_text(json.dumps(settings))
    return path


def _limit_of_jobs(path: Path) -> Any:
    """As a process started now sees it."""
    ctx = _open(path)
    try:
        return ctx.settings.max_jobs
    finally:
        ctx.close()


@pytest.mark.parametrize("flags", [{}, {"assets": "store"}])
def test_a_project_with_files_leaves_the_settings_of_another_in_the_store(
    project: Path, tmp_path: Path, flags: Dict[str, Any]
) -> None:
    first = _open(project)
    file = _file(tmp_path / "b", store=str(tmp_path / "s.sqlite"))
    second = _open(file, **flags)
    for days in (1, 2):
        document = {**second.settings.to_dict(), "assets": "files", "mcp": None, "max_jobs": days}
        uc.save_settings(second, document)
    first.refresh_settings(at_once=True)
    assert first.settings.max_jobs == 3 and first.settings.base_url == "http://llm/v1"
    for each in (first, second):
        each.close()
    assert (_limit_of_jobs(project), _limit_of_jobs(file)) == (3, 2)


@pytest.mark.parametrize("flags", [{}, {"workflows_dir": "."}])
def test_a_store_that_only_a_flag_names_keeps_its_settings(
    project: Path, tmp_path: Path, flags: Dict[str, Any]
) -> None:
    _open(project).close()
    file = _file(tmp_path / "b", store="own.sqlite", assets="store")
    assert _limit_of_jobs(file) is None  # its settings are in its own store
    second = _open(file, store_path=tmp_path / "s.sqlite", **flags)
    document = {**second.settings.to_dict(), "assets": "files", "mcp": None, "max_jobs": 1}
    uc.save_settings(second, document)
    second.close()
    assert _limit_of_jobs(project) == 3


def test_settings_that_went_to_the_file_dont_end_those_that_came_after(
    project: Path, tmp_path: Path
) -> None:
    ctx, own = _open(project), _open(project, workflows_dir=tmp_path)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": None, "mcp": "mcp.json"})
    ctx.close()
    other = _file(tmp_path / "b", store=str(tmp_path / "s.sqlite"), assets="store", max_jobs=8)
    assert _limit_of_jobs(other) == 8
    with pytest.raises(Conflict, match="Saving again"):
        uc.import_settings(own, {"max_jobs": 4})
    uc.import_settings(own, {"max_jobs": 4})
    own.close()
    assert (_limit_of_jobs(project), _limit_of_jobs(other)) == (4, 8)


@pytest.mark.parametrize("starts", [{}, {"workflows_dir": "."}])
def test_a_projects_own_settings_still_move_to_its_file(
    project: Path, starts: Dict[str, Any]
) -> None:
    ctx = _open(project)
    ctx.close()
    ctx, other = _open(project, **starts), _open(project)
    uc.import_settings(other, {"mcp": None})
    document = {**ctx.settings.to_dict(), "assets": "files", "mcp": None, "max_jobs": 5}
    if starts:
        uc.import_settings(ctx, {"max_jobs": 5})
    else:
        uc.save_settings(ctx, document)
    other.refresh_settings(at_once=True)
    assert (other.settings.assets, other.settings.max_jobs) == ("files", 5)
    record = ctx.run_store().find_one("project_settings", {})
    assert record is not None and record["in_file"]
    ctx.close()
    other.close()


def test_own_settings_move_to_the_file_also_before_the_restart_with_a_new_store(
    project: Path,
) -> None:
    ctx, other = _open(project), _open(project)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "store": "new.sqlite", "mcp": None})
    restarted = _open(project)
    assert restarted.store.endswith("new.sqlite")
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": "files", "max_jobs": 5})
    for each in (other, restarted):
        each.refresh_settings(at_once=True)
        assert each.settings.assets != "store" and each.settings.max_jobs == 5
    for each in (ctx, other, restarted):
        each.close()


@pytest.mark.parametrize("flags", [{}, {"store_path": "used.sqlite"}])
def test_a_process_with_folders_of_its_own_follows_a_store_named_by_hand(
    project: Path, tmp_path: Path, flags: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It ends the settings where they were, not those of the project that has the other store."""
    other = _file(tmp_path / "b", store="b.sqlite", assets="store", max_jobs=8)
    assert _limit_of_jobs(other) == 8
    monkeypatch.chdir(tmp_path)
    ctx, own = _open(project), _open(project, workflows_dir=tmp_path, **flags)
    kept = json.loads(project.read_text())
    project.write_text(json.dumps({**kept, "store": str(tmp_path / "b" / "b.sqlite")}))
    if flags:  # the store of the file isn't the one in use
        with pytest.raises(Conflict, match="Saving again"):
            uc.import_settings(own, {"max_jobs": 5, "mcp": None})
    uc.import_settings(own, {"max_jobs": 5, "mcp": None})
    ctx.refresh_settings(at_once=True)
    assert ctx.settings.assets != "store" and ctx.settings.max_jobs == 5
    ctx.close()
    own.close()
    assert _limit_of_jobs(other) == 8


def test_a_store_that_the_file_names_by_hand_keeps_another_projects_settings(
    project: Path, tmp_path: Path
) -> None:
    other = _file(tmp_path / "b", store="b.sqlite", assets="store", max_jobs=8)
    assert _limit_of_jobs(other) == 8
    ctx = _open(project)
    kept = json.loads(project.read_text())
    project.write_text(json.dumps({**kept, "store": str(tmp_path / "b" / "b.sqlite")}))
    document = {**ctx.settings.to_dict(), "assets": "files", "mcp": None}
    with pytest.raises(Conflict):
        uc.save_settings(ctx, document)
    uc.save_settings(ctx, document)
    ctx.close()
    assert _limit_of_jobs(other) == 8


@pytest.mark.parametrize("broken", [True, False])
def test_a_file_that_cant_be_read_ends_no_settings_in_the_store(
    project: Path, tmp_path: Path, broken: bool
) -> None:
    ctx, own = _open(project), _open(project, workflows_dir=tmp_path)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": None, "mcp": "mcp.json"})
    ctx.close()
    other = _file(tmp_path / "b", store=str(tmp_path / "s.sqlite"), assets="store", max_jobs=8)
    assert _limit_of_jobs(other) == 8
    if broken:
        project.write_text("{")
    else:
        project.unlink()
    uc.save_settings(own, {**own.settings.to_dict(), "max_jobs": 4})
    own.close()
    assert (_limit_of_jobs(project), _limit_of_jobs(other)) == (4, 8)


def test_own_settings_move_to_the_file_after_another_process_chose_a_new_store(
    project: Path, tmp_path: Path
) -> None:
    ctx, own = _open(project), _open(project, workflows_dir=tmp_path)
    uc.save_settings(ctx, {**ctx.settings.to_dict(), "store": "new.sqlite", "mcp": None})
    restarted = _open(project)
    uc.import_settings(own, {"max_jobs": 5})
    assert load_settings(project).max_jobs == 5 and load_settings(project).assets != "store"
    for each in (ctx, restarted):
        each.refresh_settings(at_once=True)
        assert each.settings.assets != "store" and each.settings.max_jobs == 5
    for each in (ctx, own, restarted):
        each.close()
