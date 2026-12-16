"""The escalation use cases: list, read, claim, release and resolve."""

from pathlib import Path
from typing import Iterator

import pytest

from agent_framework.application import escalations as uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import Conflict, Invalid, NotFound
from agent_framework.tests.test_escalations import ACTIONS


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    ctx = AppContext.from_settings(tmp_path / "store.json")
    yield ctx
    ctx.close()


def _open(ctx: AppContext, run_id: str = "run1") -> str:
    with ctx.escalations() as store:
        escalation = store.create("human_task", "Approve the reply", ACTIONS, run_id=run_id)
    return str(escalation["escalation_id"])


def test_list_filters_and_counts_open(ctx: AppContext) -> None:
    first, second = _open(ctx, "run1"), _open(ctx, "run2")
    uc.act_on_escalation(ctx, first, "claim", "alex")

    listed = uc.list_escalations(ctx)
    assert listed["open_count"] == 2
    assert {e["escalation_id"] for e in listed["escalations"]} == {first, second}
    assert [
        e["escalation_id"] for e in uc.list_escalations(ctx, unclaimed=True)["escalations"]
    ] == [second]
    assert (
        uc.list_escalations(ctx, run_id="run1", claimed_by="alex")["escalations"][0][
            "escalation_id"
        ]
        == first
    )
    assert len(uc.list_escalations(ctx, limit=1)["escalations"]) == 1


def test_get_has_events_and_no_run_or_graph_without_a_run(ctx: AppContext) -> None:
    escalation_id = _open(ctx)
    uc.act_on_escalation(ctx, escalation_id, "claim", "alex")

    escalation = uc.get_escalation(ctx, escalation_id)
    assert [e["event"] for e in escalation["events"]][-1] == "claimed"
    assert escalation["run"] is None
    assert escalation["workflow_file"] is escalation["graph"] is escalation["diagram"] is None


def test_unknown_escalation_or_verb_is_not_found(ctx: AppContext) -> None:
    with pytest.raises(NotFound, match="No escalation 'nope'"):
        uc.get_escalation(ctx, "nope")
    with pytest.raises(NotFound):
        uc.act_on_escalation(ctx, "nope", "claim", "alex")
    with pytest.raises(NotFound, match="Unknown action 'delete'"):
        uc.act_on_escalation(ctx, _open(ctx), "delete", "alex")


def test_claimed_by_someone_else_is_a_conflict(ctx: AppContext) -> None:
    escalation_id = _open(ctx)
    uc.act_on_escalation(ctx, escalation_id, "claim", "alex")
    with pytest.raises(Conflict, match="claimed by alex"):
        uc.act_on_escalation(ctx, escalation_id, "claim", "kim")
    with pytest.raises(Conflict):
        uc.act_on_escalation(ctx, escalation_id, "release", "kim")
    assert uc.act_on_escalation(ctx, escalation_id, "release", "alex")["status"] == "open"


def test_invalid_response_lists_the_errors(ctx: AppContext) -> None:
    escalation_id = _open(ctx)
    with pytest.raises(Invalid) as invalid:
        uc.act_on_escalation(ctx, escalation_id, "resolve", "alex", "edit", {"reply": ""})
    assert isinstance(invalid.value.errors, list) and invalid.value.errors
    with pytest.raises(Invalid, match="Unknown action"):
        uc.act_on_escalation(ctx, escalation_id, "resolve", "alex", "maybe")


def test_resolving_again_with_the_same_key_is_idempotent(ctx: AppContext) -> None:
    escalation_id = _open(ctx)
    resolved = uc.act_on_escalation(
        ctx, escalation_id, "resolve", "alex", "edit", {"reply": "ok"}, "key-1"
    )
    assert resolved["status"] == "resolved"
    again = uc.act_on_escalation(
        ctx, escalation_id, "resolve", "alex", "edit", {"reply": "ok"}, "key-1"
    )
    assert again == resolved
    with pytest.raises(Conflict):
        uc.act_on_escalation(ctx, escalation_id, "resolve", "alex", "approve", None, "key-2")
