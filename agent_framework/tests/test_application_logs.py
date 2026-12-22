"""Tests for the process-wide project log: what is stored, shown and deleted."""

import json
import logging
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from agent_framework.application import assets as assets_uc
from agent_framework.application import escalations as escalations_uc
from agent_framework.application import events as events_uc
from agent_framework.application import schedules as schedules_uc
from agent_framework.application import settings as settings_uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.application.logs import current_project
from agent_framework.application.project_settings import StudioSettings
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.log_handler import log_records
from agent_framework.core.status_logger import WorkflowStatusLogger, current_run_id

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "workflows"
FRAMEWORK = logging.getLogger("agent_framework.tests.logs")
LIBRARY = logging.getLogger("some_library")


def _bare_root(monkeypatch: pytest.MonkeyPatch) -> logging.Logger:
    """The root logger as in a process that configured no logging. Called in the test:
    pytest adds its handlers after the fixtures ran."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    return root


def _context(root: Path, **settings: Any) -> AppContext:
    root.mkdir(exist_ok=True)
    (root / "flows").mkdir(exist_ok=True)
    values = StudioSettings(workflows="flows", **settings)
    store = f"sqlite:///{root / 'status.sqlite'}"
    return AppContext(root, values, store, settings_path=root / "studio.json")


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    context = _context(tmp_path / "project")
    context.start_logs()
    yield context
    context.close()


def _messages(ctx: AppContext) -> List[str]:
    ctx.flush_logs()
    return [r.message or "" for r in log_records(ctx.run_store())]


def test_the_framework_is_stored_from_the_level_and_libraries_from_warning(
    ctx: AppContext,
) -> None:
    for logger in (FRAMEWORK, LIBRARY, logging.getLogger("agent_framework_plugin")):
        for level in (logging.DEBUG, logging.INFO, logging.WARNING):
            logger.log(level, "%s %s", logger.name, logging.getLevelName(level))
    assert _messages(ctx) == [
        "agent_framework.tests.logs INFO",
        "agent_framework.tests.logs WARNING",
        "some_library WARNING",
        "agent_framework_plugin WARNING",
    ]


def test_debug_stores_everything_and_a_saved_level_applies_at_once(ctx: AppContext) -> None:
    ctx.apply(StudioSettings(log_level="DEBUG"))
    FRAMEWORK.debug("framework debug")
    LIBRARY.debug("library debug")
    ctx.apply(StudioSettings(log_level="OFF"))
    FRAMEWORK.error("not stored")
    ctx.apply(StudioSettings(log_level="ERROR"))
    FRAMEWORK.warning("too low")
    LIBRARY.error("library error")
    messages = _messages(ctx)
    assert {"framework debug", "library debug", "library error"} <= set(messages)
    assert not {"not stored", "too low"} & set(messages)


def test_closing_stores_the_rest_and_restores_the_logging(tmp_path: Path) -> None:
    root, framework = logging.getLogger(), logging.getLogger("agent_framework")
    before = (root.level, framework.level, list(root.handlers))
    ctx = _context(tmp_path / "project", log_level="DEBUG")
    ctx.start_logs()
    ctx.start_logs()  # once per process
    assert (root.level, framework.level) == (logging.DEBUG, logging.DEBUG)
    FRAMEWORK.info("last words")
    ctx.close()
    assert (root.level, framework.level, list(root.handlers)) == before
    assert _messages(ctx).count("last words") == 1
    ctx.close()


def test_a_projects_run_is_not_stored_by_another_project(tmp_path: Path) -> None:
    mine, other = _context(tmp_path / "mine"), _context(tmp_path / "other")
    mine.start_logs()
    other.start_logs()
    token = current_project.set(mine)
    try:
        FRAMEWORK.info("in my run")
    finally:
        current_project.reset(token)
    assert _messages(mine) == ["in my run"] and _messages(other) == []
    mine.close()
    FRAMEWORK.info("the other goes on")
    assert _messages(other) == ["the other goes on"]
    other.close()


def test_a_run_of_the_applications_own_engine_is_not_stored(ctx: AppContext) -> None:
    WorkflowStatusLogger().workflow_started("theirs", {"workflow_id": "wf"})
    token = current_run_id.set("theirs")
    try:
        FRAMEWORK.warning("in their run")
    finally:
        current_run_id.reset(token)
    assert _messages(ctx) == []


def test_the_servers_errors_are_stored(tmp_path: Path) -> None:
    server = logging.getLogger("uvicorn")
    propagate, server.propagate = server.propagate, False  # as uvicorn configures it
    ctx = _context(tmp_path / "project")
    try:
        ctx.start_logs()
        logging.getLogger("uvicorn.error").error("Exception in ASGI application")
        assert _messages(ctx) == ["Exception in ASGI application"]
    finally:
        ctx.close()
        server.propagate = propagate


@pytest.mark.parametrize(
    "level, terminal, shown",
    [
        (None, True, ["info", "warning"]),
        ("ERROR", True, []),
        ("OFF", True, ["warning"]),
        (None, False, ["warning"]),
    ],
)
def test_the_terminal_shows_the_level_stored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    level: Any,
    terminal: bool,
    shown: List[str],
) -> None:
    root = _bare_root(monkeypatch)
    ctx = _context(tmp_path / "project", log_level=level)
    ctx.terminal_logs = terminal
    ctx.start_logs()
    FRAMEWORK.info("framework info")
    FRAMEWORK.warning("framework warning")
    LIBRARY.info("library info")
    ctx.close()
    lines = capsys.readouterr().err.splitlines()
    assert [line.rpartition(": framework ")[2] for line in lines] == shown
    assert root.handlers == []


def test_an_application_that_configured_logging_keeps_its_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _bare_root(monkeypatch).addHandler(logging.NullHandler())
    ctx = _context(tmp_path / "project")
    ctx.start_logs()
    FRAMEWORK.warning("theirs to show")
    ctx.close()
    assert capsys.readouterr().err == ""


def test_studio_actions_are_logged(ctx: AppContext) -> None:
    body = (EXAMPLES / "single_task_summary.json").read_bytes()
    workflows_uc.save_workflow(ctx, "summary.json", body)
    settings_uc.save_settings(
        ctx, {"workflows": "flows", "api_key_env": "SECRET_NAME", "log_retention_days": 7}
    )
    settings_uc.save_settings(ctx, ctx.settings.to_dict())  # nothing changed
    schedule = schedules_uc.create_schedule(
        ctx,
        {
            "workflow_file": "summary.json",
            "cron": "7 8 * * *",
            "input": json.loads(body)["workflow_input"]["examples"][0],
        },
    )
    schedules_uc.update_schedule(ctx, schedule.schedule_id, {"enabled": False})
    schedules_uc.delete_schedule(ctx, schedule.schedule_id)
    assets_uc.copy_assets(ctx, "import", workflows="flows", kinds=["workflow"], dry_run=True)
    assets_uc.copy_assets(ctx, "import", workflows="flows", kinds=["workflow"])
    assets_uc.copy_store(ctx, "copy.sqlite", dry_run=True)
    assets_uc.copy_store(ctx, "copy.sqlite")
    messages = _messages(ctx)
    assert messages[:-1] == [
        "Workflow summary.json saved",
        "Settings changed: api_key_env, log_retention_days",
        "Schedule of summary.json created: 7 8 * * *",
        "Schedule of summary.json changed: enabled",
        "Schedule of summary.json deleted: 7 8 * * *",
        "Assets imported: 1 workflows",
    ]
    assert messages[-1].startswith("Store copied to ")
    assert {r.level for r in log_records(ctx.run_store())} == {"INFO"}


def test_a_workflow_saved_in_the_store_is_logged_with_its_revision(ctx: AppContext) -> None:
    ctx.apply(StudioSettings(assets="store"))
    body = (EXAMPLES / "single_task_summary.json").read_bytes()
    workflows_uc.save_workflow(ctx, "summary.json", body)
    assert _messages(ctx) == ["Workflow summary.json saved, revision 1"]


def test_inbox_actions_are_logged_with_who_and_their_run(ctx: AppContext) -> None:
    item = EscalationStore(ctx.run_store()).create(
        kind="approval",
        title="Approve draft",
        message="?",
        run_id="run-1",
        actions=[{"id": "ok", "label": "OK"}],
    )
    item_id = item.escalation_id
    for verb in ("claim", "release", "claim"):
        escalations_uc.act_on_escalation(ctx, item_id, verb, "ann")
    escalations_uc.act_on_escalation(ctx, item_id, "resolve", "ann", "ok")
    ctx.flush_logs()
    assert [r.message for r in log_records(ctx.run_store(), "run-1")] == [
        f"Inbox item Approve draft {did} by ann"
        for did in ("claimed", "released", "claimed", "answered")
    ]


@pytest.mark.parametrize("days, kept", [(None, ["29 days", "now"]), (7, ["now"])])
def test_old_records_are_deleted(ctx: AppContext, days: Any, kept: List[str]) -> None:
    store = ctx.run_store()
    for message, age in (("31 days", 31), ("29 days", 29), ("now", 0)):
        record = logging.LogRecord("agent_framework", logging.INFO, "", 1, message, None, None)
        record.created -= age * 86400
        logging.getLogger("agent_framework").handle(record)
    assert len(_messages(ctx)) == 3
    ctx.settings.log_retention_days = days
    events_uc.prune_events_due(ctx)
    assert [r.message for r in log_records(store)] == kept
