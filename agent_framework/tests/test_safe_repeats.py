"""Saving over a workflow and repeating requests, when several do it at once (#586, #590)."""

import json
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest

from agent_framework.application import runs, workflows
from agent_framework.application.context import AppContext
from agent_framework.application.errors import Conflict
from agent_framework.application.models import RunAccepted, StartBuildRequest
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.workflow_guide import guide


@pytest.fixture
def ctx(tmp_path: Path) -> Any:
    (tmp_path / "workflows").mkdir()
    context = AppContext.from_settings(tmp_path / "s.sqlite", tmp_path / "workflows")
    yield context
    context.close()


def _body(name: str) -> bytes:
    return json.dumps({**guide()["example"], "workflow_name": f"Name {name}"}).encode()


def _at_once(count: int, work: Any) -> List[Any]:
    """What ``work(index)`` returns or raises, in ``count`` threads that start together."""
    ready, found = threading.Barrier(count), [None] * count

    def run(index: int) -> None:
        ready.wait()
        try:
            found[index] = work(index)
        except Exception as e:
            found[index] = e

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return found


def test_of_several_changes_of_one_version_one_is_saved(ctx: AppContext) -> None:
    version = workflows.save_workflow(ctx, "a.json", _body("0")).content_version
    for round_ in range(5):
        found = _at_once(
            4,
            lambda i, r=round_, v=version: workflows.save_workflow(
                ctx, "a.json", _body(f"{r}-{i}"), v
            ),
        )
        [saved] = [f for f in found if not isinstance(f, Conflict)]
        assert workflows.get_workflow(ctx, "a.json").content_version == saved.content_version
        version = saved.content_version


def test_a_replaced_file_keeps_its_permissions(ctx: AppContext, tmp_path: Path) -> None:
    version = workflows.save_workflow(ctx, "a.json", _body("0")).content_version
    file = tmp_path / "workflows" / "a.json"
    file.chmod(0o600)
    workflows.save_workflow(ctx, "a.json", _body("1"), version)
    assert file.stat().st_mode & 0o777 == 0o600
    assert [f.name for f in file.parent.iterdir()] == ["a.json"]


def test_a_version_belongs_to_the_definition_it_came_with(
    ctx: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflows.save_workflow(ctx, "a.json", _body("0"))
    describe = workflows.describe

    def edited_meanwhile(*args: Any) -> Dict[str, Any]:
        (tmp_path / "workflows" / "a.json").write_bytes(_body("someone else's"))
        return describe(*args)

    with monkeypatch.context() as patch:
        patch.setattr(workflows, "describe", edited_meanwhile)
        version = workflows.get_workflow(ctx, "a.json").content_version
    with pytest.raises(Conflict, match="changed meanwhile"):
        workflows.save_workflow(ctx, "a.json", _body("mine"), version)


def test_a_repeat_finds_the_run_that_the_first_request_went_on_with(ctx: AppContext) -> None:
    logger = WorkflowStatusLogger(store=ctx.run_store())
    logger.workflow_started("old", guide()["example"])
    going_on, recorded = threading.Event(), threading.Event()

    def go_on(_: str) -> RunAccepted:
        recorded.set()
        going_on.wait(10)
        return RunAccepted(run_id="old")

    def never(_: str) -> RunAccepted:
        raise AssertionError("started twice")

    first = threading.Thread(target=runs.once, args=(ctx, "k", {"a": 1}, go_on))
    first.start()
    assert recorded.wait(10)
    threading.Timer(0.3, going_on.set).start()
    repeat = runs.once(ctx, "k", {"a": 1}, never)
    first.join()
    assert (repeat.run_id, repeat.repeated) == ("old", True)


def test_a_failed_repeat_leaves_the_key_to_its_owner(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs.once(ctx, "k", {"a": 1}, lambda run_id: RunAccepted(run_id=run_id))  # not recorded yet
    monkeypatch.setattr(runs, "_appears", lambda *_: None)

    def refused(_: str) -> RunAccepted:
        raise Conflict("a worker is executing it")

    with pytest.raises(Conflict):
        runs.once(ctx, "k", {"a": 1}, refused)
    assert ctx.run_store().find_one(runs.KEYS_COLLECTION, {"key": "k"}) is not None


def test_a_build_asked_for_again_later_is_the_same_request(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    logger = WorkflowStatusLogger(store=ctx.run_store())

    def start(*args: Any) -> str:
        logger.workflow_started(args[-1], guide()["example"])
        return str(args[-1])

    monkeypatch.setattr(runs, "start_build", start)
    task = runs.given_task("Name", "Do it", [])
    asked = []
    for at in ("2026-01-01T00:00:00", "2026-01-01T00:01:00"):
        given = {**task, "metadata": {**task["metadata"], "clarification_timestamp": at}}
        request = StartBuildRequest(task=given, idempotency_key="b")
        asked.append(runs.build_requested(ctx, request))
    assert asked[0].run_id == asked[1].run_id and asked[1].repeated
