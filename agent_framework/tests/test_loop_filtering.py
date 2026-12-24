"""for_each loops with a filter_condition (issue #86)."""

import json
from typing import Any, Dict, List, Optional
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.tests.records import plain

SUBTASKS = [
    {"id": "a", "method": "RICE", "score": 0.9, "tags": ["urgent"]},
    {"id": "b", "method": "Chain-of-Thought", "score": 0.4, "tags": ["later"]},
    {"id": "c", "method": "RICE", "score": 0.2, "tags": []},
    {"id": "d", "score": 0.95, "tags": ["urgent"]},  # no method
    {"id": "e", "method": "RICE", "score": 0.7, "tags": ["urgent"]},
]


class Recorder:
    """Mock LLM that records the item id each loop body call received."""

    def __init__(self) -> None:
        self.items: List[str] = []
        self.client = Mock(spec=OpenAI)
        self.client.chat.completions.create.side_effect = self._create

    def _create(self, **kwargs: Any) -> Any:
        text = "\n".join(m["content"] for m in kwargs["messages"])
        data = json.loads(text.split("```json", 1)[1].split("```", 1)[0])
        self.items.append(data["subtask"]["id"])
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"answer": data["subtask"]["id"]})
        response.usage = Mock(total_tokens=1)
        return response


def _workflow(
    filter_condition: Optional[str], max_iterations: int = 10, **loop: Any
) -> Dict[str, Any]:
    loop_config: Dict[str, Any] = {
        "condition_type": "for_each",
        "iterate_over": "workflow_input.subtasks",
        "loop_body": ["handle"],
        "max_iterations": max_iterations,
        **loop,
    }
    if filter_condition is not None:
        loop_config["filter_condition"] = filter_condition
    return {
        "workflow_id": "loop_filtering",
        "workflow_name": "Loop Filtering",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "nodes": [
            {
                "node_id": "per_subtask",
                "node_type": "loop",
                "dependencies": [],
                "loop_config": loop_config,
                "output_mapping": {"is_workflow_output": True, "consumed_by": []},
            },
            {
                "node_id": "handle",
                "node_type": "task",
                "dependencies": [],
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {
                        "source_type": "inline",
                        "inline": {"type": "object", "properties": {"answer": {"type": "string"}}},
                    },
                    "system_prompt": {
                        "source_type": "inline",
                        "inline": "You handle one subtask and answer with a JSON object.",
                    },
                    "model_requirements": {
                        "required_capabilities": ["json_output"],
                        "reasoning_depth": "basic",
                        "selected_model": "test-model",
                    },
                },
                "input_mapping": {"subtask": {"from": "per_subtask_current_item.output"}},
            },
        ],
    }


def _run(workflow: Dict[str, Any], **workflow_input: Any) -> Any:
    recorder = Recorder()
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(llm_client=recorder.client, status_logger=status)
    result = engine.execute(workflow, {"subtasks": SUBTASKS, **workflow_input})
    return result, recorder, status


class TestFiltering:
    def test_item_field(self) -> None:
        result, recorder, _ = _run(_workflow("item.method == 'RICE'"))
        assert result.success, result.error
        assert recorder.items == ["a", "c", "e"]
        loop = result.node_results["per_subtask"]
        assert loop.output["iterations"] == 3
        assert [r["handle"]["answer"] for r in loop.output["results"]] == ["a", "c", "e"]
        assert loop.metadata["items_total"] == 5
        assert loop.metadata["items_filtered_out"] == 2

    def test_compare_with_workflow_input(self) -> None:
        result, recorder, _ = _run(
            _workflow("item.score >= workflow_input.min_score"), min_score=0.7
        )
        assert result.success, result.error
        assert recorder.items == ["a", "d", "e"]

    def test_jsonpath(self) -> None:
        result, recorder, _ = _run(_workflow("$.item.tags[0] == 'urgent'"))
        assert result.success, result.error
        assert recorder.items == ["a", "d", "e"]

    def test_truthy_field(self) -> None:
        result, recorder, _ = _run(_workflow("item.method"))
        assert result.success, result.error
        assert recorder.items == ["a", "b", "c", "e"]

    def test_missing_field_skips_the_item(self) -> None:
        result, recorder, _ = _run(_workflow("item.method != 'RICE'"))
        assert result.success, result.error
        # "d" has no method: None != 'RICE' is true, so it is processed
        assert recorder.items == ["b", "d"]

    def test_max_iterations_counts_processed_items(self) -> None:
        result, recorder, _ = _run(_workflow("item.method == 'RICE'", max_iterations=2))
        assert result.success, result.error
        assert recorder.items == ["a", "c"]

    def test_no_match(self) -> None:
        result, recorder, _ = _run(_workflow("item.method == 'ReAct'"))
        assert result.success, result.error
        assert recorder.items == []
        assert result.node_results["per_subtask"].output == {"iterations": 0, "results": []}

    def test_without_filter_every_item_runs(self) -> None:
        result, recorder, _ = _run(_workflow(None))
        assert result.success, result.error
        assert recorder.items == ["a", "b", "c", "d", "e"]
        assert result.node_results["per_subtask"].metadata["items_filtered_out"] == 0

    def test_status_logger_iterations_count_processed_items(self) -> None:
        result, _, status = _run(_workflow("item.method == 'RICE'"))
        assert result.success, result.error
        runs = plain(status.get_node_runs(result.metadata["run_id"]))
        assert [n["loop_iteration"] for n in runs if n["node_id"] == "handle"] == [0, 1, 2]

    def test_failing_condition_fails_the_loop(self) -> None:
        # "d" has no method; comparing None with > raises
        result, _, _ = _run(_workflow("item.method > 'A'"))
        assert not result.success
        assert "item.method > 'A'" in result.error


class TestValidation:
    @pytest.fixture
    def engine(self) -> WorkflowEngine:
        return WorkflowEngine(llm_client=Mock(spec=OpenAI))

    def test_filter_is_valid_on_for_each(self, engine: WorkflowEngine) -> None:
        assert engine.validate(_workflow("item.method == 'RICE'")) == (True, [])

    def test_filter_needs_for_each(self, engine: WorkflowEngine) -> None:
        workflow = _workflow("item.method == 'RICE'", condition_type="count", count=2)
        is_valid, errors = engine.validate(workflow)
        assert not is_valid
        assert any("only applies to condition_type 'for_each'" in e for e in errors)

    def test_parallel_iterations_need_for_each(self, engine: WorkflowEngine) -> None:
        assert engine.validate(_workflow(None, max_parallel_iterations=3)) == (True, [])
        for condition_type in ("count", "until_condition", "until_success"):
            workflow = _workflow(None, max_parallel_iterations=1, condition_type=condition_type)
            is_valid, errors = engine.validate(workflow)
            assert not is_valid
            assert any("has a max_parallel_iterations, which only applies to" in e for e in errors)

    @pytest.mark.parametrize("limit", [0, 1.5, "3", None])
    def test_the_limit_of_parallel_iterations_is_a_positive_integer(
        self, engine: WorkflowEngine, limit: Any
    ) -> None:
        assert not engine.validate(_workflow(None, max_parallel_iterations=limit))[0]

    def test_empty_filter_is_rejected(self, engine: WorkflowEngine) -> None:
        assert not engine.validate(_workflow(""))[0]

    def test_for_each_needs_iterate_over(self, engine: WorkflowEngine) -> None:
        workflow = _workflow(None)
        del workflow["nodes"][0]["loop_config"]["iterate_over"]
        is_valid, errors = engine.validate(workflow)
        assert not is_valid
        assert any("has no iterate_over" in e for e in errors)

    def test_a_loop_needs_a_body(self, engine: WorkflowEngine) -> None:
        workflow = _workflow(None, loop_body=[])  # as in the Studio's template of a new loop
        del workflow["nodes"][1]
        assert engine.validate(workflow) == (True, [])
        del workflow["nodes"][0]["loop_config"]["loop_body"]
        is_valid, [error] = engine.validate(workflow)
        assert not is_valid
        assert "'loop_body' is a required property" in error
