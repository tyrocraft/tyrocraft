"""Tests for DataRouter class."""

import pytest

from agent_framework.core.data_router import DataRouter

from agent_framework.core.workflow_exceptions import DataRoutingError


class TestDataRouterBasics:
    """Test suite for basic DataRouter functionality."""

    @pytest.fixture
    def sample_input(self):
        """Create sample workflow input."""

        return {

            "text": "Hello, world!",

            "config": {

                "max_length": 100,

                "format": "json"

            },

            "items": [1, 2, 3, 4, 5]

        }

    def test_initialization(self, sample_input):
        """Test DataRouter initialization."""

        router = DataRouter(sample_input, workflow_id="test")

        assert router.workflow_input == sample_input

        assert router.node_outputs == {}

    def test_store_and_get_output(self, sample_input):
        """Test storing and retrieving node output."""

        router = DataRouter(sample_input)

        output = {"result": "success", "score": 0.95}

        router.store_output("node_1", output)

        assert router.has_output("node_1")

        assert router.get_output("node_1") == output

        assert not router.has_output("node_2")

    def test_get_nonexistent_output(self, sample_input):
        """Test getting output from non-existent node."""

        router = DataRouter(sample_input)

        assert router.get_output("nonexistent") is None


class TestDataRouterInputRouting:
    """Test suite for input routing functionality."""

    @pytest.fixture
    def router_with_outputs(self):
        """Create router with some node outputs."""

        workflow_input = {

            "data": [1, 2, 3],

            "config": {"threshold": 0.5}

        }

        router = DataRouter(workflow_input)

        # Add some node outputs

        router.store_output("step_1", {

            "processed": [10, 20, 30],

            "metadata": {"count": 3}

        })

        router.store_output("step_2", {

            "analysis": "Good",

            "score": 0.85

        })

        return router

    def test_route_from_workflow_input(self, router_with_outputs):
        """Test routing data from workflow input."""

        input_mapping = {

            "input_data": {"from": "workflow_input.data"},

            "threshold": {"from": "workflow_input.config.threshold"}

        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["input_data"] == [1, 2, 3]

        assert result["threshold"] == 0.5

    def test_route_from_node_output(self, router_with_outputs):
        """Test routing data from node output."""

        input_mapping = {

            "previous_result": {"from": "step_1.output.processed"},

            "count": {"from": "step_1.output.metadata.count"}

        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["previous_result"] == [10, 20, 30]

        assert result["count"] == 3

    def test_route_with_default(self, router_with_outputs):
        """Test routing with default value."""

        input_mapping = {

            "existing": {"from": "step_1.output.processed"},

            "missing": {"from": "step_999.output.data", "default": "fallback"}

        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["existing"] == [10, 20, 30]

        assert result["missing"] == "fallback"

    def test_route_optional_missing(self, router_with_outputs):
        """Test routing optional field that's missing."""

        input_mapping = {

            "required": {"from": "step_1.output.processed"},

            "optional": {"from": "step_999.output.data", "optional": True}

        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["required"] == [10, 20, 30]

        assert "optional" not in result or result["optional"] is None

    def test_route_required_missing_error(self, router_with_outputs):
        """Test error when required field is missing."""

        input_mapping = {

            "required": {"from": "nonexistent_node.output.data"}

        }

        with pytest.raises(DataRoutingError) as exc_info:
            router_with_outputs.route_input(input_mapping, "test_node")

        assert "required" in str(exc_info.value)

        assert "nonexistent_node" in str(exc_info.value)


class TestDataRouterTransforms:
    """Test suite for data transformation functionality."""

    @pytest.fixture
    def router_with_data(self):
        """Create router with sample data."""

        workflow_input = {

            "items": [{"name": "a"}, {"name": "b"}, {"name": "c"}],

            "config": {"keys": ["x", "y", "z"]}

        }

        router = DataRouter(workflow_input)

        router.store_output("processor", {

            "results": [10, 20, 30, 40],

            "mapping": {"a": 1, "b": 2}

        })

        return router

    def test_transform_length(self, router_with_data):
        """Test length transform."""

        input_mapping = {

            "count": {"from": "processor.output.results", "transform": "length"}

        }

        result = router_with_data.route_input(input_mapping, "test")

        assert result["count"] == 4

    def test_transform_keys(self, router_with_data):
        """Test keys transform."""

        input_mapping = {

            "key_list": {"from": "processor.output.mapping", "transform": "keys"}

        }

        result = router_with_data.route_input(input_mapping, "test")

        assert set(result["key_list"]) == {"a", "b"}

    def test_transform_values(self, router_with_data):
        """Test values transform."""

        input_mapping = {

            "value_list": {"from": "processor.output.mapping", "transform": "values"}

        }

        result = router_with_data.route_input(input_mapping, "test")

        assert set(result["value_list"]) == {1, 2}

    def test_transform_array_index(self, router_with_data):
        """Test array index access."""

        input_mapping = {

            "first": {"from": "processor.output.results", "transform": "0"},

            "second": {"from": "processor.output.results", "transform": "1"}

        }

        result = router_with_data.route_input(input_mapping, "test")

        assert result["first"] == 10

        assert result["second"] == 20

    def test_transform_nested_field(self, router_with_data):
        """Test nested field access via transform."""

        input_mapping = {

            "first_name": {"from": "workflow_input.items", "transform": "0.name"}

        }

        result = router_with_data.route_input(input_mapping, "test")

        assert result["first_name"] == "a"


class TestDataRouterWorkflowOutput:
    """Test suite for building workflow output."""

    def test_build_simple_output(self):
        """Test building simple workflow output."""

        router = DataRouter({"input": "data"})

        router.store_output("final", {"result": "success"})

        output_nodes = [

            {

                "node_id": "final",

                "output_mapping": {

                    "is_workflow_output": True,

                    "workflow_output_field": "final_result"

                }

            }

        ]

        output = router.build_workflow_output(output_nodes)

        assert output == {"final_result": {"result": "success"}}

    def test_build_merged_output(self):
        """Test building merged workflow output."""

        router = DataRouter({})

        router.store_output("step_1", {"analysis": "good"})

        router.store_output("step_2", {"score": 0.95})

        output_nodes = [

            {

                "node_id": "step_1",

                "output_mapping": {"is_workflow_output": True}

            },

            {

                "node_id": "step_2",

                "output_mapping": {"is_workflow_output": True}

            }

        ]

        output = router.build_workflow_output(output_nodes)

        assert output["analysis"] == "good"

        assert output["score"] == 0.95

    def test_non_output_nodes_ignored(self):
        """Test that non-output nodes are ignored."""

        router = DataRouter({})

        router.store_output("internal", {"temp": "data"})

        router.store_output("final", {"result": "success"})

        output_nodes = [

            {"node_id": "internal", "output_mapping": {"is_workflow_output": False}},

            {"node_id": "final", "output_mapping": {"is_workflow_output": True}}

        ]

        output = router.build_workflow_output(output_nodes)

        assert "temp" not in output

        assert "result" in output


class TestDataRouterContextManagement:
    """Test suite for context management functionality."""

    def test_clear_node_output(self):
        """Test clearing a specific node output."""

        router = DataRouter({})

        router.store_output("node_1", {"data": 1})

        router.store_output("node_2", {"data": 2})

        router.clear_node_output("node_1")

        assert not router.has_output("node_1")

        assert router.has_output("node_2")

    def test_clear_all_outputs(self):
        """Test clearing all outputs."""

        router = DataRouter({})

        router.store_output("node_1", {"data": 1})

        router.store_output("node_2", {"data": 2})

        router.clear_all_outputs()

        assert router.node_outputs == {}

    def test_context_snapshot_and_restore(self):
        """Test taking and restoring context snapshots."""

        router = DataRouter({"original": "input"})

        router.store_output("step_1", {"result": "first"})

        # Take snapshot

        snapshot = router.get_context_snapshot()

        # Modify context

        router.store_output("step_2", {"result": "second"})

        router.clear_node_output("step_1")

        # Restore

        router.restore_context(snapshot)

        assert router.has_output("step_1")

        assert not router.has_output("step_2")

        assert router.workflow_input == {"original": "input"}

    def test_input_preview(self):
        """Test getting input preview."""

        router = DataRouter({"data": [1, 2, 3]})

        router.store_output("step_1", {"result": "ok"})

        input_mapping = {

            "available": {"from": "workflow_input.data"},

            "from_node": {"from": "step_1.output.result"},

            "missing": {"from": "step_2.output.data"},

            "optional_missing": {"from": "step_3.output.data", "optional": True},

            "with_default": {"from": "step_4.output.data", "default": "fallback"}

        }

        preview = router.get_node_input_preview(input_mapping, "test")

        assert preview["available"]["status"] == "resolved"

        assert preview["from_node"]["status"] == "resolved"

        assert preview["missing"]["status"] == "pending"

        assert preview["optional_missing"]["status"] == "optional_missing"

        assert preview["with_default"]["status"] == "default"

