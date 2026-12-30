"""Settings files that another process or an editor changes while a process has them in memory."""

import contextlib
import json
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import pytest

from tyrocraft import cli
from tyrocraft.application import context
from tyrocraft.application import settings as settings_uc
from tyrocraft.application.access import add_user
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Conflict, Invalid
from tyrocraft.application.project_settings import (
    SettingsError,
    StudioSettings,
    load_settings,
    settings_lock,
    store_settings,
    stored_settings,
)
from tyrocraft.application.roles import acting_as


@pytest.fixture
def path(tmp_path: Path) -> Path:
    cli.main(["init", str(tmp_path / "p")])
    return tmp_path / "p" / "studio.json"


@pytest.fixture
def ctx(path: Path) -> Iterator[AppContext]:
    context = AppContext.from_settings(settings_path=path)
    yield context
    context.close()


def _edit(path: Path, **changed: Any) -> None:
    path.write_text(json.dumps({**json.loads(path.read_text()), **changed}))


def test_two_processes_save_at_the_same_moment(
    ctx: AppContext, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = AppContext.from_settings(settings_path=path)
    keep, threads, waited = settings_uc.keep_settings, [], []

    def slow(context: AppContext, settings: Any) -> None:
        if context is ctx:  # it has read and checked: now the other one comes
            thread = threading.Thread(
                target=settings_uc.import_settings, args=(other, {"max_jobs": 3})
            )
            threads.append(thread)
            thread.start()
            thread.join(0.5)
            waited.append(thread.is_alive())
        keep(context, settings)

    monkeypatch.setattr(settings_uc, "keep_settings", slow)
    try:
        settings_uc.import_settings(ctx, {"log_retention_days": 5})
        threads[0].join(30)
        assert waited == [True]
        kept = load_settings(path)
        assert (kept.max_jobs, kept.log_retention_days) == (3, 5)
    finally:
        other.close()
    assert not [p.name for p in path.parent.iterdir() if "lock" in p.name]  # nothing for Git


def test_an_import_keeps_what_an_editor_changed(ctx: AppContext, path: Path) -> None:
    _edit(path, analytics_last_runs=7, mcp_disabled=["crm"])
    settings_uc.import_settings(ctx, {"max_jobs": 3})
    kept = load_settings(path)
    assert (kept.analytics_last_runs, kept.mcp_disabled, kept.max_jobs) == (7, ["crm"], 3)
    assert ctx.settings == kept


@pytest.mark.parametrize("with_version", [True, False])
def test_a_save_of_everything_is_refused_once(
    ctx: AppContext, path: Path, with_version: bool
) -> None:
    old = settings_uc.get_settings(ctx)
    _edit(path, analytics_last_runs=7)
    document = {**old.settings.to_dict(), "max_jobs": 3}
    before = path.read_text()
    with pytest.raises(Conflict):
        settings_uc.save_settings(ctx, document, replaces=old.version if with_version else None)
    assert path.read_text() == before
    view = settings_uc.get_settings(ctx)  # what the page shows once it is loaded again
    assert view.settings.analytics_last_runs == 7
    settings_uc.save_settings(
        ctx, {**view.settings.to_dict(), "max_jobs": 3}, replaces=view.version
    )
    assert load_settings(path).analytics_last_runs == 7


def test_a_save_based_on_the_changed_file_is_taken(ctx: AppContext, path: Path) -> None:
    _edit(path, analytics_last_runs=7)
    new = load_settings(path)
    settings_uc.save_settings(ctx, {**new.to_dict(), "max_jobs": 3}, replaces=new.version())
    assert load_settings(path).max_jobs == 3


def test_flags_count(path: Path) -> None:
    ctx = AppContext.from_settings(
        settings_path=path, base_url="http://flag.example/v1", default_model="flag"
    )
    try:
        _edit(path, analytics_last_runs=7)
        settings_uc.import_settings(ctx, {"max_jobs": 3})
        kept = load_settings(path)
        assert (kept.model, kept.analytics_last_runs) == ("flag", 7)
    finally:
        ctx.close()


def test_a_flag_doesnt_overwrite_a_change_unasked(path: Path) -> None:
    ctx = AppContext.from_settings(
        settings_path=path, base_url="http://flag.example/v1", default_model="flag"
    )
    try:
        _edit(path, model="edited")
        with pytest.raises(Conflict, match="model"):
            settings_uc.import_settings(ctx, {"max_jobs": 3})
        assert ctx.settings.model == "flag" and load_settings(path).model == "edited"
        settings_uc.import_settings(ctx, {"max_jobs": 3})  # told, and asked again
        assert load_settings(path).model == "flag"
    finally:
        ctx.close()


@pytest.mark.parametrize("broken", ["{", '{"unknown": 1}'])
def test_a_broken_file_can_be_replaced(ctx: AppContext, path: Path, broken: str) -> None:
    path.write_text(broken)
    settings_uc.save_settings(ctx, {**ctx.settings.to_dict(), "max_jobs": 3})
    assert load_settings(path) == ctx.settings and ctx.settings.max_jobs == 3


@pytest.mark.parametrize(
    "bad",
    [
        {"mcp": "{"},
        {"workflows": "missing"},
        {"base_url": "http://x:abc/v1"},
        {"model_registry": "~nosuchuser/x"},
        {"schemas": ["\0"]},
    ],
)
def test_a_value_that_cant_be_used_is_named_and_not_put_into_effect(
    ctx: AppContext, path: Path, bad: Any
) -> None:
    good = {name: getattr(ctx.settings, name) for name in bad}
    _edit(path, max_token_days=5, **bad)
    before = path.read_text()
    with pytest.raises(Conflict, match=next(iter(bad))):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert path.read_text() == before
    assert {name: getattr(ctx.settings, name) for name in bad} == good
    settings_uc.import_settings(ctx, {"max_jobs": 3})  # told, and asked again
    kept = load_settings(path)
    assert (kept.max_token_days, kept.max_jobs) == (5, 3)
    assert {name: getattr(kept, name) for name in bad} == good


def test_a_missing_store_isnt_given_up_for_a_bad_value(ctx: AppContext, path: Path) -> None:
    path.write_text(json.dumps({"store": "gone.sqlite", "assets": "store", "mcp": "{"}))
    before = path.read_text()
    with pytest.raises(Invalid):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert path.read_text() == before


@pytest.fixture
def in_store(path: Path) -> Path:
    ctx = AppContext.from_settings(settings_path=path)
    try:
        document = {
            **ctx.settings.to_dict(),
            **{"assets": "store", "max_jobs": 2, "log_retention_days": 5, "max_token_days": 9},
            **{"base_url": "http://kept.example/v1", "model": "kept"},
            "mcp": json.dumps({"mcpServers": {}}),
        }
        settings_uc.save_settings(ctx, document)
    finally:
        ctx.close()
    return path


@pytest.mark.parametrize("flags", [{"workflows_dir": "workflows"}, {"assets": "files"}])
@pytest.mark.parametrize("whole", [True, False])
def test_a_command_with_flags_on_a_project_in_the_store(
    in_store: Path, flags: Any, whole: bool
) -> None:
    """Each command is a process of its own: one that is refused once is refused forever."""
    flags = {k: in_store.parent / v if k == "workflows_dir" else v for k, v in flags.items()}
    ctx = AppContext.from_settings(
        settings_path=in_store,
        base_url="http://flag.example/v1",
        default_model="flag",
        **flags,
    )
    try:
        if whole:
            settings_uc.save_settings(ctx, {"store": "runs.sqlite", "max_jobs": 3})
        else:
            settings_uc.import_settings(ctx, {"max_jobs": 3, "mcp": None})
        kept = load_settings(in_store)
        assert (kept.max_jobs, kept.max_token_days) == (3, 9)
        assert (kept.log_retention_days, kept.model) == ((None, None) if whole else (5, "flag"))
    finally:
        ctx.close()


def test_a_process_with_folders_of_its_own_notices_changes_in_the_store(in_store: Path) -> None:
    own = AppContext.from_settings(
        settings_path=in_store, workflows_dir=in_store.parent / "workflows"
    )
    other = AppContext.from_settings(settings_path=in_store)
    try:
        settings_uc.import_settings(other, {"max_jobs": 8})
        with pytest.raises(Conflict, match="max_jobs"):
            settings_uc.save_settings(own, own.settings.to_dict())
    finally:
        own.close()
        other.close()


def test_a_new_server_from_the_file_doesnt_get_the_api_key(
    ctx: AppContext, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    _edit(path, base_url="http://new.example/v1")
    with pytest.raises(Conflict):
        settings_uc.save_settings(ctx, ctx.settings.to_dict())
    assert settings_uc.get_settings(ctx).api_key_withheld


def test_settings_that_moved_to_the_store_arent_abandoned(ctx: AppContext, path: Path) -> None:
    other = AppContext.from_settings(settings_path=path)
    try:
        settings_uc.import_settings(other, {"max_jobs": 3})
        document = {**other.settings.to_dict(), "assets": "store"}
        settings_uc.save_settings(other, document)
        before = path.read_text()
        for _ in range(2):  # until a restart
            with pytest.raises(Conflict, match="restart"):
                settings_uc.import_settings(ctx, {"max_jobs": 4})
        assert path.read_text() == before
        settings_uc.import_settings(other, {"log_retention_days": 5})
        assert other.settings.max_jobs == 3
    finally:
        other.close()


def test_with_the_settings_in_the_store_the_file_counts_too(path: Path) -> None:
    """It has the store and the directories."""
    ctx = AppContext.from_settings(settings_path=path)
    try:
        settings_uc.save_settings(ctx, {**ctx.settings.to_dict(), "assets": "store"})
        (path.parent / "more").mkdir()
        _edit(path, schemas=["more"])
        settings_uc.import_settings(ctx, {"max_jobs": 3})
        assert json.loads(path.read_text())["schemas"] == ["more"] and ctx.settings.max_jobs == 3
    finally:
        ctx.close()


def test_the_lock_makes_no_folder_of_a_deleted_group(tmp_path: Path) -> None:
    with (
        pytest.raises(FileNotFoundError),
        settings_lock(tmp_path / "gone" / "studio.json", make_folder=False),
    ):
        pass
    assert not (tmp_path / "gone").exists()


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize("store", ["sqlite:///:memory:", "new.sqlite"])
def test_a_command_with_flags_and_another_store(
    in_store: Path, monkeypatch: pytest.MonkeyPatch, store: str, whole: bool
) -> None:
    monkeypatch.chdir(in_store.parent)
    ctx = AppContext.from_settings(
        store,
        settings_path=in_store,
        workflows_dir=Path("workflows"),
        base_url="http://flag.example/v1",
        default_model="flag",
    )
    try:
        assert not Path("new.sqlite").exists()  # opening the project makes no store
        if whole:
            settings_uc.save_settings(ctx, {"store": "runs.sqlite", "max_jobs": 3})
        else:
            settings_uc.import_settings(ctx, {"max_jobs": 3, "mcp": None})
        assert load_settings(in_store).max_jobs == 3
    finally:
        ctx.close()


def test_a_change_that_breaks_another_setting_takes_no_effect(ctx: AppContext, path: Path) -> None:
    given = {"base_url": "http://a.example/v1", "model": "m", "builder_workflows": ["a", "b"]}
    settings_uc.import_settings(ctx, {**given})
    client = ctx.llm_client
    _edit(path, base_url=None, max_builder_workflows=1, analytics_last_runs=7)
    with pytest.raises(Conflict, match="base_url"):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert ctx.llm_client is client and ctx.settings.base_url == given["base_url"]
    settings_uc.import_settings(ctx, {"max_jobs": 3})
    kept = load_settings(path)
    assert (kept.base_url, kept.max_builder_workflows) == (given["base_url"], None)
    assert (kept.analytics_last_runs, kept.max_jobs) == (7, 3)


def test_changes_that_need_each_other_are_taken(ctx: AppContext, path: Path) -> None:
    _edit(path, base_url="http://a.example/v1", model="m", schemas=["missing"])
    with pytest.raises(Conflict, match=r"\(schemas\)"):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert (ctx.settings.base_url, ctx.settings.model) == ("http://a.example/v1", "m")
    settings_uc.import_settings(ctx, {"max_jobs": 3})
    _edit(path, base_url=None, model=None)
    settings_uc.import_settings(ctx, {"max_jobs": 4})
    assert (ctx.settings.base_url, ctx.settings.model) == (None, None)


def test_one_path_that_is_none_doesnt_hide_the_other_changes(ctx: AppContext, path: Path) -> None:
    _edit(path, model_registry="~nosuchuser/x", analytics_last_runs=7)
    with pytest.raises(Conflict, match=r"\(model_registry\)"):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert load_settings(path).analytics_last_runs == 7


def test_the_old_server_doesnt_get_the_key_of_a_new_one(
    ctx: AppContext, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEW_KEY", "sk-new")
    old = {"base_url": "http://old.example/v1", "model": "old"}
    settings_uc.import_settings(ctx, {**old})
    client = ctx.llm_client
    _edit(path, base_url="new.example/v1", api_key_env="NEW_KEY", model="new", max_jobs=2)
    with pytest.raises(Conflict, match="base_url, model, api_key_env"):
        settings_uc.import_settings(ctx, {"log_retention_days": 3})
    assert ctx.llm_client is client and ctx.settings.api_key_env == "OPENAI_API_KEY"
    settings_uc.import_settings(ctx, {"log_retention_days": 3})
    kept = load_settings(path)
    assert (kept.base_url, kept.model) == (old["base_url"], old["model"])
    assert (kept.api_key_env, kept.max_jobs) == ("OPENAI_API_KEY", 2)


@pytest.mark.parametrize("bad", [{}, {"max_jobs": -1, "mcp": None}])
def test_a_refused_import_changes_nothing_in_the_store_or_in_effect(
    in_store: Path, bad: Any
) -> None:
    """Without ``mcp``: a project with files can't keep the configuration in the store."""
    own = AppContext.from_settings(
        settings_path=in_store, workflows_dir=in_store.parent / "workflows"
    )
    try:
        before, text = own.settings, in_store.read_text()
        with pytest.raises(Invalid) as refused:
            settings_uc.import_settings(own, {"log_retention_days": 4, **bad})
        assert list(refused.value.errors or {}) == ["max_jobs" if bad else "mcp"]
        # The limit counts for every process
        assert own.settings == replace(before, max_token_days=9) and own.llm_client is None
        assert in_store.read_text() == text
        assert stored_settings(own.run_store()) is not None
        (in_store.parent / "mcp.json").write_text(json.dumps({"mcpServers": {}}))
        settings_uc.import_settings(own, {"mcp": "mcp.json"})
        assert (load_settings(in_store).mcp, own.settings.model) == ("mcp.json", "kept")
    finally:
        own.close()


@pytest.mark.parametrize("bad", [{"base_url": "http://x:abc/v1"}, {"schemas": ["missing"]}])
def test_a_move_to_files_isnt_undone_for_a_bad_value(in_store: Path, bad: Any) -> None:
    slow, other = (AppContext.from_settings(settings_path=in_store) for _ in range(2))
    try:
        document = {**other.settings.to_dict(), "assets": "files", "mcp": None}
        settings_uc.save_settings(other, document)
        _edit(in_store, analytics_last_runs=7, api_key_env="NEW_KEY", **bad)
        with pytest.raises(Conflict, match=next(iter(bad))):
            settings_uc.import_settings(slow, {"max_jobs": 3})
        if "base_url" in bad:
            assert slow.settings.api_key_env == "OPENAI_API_KEY"
        settings_uc.import_settings(slow, {"max_jobs": 3})
        kept = load_settings(in_store)
        assert (kept.assets, kept.analytics_last_runs, kept.max_jobs) == ("files", 7, 3)
        assert kept.base_url == "http://kept.example/v1"
    finally:
        slow.close()
        other.close()


def test_a_path_of_nobody_is_named(ctx: AppContext) -> None:
    before = sorted(ctx.root.rglob("*"))
    for name in ("workflows", "mcp", "model_registry", "store"):
        for value in ("~nosuchuser/x", "~nosuchuser", "~typo.sqlite", "sqlcipher:///~nosuchuser"):
            with pytest.raises(Invalid) as refused:
                settings_uc.save_settings(ctx, {**ctx.settings.to_dict(), name: value})
            assert list(refused.value.errors or {}) == [name]
    assert sorted(ctx.root.rglob("*")) == before  # nothing is made at such a path


OLD, NEW, FLAG = "http://old.example/v1", "http://new.example/v1", "http://flag.example/v1"
_EDITS: Any = [
    {"base_url": NEW},
    {"base_url": "new.example/v1"},
    {"base_url": None, "model": None},
    {"api_key_env": "NEW_KEY"},
    {"base_url": NEW, "api_key_env": "NEW_KEY", "model": "new"},
    {"base_url": "http://1.2.3.999/v1", "api_key_env": "NEW_KEY"},
    {"base_url": OLD, "api_key_env": "OPENAI_API_KEY", "model": "old"},
]


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The server and the variable of the key of every client that gets a key."""
    built = []

    def client(settings: Any, send_key: bool = True) -> Any:
        if send_key:
            built.append((settings.base_url, settings.api_key_env))
        return settings.base_url, settings.api_key_env, send_key

    monkeypatch.setattr(context, "_openai_client", client)
    return built


@pytest.mark.parametrize("asked", [1, 2])
@pytest.mark.parametrize("mode", ["files", "store", "moved", "own"])
@pytest.mark.parametrize("flag", [None, FLAG])
@pytest.mark.parametrize("second", range(len(_EDITS)))
@pytest.mark.parametrize("first", range(len(_EDITS)))
def test_no_server_gets_the_key_of_another(
    path: Path, clients: Any, first: int, second: int, flag: Any, mode: str, asked: int
) -> None:
    """Whatever changes in the file or the store: a client has the server and the key of one state
    of it. ``asked``: how often between the two edits, as the first time may be refused."""
    start = {"base_url": OLD, "model": "old", "assets": "files" if mode == "files" else "store"}
    with contextlib.closing(AppContext.from_settings(settings_path=path)) as other:
        settings_uc.save_settings(other, {**other.settings.to_dict(), **start})
    folders = {"workflows_dir": path.parent / "workflows"} if mode == "own" else {}
    ctx = AppContext.from_settings(settings_path=path, base_url=flag, **folders)
    known = {(OLD, "OPENAI_API_KEY"), (flag, "OPENAI_API_KEY"), (None, "OPENAI_API_KEY")}
    try:
        if mode == "moved":
            with contextlib.closing(AppContext.from_settings(settings_path=path)) as other:
                settings_uc.save_settings(other, {**other.settings.to_dict(), "assets": "files"})
        for edit in (_EDITS[first], _EDITS[second]):
            if mode in ("own", "store") and json.loads(path.read_text())["assets"] == "store":
                stored = {**json.loads(stored_settings(ctx.run_store())["settings"]), **edit}  # type: ignore[index]
                store_settings(ctx.run_store(), StudioSettings.from_dict(stored), False)
                known.add((stored["base_url"], stored["api_key_env"]))
            else:
                _edit(path, **edit)
                now = load_settings(path)
                known.add((now.base_url, now.api_key_env))
            clients.clear()
            for _ in range(asked):
                with contextlib.suppress(Conflict, Invalid):
                    settings_uc.import_settings(ctx, {"max_jobs": 3})
                settings = ctx.settings
                assert (settings.base_url, settings.api_key_env) in known
                if settings.base_url:
                    assert ctx.llm_client[:2] == (settings.base_url, settings.api_key_env)  # type: ignore[index]
            assert not [pair for pair in clients if pair[0] == NEW]  # nobody confirmed it
            assert set(clients) <= known
    finally:
        ctx.close()


def test_a_corrected_address_is_taken_with_its_key(ctx: AppContext, path: Path) -> None:
    _edit(path, base_url="new.example/v1", api_key_env="NEW_KEY", model="new")
    with pytest.raises(Conflict):
        settings_uc.import_settings(ctx, {"max_jobs": 3})
    _edit(path, base_url=NEW)
    settings_uc.import_settings(ctx, {"max_jobs": 3})
    kept = load_settings(path)
    assert (kept.base_url, kept.api_key_env, kept.model) == (NEW, "NEW_KEY", "new")


def test_a_save_that_fails_confirms_no_server(
    ctx: AppContext, path: Path, clients: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*_: Any) -> None:
        raise OSError("No space left on device")

    with monkeypatch.context() as patch, pytest.raises(OSError):
        patch.setattr(settings_uc, "keep_settings", full_disk)
        settings_uc.import_settings(ctx, {"base_url": NEW})
    clients.clear()
    _edit(path, base_url=NEW)
    settings_uc.import_settings(ctx, {"max_jobs": 3})
    assert not clients and ctx.settings.base_url == NEW
    both = {"base_url": NEW, "api_key_env": "OPENAI_API_KEY"}
    settings_uc.import_settings(ctx, both)  # named by who runs this process
    assert clients == [(NEW, "OPENAI_API_KEY")]


def test_what_another_process_confirms_and_its_key_count(in_store: Path, clients: Any) -> None:
    ctx, other = (AppContext.from_settings(settings_path=in_store) for _ in range(2))
    try:
        settings_uc.import_settings(other, {"api_key_env": "NEW_KEY"})
        ctx.refresh_settings(at_once=True)
        assert ctx.llm_client == ("http://kept.example/v1", "NEW_KEY", True)
        for confirmed in (False, True):
            store_settings(other.run_store(), replace(other.settings, base_url=NEW), confirmed)
            ctx.refresh_settings(at_once=True)
            assert ctx.llm_client == (NEW, "NEW_KEY", confirmed)
    finally:
        ctx.close()
        other.close()


@pytest.mark.parametrize("name", ["workflows", "mcp", "model_registry", "base_url"])
@pytest.mark.parametrize("value", ["~\0u", "~\ud800/x", "http://1.2.3.999/v1"])
def test_what_no_client_or_path_takes_is_named(ctx: AppContext, name: str, value: str) -> None:
    with pytest.raises(Invalid) as refused:
        settings_uc.save_settings(ctx, {**ctx.settings.to_dict(), name: value})
    assert list(refused.value.errors or {}) == [name]


@pytest.mark.parametrize("given", [{"base_url": OLD}, {"api_key_env": "OTHER_KEY"}])
@pytest.mark.parametrize("in_the_store", [True, False])
@pytest.mark.parametrize("in_effect", [True, False])
def test_half_of_a_changed_server_and_key_is_refused(
    ctx: AppContext, path: Path, clients: Any, given: Any, in_the_store: bool, in_effect: bool
) -> None:
    """``in_effect``: the change is already, as every request takes it over, or another's save."""
    start = {"base_url": OLD, "model": "m", "assets": "store" if in_the_store else "files"}
    settings_uc.save_settings(ctx, {**ctx.settings.to_dict(), **start})
    new = {"base_url": NEW, "api_key_env": "NEW_KEY"}
    if in_the_store:
        store_settings(ctx.run_store(), replace(ctx.settings, **new), False)
    else:
        _edit(path, **new)
    clients.clear()
    if in_effect:
        ctx.refresh_settings(at_once=True)
        settings_uc.import_settings(ctx, {"max_jobs": 2})
    with pytest.raises(Conflict, match="save both"):
        settings_uc.import_settings(ctx, {**given, "max_jobs": 3})
    assert not clients
    both = {"base_url": OLD, "api_key_env": "OPENAI_API_KEY"}
    settings_uc.import_settings(ctx, {**both, "max_jobs": 3})
    assert clients == [(OLD, "OPENAI_API_KEY")]


def test_a_key_in_the_store_isnt_replaced_unasked(in_store: Path) -> None:
    ctx = AppContext.from_settings(settings_path=in_store, base_url=FLAG)
    try:
        changed = replace(ctx.settings, base_url=OLD, api_key_env="NEW_KEY")
        store_settings(ctx.run_store(), changed, False)
        ctx.refresh_settings(at_once=True)
        with pytest.raises(Conflict, match="api_key_env"):
            settings_uc.import_settings(ctx, {"max_jobs": 3})
        assert "NEW_KEY" in (stored_settings(ctx.run_store()) or {})["settings"]
        settings_uc.import_settings(ctx, {"max_jobs": 3})
        assert (ctx.settings.base_url, ctx.settings.api_key_env) == (FLAG, "OPENAI_API_KEY")
    finally:
        ctx.close()


@pytest.mark.parametrize("name", ["model_registry", "mcp"])
def test_a_path_of_another_machine_stops_nobody(in_store: Path, name: str) -> None:
    ctx = AppContext.from_settings(settings_path=in_store)
    try:
        changed = replace(ctx.settings, max_jobs=7, **{name: "~nosuchuser/x"})  # type: ignore[arg-type]
        store_settings(ctx.run_store(), changed)
        ctx.refresh_settings(at_once=True)
        assert list(settings_uc.get_settings(ctx).problems) == [name]
        assert ctx.settings.max_jobs == 7
        settings_uc.list_models(ctx)
        assert not list(in_store.parent.glob("~*"))
        AppContext.from_settings(settings_path=in_store).close()  # another one starts, too
        settings_uc.import_settings(ctx, {name: None})
    finally:
        ctx.close()


def test_an_address_in_the_store_that_no_client_takes_changes_nothing(in_store: Path) -> None:
    ctx = AppContext.from_settings(settings_path=in_store)
    try:
        before = ctx.settings
        store_settings(ctx.run_store(), replace(before, base_url="http://1.2.3.999/v1"))
        for _ in range(2):
            ctx._settings_checked = 0.0
            ctx.refresh_settings()
            with pytest.raises(Invalid):
                settings_uc.import_settings(ctx, {"max_jobs": 3})
        assert ctx.settings == before
    finally:
        ctx.close()


@pytest.mark.parametrize("base_url", [None, OLD])
@pytest.mark.parametrize("in_the_store", [True, False])
def test_a_client_that_was_given_stays(path: Path, base_url: Any, in_the_store: bool) -> None:
    with contextlib.closing(AppContext.from_settings(settings_path=path)) as other:
        start = {"base_url": base_url, "assets": "store" if in_the_store else "files"}
        settings_uc.save_settings(other, {**other.settings.to_dict(), **start})
    mine: Any = object()
    ctx = AppContext.from_settings(settings_path=path, llm_client=mine)
    try:
        if in_the_store:
            store_settings(ctx.run_store(), replace(ctx.settings, api_key_env="NEW_KEY"))
        else:
            _edit(path, api_key_env="NEW_KEY")
        settings_uc.import_settings(ctx, {"max_jobs": 3})
        assert ctx.settings.api_key_env == "NEW_KEY" and ctx.llm_client is mine
    finally:
        ctx.close()


def test_a_store_of_nobody_isnt_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError):
        AppContext.from_store("~typo.sqlite")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("half", [True, False])
def test_only_who_sees_the_server_is_told_of_its_change(in_store: Path, half: bool) -> None:
    """What a group admin saves doesn't use up the warning for a super admin."""
    ctx = AppContext.from_settings(settings_path=in_store)
    try:
        new = replace(ctx.settings, base_url=NEW, api_key_env="NEW_KEY")
        store_settings(ctx.run_store(), new, False)
        ctx.refresh_settings(at_once=True)
        add_user(ctx, "ann", "admin")
        with acting_as(ctx.access.person(ctx.access.user("ann")["user_id"])):
            if half:
                with pytest.raises(Conflict, match="save both"):
                    settings_uc.import_settings(ctx, {"base_url": NEW})
                settings_uc.import_settings(ctx, {"base_url": NEW, "api_key_env": "NEW_KEY"})
            else:
                version = settings_uc.get_settings(ctx).version
                settings_uc.save_settings(ctx, {"max_jobs": 3}, replaces=version)
        with pytest.raises(Conflict, match="save both"):
            settings_uc.import_settings(ctx, {"base_url": OLD})
    finally:
        ctx.close()


@pytest.mark.parametrize("assets", ["store", "files"])
def test_a_store_of_nobody_in_the_file_is_named_at_the_start(path: Path, assets: str) -> None:
    _edit(path, store="~nosuchuser/x", assets=assets)
    with pytest.raises(SettingsError) as refused:
        AppContext.from_settings(settings_path=path)
    assert list(refused.value.errors) == ["store"]
