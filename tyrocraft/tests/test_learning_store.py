"""What learning stored survives an update (#41).

``fixtures/learning_v1.json`` and ``.sqlite`` were written by the code of version 0.1.1; don't
make these files again. If a stored field is renamed without a step in ``UPGRADES``, these
tests fail.
"""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from tyrocraft.application import lessons as uc
from tyrocraft.application.context import AppContext
from tyrocraft.core.agent_memory import NodeMemory
from tyrocraft.core.decisions import acceptance_rates, decisions, held_back
from tyrocraft.core.nosql_engine import FORMAT_COLLECTION, STORE_FORMAT, NoSQLEngine, open_store
from tyrocraft.core.recommendations import (
    mark_applied,
    recommendation_item,
    refresh_recommendations,
)
from tyrocraft.core.status_logger import WorkflowStatusLogger

FIXTURES = Path(__file__).parent / "fixtures"
REWORDED = ("lesson_change", "reword", "mcp:helper")


@pytest.fixture(params=["learning_v1.json", "learning_v1.sqlite"])
def location(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    return Path(shutil.copy(FIXTURES / request.param, tmp_path / request.param))


@pytest.fixture
def store(location: Path) -> Iterator[NoSQLEngine]:
    with open_store(location) as opened:
        yield opened


def _lessons(store: NoSQLEngine, workflow_id: str = "flow") -> Dict[str, Dict[str, Any]]:
    return {lesson["lesson"]: lesson for lesson in NodeMemory(store=store).lessons(workflow_id)}


def test_lessons_keep_their_state(store: NoSQLEngine) -> None:
    found = _lessons(store)
    assert {name: lesson["status"] for name, lesson in found.items()} == {
        "Answer is required": "active",
        "Stay below 5 characters": "active",
        "Name the cost centre": "active",
        "Use euros": "proposed",
        "Mention the season": "rejected",
    }
    learned = found["Answer is required"]
    assert [learned[key] for key in ("count", "injected", "recurred", "clean_runs")] == [2, 2, 1, 1]
    assert (learned["current"], learned["pinned"], learned.get("approved")) == (True, False, None)
    pinned = found["Stay below 5 characters"]
    assert (pinned["pinned"], pinned["text"]) == (True, "Keep notes short")
    approved = found["Name the cost centre"]
    assert (approved["approved"], approved["text"]) == (True, "Always name the cost centre")
    assert (approved["proposed_by"], approved["reviewed_by"]) == ("Ada", "Ada")
    assert all("suggestion" not in lesson for lesson in found.values())


def test_lessons_are_still_used_and_learned(store: NoSQLEngine) -> None:
    memory = NodeMemory(store=store)
    fingerprint = _lessons(store)["Answer is required"]["fingerprint"]
    used = memory.recall("flow", "a", fingerprint)
    assert {lesson["lesson"] for lesson in used} == {
        "Answer is required",
        "Stay below 5 characters",
        "Name the cost centre",
    }
    memory.record("flow", "a", fingerprint, ["Answer is required"], "new", used=used)
    learned = _lessons(store)["Answer is required"]
    assert [learned[key] for key in ("count", "injected", "recurred")] == [3, 3, 2]
    # An edit that one run made before the update, and another one now: two are enough
    assert memory.propose_from_human_node("flow", "a", "Say thank you", "new", after_runs=2)


def test_what_waited_can_be_decided(location: Path) -> None:
    ctx = AppContext.from_settings(location)
    ctx.run_worker = False
    try:
        waiting = {m.lesson: m for m in uc.list_lessons(ctx, "flow", "waiting").lessons}
        assert set(waiting) == {"Answer is required", "Use euros"}
        change = waiting["Answer is required"].proposed_change
        assert change is not None and change.proposed_at
        assert (change.action, change.text) == ("reword", "Always give an answer")
        assert (change.reason, change.proposed_by) == ("It is clearer", "mcp:improver")
        lesson_id = waiting["Answer is required"].lesson_id
        changed = uc.review_lesson_change(ctx, lesson_id, change.change_id, "accept", "Ada")
        assert changed.text == "Always give an answer"
        assert uc.review_lesson(ctx, waiting["Use euros"].lesson_id, "approve", "Ada").approved
        assert uc.list_lessons(ctx, "flow", "waiting").lessons == []
    finally:
        ctx.close()


def test_a_declined_change_is_not_proposed_again(store: NoSQLEngine) -> None:
    pinned = _lessons(store)["Stay below 5 characters"]
    assert pinned["proposed_change"]["status"] == "declined"
    same = NodeMemory(store=store).propose_change(
        pinned["lesson_id"], "reword", "Once more", "mcp:helper", "Short notes 9"
    )
    assert same["proposed_change"]["change_id"] == pinned["proposed_change"]["change_id"]


def test_decisions_still_count(store: NoSQLEngine) -> None:
    rates = {
        (rate["about"], rate["kind"], rate["source"]): (rate["accepted"], rate["decisions"])
        for rate in acceptance_rates(decisions(store, "flow"))
    }
    assert rates == {
        ("lesson", "lesson", "person"): (1, 2),
        REWORDED: (0, 10),
        ("recommendation", "schema", "mcp:improver"): (1, 1),
    }
    soon = max(datetime.fromisoformat(decision.at) for decision in decisions(store))
    # A person asked to see those of the workflow "other" again
    assert held_back(store, now=soon) == {"flow": {REWORDED}}
    assert held_back(store, now=datetime(2030, 1, 1, tzinfo=UTC)) == {}


def test_recommendations_stay(store: NoSQLEngine) -> None:
    status = WorkflowStatusLogger(store=store)
    for item in (recommendation_item(status, "flow"), refresh_recommendations(status, "flow")):
        assert item is not None and item.status == "open"
        assert [r.kind for r in item.recommendations] == ["error", "prompt"]
    assert item is not None
    prompt = item.recommendations[1]
    assert (prompt.reason, prompt.source) == ("It is often missing", "mcp:improver")
    left = mark_applied(status, "flow", prompt.id, "Ada")
    assert [r.kind for r in left.recommendations] == ["error"]


def test_a_change_made_between_the_releases_wins(location: Path) -> None:
    """The names changed before the upgrade was there: ``suggestion`` is then the older one."""
    with open_store(location) as store:
        lesson = _lessons(store)["Use euros"]
        key = {"lesson_id": lesson["lesson_id"]}
        old = {"suggestion_id": "s", "status": "open", "action": "approve"}
        store.update("agent_memories", key, {"suggestion": old, "proposed_change": None})
        store.update(FORMAT_COLLECTION, {}, {"format": 1})
    with open_store(location) as store:
        assert store.find(FORMAT_COLLECTION)[0]["format"] == STORE_FORMAT
        found = _lessons(store)["Use euros"]
        assert found["proposed_change"] is None and "suggestion" not in found
