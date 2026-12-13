"""Tests for DataRouter class."""

import logging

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
            "config": {"max_length": 100, "format": "json"},
            "items": [1, 2, 3, 4, 5],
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

        workflow_input = {"data": [1, 2, 3], "config": {"threshold": 0.5}}

        router = DataRouter(workflow_input)

        # Add some node outputs

        router.store_output("step_1", {"processed": [10, 20, 30], "metadata": {"count": 3}})

        router.store_output("step_2", {"analysis": "Good", "score": 0.85})

        return router

    def test_route_from_workflow_input(self, router_with_outputs):
        """Test routing data from workflow input."""

        input_mapping = {
            "input_data": {"from": "workflow_input.data"},
            "threshold": {"from": "workflow_input.config.threshold"},
        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["input_data"] == [1, 2, 3]

        assert result["threshold"] == 0.5

    def test_route_from_node_output(self, router_with_outputs):
        """Test routing data from node output."""

        input_mapping = {
            "previous_result": {"from": "step_1.output.processed"},
            "count": {"from": "step_1.output.metadata.count"},
        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["previous_result"] == [10, 20, 30]

        assert result["count"] == 3

    def test_route_with_default(self, router_with_outputs):
        """Test routing with default value."""

        input_mapping = {
            "existing": {"from": "step_1.output.processed"},
            "missing": {"from": "step_999.output.data", "default": "fallback"},
        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["existing"] == [10, 20, 30]

        assert result["missing"] == "fallback"

    def test_route_optional_missing(self, router_with_outputs):
        """Test routing optional field that's missing."""

        input_mapping = {
            "required": {"from": "step_1.output.processed"},
            "optional": {"from": "step_999.output.data", "optional": True},
        }

        result = router_with_outputs.route_input(input_mapping, "test_node")

        assert result["required"] == [10, 20, 30]

        assert "optional" not in result or result["optional"] is None

    def test_route_required_missing_error(self, router_with_outputs):
        """Test error when required field is missing."""

        input_mapping = {"required": {"from": "nonexistent_node.output.data"}}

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
            "config": {"keys": ["x", "y", "z"]},
        }

        router = DataRouter(workflow_input)

        router.store_output("processor", {"results": [10, 20, 30, 40], "mapping": {"a": 1, "b": 2}})

        return router

    def test_transform_length(self, router_with_data):
        """Test length transform."""

        input_mapping = {"count": {"from": "processor.output.results", "transform": "length"}}

        result = router_with_data.route_input(input_mapping, "test")

        assert result["count"] == 4

    def test_transform_keys(self, router_with_data):
        """Test keys transform."""

        input_mapping = {"key_list": {"from": "processor.output.mapping", "transform": "keys"}}

        result = router_with_data.route_input(input_mapping, "test")

        assert set(result["key_list"]) == {"a", "b"}

    def test_transform_values(self, router_with_data):
        """Test values transform."""

        input_mapping = {"value_list": {"from": "processor.output.mapping", "transform": "values"}}

        result = router_with_data.route_input(input_mapping, "test")

        assert set(result["value_list"]) == {1, 2}

    def test_transform_array_index(self, router_with_data):
        """Test array index access."""

        input_mapping = {
            "first": {"from": "processor.output.results", "transform": "0"},
            "second": {"from": "processor.output.results", "transform": "1"},
        }

        result = router_with_data.route_input(input_mapping, "test")

        assert result["first"] == 10

        assert result["second"] == 20

    def test_transform_nested_field(self, router_with_data):
        """Test nested field access via transform."""

        input_mapping = {"first_name": {"from": "workflow_input.items", "transform": "0.name"}}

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
                    "workflow_output_field": "final_result",
                },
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
            {"node_id": "step_1", "output_mapping": {"is_workflow_output": True}},
            {"node_id": "step_2", "output_mapping": {"is_workflow_output": True}},
        ]

        output = router.build_workflow_output(output_nodes)

        assert output["analysis"] == "good"

        assert output["score"] == 0.95

    def test_only_the_given_nodes_are_used(self):
        """The caller chooses the output nodes (marked ones, or leaf nodes as fallback)."""

        router = DataRouter({})

        router.store_output("internal", {"temp": "data"})

        router.store_output("final", {"result": "success"})

        # A fallback leaf node is not marked, but its output is used
        output = router.build_workflow_output([{"node_id": "final"}])

        assert output == {"result": "success"}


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
            "with_default": {"from": "step_4.output.data", "default": "fallback"},
        }

        preview = router.get_node_input_preview(input_mapping, "test")

        assert preview["available"]["status"] == "resolved"

        assert preview["from_node"]["status"] == "resolved"

        assert preview["missing"]["status"] == "pending"

        assert preview["optional_missing"]["status"] == "optional_missing"

        assert preview["with_default"]["status"] == "default"


class TestDataRouterTemplateStrings:
    """Test suite for template string resolution."""

    @pytest.fixture
    def router_with_model_recommender(self):
        """Create router with model recommender output."""
        workflow_input = {"task": "analyze data"}
        router = DataRouter(workflow_input)

        # Add model recommender output
        router.store_output(
            "recommend_model",
            {
                "subtask_id": "task_123",
                "recommendation": {
                    "selected_model": {
                        "model_id": "gpt-4-turbo",
                        "model_name": "GPT-4 Turbo",
                        "provider": "OpenAI",
                    },
                    "execution_parameters": {
                        "temperature": 0.7,
                        "max_tokens": 2000,
                        "top_p": 0.9,
                    },
                    "selection_reasoning": {
                        "primary_factors": ["reasoning_capability", "context_length"],
                        "model_strengths": "Best for complex reasoning",
                        "parameter_rationale": "Balanced creativity",
                    },
                },
                "metadata": {"models_evaluated": 3, "confidence": "high"},
            },
        )

        return router

    def test_template_string_simple_field(self, router_with_model_recommender):
        """Test template string resolution for simple field."""
        input_mapping = {
            "model": {"from": "${recommend_model.output.recommendation.selected_model.model_id}"}
        }

        result = router_with_model_recommender.route_input(input_mapping, "test_node")
        assert result["model"] == "gpt-4-turbo"

    def test_template_string_nested_field(self, router_with_model_recommender):
        """Test template string resolution for nested field."""
        input_mapping = {
            "temperature": {
                "from": "${recommend_model.output.recommendation.execution_parameters.temperature}"
            }
        }

        result = router_with_model_recommender.route_input(input_mapping, "test_node")
        assert result["temperature"] == 0.7

    def test_template_string_multiple_fields(self, router_with_model_recommender):
        """Test multiple template strings in same mapping."""
        input_mapping = {
            "model": {"from": "${recommend_model.output.recommendation.selected_model.model_id}"},
            "temperature": {
                "from": "${recommend_model.output.recommendation.execution_parameters.temperature}"
            },
            "max_tokens": {
                "from": "${recommend_model.output.recommendation.execution_parameters.max_tokens}"
            },
        }

        result = router_with_model_recommender.route_input(input_mapping, "test_node")
        assert result["model"] == "gpt-4-turbo"
        assert result["temperature"] == 0.7
        assert result["max_tokens"] == 2000

    def test_template_string_with_default(self, router_with_model_recommender):
        """Test template string with default value."""
        input_mapping = {
            "existing": {
                "from": "${recommend_model.output.recommendation.selected_model.model_id}"
            },
            "missing": {"from": "${nonexistent.output.field}", "default": "fallback"},
        }

        result = router_with_model_recommender.route_input(input_mapping, "test_node")
        assert result["existing"] == "gpt-4-turbo"
        assert result["missing"] == "fallback"

    def test_template_string_optional(self, router_with_model_recommender):
        """Test template string with optional field."""
        input_mapping = {
            "required": {
                "from": "${recommend_model.output.recommendation.selected_model.model_id}"
            },
            "optional": {"from": "${nonexistent.output.field}", "optional": True},
        }

        result = router_with_model_recommender.route_input(input_mapping, "test_node")
        assert result["required"] == "gpt-4-turbo"
        assert "optional" not in result or result["optional"] is None

    def test_template_string_from_workflow_input(self):
        """Test template string resolution from workflow input."""
        router = DataRouter({"config": {"setting": "value123"}})

        input_mapping = {"setting": {"from": "${workflow_input.config.setting}"}}

        result = router.route_input(input_mapping, "test_node")
        assert result["setting"] == "value123"


#: execute_task's upstream nodes, nearest first
UPSTREAM = ["step_2", "recommend_model", "step_1", "regular_node"]


class TestDataRouterAutoInjection:
    """Test suite for automatic parameter injection from model recommender."""

    @pytest.fixture
    def sample_recommender_output(self):
        """Create sample model recommender output."""
        return {
            "subtask_id": "task_123",
            "recommendation": {
                "selected_model": {
                    "model_id": "gpt-4-turbo",
                    "model_name": "GPT-4 Turbo",
                    "provider": "OpenAI",
                },
                "execution_parameters": {
                    "temperature": 0.7,
                    "max_tokens": 2000,
                    "top_p": 0.9,
                    "frequency_penalty": 0.1,
                },
                "selection_reasoning": {
                    "primary_factors": ["reasoning", "speed"],
                    "model_strengths": "Great reasoning",
                    "parameter_rationale": "Balanced approach",
                },
            },
            "metadata": {"models_evaluated": 5, "confidence": "high"},
        }

    def test_is_model_recommender_output_valid(self, sample_recommender_output):
        """Test detection of valid model recommender output."""
        router = DataRouter({})
        assert router._is_model_recommender_output(sample_recommender_output) is True

    def test_is_model_recommender_output_missing_recommendation(self):
        """Test detection fails when recommendation is missing."""
        router = DataRouter({})
        output = {"subtask_id": "task_123", "metadata": {}}
        assert router._is_model_recommender_output(output) is False

    def test_is_model_recommender_output_missing_selected_model(self):
        """Test detection fails when selected_model is missing."""
        router = DataRouter({})
        output = {
            "recommendation": {"execution_parameters": {"temperature": 0.7}},
        }
        assert router._is_model_recommender_output(output) is False

    def test_is_model_recommender_output_missing_execution_params(self):
        """Test detection fails when execution_parameters is missing."""
        router = DataRouter({})
        output = {
            "recommendation": {
                "selected_model": {"model_id": "gpt-4"},
            },
        }
        assert router._is_model_recommender_output(output) is False

    def test_is_model_recommender_output_not_dict(self):
        """Test detection fails for non-dict output."""
        router = DataRouter({})
        assert router._is_model_recommender_output("not a dict") is False
        assert router._is_model_recommender_output([]) is False
        assert router._is_model_recommender_output(None) is False

    def test_inject_execution_parameters_empty_config(self, sample_recommender_output):
        """Test injecting parameters into empty agent config."""
        router = DataRouter({})
        router.store_output("recommend_model", sample_recommender_output)

        agent_config = {}
        router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        # Check that model was injected
        assert "model_requirements" in agent_config
        assert agent_config["model_requirements"]["selected_model"] == "gpt-4-turbo"

        # Check that execution config was injected
        assert "execution_config" in agent_config
        assert agent_config["execution_config"]["temperature"] == 0.7
        assert agent_config["execution_config"]["max_tokens"] == 2000
        assert agent_config["execution_config"]["top_p"] == 0.9
        assert agent_config["execution_config"]["frequency_penalty"] == 0.1

    def test_inject_execution_parameters_respects_explicit_model(self, sample_recommender_output):
        """Test that explicit model config takes precedence over injection."""
        router = DataRouter({})
        router.store_output("recommend_model", sample_recommender_output)

        agent_config = {
            "model_requirements": {"selected_model": "claude-3-opus"},
        }
        router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        # Explicit model should remain unchanged
        assert agent_config["model_requirements"]["selected_model"] == "claude-3-opus"

        # But execution config should still be injected
        assert "execution_config" in agent_config
        assert agent_config["execution_config"]["temperature"] == 0.7

    def test_inject_execution_parameters_respects_explicit_execution_config(
        self, sample_recommender_output
    ):
        """Test that explicit execution config takes precedence over injection."""
        router = DataRouter({})
        router.store_output("recommend_model", sample_recommender_output)

        agent_config = {
            "execution_config": {"temperature": 0.3, "max_tokens": 1000},
        }
        router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        # Explicit execution config should remain unchanged
        assert agent_config["execution_config"]["temperature"] == 0.3
        assert agent_config["execution_config"]["max_tokens"] == 1000

        # But model should still be injected
        assert "model_requirements" in agent_config
        assert agent_config["model_requirements"]["selected_model"] == "gpt-4-turbo"

    def test_inject_execution_parameters_no_recommender_output(self):
        """Test injection does nothing when no recommender output exists."""
        router = DataRouter({})
        router.store_output("regular_node", {"result": "data"})

        agent_config = {}
        router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        # Config should remain empty
        assert agent_config == {}

    def test_inject_execution_parameters_multiple_outputs(self, sample_recommender_output):
        """Test injection uses first recommender when multiple outputs exist."""
        router = DataRouter({})

        # Store multiple outputs, only one is recommender
        router.store_output("step_1", {"result": "data"})
        router.store_output("recommend_model", sample_recommender_output)
        router.store_output("step_2", {"other": "data"})

        agent_config = {}
        router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        # Should find and use the recommender output
        assert agent_config["model_requirements"]["selected_model"] == "gpt-4-turbo"
        assert agent_config["execution_config"]["temperature"] == 0.7

    def test_inject_execution_parameters_skips_unsupported_keys(self, caplog):
        """Only keys a node's execution_config supports are injected; others are logged."""
        router = DataRouter({})
        router.store_output(
            "recommend_model",
            {
                "recommendation": {
                    "selected_model": {"model_id": "gpt-4-turbo"},
                    "execution_parameters": {
                        "temperature": 0.7,
                        "top_p": 0.9,
                        "additional_params": {"seed": 1},
                    },
                }
            },
        )

        agent_config = {}
        with caplog.at_level(logging.DEBUG, logger="agent_framework.core.data_router"):
            router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        assert agent_config["execution_config"] == {"temperature": 0.7, "top_p": 0.9}
        assert "additional_params" in caplog.text

    def test_inject_execution_parameters_selected_model_as_string(self):
        """Test injection handles selected_model as string instead of object."""
        router = DataRouter({})
        recommender_output = {
            "recommendation": {
                "selected_model": "gpt-4-turbo",  # String instead of object
                "execution_parameters": {"temperature": 0.7, "max_tokens": 2000},
            }
        }
        router.store_output("recommend_model", recommender_output)

        agent_config = {}
        router.inject_execution_parameters("execute_task", agent_config, UPSTREAM)

        # Should handle string model_id correctly
        assert agent_config["model_requirements"]["selected_model"] == "gpt-4-turbo"
