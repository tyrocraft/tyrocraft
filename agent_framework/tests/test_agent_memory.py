"""Tests for agent memory: lesson extraction, storage, ranking and isolation."""

import json
import multiprocessing
import threading
import uuid
from pathlib import Path

import pytest

from agent_framework.core import WorkflowValidator
from agent_framework.core.agent_component import CUT_OFF_ERROR, ExecutionMetadata
from agent_framework.core.agent_memory import (
    MAX_LESSON_LENGTH,
    NodeMemory,
    extract_lessons,
    format_prompt,
    in_control_group,
    lesson_for_upstream,
    lesson_from_error,
)
from agent_framework.core.nosql_engine import TinyDBEngine, open_store
from agent_framework.core.schema_validator import SchemaValidator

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
