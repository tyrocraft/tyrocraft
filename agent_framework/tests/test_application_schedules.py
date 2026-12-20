"""The schedule use cases: list, read, create, change, delete and check schedules."""

from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from agent_framework.application import schedules as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import BadRequest, Invalid, NotFound
from agent_framework.application.models import dump
from agent_framework.tests.test_studio import EXAMPLES_DIR, _triage_input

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
    assert dump(check) == {"interval_seconds": 300, "p95_seconds": 600, "too_often": True}
    with pytest.raises(Invalid, match="p95") as refused:
        uc.create_schedule(ctx, _body(cron="*/5 * * * *"))
    assert refused.value.details == {"check": dump(check)}
    assert uc.create_schedule(ctx, _body(cron="*/5 * * * *", overlap="allow")).check == check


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
