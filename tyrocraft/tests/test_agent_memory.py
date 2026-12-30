"""Tests for agent memory: lesson extraction, storage, ranking and isolation."""

import json
import multiprocessing
import threading
import uuid
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tyrocraft.core import WorkflowValidator
from tyrocraft.core.agent_component import CUT_OFF_ERROR, ExecutionMetadata
from tyrocraft.core.agent_memory import (
    MAX_LESSON_LENGTH,
    MAX_NOTE_LENGTH,
    LessonConflict,
    NodeMemory,
    extract_lessons,
    format_prompt,
    in_control_group,
    lesson_for_upstream,
    lesson_from_error,
    lesson_from_reason,
    lesson_text,
    lessons_from_edits,
)
from tyrocraft.core.nosql_engine import TinyDBEngine, open_store
from tyrocraft.core.schema_validator import SchemaValidator

SCHEMA = {
    "type": "object",
    "required": ["answer"],
    "additionalProperties": False,
    "properties": {
        "answer": {"enum": ["yes", "no"]},
        "note": {"type": ["string", "null"], "maxLength": 5},
        "a.b": {"type": "integer"},
        "items": {"type": "array", "items": {"$ref": "#/definitions/item"}},
        "people": {"type": "object", "additionalProperties": {"type": "integer"}},
        "either": {"anyOf": [{"type": "integer"}, {"type": "boolean"}]},
    },
    "definitions": {"item": {"type": "object", "required": ["id"]}},
}


def _lessons(*outputs):
    """The lessons of a node whose LLM gave these (invalid) outputs."""
    errors = [e for output in outputs for e in SchemaValidator.validate(output, SCHEMA)[1]]
    assert errors
    return extract_lessons(ExecutionMetadata(input_valid=True, validation_errors=errors), SCHEMA)


class TestExtractLessons:
    @pytest.mark.parametrize(
        "output, lesson",
        [
            ({}, "`answer` is required but was missing."),
            ({"answer": "SECRET"}, '`answer` must be one of: "yes", "no".'),
            ({"answer": "no", "note": 7}, "`note` must be of type string or null."),
            ({"answer": "no", "note": "SECRET"}, "`note` must meet the rule maxLength: 5."),
            ({"answer": "no", "a.b": "SECRET"}, "`a.b` must be of type integer."),
            (
                {"answer": "no", "items": [{"id": 1}, {}]},
                "`items.*.id` is required but was missing.",
            ),
            ({"answer": "no", "people": {"SECRET": "x"}}, "`people.*` must be of type integer."),
            (
                {"answer": "no", "either": "SECRET"},
                "`either` must meet the rule anyOf of its schema.",
            ),
            (
                {"answer": "no", "SECRET": 1},
                "The output must only have the properties its schema lists.",
            ),
        ],
    )
    def test_lessons_name_field_and_rule_but_no_output_value(self, output, lesson):
        assert _lessons(output) == [lesson]

    def test_one_lesson_per_mistake_whatever_the_value(self):
        assert len(_lessons({"answer": "maybe"}, {"answer": "perhaps"}, {"answer": 3})) == 1

    @pytest.mark.parametrize(
        "error, lesson",
        [
            (
                "Failed to parse LLM response as JSON: Expecting value: line 1 column 12",
                "The response must be one valid JSON object and nothing else.",
            ),
            (
                f"{CUT_OFF_ERROR} (finish_reason: length, max_tokens: 5)",
                "The response was cut off by the token limit: keep it shorter.",
            ),
            ("Derived field 'a.b' has empty value", "`a.b` must not be empty."),
            ("At 'x': SECRET (schema path: gone.type)", "The output must match the output schema."),
        ],
    )
    def test_other_errors(self, error, lesson):
        assert lesson_from_error(error, SCHEMA) == lesson

    def test_clean_run_has_no_lessons(self):
        assert extract_lessons(ExecutionMetadata(input_valid=True, attempts=1), SCHEMA) == []

    def test_many_attempts_are_no_lesson(self):
        meta = ExecutionMetadata(input_valid=True, requires_human_review=True)
        assert extract_lessons(meta, SCHEMA) == []

    def test_invalid_input_is_not_a_lesson(self):
        meta = ExecutionMetadata(input_valid=False, validation_errors=["input bad"])
        assert extract_lessons(meta, SCHEMA) == []

    def test_long_lessons_are_truncated(self):
        schema = {"properties": {"x": {"enum": ["e" * 1000, "f"]}}}
        _, errors = SchemaValidator.validate({"x": 1}, schema)
        assert len(lesson_from_error(errors[0], schema)) > MAX_LESSON_LENGTH
        meta = ExecutionMetadata(input_valid=True, validation_errors=errors)
        assert len(extract_lessons(meta, schema)[0]) == MAX_LESSON_LENGTH


def _record_runs(path, worker, start):
    memory = NodeMemory(store=open_store(path))
    start.wait()
    for run in range(10):
        memory.record("wf", "a", "1", ["L"], run_id=f"{worker}-{run}")


class TestLessonForUpstream:
    MAPPING = {
        "answer": {"from": "draft.output.data.verdict"},
        "items": {"from": "${draft.output.rows}"},
        "note": {"from": "draft.note"},
        "people": {"from": "draft.output.people", "transform": "x"},
        "either": {"from": "workflow_input.either"},
        "a.b": {"from": "draft.output.ab", "default": 1},
    }

    @pytest.mark.parametrize(
        "data, taught",
        [
            ({"answer": "SECRET"}, '`data.verdict` must be one of: "yes", "no"'),
            ({}, "`data.verdict` is required but was missing"),
            ({"answer": "no", "items": [{}]}, "`rows.*.id` is required but was missing"),
            ({"answer": "no", "note": 7}, "`note` must be of type string or null"),
            ({"answer": "no", "people": 1}, None),  # transformed on the way
            ({"answer": "no", "either": "x"}, None),  # not from a node
            ({"answer": "no", "a.b": "x"}, None),  # may be the default
            ({"answer": "no", "SECRET": 1}, None),  # no field
        ],
    )
    def test_names_the_field_of_the_producers_output(self, data, taught):
        schema = {**SCHEMA, "properties": {**SCHEMA["properties"], "people": {"type": "object"}}}
        (error,) = SchemaValidator.validate(data, schema)[1]
        found = lesson_for_upstream(error, schema, self.MAPPING, "review")
        assert found == (
            None if taught is None else ("draft", f"{taught} (node `review` takes it as input).")
        )


def test_control_group_is_random_with_the_given_share_and_stable():
    ids = [str(i) for i in range(5000)]
    picked = [i for i in ids if in_control_group(i, 0.1)]
    assert 400 < len(picked) < 600
    assert picked == [i for i in ids if in_control_group(i, 0.1)]
    assert not any(in_control_group(i, 0) for i in ids)


def test_first_executions_have_a_larger_control_group() -> None:
    memory, node = NodeMemory(), ("flow", "a", "f1")

    def count(group: str, first_pass: bool, times: int) -> float:
        for _ in range(times):
            memory.count_trial(*node, group, first_pass)
        return memory.control_share(*node)

    assert count("lessons", True, 1) == 0.5
    assert all("trial" not in n for n in memory.nodes())  # never recorded: nothing to count for
    memory.record(*node, [], run_id="r1")
    assert count("lessons", False, 249) == 0.5  # harm: the control group is better off
    assert count("control", True, 250) == 0.5
    assert count("control", True, 1) == 0.1
    [state] = memory.nodes()
    assert count("control", True, 5) == 0.1
    assert memory.nodes() == [state]  # late ones don't count
    assert memory.control_share("flow", "a", "f2") == 0.5  # another prompt or schema
    assert memory.control_share("flow", "b", "f1") == 0.5


def test_first_executions_end_early_if_lessons_clearly_help() -> None:
    memory, node = NodeMemory(), ("flow", "a", "f1")
    memory.record(*node, [], run_id="r1")
    shares = []
    for _ in range(60):
        memory.count_trial(*node, "lessons", True)
        memory.count_trial(*node, "control", False)
        shares.append(memory.control_share(*node))
    assert shares[9] == 0.5 and shares[-1] == 0.1
    assert shares == sorted(shares, reverse=True)


def _runs(memory, times, lessons):
    """As many further runs of node a that made these mistakes."""
    for _ in range(times):
        memory.record("wf", "a", "1", lessons, run_id=uuid.uuid4().hex)


class TestNodeMemory:
    def test_record_and_recall(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["L1"], run_id="r1", node_run_id="n1")
        (lesson,) = memory.recall("wf", "a", "1")
        assert lesson["lesson"] == "L1"
        assert lesson["count"] == 1
        assert lesson["last_run_id"] == "r1"
        assert lesson["node_run_id"] == "n1"

    def test_count_rises_once_per_run(self):
        memory = NodeMemory()
        for _ in range(3):  # e.g. a loop repeating the error within one run
            memory.record("wf", "a", "1", ["L1"], run_id="r1")
        memory.record("wf", "a", "1", ["L1"], run_id="r2")
        assert memory.recall("wf", "a", "1")[0]["count"] == 2

    def test_ranked_by_count_then_recency(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["old", "frequent"], run_id="r1")
        memory.record("wf", "a", "1", ["frequent"], run_id="r2")
        memory.record("wf", "a", "1", ["new"], run_id="r3")
        assert [m["lesson"] for m in memory.recall("wf", "a", "1")] == ["frequent", "new", "old"]

    def test_recent_mistakes_outrank_older_more_frequent_ones(self):
        memory = NodeMemory()
        _runs(memory, 20, ["old"])
        _runs(memory, 20, [])
        _runs(memory, 5, ["new"])
        assert [m["lesson"] for m in memory.recall("wf", "a", "1")] == ["new", "old"]
        assert [m["count"] for m in memory.recall("wf", "a", "1")] == [5, 20]

    def test_a_lesson_retires_after_clean_runs_and_returns_with_the_mistake(self):
        memory = NodeMemory()
        _runs(memory, 1, ["L"])
        _runs(memory, 2, [])
        assert len(memory.recall("wf", "a", "1", retire_after=3)) == 1
        _runs(memory, 1, [])
        assert memory.recall("wf", "a", "1", retire_after=3) == []
        assert len(memory.recall("wf", "a", "1", retire_after=0)) == 1
        assert len(memory.recall("wf", "a", "1")) == 1  # 30 by default
        _runs(memory, 1, ["L"])
        (lesson,) = memory.recall("wf", "a", "1", retire_after=3)
        assert lesson["count"] == 2

    def test_a_loop_ages_lessons_by_one_run(self):
        memory = NodeMemory()
        _runs(memory, 1, ["L"])
        for _ in range(5):
            memory.record("wf", "a", "1", [], run_id="loop")
        assert len(memory.recall("wf", "a", "1", retire_after=2)) == 1

    def test_effect_of_used_lessons(self):
        memory = NodeMemory()
        _runs(memory, 1, ["helps", "does not"])
        memory.record("wf", "b", "1", ["other"], run_id="r1")
        for run in ("r2", "r3"):
            used = memory.recall("wf", "a", "1", workflow_scope=True)
            memory.record("wf", "a", "1", ["does not"], run_id=run, used=used)
        effect = {
            m["lesson"]: (m["injected"], m["recurred"])
            for m in memory.recall("wf", "a", "1", workflow_scope=True)
        }
        assert effect == {"helps": (2, 0), "does not": (2, 2), "other": (0, 0)}

    def test_teach_a_node_that_ran_before(self):
        memory = NodeMemory()
        assert not memory.teach("wf", "a", "L", run_id="r1")  # never ran with memory
        for run in ("r1", "r2"):
            used = memory.recall("wf", "a", "1")
            memory.record("wf", "a", "1", [], run_id=run, used=used)
            for _ in range(2):  # the later node is retried with the same input
                assert memory.teach("wf", "a", "L", run_id=run, used=bool(used))
        (lesson,) = memory.recall("wf", "a", retire_after=1)
        assert (lesson["count"], lesson["injected"], lesson["recurred"]) == (2, 1, 1)

    def test_a_pinned_lesson_comes_first_never_retires_and_stays_with_the_node(self):
        memory = NodeMemory()
        _runs(memory, 1, ["pinned"])
        _runs(memory, 3, ["frequent"])
        memory.store.update(memory.collection, {"lesson": "pinned"}, {"pinned": True})
        assert [m["lesson"] for m in memory.recall("wf", "a", "1")] == ["pinned", "frequent"]
        _runs(memory, 5, [])
        assert [m["lesson"] for m in memory.recall("wf", "a", "1", retire_after=2)] == ["pinned"]
        memory.record("wf", "a", "2", ["pinned"], run_id="new prompt")
        (lesson,) = memory.recall("wf", "a", "2")
        assert (lesson["lesson"], lesson["count"]) == ("pinned", 2)

    def test_limit(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", [f"L{i}" for i in range(10)], run_id="r1")
        assert len(memory.recall("wf", "a", "1", limit=3)) == 3
        assert memory.recall("wf", "a", "1", limit=0) == []

    def test_isolated_between_nodes_workflows_and_fingerprints(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["La"], run_id="r1")
        memory.record("wf", "b", "1", ["Lb"], run_id="r1")
        memory.record("other", "a", "1", ["Lother"], run_id="r2")
        memory.record("wf", "a", "2", ["Lv2"], run_id="r3")
        assert [m["lesson"] for m in memory.recall("wf", "a", "1")] == ["La"]
        assert [m["lesson"] for m in memory.recall("wf", "a", "2")] == ["Lv2"]
        assert [m["lesson"] for m in memory.recall("other", "a", "1")] == ["Lother"]

    def test_workflow_scope_adds_other_nodes_of_same_workflow(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["La"], run_id="r1")
        memory.record("wf", "b", "1", ["Lb"], run_id="r1")
        memory.record("other", "c", "1", ["Lc"], run_id="r2")
        recalled = memory.recall("wf", "a", "1", workflow_scope=True)
        assert [(m["node_id"], m["lesson"]) for m in recalled] == [("a", "La"), ("b", "Lb")]

    def test_prompt(self):
        assert format_prompt([], "a") == ""
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["La"], run_id="r1")
        memory.record("wf", "b", "1", ["Lb"], run_id="r1")
        prompt = format_prompt(memory.recall("wf", "a", workflow_scope=True), "a")
        assert prompt.startswith("\n\n## Lessons from previous runs\n")
        assert "- La" in prompt
        assert "- [b] Lb" in prompt

    def test_default_fingerprint_is_that_of_the_latest_run(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["old prompt"], run_id="r1")
        memory.record("wf", "a", "2", [], run_id="r2")
        assert memory.recall("wf", "a") == []
        assert memory.recall("wf", "b", workflow_scope=True) == []
        memory.record("wf", "a", "1", [], run_id="r3")
        assert [m["lesson"] for m in memory.recall("wf", "a")] == ["old prompt"]
        assert len(memory.recall("wf", "b", workflow_scope=True)) == 1

    def test_clear(self):
        memory = NodeMemory()
        memory.record("wf", "a", "1", ["La"], run_id="r1")
        memory.record("wf", "b", "1", ["Lb"], run_id="r1")
        memory.record("wf", "a", "2", ["La2"], run_id="r2")
        assert memory.clear("wf", node_id="b") == 1
        assert memory.clear("wf") == 2

    def test_custom_store_and_collection(self, tmp_path):
        store = TinyDBEngine(str(tmp_path / "memory.json"))
        NodeMemory(store=store, collection="lessons").record("wf", "a", "1", ["L"], run_id="r1")
        reopened = NodeMemory(
            store=TinyDBEngine(str(tmp_path / "memory.json")), collection="lessons"
        )
        assert len(reopened.recall("wf", "a", "1")) == 1

    def test_concurrent_records_count_each_run(self):
        memory = NodeMemory()
        threads = [
            threading.Thread(target=memory.record, args=("wf", "a", "1", ["L"], f"r{i}"))
            for i in range(20)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        (lesson,) = memory.recall("wf", "a", "1")
        assert lesson["count"] == 20

    def test_concurrent_processes_count_each_run(self, tmp_path):
        path = str(tmp_path / "memory.sqlite")
        with open_store(path) as store:
            store.insert("other", {})
        context = multiprocessing.get_context("spawn")
        start = context.Barrier(3)
        workers = [
            context.Process(target=_record_runs, args=(path, worker, start)) for worker in range(3)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        with open_store(path) as store:
            (lesson,) = store.find("agent_memories")
        assert lesson["count"] == 30

    def test_lessons_of_the_first_format_are_never_used_but_kept_until_cleared(self):
        memory = NodeMemory()
        old = {"workflow_id": "wf", "version": "1", "node_id": "a", "lesson": "SECRET", "count": 9}
        memory.store.insert(memory.collection, old)
        assert memory.recall("wf", "a", "1", workflow_scope=True) == []
        assert memory.recall("wf", "b", "1", workflow_scope=True) == []
        assert memory.store.count(memory.collection) == 1
        assert memory.clear("wf") == 1


class TestLessonsFromPeople:
    @staticmethod
    def _proposed(memory, run_id="r1", lesson="Prefer  short\nanswers"):
        memory.propose("wf", "a", lesson, run_id=run_id, proposed_by="ana")
        return memory.lessons("wf")[0]

    def test_waits_for_approval_then_is_used_with_any_prompt(self):
        memory = NodeMemory()
        proposed = self._proposed(memory)
        assert (proposed["lesson"], proposed["status"]) == ("Prefer short answers", "proposed")
        assert proposed["proposed_by"] == "ana"
        assert memory.recall("wf", "a", "1") == []

        lesson = memory.review(proposed["lesson_id"], True, "ben", text="Answer briefly.")
        assert (lesson["status"], lesson["reviewed_by"]) == ("active", "ben")
        assert (lesson["approved"], lesson["pinned"]) == (True, False)
        assert "- Answer briefly." in format_prompt(memory.recall("wf", "a", "any"), "a")
        with pytest.raises(LessonConflict, match="is active"):
            memory.review(proposed["lesson_id"], False)

    def test_approved_stays_but_ranks_among_the_learned_ones(self):
        memory = NodeMemory()
        memory.review(self._proposed(memory, lesson="P")["lesson_id"], True)
        _runs(memory, 3, ["frequent"])
        assert [m["lesson"] for m in memory.recall("wf", "a", "1")] == ["frequent", "P"]
        _runs(memory, 40, [])
        assert [m["lesson"] for m in memory.recall("wf", "a", "1")] == ["P"]
        (found,) = [m for m in memory.lessons() if m["lesson"] == "P"]
        assert found["current"]

    def test_unpinned_is_used_on_but_one_switched_off_before_stays_off(self):
        memory = NodeMemory()
        lesson_id = self._proposed(memory)["lesson_id"]
        memory.review(lesson_id, True)
        before = {"approved": None, "pinned": True}  # as approving left it before
        memory.store.update(memory.collection, {"lesson_id": lesson_id}, before)
        assert memory.change(lesson_id, pinned=False)["approved"]
        assert len(memory.recall("wf", "a", "any")) == 1
        off = {"approved": None, "pinned": False}
        memory.store.update(memory.collection, {"lesson_id": lesson_id}, off)
        assert memory.recall("wf", "a", "any") == []

    def test_a_learned_lesson_that_replaces_an_approved_one_holds_for_any_prompt(self):
        memory = NodeMemory()
        _runs(memory, 1, ["L"])
        kept = memory.lessons()[0]["lesson_id"]
        approved = self._proposed(memory, lesson="P")["lesson_id"]
        memory.review(approved, True)
        merge = memory.propose_change(kept, "merge", "Same", duplicates=[approved])[
            "proposed_change"
        ]
        memory.review_change(kept, merge["change_id"], True)
        assert [m["lesson_id"] for m in memory.recall("wf", "a", "new prompt")] == [kept]
        memory.record("wf", "a", "2", ["L"], run_id="new prompt")
        (lesson,) = memory.lessons("wf")
        assert lesson["count"] == 2

    def test_rejected_is_never_used_nor_proposed_again(self):
        memory = NodeMemory()
        memory.review(self._proposed(memory)["lesson_id"], False, "ben")
        again = self._proposed(memory, "r2")
        assert (again["status"], again["count"]) == ("rejected", 2)
        assert memory.recall("wf", "a") == [] == memory.lessons(status="proposed")
        with pytest.raises(LessonConflict, match="is rejected"):
            memory.change(again["lesson_id"], pinned=True)

    def test_long_notes_are_truncated_and_edits_checked(self):
        memory = NodeMemory()
        proposed = self._proposed(memory, lesson="x" * 5000)
        assert len(proposed["lesson"]) == MAX_NOTE_LENGTH
        for text in ("  ", "x" * (MAX_NOTE_LENGTH + 1)):
            with pytest.raises(ValueError, match="1 to 1000 characters"):
                memory.review(proposed["lesson_id"], True, text=text)
        assert memory.get(proposed["lesson_id"])["status"] == "proposed"


class TestManageLessons:
    def test_list_tells_whether_a_lesson_is_current_and_its_clean_runs(self):
        memory = NodeMemory()
        memory.record("wf", "a", "old", ["L1"], run_id="r1")
        _runs(memory, 1, ["L2"])
        _runs(memory, 3, [])
        memory.record("other", "a", "1", ["L3"], run_id="r2")
        found = {m["lesson"]: (m["current"], m["clean_runs"]) for m in memory.lessons("wf")}
        assert found == {"L1": (False, 0), "L2": (True, 3)}
        assert len(memory.lessons()) == 3

    def test_an_edited_lesson_still_stands_for_its_mistake(self):
        memory = NodeMemory()
        _runs(memory, 1, ["L"])
        lesson_id = memory.recall("wf", "a")[0]["lesson_id"]
        memory.change(lesson_id, text="Better words")
        used = memory.recall("wf", "a")
        assert format_prompt(used, "a").endswith("- Better words")
        memory.record("wf", "a", "1", ["L"], run_id="next", used=used)
        (lesson,) = memory.recall("wf", "a")
        assert (lesson["text"], lesson["count"], lesson["recurred"]) == ("Better words", 2, 1)

    def test_pin_and_delete(self):
        memory = NodeMemory()
        _runs(memory, 1, ["L"])
        lesson_id = memory.lessons()[0]["lesson_id"]
        assert memory.change(lesson_id, pinned=True)["pinned"]
        assert len(memory.recall("wf", "a", "new prompt")) == 1
        assert memory.delete(lesson_id) and not memory.delete(lesson_id)
        with pytest.raises(KeyError):
            memory.get(lesson_id)


class TestMemorySchema:
    @staticmethod
    def _workflow():
        path = (
            Path(__file__).resolve().parent.parent / "workflows/templates/single_task_summary.json"
        )
        return json.loads(path.read_text())

    def test_memory_settings_validate(self):
        workflow = self._workflow()
        workflow["global_config"] = {
            "memory": {
                "enabled": True,
                "max_injected": 3,
                "workflow_scope": True,
                "retire_after": 9,
                "control_share": 0.2,
                "learn_from_people": True,
            }
        }
        workflow["nodes"][0]["agent_component"]["memory"] = False
        valid, errors = WorkflowValidator().validate(workflow)
        assert valid, errors

    def test_unknown_memory_setting_is_rejected(self):
        workflow = self._workflow()
        workflow["global_config"] = {"memory": {"scope": "global"}}
        valid, _ = WorkflowValidator().validate(workflow)
        assert not valid


class TestLessonChanges:
    """A lesson change that an assistant proposes changes nothing before a person accepts it."""

    @staticmethod
    def _learned(*lessons):
        memory = NodeMemory()
        memory.record("wf", "a", "1", list(lessons), run_id="r1")
        return memory, {m["lesson"]: m["lesson_id"] for m in memory.lessons("wf")}

    @staticmethod
    def _decide(memory, lesson, accept=True, text=None):
        change_id = lesson["proposed_change"]["change_id"]
        return memory.review_change(lesson["lesson_id"], change_id, accept, "ben", text)

    def test_rewording_waits_for_a_person(self):
        memory, ids = self._learned("L")
        proposed = memory.propose_change(ids["L"], "reword", "Too vague", "mcp", "Say  more")
        assert proposed["proposed_change"]["text"] == "Say more"
        assert [lesson_text(m) for m in memory.recall("wf", "a", "1")] == ["L"]
        changed = self._decide(memory, proposed, text="Say much more")
        assert (changed["text"], changed["proposed_change"]["status"]) == (
            "Say much more",
            "accepted",
        )
        with pytest.raises(LessonConflict):  # decided on once
            self._decide(memory, proposed)

    def test_declined_is_not_proposed_again(self):
        memory, ids = self._learned("L")
        declined = self._decide(memory, memory.propose_change(ids["L"], "delete", "Useless"), False)
        assert memory.propose_change(ids["L"], "delete", "Really") == declined
        assert declined["proposed_change"]["reviewed_by"] == "ben"
        other = memory.propose_change(ids["L"], "reword", "Unclear", text="M")
        assert other["proposed_change"]["status"] == "open"

    def test_merging_deletes_the_duplicates_as_shown(self):
        memory, ids = self._learned("L", "M", "N", "O")
        memory.change(ids["M"], pinned=True)
        others = [ids["M"], ids["N"], ids["O"], ids["M"]]
        proposed = memory.propose_change(ids["L"], "merge", "Same", text="All", duplicates=others)
        assert [d["text"] for d in proposed["proposed_change"]["duplicates"]] == ["M", "N", "O"]
        memory.change(ids["N"], text="Changed since")  # not what the person sees: stays
        memory.delete(ids["O"])
        merged = self._decide(memory, proposed)
        assert (merged["text"], merged["pinned"]) == ("All", True)  # as M was
        assert {lesson_text(m) for m in memory.lessons("wf")} == {"All", "Changed since"}

    def test_deleting_and_reviewing(self):
        memory, ids = self._learned("L")
        gone = self._decide(memory, memory.propose_change(ids["L"], "delete", "Useless"))
        assert gone["proposed_change"]["status"] == "accepted" and memory.lessons("wf") == []
        for text in ("P", "Q"):
            memory.propose("wf", "a", text, run_id="r1")
        ids = {m["lesson"]: m["lesson_id"] for m in memory.lessons("wf")}
        approved = self._decide(
            memory, memory.propose_change(ids["P"], "approve", "Good", text="Pp")
        )
        assert (approved["status"], approved["approved"]) == ("active", True)
        assert approved["text"] == "Pp"
        assert approved["reviewed_by"] == "ben"
        rejected = self._decide(memory, memory.propose_change(ids["Q"], "reject", "One run only"))
        assert rejected["status"] == "rejected"

    def test_a_persons_own_decision_ends_a_lesson_change(self):
        memory, ids = self._learned("L")
        proposed = memory.propose_change(ids["L"], "reword", "Unclear", text="M")
        memory.change(ids["L"], pinned=True)
        assert memory.get(ids["L"])["proposed_change"]["status"] == "open"
        memory.change(ids["L"], text="Mine")
        with pytest.raises(LessonConflict):
            self._decide(memory, proposed)
        assert memory.get(ids["L"])["text"] == "Mine"

    def test_only_what_fits_the_lesson(self):
        memory, ids = self._learned("L", "M")
        memory.record("wf", "b", "1", ["B"], run_id="r1")
        elsewhere = memory.lessons("wf")[0]["lesson_id"]
        assert elsewhere not in ids.values()
        propose = partial(memory.propose_change, ids["L"], reason="Why")
        for wrong in (
            {"action": "praise"},
            {"action": "reword"},
            {"action": "delete", "text": "x"},
            {"action": "merge"},
            {"action": "merge", "duplicates": [ids["L"]]},
            {"action": "merge", "duplicates": [elsewhere]},
            {"action": "delete", "duplicates": [ids["M"]]},
            {"action": "delete", "reason": " "},
        ):
            with pytest.raises(ValueError):
                propose(**wrong)
        with pytest.raises(LessonConflict):
            propose(action="approve")
        with pytest.raises(KeyError):
            propose(action="merge", duplicates=["nope"])
        assert memory.get(ids["L"]).get("proposed_change") is None


FROM_A, FROM_B = {"from": "a.output.text"}, {"from": "${b.output}"}
TOPIC = {"from": "workflow_input.topic"}


@pytest.mark.parametrize(
    "mapping, response, expected",
    [
        ({"text": FROM_A, "topic": TOPIC}, {"reason": "Too long"}, ("a", "Too long")),
        ({"text": FROM_A}, {"note": "Too long"}, ("a", "Too long")),
        ({"text": FROM_A}, {"reason": "Other", "note": "Too long"}, ("a", "Too long")),
        ({"text": FROM_A}, {"reason": "Other"}, None),
        ({"text": FROM_A}, {"reason": "Wrong", "note": "Add VAT"}, ("a", "Wrong: Add VAT")),
        ({"text": FROM_A, "b": FROM_B}, {"reason": "Too long"}, None),  # whose fault?
        ({"topic": TOPIC}, {"reason": "Too long"}, None),
        ({"reason": FROM_A}, {"reason": "Edited"}, None),  # part of the draft
        ({"text": FROM_A}, {"reason": 3}, None),
        ({"text": FROM_A}, None, None),
    ],
)
def test_a_reason_teaches_the_one_node_that_was_shown(
    mapping: Any, response: Any, expected: Any
) -> None:
    assert lesson_from_reason(mapping, response) == expected


def test_edits_teach_the_node_that_wrote_each_field() -> None:
    mapping = {
        "text": FROM_A,
        "all": FROM_B,
        "topic": TOPIC,
        "changed": {**FROM_A, "transform": "upper"},
        "maybe": {**FROM_A, "default": "none"},
        "empty": {"from": "a.output.empty"},
        "same": {"from": "a.output.same"},
    }
    shown = {name: "secret" for name in mapping} | {"empty": ""}
    edited = {name: "new" for name in mapping} | {"same": "secret", "added": "new"}
    found = lessons_from_edits(mapping, shown, edited)
    assert [(node, "`text`" in lesson) for node, lesson in found] == [("a", True), ("b", False)]
    assert not any("secret" in lesson or "new" in lesson for _, lesson in found)
    assert lessons_from_edits(mapping, shown, None) == []


def test_edits_count_once_per_run_and_for_the_latest_prompt() -> None:
    memory = NodeMemory()

    def edit(run_id: str) -> bool:
        return memory.propose_from_human_node("wf", "a", "Check it", run_id, after_runs=2)

    assert not edit("r1")  # the node never ran with memory
    memory.record("wf", "a", "f1", [], "r1")
    assert [edit("r1"), edit("r1")] == [False, False]
    memory.record("wf", "a", "f2", [], "r2")
    assert not edit("r2")  # another prompt: counted afresh
    assert memory.clear("wf") == 0
    memory.record("wf", "a", "f2", [], "r3")
    assert [edit("r3"), edit("r4")] == [False, True]
