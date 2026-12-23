"""Tests for agent memory: lesson extraction, storage, ranking and isolation."""

import json
import threading
from pathlib import Path

from agent_framework.core import WorkflowValidator
from agent_framework.core.agent_component import ExecutionMetadata
from agent_framework.core.agent_memory import MAX_LESSON_LENGTH, NodeMemory, extract_lessons
from agent_framework.core.nosql_engine import TinyDBEngine


def _meta(**kwargs):
    return ExecutionMetadata(input_valid=True, **kwargs)


class TestExtractLessons:
    def test_validation_errors_become_lessons(self):
        lessons = extract_lessons(_meta(validation_errors=["'score' is required"], attempts=2))
        assert lessons == ["Output was rejected by validation: 'score' is required"]

    def test_clean_run_has_no_lessons(self):
        assert extract_lessons(_meta(attempts=1)) == []

    def test_repeated_errors_give_one_lesson(self):
        assert len(extract_lessons(_meta(validation_errors=["x", "x"]))) == 1

    def test_human_review(self):
        assert extract_lessons(_meta(requires_human_review=True)) == [
            "Output was flagged for human review."
        ]

    def test_invalid_input_is_not_a_lesson(self):
        meta = ExecutionMetadata(input_valid=False, validation_errors=["input bad"])
        assert extract_lessons(meta) == []

    def test_long_errors_are_truncated(self):
        (lesson,) = extract_lessons(_meta(validation_errors=["e" * 1000]))
        assert len(lesson) == MAX_LESSON_LENGTH


class TestNodeMemory:
    def test_record_and_recall(self):
        memory = NodeMemory()
        memory.record("wf", "1", "a", ["L1"], run_id="r1", node_run_id="n1")
        (lesson,) = memory.recall("wf", "1", "a")
        assert lesson["lesson"] == "L1"
        assert lesson["count"] == 1
        assert lesson["last_run_id"] == "r1"
        assert lesson["node_run_id"] == "n1"

    def test_count_rises_once_per_run(self):
        memory = NodeMemory()
        for _ in range(3):  # e.g. a loop repeating the error within one run
            memory.record("wf", "1", "a", ["L1"], run_id="r1")
        memory.record("wf", "1", "a", ["L1"], run_id="r2")
        assert memory.recall("wf", "1", "a")[0]["count"] == 2

    def test_ranked_by_count_then_recency(self):
        memory = NodeMemory()
        memory.record("wf", "1", "a", ["old"], run_id="r1")
        memory.record("wf", "1", "a", ["frequent"], run_id="r1")
        memory.record("wf", "1", "a", ["frequent"], run_id="r2")
        memory.record("wf", "1", "a", ["new"], run_id="r3")
        assert [m["lesson"] for m in memory.recall("wf", "1", "a")] == ["frequent", "new", "old"]

    def test_limit(self):
        memory = NodeMemory()
        memory.record("wf", "1", "a", [f"L{i}" for i in range(10)], run_id="r1")
        assert len(memory.recall("wf", "1", "a", limit=3)) == 3
        assert memory.recall("wf", "1", "a", limit=0) == []

    def test_isolated_between_nodes_workflows_and_versions(self):
        memory = NodeMemory()
        memory.record("wf", "1", "a", ["La"], run_id="r1")
        memory.record("wf", "1", "b", ["Lb"], run_id="r1")
        memory.record("other", "1", "a", ["Lother"], run_id="r2")
        memory.record("wf", "2", "a", ["Lv2"], run_id="r3")
        assert [m["lesson"] for m in memory.recall("wf", "1", "a")] == ["La"]
        assert [m["lesson"] for m in memory.recall("wf", "2", "a")] == ["Lv2"]
        assert [m["lesson"] for m in memory.recall("other", "1", "a")] == ["Lother"]

    def test_workflow_scope_adds_other_nodes_of_same_workflow(self):
        memory = NodeMemory()
        memory.record("wf", "1", "a", ["La"], run_id="r1")
        memory.record("wf", "1", "b", ["Lb"], run_id="r1")
        memory.record("other", "1", "c", ["Lc"], run_id="r2")
        recalled = memory.recall("wf", "1", "a", workflow_scope=True)
        assert [(m["node_id"], m["lesson"]) for m in recalled] == [("a", "La"), ("b", "Lb")]

    def test_prompt(self):
        memory = NodeMemory()
        assert memory.prompt("wf", "1", "a") == ""
        memory.record("wf", "1", "a", ["La"], run_id="r1")
        memory.record("wf", "1", "b", ["Lb"], run_id="r1")
        prompt = memory.prompt("wf", "1", "a", workflow_scope=True)
        assert prompt.startswith("\n\n## Lessons from previous runs\n")
        assert "- La" in prompt
        assert "- [b] Lb" in prompt
        assert "Lb" not in memory.prompt("wf", "1", "a")

    def test_unversioned_workflow(self):
        memory = NodeMemory()
        memory.record("wf", None, "a", ["L"], run_id="r1")
        assert len(memory.recall("wf", None, "a")) == 1
        assert memory.recall("wf", "1", "a") == []

    def test_clear(self):
        memory = NodeMemory()
        memory.record("wf", "1", "a", ["La"], run_id="r1")
        memory.record("wf", "1", "b", ["Lb"], run_id="r1")
        memory.record("wf", "2", "a", ["La2"], run_id="r2")
        assert memory.clear("wf", node_id="b") == 1
        assert memory.clear("wf", version="2") == 1
        assert memory.clear("wf") == 1

    def test_custom_store_and_collection(self, tmp_path):
        store = TinyDBEngine(str(tmp_path / "memory.json"))
        NodeMemory(store=store, collection="lessons").record("wf", "1", "a", ["L"], run_id="r1")
        reopened = NodeMemory(
            store=TinyDBEngine(str(tmp_path / "memory.json")), collection="lessons"
        )
        assert len(reopened.recall("wf", "1", "a")) == 1

    def test_concurrent_records_count_each_run(self):
        memory = NodeMemory()
        threads = [
            threading.Thread(target=memory.record, args=("wf", "1", "a", ["L"], f"r{i}"))
            for i in range(20)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        (lesson,) = memory.recall("wf", "1", "a")
        assert lesson["count"] == 20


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
            "memory": {"enabled": True, "max_injected": 3, "workflow_scope": True}
        }
        workflow["nodes"][0]["agent_component"]["memory"] = False
        valid, errors = WorkflowValidator().validate(workflow)
        assert valid, errors

    def test_unknown_memory_setting_is_rejected(self):
        workflow = self._workflow()
        workflow["global_config"] = {"memory": {"scope": "global"}}
        valid, _ = WorkflowValidator().validate(workflow)
        assert not valid
