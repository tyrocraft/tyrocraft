"""What learning stored survives an update (#41).

``fixtures/learning_v1.json`` and ``.sqlite`` were written by the code of version 0.1.1; don't
make these files again. If a stored field is renamed without a step in ``UPGRADES``, these
tests fail.
"""

import multiprocessing
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from tyrocraft import cli
from tyrocraft.application import lessons as uc
from tyrocraft.application.assets import copy_store
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Invalid
from tyrocraft.core import nosql_engine
from tyrocraft.core.agent_memory import NodeMemory
from tyrocraft.core.decisions import acceptance_rates, decisions, held_back
from tyrocraft.core.nosql_engine import (
    FORMAT_COLLECTION,
    STORE_FORMAT,
    NoSQLEngine,
    StoreFormatError,
    check_format,
    open_engine,
    open_store,
)
from tyrocraft.core.nosql_engine import copy_store as copy_documents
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


class _Stopped(BaseException):
    """As Ctrl-C: not an error that something handles."""


def test_an_interrupted_upgrade_loses_nothing(location: Path, tmp_path: Path) -> None:
    """Stopped before each of its writes in turn, and opened again."""
    writes = ("insert", "insert_many", "update", "delete")
    stops = 0
    while True:
        copy = Path(shutil.copy(location, tmp_path / f"stopped{stops}{location.suffix}"))
        store = open_engine(copy)
        left = stops

        def stopping(write: Any) -> Any:
            def stop_or_write(*args: Any, **kwargs: Any) -> Any:
                nonlocal left
                if left == 0:
                    raise _Stopped
                left -= 1
                return write(*args, **kwargs)

            return stop_or_write

        for name in writes:
            setattr(store, name, stopping(getattr(store, name)))
        try:
            check_format(store)
            finished = True
        except _Stopped:
            finished = False
        store.close()
        with open_store(copy) as again:
            assert again.count("agent_memories") == 6
            assert len(_lessons(again)) == 5 and len(_lessons(again, "other")) == 1
            change = _lessons(again)["Answer is required"]["proposed_change"]
            assert (change["status"], change["text"]) == ("open", "Always give an answer")
            assert len([d for d in decisions(again) if d.about == "lesson_change"]) == 20
        if finished:
            break
        stops += 1
    assert stops >= 4


@pytest.mark.parametrize("nodes", [True, False], ids=["a node ran", "only proposed"])
def test_lessons_of_another_collection_are_upgraded(location: Path, nodes: bool) -> None:
    with open_engine(location) as store:
        for name in ("agent_memories", "agent_memories_nodes"):
            documents = store.find(name)
            store.drop_collection(name)
            if nodes or name == "agent_memories":
                store.insert_many(name.replace("agent_memories", "mine"), documents)
    with open_store(location) as store:
        found = NodeMemory(store=store, collection="mine").lessons()
        assert len(found) == 6 and all("suggestion" not in lesson for lesson in found)
        assert sum(bool(lesson.get("proposed_change")) for lesson in found) == 3


def test_a_copy_of_an_old_store_is_upgraded_and_the_source_is_not(
    location: Path, tmp_path: Path
) -> None:
    with open_engine(location) as source, open_store(tmp_path / "new.sqlite") as target:
        assert copy_documents(source, target)["agent_memories"] == 6
        assert source.find(FORMAT_COLLECTION)[0]["format"] == 1
        assert source.count("agent_memories", {"suggestion": {"$exists": True}})
        assert _lessons(target)["Answer is required"]["proposed_change"]["status"] == "open"
        assert not target.count("workflow_decisions", {"about": "suggestion"})
        assert target.find(FORMAT_COLLECTION)[0]["format"] == STORE_FORMAT
        source.update(FORMAT_COLLECTION, {}, {"format": 99, "version": "9.0.0"})
        with pytest.raises(StoreFormatError, match="format 99"):
            copy_documents(source, target)


def _open_together(location: str, start: Any, left: Any) -> None:
    start.wait()
    with open_store(location) as store:
        if store.count("agent_memories") == 6 and store.count("workflow_runs") >= 20:
            left.put(True)


def test_several_processes_open_an_old_store_at_once(location: Path) -> None:
    with open_engine(location) as store:  # large enough that a write takes a while
        store.insert_many(
            "workflow_runs", [{"run_id": f"r{n}", "x": "x" * 999} for n in range(3000)]
        )
    context = multiprocessing.get_context("spawn")
    start, left = context.Barrier(6), context.Queue()
    processes = [
        context.Process(target=_open_together, args=(str(location), start, left)) for _ in range(6)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(60)
    assert [process.exitcode for process in processes] == [0] * 6
    assert [left.get(timeout=5) for _ in processes] == [True] * 6


def test_a_lock_that_stays_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """As with ``flock store.json tyrocraft ...``, which ends only after the command."""
    fcntl = pytest.importorskip("fcntl")
    monkeypatch.setattr(nosql_engine, "_BUSY_TIMEOUT_SECONDS", 0.2)
    path = Path(shutil.copy(FIXTURES / "learning_v1.json", tmp_path / "old.json"))
    with path.open("rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(StoreFormatError, match="another process has it locked"):
            open_store(path)
        fcntl.flock(other, fcntl.LOCK_UN)
        open_store(path).close()
        fcntl.flock(other, fcntl.LOCK_EX)
        with open_store(path) as store:  # nothing to upgrade: nothing to wait for
            assert store.count("agent_memories") == 6


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_refused_copy_leaves_its_target_as_it_was(
    location: Path, tmp_path: Path, dry_run: bool
) -> None:
    ctx = AppContext.from_store(tmp_path / "source.json")
    try:
        with pytest.raises(Invalid, match="not empty"):
            copy_store(ctx, str(location), dry_run)
    finally:
        ctx.close()
    with open_engine(location) as store:
        assert store.find(FORMAT_COLLECTION)[0]["format"] == 1


def test_a_context_on_the_store_alone_upgrades_it(location: Path) -> None:
    ctx = AppContext.from_store(location)
    try:
        assert len(uc.list_lessons(ctx, "flow", "waiting").lessons) == 2
    finally:
        ctx.close()


def test_a_command_on_a_newer_store_says_so(
    location: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with open_store(location) as store:
        store.update(FORMAT_COLLECTION, {}, {"format": 99, "version": "9.0.0"})
    empty = str(tmp_path / "empty.json")
    for command in ([str(location), empty], [empty, str(location)]):
        with pytest.raises(SystemExit) as ended:
            cli.main(["store", "copy", *command])
        assert ended.value.code != 0 and "error" in capsys.readouterr().err


def test_a_dry_run_says_that_the_target_is_newer(tmp_path: Path) -> None:
    with open_store(tmp_path / "target.json") as store:
        store.update(FORMAT_COLLECTION, {}, {"format": 99, "version": "9.0.0"})
    ctx = AppContext.from_store(tmp_path / "source.json")
    try:
        for dry_run in (True, False):
            with pytest.raises(Invalid, match="format 99"):
                copy_store(ctx, str(tmp_path / "target.json"), dry_run)
    finally:
        ctx.close()


@pytest.mark.parametrize("suggestion", ["try it", {"a": 1}, None])
def test_collections_of_the_user_are_left_alone(location: Path, suggestion: Any) -> None:
    with open_engine(location) as store:
        store.insert("graphs", {"title": "x", "suggestion": suggestion, "lesson_id": "mine"})
        store.insert("graphs_nodes", {"title": "y"})
    with open_store(location) as store:
        [own] = store.find("graphs")
        assert (own["title"], own["suggestion"]) == ("x", suggestion)
        assert _lessons(store)["Answer is required"]["proposed_change"]["status"] == "open"
