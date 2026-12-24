"""Tests for JSONPath condition evaluation in workflow conditional nodes."""

from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core.data_router import DataRouter
from agent_framework.core.node_executor import NodeExecutor
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.core.workflow_exceptions import ConditionEvaluationError


class TestJSONPathConditions:
    """Test JSONPath support in conditional node evaluation."""

    @pytest.fixture
    def node_executor(self):
        """Create a NodeExecutor instance for testing."""
        schema_resolver = Mock(spec=SchemaResolver)
        llm_client = Mock(spec=OpenAI)

        # Set up some test data for the data router
        workflow_input = {
            "document_type": "contract",
            "items": [
                {"name": "item1", "price": 100},
                {"name": "item2", "price": 200},
                {"name": "item3", "price": 50},
            ],
            "metadata": {"status": "active", "priority": "high"},
        }

        data_router = DataRouter(workflow_input=workflow_input, workflow_id="test_workflow")

        # Add some node outputs
        data_router.store_output(
            "task1", {"result": "success", "confidence": 0.95, "items_processed": 3}
        )

        data_router.store_output("task2", {"result": "pending", "confidence": 0.75})

        executor = NodeExecutor(
            schema_resolver=schema_resolver,
            llm_client=llm_client,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        return executor

    def test_jsonpath_simple_field_equality(self, node_executor):
        """Test JSONPath condition with simple field equality."""
        condition = "$.workflow_input.document_type == 'contract'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_simple_field_inequality(self, node_executor):
        """Test JSONPath condition with field inequality."""
        condition = "$.workflow_input.document_type != 'invoice'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_array_index_access(self, node_executor):
        """Test JSONPath condition with array indexing."""
        condition = "$.workflow_input.items[0].name == 'item1'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_array_index_numeric_comparison(self, node_executor):
        """Test JSONPath condition with numeric comparison on array element."""
        condition = "$.workflow_input.items[1].price > 150"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_array_index_less_than(self, node_executor):
        """Test JSONPath condition with less than comparison."""
        condition = "$.workflow_input.items[2].price < 100"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_nested_field_access(self, node_executor):
        """Test JSONPath condition with nested field access."""
        condition = "$.workflow_input.metadata.status == 'active'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_node_output_access(self, node_executor):
        """Test JSONPath condition accessing node outputs."""
        condition = "$.task1.output.result == 'success'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_node_output_numeric(self, node_executor):
        """Test JSONPath condition with numeric comparison on node output."""
        condition = "$.task1.output.confidence >= 0.9"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_truthy_check(self, node_executor):
        """Test JSONPath condition with truthy check (no operator)."""
        condition = "$.workflow_input.metadata.status"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_truthy_check_false(self, node_executor):
        """Test JSONPath condition with truthy check that returns False."""
        condition = "$.workflow_input.nonexistent_field"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is False

    def test_jsonpath_no_match_returns_false(self, node_executor):
        """Test JSONPath condition when path doesn't match returns False."""
        condition = "$.workflow_input.invalid_path == 'value'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is False

    def test_jsonpath_greater_than_or_equal(self, node_executor):
        """Test JSONPath condition with >= operator."""
        condition = "$.task1.output.items_processed >= 3"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_less_than_or_equal(self, node_executor):
        """Test JSONPath condition with <= operator."""
        condition = "$.task2.output.confidence <= 0.8"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_invalid_syntax_raises_error(self, node_executor):
        """Test that invalid JSONPath syntax raises ConditionEvaluationError."""
        condition = "$.workflow_input.[invalid syntax"
        with pytest.raises(ConditionEvaluationError) as exc_info:
            node_executor._evaluate_condition(condition, "test_node")
        assert "Invalid JSONPath expression" in str(exc_info.value)

    def test_invalid_jsonpath_error_names_the_whole_condition(self, node_executor):
        """Also with an operator, and in the field of a switch."""
        condition = "$.a.[ == 'x'"
        with pytest.raises(ConditionEvaluationError, match="Invalid JSONPath") as exc_info:
            node_executor._evaluate_condition(condition, "test_node")
        assert condition in str(exc_info.value)
        with pytest.raises(ConditionEvaluationError, match="Invalid JSONPath"):
            node_executor._evaluate_switch_field("$.a.[", "test_node")

    def test_switch_field_jsonpath(self, node_executor):
        """The first match, or None."""
        value = node_executor._evaluate_switch_field
        assert value(" $.workflow_input.document_type", "test_node") == "contract"
        assert value("$.workflow_input.nonexistent", "test_node") is None

    def test_backward_compatibility_simple_path(self, node_executor):
        """Test that simple path resolution still works (backward compatibility)."""
        condition = "workflow_input.document_type == 'contract'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_backward_compatibility_node_output(self, node_executor):
        """Test that simple node output path still works."""
        condition = "task1.output.result == 'success'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    @pytest.mark.parametrize(
        ("condition", "expected"),
        [
            ("task1.output.items_processed >= 3", True),
            ("task1.output.items_processed >= 4", False),
            ("task1.output.items_processed <= 3", True),
            ("task1.output.items_processed <= 2", False),
            ("task1.output.items_processed>=3", True),
        ],
    )
    def test_simple_path_two_char_operators(self, node_executor, condition, expected):
        """>= and <= must not be parsed as > / < followed by '= value'."""
        assert node_executor._evaluate_condition(condition, "test_node") is expected

    def test_backward_compatibility_truthy_check(self, node_executor):
        """Test that simple truthy check still works."""
        condition = "workflow_input.metadata.status"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_empty_condition_returns_true(self, node_executor):
        """Test that empty condition returns True."""
        condition = ""
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_with_string_quotes(self, node_executor):
        """Test JSONPath condition with quoted string value."""
        condition = '$.workflow_input.metadata.priority == "high"'
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_with_single_quotes(self, node_executor):
        """Test JSONPath condition with single-quoted string value."""
        condition = "$.workflow_input.metadata.priority == 'high'"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_boolean_comparison(self, node_executor):
        """Test JSONPath condition with boolean value."""
        # Add boolean to data router
        node_executor._data_router.workflow_input["is_valid"] = True
        condition = "$.workflow_input.is_valid == true"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_null_comparison(self, node_executor):
        """Test JSONPath condition with null value."""
        # Add null to data router
        node_executor._data_router.workflow_input["optional_field"] = None
        condition = "$.workflow_input.optional_field == null"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_integer_value(self, node_executor):
        """Test JSONPath condition with integer comparison."""
        condition = "$.task1.output.items_processed == 3"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True

    def test_jsonpath_float_value(self, node_executor):
        """Test JSONPath condition with float comparison."""
        condition = "$.task1.output.confidence == 0.95"
        result = node_executor._evaluate_condition(condition, "test_node")
        assert result is True


class TestJSONPathConditionsIntegration:
    """Integration tests for JSONPath in conditional nodes."""

    @pytest.fixture
    def workflow_with_jsonpath_condition(self):
        """Create a workflow definition with JSONPath conditions."""
        return {
            "workflow_id": "jsonpath_test_workflow",
            "workflow_name": "JSONPath Test Workflow",
            "version": "1.0",
            "execution_strategy": "sequential",
            "workflow_input": {
                "source": "inline",
                "schema": {
                    "type": "object",
                    "properties": {
                        "document_type": {"type": "string"},
                        "amount": {"type": "number"},
                    },
                },
            },
            "workflow_output": {
                "source": "inline",
                "schema": {"type": "object", "properties": {"result": {"type": "string"}}},
            },
            "nodes": [
                {
                    "node_id": "check_document_type",
                    "node_type": "conditional",
                    "conditional_config": {
                        "condition": "$.workflow_input.document_type == 'contract'",
                        "if_true": "process_contract",
                        "if_false": "process_other",
                    },
                }
            ],
        }

    def test_workflow_definition_structure(self, workflow_with_jsonpath_condition):
        """Test that workflow definition with JSONPath is valid."""
        workflow = workflow_with_jsonpath_condition
        assert workflow["nodes"][0]["node_type"] == "conditional"
        assert workflow["nodes"][0]["conditional_config"]["condition"].startswith("$")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
