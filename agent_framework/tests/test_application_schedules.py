"""The schedule use cases: list, read, create, change, delete and check schedules."""

import json
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from agent_framework.application import schedules as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import BadRequest, Invalid, NotFound
from agent_framework.application.models import dump
from agent_framework.application.project_settings import OWN_MCP_SERVER  # noqa: E402
from agent_framework.core.records import Schedule
from agent_framework.dry_run import DryRunClient
from agent_framework.runtime.scheduler import ScheduleWaits
from agent_framework.tests.studio_helpers import EXAMPLES_DIR, _triage_input
from agent_framework.tests.test_application_runs import MODEL_FREE, _finished

FILE = "support_ticket_triage.json"


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    ctx = AppContext.from_settings(tmp_path / "store.json", EXAMPLES_DIR)
    yield ctx
    ctx.close()


def _body(**fields: Any) -> Dict[str, Any]:
    return {"workflow_file": FILE, "cron": "0 9 * * *", "input": _triage_input(), **fields}


def test_create_list_get_update_delete(ctx: AppContext) -> None:
    created = uc.create_schedule(ctx, _body())
    schedule_id = created.schedule_id
    assert created.check.too_often is False and created.overlap == "skip"
    assert [s.schedule_id for s in uc.list_schedules(ctx).schedules] == [schedule_id]
    assert uc.update_schedule(ctx, schedule_id, {"enabled": False}).enabled is False
    assert uc.get_schedule(ctx, schedule_id).enabled is False
    assert uc.delete_schedule(ctx, schedule_id).deleted is True
    for op in (uc.get_schedule, uc.delete_schedule):
        with pytest.raises(NotFound):
            op(ctx, schedule_id)
    with pytest.raises(NotFound, match="No schedule"):
        uc.update_schedule(ctx, schedule_id, {"enabled": True})


def test_p95_overlap_check(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"workflow": {"duration_ms": {"p50": 1000, "p95": 600_000}}}

    monkeypatch.setattr(uc, "workflow_analytics", slow)
    check = uc.check_schedule(ctx, FILE, "*/5 * * * *", None)
    assert (check.interval_seconds, check.p95_seconds, check.too_often) == (300, 600, True)
    assert check.problem is None and len(check.next_runs) == 3
    with pytest.raises(Invalid, match="p95") as refused:
        uc.create_schedule(ctx, _body(cron="*/5 * * * *"))
    # A moment later the next runs may be others
    again = {**refused.value.details["check"], "next_runs": check.next_runs}
    assert again == dump(check)
    assert uc.create_schedule(ctx, _body(cron="*/5 * * * *", overlap="allow")).check.too_often


@pytest.mark.parametrize("fields", [{"cron": "every day"}, {"timezone": "Mars/Base"}])
def test_invalid_cron_or_timezone(ctx: AppContext, fields: Dict[str, Any]) -> None:
    check = uc.check_schedule(ctx, FILE, fields.get("cron", "0 9 * * *"), fields.get("timezone"))
    assert check.interval_seconds is None and check.too_often is False
    with pytest.raises(Invalid):
        uc.create_schedule(ctx, _body(**fields))
    assert uc.list_schedules(ctx).schedules == []


def test_workflow_not_listed_is_not_found(ctx: AppContext) -> None:
    with pytest.raises(NotFound, match="No workflow file"):
        uc.create_schedule(ctx, _body(workflow_file="nope.json"))


def test_preflight_failure_is_invalid(ctx: AppContext) -> None:
    with pytest.raises(Invalid, match="can't start"):
        uc.create_schedule(ctx, _body(input={}))
    with pytest.raises(Invalid, match="required"):
        uc.create_schedule(ctx, _body(input=[]))


def test_bad_document_is_bad_request(ctx: AppContext) -> None:
    for document in ([], {"dry_run": True}):
        with pytest.raises(BadRequest, match="Send a JSON object"):
            uc.create_schedule(ctx, document)


def test_an_unknown_run_is_not_active(ctx: AppContext) -> None:
    assert uc.run_active(ctx, "missing") is False


class TestShipped:
    @staticmethod
    def _shipped(ctx: AppContext) -> Schedule:
        uc.ship_schedules(ctx)
        return next(s for s in uc.list_schedules(ctx).schedules if s.bundled)

    def test_a_project_gets_each_once(self, ctx: AppContext) -> None:
        shipped = self._shipped(ctx)
        assert (shipped.enabled, shipped.catch_up, shipped.input) == (True, True, {})
        uc.update_schedule(ctx, shipped.schedule_id, {"cron": "0 6 * * 5"})
        uc.ship_schedules(ctx)
        kept = {s.bundled: s.cron for s in uc.list_schedules(ctx).schedules}
        assert set(kept) == set(uc.BUNDLED) and kept[shipped.bundled] == "0 6 * * 5"
        for schedule in uc.list_schedules(ctx).schedules:
            uc.delete_schedule(ctx, schedule.schedule_id)
        uc.ship_schedules(ctx)
        assert uc.list_schedules(ctx).schedules == []  # stay deleted

    @pytest.mark.parametrize("name", list(uc.BUNDLED))
    def test_can_run_and_be_changed(self, ctx: AppContext, name: str) -> None:
        file, cron = uc.BUNDLED[name]
        saved = uc.create_schedule(ctx, {"workflow_file": file, "cron": cron})
        assert saved.workflow_id == name

    def test_waits_for_a_model_and_the_mcp_server(self, ctx: AppContext) -> None:
        shipped = self._shipped(ctx)
        with pytest.raises(ScheduleWaits, match="a model"):
            uc.launch_scheduled(ctx, shipped)
        ctx.llm_client, ctx.default_model = DryRunClient(), "m"
        ctx.settings.mcp_server = "off"
        with pytest.raises(ScheduleWaits, match="the MCP server"):
            uc.launch_scheduled(ctx, shipped)
        off = uc.update_schedule(ctx, shipped.schedule_id, {"enabled": False})
        assert not off.enabled and off.workflow_id == shipped.workflow_id
        ctx.settings.mcp_server = None
        ctx.settings.mcp_disabled = [OWN_MCP_SERVER]
        with pytest.raises(ScheduleWaits, match="the MCP server"):
            uc.launch_scheduled(ctx, shipped)
        ctx.settings.mcp_disabled = []
        ctx.run_worker = False
        run_id = uc.launch_scheduled(ctx, shipped)
        assert uc.run_active(ctx, run_id)


def test_a_workflow_without_task_nodes_is_launched_without_a_model(tmp_path: Path) -> None:
    (tmp_path / "free.json").write_text(json.dumps(MODEL_FREE))
    ctx = AppContext.from_settings(tmp_path / "store.json", tmp_path)
    try:
        body = {"workflow_file": "free.json", "cron": "0 9 * * *", "input": {"given": {"a": 1}}}
        created = uc.create_schedule(ctx, body)
        run_id = uc.launch_scheduled(
            ctx, Schedule(**dump(uc.get_schedule(ctx, created.schedule_id)))
        )
        run = _finished(ctx, run_id)
    finally:
        ctx.close()
    assert run.status == "succeeded" and "scheduled" in run.tags, run.error
