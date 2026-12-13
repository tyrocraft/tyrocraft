"""The workflow output: marked output nodes, else the top-level leaf nodes."""

import json
from typing import Any, Dict

from agent_framework.core import WorkflowEngine
from agent_framework.core.dependency_graph import DependencyGraph, collect_child_node_ids
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR, schema_driven_llm
from agent_framework.tests.test_status_logger import _client, _task

TRIAGE = EXAMPLES_DIR / "support_ticket_triage.json"


def _chain(**second: Any) -> Dict[str, Any]:
    first = _task("first", [])
    first.pop("output_mapping")
    last = _task("second", ["first"], **second)
    last.pop("output_mapping")
    return {
        "workflow_id": "two_steps",
        "workflow_name": "Two Steps",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "nodes": [first, last],
    }


def _unmarked(workflow: Dict[str, Any]) -> Dict[str, Any]:
    for node in workflow["nodes"]:
        mapping = node.get("output_mapping")
        if mapping:
            mapping["is_workflow_output"] = False
            mapping.pop("workflow_output_field", None)
    return workflow


class TestUnmarkedWorkflows:
    def test_leaf_node_output_is_the_workflow_output(self) -> None:
        result = WorkflowEngine(default_model="gpt-4", llm_client=_client()).execute(_chain(), {})
        assert result.success, result.error
        assert result.output == {"answer": "ok"}

    def test_container_children_are_not_output_nodes(self) -> None:
        with open(TRIAGE, encoding="utf-8") as f:
            workflow = _unmarked(json.load(f))
        engine = WorkflowEngine(default_model="gpt-4", llm_client=schema_driven_llm(workflow))
        result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
        assert result.success, result.error

        leaves = DependencyGraph(workflow).get_leaf_nodes()
        children = collect_child_node_ids(workflow)
        top_level_leaves = [n for n in leaves if n not in children]
        assert top_level_leaves, "the example should have a top-level leaf node"
        assert any(n in children for n in leaves), "the example should have child leaves"

        expected: Dict[str, Any] = {}
        for node_id in top_level_leaves:
            expected.update(result.node_results[node_id].output)
        assert result.output == expected

    def test_preserve_intermediate_outputs_off_keeps_leaf_outputs(self) -> None:
        workflow = _chain()
        workflow["global_config"] = {"preserve_intermediate_outputs": False}
        result = WorkflowEngine(default_model="gpt-4", llm_client=_client()).execute(workflow, {})
        assert result.success, result.error
        assert result.node_results["first"].output == {}
        assert result.node_results["second"].output == {"answer": "ok"}


class TestMarkedWorkflows:
    def test_marked_nodes_win(self) -> None:
        workflow = _chain()
        workflow["nodes"][0]["output_mapping"] = {
            "is_workflow_output": True,
            "workflow_output_field": "first_answer",
            "consumed_by": ["second"],
        }
        result = WorkflowEngine(default_model="gpt-4", llm_client=_client()).execute(workflow, {})
        assert result.success, result.error
        assert result.output == {"first_answer": {"answer": "ok"}}


def test_a_container_whose_child_has_a_dependent_is_not_an_output() -> None:
    """finish depends on a child of the group: only finish is the workflow output (#151)."""
    workflow = _chain()
    start, finish = workflow["nodes"]
    finish["node_id"], finish["dependencies"] = "finish", ["left_branch"]
    left, right = _task("left_branch", []), _task("right_branch", [])
    left.pop("output_mapping")
    right.pop("output_mapping")
    fan_out = {
        "node_id": "fan_out",
        "node_type": "group",
        "dependencies": ["first"],
        "group_nodes": ["left_branch", "right_branch"],
        "group_execution": "parallel",
    }
    workflow["execution_strategy"] = "dag"
    workflow["nodes"] = [start, fan_out, left, right, finish]

    result = WorkflowEngine(default_model="gpt-4", llm_client=_client()).execute(workflow, {})

    assert result.success, result.error
    assert result.node_results["fan_out"].success
    assert result.output == {"answer": "ok"}
