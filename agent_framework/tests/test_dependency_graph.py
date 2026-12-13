"""Tests for DependencyGraph class."""

from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import WorkflowEngine
from agent_framework.core.dependency_graph import (
    DependencyGraph,
    collect_child_node_ids,
    execution_plan,
    top_level_containers,
)
from agent_framework.core.workflow_exceptions import (
    DependencyCycleError,
    NodeNotFoundError,
)


class TestDependencyGraphConstruction:
    """Test suite for DependencyGraph construction."""

    @pytest.fixture
    def simple_workflow(self):
        """Create a simple linear workflow."""

        return {
            "workflow_id": "simple_test",
            "workflow_name": "Simple Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {"node_id": "step_2", "node_type": "task", "dependencies": ["step_1"]},
                {"node_id": "step_3", "node_type": "task", "dependencies": ["step_2"]},
            ],
        }

    @pytest.fixture
    def parallel_workflow(self):
        """Create a workflow with parallel branches."""

        return {
            "workflow_id": "parallel_test",
            "workflow_name": "Parallel Test",
            "version": "1.0.0",
            "execution_strategy": "parallel",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "start", "node_type": "task", "dependencies": []},
                {"node_id": "branch_a", "node_type": "task", "dependencies": ["start"]},
                {"node_id": "branch_b", "node_type": "task", "dependencies": ["start"]},
                {"node_id": "branch_c", "node_type": "task", "dependencies": ["start"]},
                {
                    "node_id": "merge",
                    "node_type": "task",
                    "dependencies": ["branch_a", "branch_b", "branch_c"],
                },
            ],
        }

    @pytest.fixture
    def diamond_workflow(self):
        """Create a diamond-shaped dependency graph."""

        return {
            "workflow_id": "diamond_test",
            "workflow_name": "Diamond Test",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "top", "node_type": "task", "dependencies": []},
                {"node_id": "left", "node_type": "task", "dependencies": ["top"]},
                {"node_id": "right", "node_type": "task", "dependencies": ["top"]},
                {
                    "node_id": "bottom",
                    "node_type": "task",
                    "dependencies": ["left", "right"],
                },
            ],
        }

    def test_build_simple_graph(self, simple_workflow):
        """Test building a simple linear graph."""

        graph = DependencyGraph(simple_workflow)

        assert len(graph) == 3

        assert "step_1" in graph

        assert "step_2" in graph

        assert "step_3" in graph

    def test_build_parallel_graph(self, parallel_workflow):
        """Test building a parallel graph."""

        graph = DependencyGraph(parallel_workflow)

        assert len(graph) == 5

        assert graph.get_node_dependencies("merge") == [
            "branch_a",
            "branch_b",
            "branch_c",
        ]

    def test_dependencies_and_dependents(self, parallel_workflow):
        """Test dependency and dependent relationships."""

        graph = DependencyGraph(parallel_workflow)

        # start has no dependencies but 3 dependents

        assert graph.get_node_dependencies("start") == []

        assert set(graph.get_node_dependents("start")) == {
            "branch_a",
            "branch_b",
            "branch_c",
        }

        # merge depends on all branches

        assert len(graph.get_node_dependencies("merge")) == 3


class TestDependencyGraphExecution:
    """Test suite for execution-related methods."""

    @pytest.fixture
    def simple_workflow(self):
        """Create a simple linear workflow."""

        return {
            "workflow_id": "simple_test",
            "workflow_name": "Simple Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {"node_id": "step_2", "node_type": "task", "dependencies": ["step_1"]},
                {"node_id": "step_3", "node_type": "task", "dependencies": ["step_2"]},
            ],
        }

    @pytest.fixture
    def parallel_workflow(self):
        """Create a workflow with parallel branches."""

        return {
            "workflow_id": "parallel_test",
            "workflow_name": "Parallel Test",
            "version": "1.0.0",
            "execution_strategy": "parallel",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "start", "node_type": "task", "dependencies": []},
                {"node_id": "branch_a", "node_type": "task", "dependencies": ["start"]},
                {"node_id": "branch_b", "node_type": "task", "dependencies": ["start"]},
                {
                    "node_id": "merge",
                    "node_type": "task",
                    "dependencies": ["branch_a", "branch_b"],
                },
            ],
        }

    def test_execution_order_linear(self, simple_workflow):
        """Test execution order for linear workflow."""

        graph = DependencyGraph(simple_workflow)

        order = graph.get_execution_order()

        assert order == ["step_1", "step_2", "step_3"]

    def test_execution_order_parallel(self, parallel_workflow):
        """Test execution order for parallel workflow."""

        graph = DependencyGraph(parallel_workflow)

        order = graph.get_execution_order()

        # start must be first, merge must be last

        assert order[0] == "start"

        assert order[-1] == "merge"

        # branches can be in any order between start and merge

        assert set(order[1:3]) == {"branch_a", "branch_b"}

    def test_ready_nodes_initial(self, parallel_workflow):
        """Test getting ready nodes at start."""

        graph = DependencyGraph(parallel_workflow)

        ready = graph.get_ready_nodes(completed_nodes=set())

        # Only start has no dependencies

        assert ready == ["start"]

    def test_ready_nodes_after_start(self, parallel_workflow):
        """Test getting ready nodes after start completes."""

        graph = DependencyGraph(parallel_workflow)

        ready = graph.get_ready_nodes(completed_nodes={"start"})

        # Both branches are now ready

        assert set(ready) == {"branch_a", "branch_b"}

    def test_ready_nodes_before_merge(self, parallel_workflow):
        """Test merge isn't ready until all branches complete."""

        graph = DependencyGraph(parallel_workflow)

        # With only one branch complete, merge not ready

        ready = graph.get_ready_nodes(completed_nodes={"start", "branch_a"})

        assert "merge" not in ready

        # With both branches complete, merge is ready

        ready = graph.get_ready_nodes(completed_nodes={"start", "branch_a", "branch_b"})

        assert ready == ["merge"]

    def test_parallel_groups(self, parallel_workflow):
        """Test getting parallel execution groups."""

        graph = DependencyGraph(parallel_workflow)

        groups = graph.get_parallel_groups()

        assert len(groups) == 3

        assert groups[0] == ["start"]

        assert set(groups[1]) == {"branch_a", "branch_b"}

        assert groups[2] == ["merge"]


class TestDependencyGraphNodes:
    """Test suite for node-related methods."""

    @pytest.fixture
    def workflow_with_outputs(self):
        """Create a workflow with output mappings."""

        return {
            "workflow_id": "output_test",
            "workflow_name": "Output Test",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "step_1", "node_type": "task", "dependencies": []},
                {
                    "node_id": "step_2",
                    "node_type": "task",
                    "dependencies": ["step_1"],
                    "output_mapping": {
                        "is_workflow_output": True,
                        "workflow_output_field": "result",
                    },
                },
            ],
        }

    def test_get_node(self, workflow_with_outputs):
        """Test getting a node by ID."""

        graph = DependencyGraph(workflow_with_outputs)

        node = graph.get_node("step_1")

        assert node["node_id"] == "step_1"

        assert node["node_type"] == "task"

    def test_get_node_not_found(self, workflow_with_outputs):
        """Test getting a non-existent node."""

        graph = DependencyGraph(workflow_with_outputs)

        with pytest.raises(NodeNotFoundError) as exc_info:
            graph.get_node("nonexistent")

        assert "nonexistent" in str(exc_info.value)

    def test_get_root_nodes(self, workflow_with_outputs):
        """Test getting root nodes (no dependencies)."""

        graph = DependencyGraph(workflow_with_outputs)

        roots = graph.get_root_nodes()

        assert roots == ["step_1"]

    def test_get_leaf_nodes(self, workflow_with_outputs):
        """Test getting leaf nodes (no dependents)."""

        graph = DependencyGraph(workflow_with_outputs)

        leaves = graph.get_leaf_nodes()

        assert leaves == ["step_2"]

    def test_get_workflow_output_nodes(self, workflow_with_outputs):
        """Test getting workflow output nodes."""

        graph = DependencyGraph(workflow_with_outputs)

        outputs = graph.get_workflow_output_nodes()

        assert outputs == ["step_2"]

    def test_unmarked_workflow_falls_back_to_leaf_nodes(self, workflow_with_outputs):
        """Without marked nodes the leaf nodes are the output, except excluded ones."""

        workflow_with_outputs["nodes"][1].pop("output_mapping")
        workflow_with_outputs["nodes"].append(
            {"node_id": "loop_child", "node_type": "task", "dependencies": []}
        )
        graph = DependencyGraph(workflow_with_outputs)

        assert graph.get_workflow_output_nodes() == ["step_2", "loop_child"]
        assert graph.get_workflow_output_nodes(exclude={"loop_child"}) == ["step_2"]

    def test_marked_nodes_ignore_exclusions(self, workflow_with_outputs):
        """Marked output nodes are used as they are."""

        graph = DependencyGraph(workflow_with_outputs)

        assert graph.get_workflow_output_nodes(exclude={"step_2"}) == ["step_2"]

    def test_get_node_type(self, workflow_with_outputs):
        """Test getting node type."""

        graph = DependencyGraph(workflow_with_outputs)

        assert graph.get_node_type("step_1") == "task"

    def test_get_all_node_ids(self, workflow_with_outputs):
        """Test getting all node IDs."""

        graph = DependencyGraph(workflow_with_outputs)

        ids = graph.get_all_node_ids()

        assert ids == {"step_1", "step_2"}


class TestDependencyGraphCycleDetection:
    """Test suite for cycle detection."""

    def test_cycle_detection(self):
        """Test that cycles are detected."""

        cyclic_workflow = {
            "workflow_id": "cyclic",
            "workflow_name": "Cyclic",
            "version": "1.0.0",
            "execution_strategy": "sequential",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "a", "node_type": "task", "dependencies": ["c"]},
                {"node_id": "b", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "c", "node_type": "task", "dependencies": ["b"]},
            ],
        }

        graph = DependencyGraph(cyclic_workflow)

        with pytest.raises(DependencyCycleError):
            graph.get_execution_order()

    def test_no_false_cycle_detection(self):
        """Test that diamond patterns aren't falsely detected as cycles."""

        diamond_workflow = {
            "workflow_id": "diamond",
            "workflow_name": "Diamond",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "top", "node_type": "task", "dependencies": []},
                {"node_id": "left", "node_type": "task", "dependencies": ["top"]},
                {"node_id": "right", "node_type": "task", "dependencies": ["top"]},
                {
                    "node_id": "bottom",
                    "node_type": "task",
                    "dependencies": ["left", "right"],
                },
            ],
        }

        graph = DependencyGraph(diamond_workflow)

        order = graph.get_execution_order()

        # Should not raise, and order should be valid

        assert len(order) == 4

        assert order[0] == "top"

        assert order[-1] == "bottom"


class TestDependencyGraphAdvanced:
    """Test suite for advanced features."""

    @pytest.fixture
    def complex_workflow(self):
        """Create a complex workflow for advanced tests."""

        return {
            "workflow_id": "complex",
            "workflow_name": "Complex",
            "version": "1.0.0",
            "execution_strategy": "dag",
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": [
                {"node_id": "a", "node_type": "task", "dependencies": []},
                {"node_id": "b", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "c", "node_type": "task", "dependencies": ["a"]},
                {"node_id": "d", "node_type": "task", "dependencies": ["b"]},
                {"node_id": "e", "node_type": "task", "dependencies": ["b", "c"]},
                {"node_id": "f", "node_type": "task", "dependencies": ["d", "e"]},
            ],
        }

    def test_critical_path(self, complex_workflow):
        """Test critical path calculation."""

        graph = DependencyGraph(complex_workflow)

        path = graph.get_critical_path()

        # Critical path should be the longest path

        assert len(path) >= 4

        assert path[0] == "a"

        assert path[-1] == "f"

    def test_is_parallelizable(self, complex_workflow):
        """Test parallelizability check."""

        graph = DependencyGraph(complex_workflow)

        # b and c can run in parallel

        assert graph.is_parallelizable(["b", "c"])

        # b and d cannot (d depends on b)

        assert not graph.is_parallelizable(["b", "d"])

    def test_subgraph(self, complex_workflow):
        """Test creating a subgraph."""

        graph = DependencyGraph(complex_workflow)

        subgraph = graph.get_subgraph({"a", "b", "c"})

        assert len(subgraph) == 3

        assert "a" in subgraph

        assert "d" not in subgraph

    def test_iteration(self, complex_workflow):
        """Test iterating over graph."""

        graph = DependencyGraph(complex_workflow)

        # Iteration should yield nodes in execution order

        order = list(graph)

        assert order == graph.get_execution_order()

    def test_contains(self, complex_workflow):
        """Test membership checking."""

        graph = DependencyGraph(complex_workflow)

        assert "a" in graph

        assert "z" not in graph


class TestExecutionPlan:
    """execution_plan(): the engine's plan, without an engine."""

    def test_matches_the_engine_plan_for_every_example(self) -> None:
        from agent_framework.tests.test_example_workflows import ALL_WORKFLOWS, _load

        engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
        for path in ALL_WORKFLOWS:
            workflow = _load(Path(path))
            assert engine.get_execution_plan(workflow) == {
                "valid": True,
                **execution_plan(workflow),
            }, path.name

    def test_containers_hide_their_children(self) -> None:
        workflow = {
            "workflow_id": "plan",
            "execution_strategy": "dag",
            "nodes": [
                {"node_id": "start", "node_type": "task"},
                {
                    "node_id": "fan_out",
                    "node_type": "group",
                    "dependencies": ["start"],
                    "group_nodes": ["left", "right"],
                },
                {"node_id": "left", "node_type": "task"},
                {"node_id": "right", "node_type": "task"},
                {"node_id": "side", "node_type": "task", "dependencies": ["start"]},
                {"node_id": "finish", "node_type": "task", "dependencies": ["fan_out", "side"]},
            ],
        }

        plan = execution_plan(workflow)

        assert plan["execution_order"][0] == "start"
        assert plan["parallel_groups"] == [["start"], ["fan_out", "side"], ["finish"]]
        assert plan["contained_nodes"] == {"fan_out": ["left", "right"]}
        assert plan["output_nodes"] == ["finish"]
        assert plan["total_nodes"] == 6
        assert "valid" not in plan


class TestOutputNodesWithDependentsOfChildren:
    """A dependency on a contained node counts as one on its top-level container (#151)."""

    @staticmethod
    def _workflow(container: Dict[str, Any], child: str, *extra: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "nodes": [
                {"node_id": "start", "node_type": "task"},
                {"node_id": "box", "dependencies": ["start"], **container},
                *extra,
                {"node_id": "finish", "node_type": "task", "dependencies": [child]},
            ]
        }

    @pytest.mark.parametrize(
        ("container", "children"),
        [
            ({"node_type": "group", "group_nodes": ["inner", "other"]}, ["inner", "other"]),
            ({"node_type": "loop", "loop_config": {"loop_body": ["inner"]}}, ["inner"]),
            (
                {"node_type": "conditional", "conditional_config": {"if_true": "inner"}},
                ["inner"],
            ),
            (
                {
                    "node_type": "switch",
                    "switch_config": {"cases": {"a": "inner"}, "default": "other"},
                },
                ["inner", "other"],
            ),
        ],
        ids=["group", "loop", "conditional", "switch"],
    )
    def test_container_of_a_depended_on_child_is_not_an_output(
        self, container: Dict[str, Any], children: List[str]
    ) -> None:
        nodes = [{"node_id": child, "node_type": "task"} for child in children]
        workflow = self._workflow(container, "inner", *nodes)

        outputs = DependencyGraph(workflow).get_workflow_output_nodes(
            exclude=collect_child_node_ids(workflow)
        )

        assert outputs == ["finish"]
        assert execution_plan(workflow)["output_nodes"] == ["finish"]

    def test_nested_child_counts_for_the_top_level_container(self) -> None:
        workflow = self._workflow(
            {"node_type": "group", "group_nodes": ["inner_loop"]},
            "deep",
            {"node_id": "inner_loop", "node_type": "loop", "loop_config": {"loop_body": ["deep"]}},
            {"node_id": "deep", "node_type": "task"},
        )

        assert execution_plan(workflow)["output_nodes"] == ["finish"]

    def test_dependencies_inside_a_container_keep_it_an_output(self) -> None:
        workflow = {
            "nodes": [
                {"node_id": "start", "node_type": "task"},
                {
                    "node_id": "box",
                    "node_type": "loop",
                    "dependencies": ["start"],
                    "loop_config": {"loop_body": ["first", "second"]},
                },
                {"node_id": "first", "node_type": "task"},
                {"node_id": "second", "node_type": "task", "dependencies": ["first"]},
            ]
        }

        assert execution_plan(workflow)["output_nodes"] == ["box"]

    def test_top_level_containers(self) -> None:
        workflow = self._workflow(
            {"node_type": "group", "group_nodes": ["inner_loop", "side"]},
            "deep",
            {"node_id": "inner_loop", "node_type": "loop", "loop_config": {"loop_body": ["deep"]}},
            {"node_id": "deep", "node_type": "task"},
            {"node_id": "side", "node_type": "task"},
        )

        assert top_level_containers(workflow) == {
            "inner_loop": "box",
            "deep": "box",
            "side": "box",
        }
