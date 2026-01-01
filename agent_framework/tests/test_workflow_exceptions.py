"""Tests for Workflow Exceptions."""

import pytest

from agent_framework.core.workflow_exceptions import (

    WorkflowError,

    WorkflowValidationError,

    WorkflowSchemaResolutionError,

    DependencyCycleError,

    NodeNotFoundError,

    DataRoutingError,

    NodeExecutionError,

    AggregationError,

    WorkflowTimeoutError,

    ConditionEvaluationError,

    LoopExecutionError

)


class TestWorkflowError:
    """Test suite for WorkflowError base exception."""

    def test_basic_message(self):
        """Test basic error message."""

        error = WorkflowError("Something went wrong")

        assert str(error) == "Something went wrong"

        assert error.workflow_id is None

    def test_with_workflow_id(self):
        """Test error with workflow ID."""

        error = WorkflowError("Something went wrong", workflow_id="test_workflow")

        assert error.workflow_id == "test_workflow"


class TestWorkflowValidationError:
    """Test suite for WorkflowValidationError."""

    def test_single_error(self):
        """Test with single validation error."""

        error = WorkflowValidationError(

            errors=["Missing required field 'nodes'"],

            workflow_id="test_workflow"

        )

        assert "Workflow validation failed" in str(error)

        assert "test_workflow" in str(error)

        assert "Missing required field" in str(error)

        assert len(error.errors) == 1

    def test_multiple_errors(self):
        """Test with multiple validation errors."""

        error = WorkflowValidationError(

            errors=["Error 1", "Error 2", "Error 3"],

            workflow_id="test"

        )

        assert len(error.errors) == 3

        assert "Error 1" in str(error)

        assert "Error 3" in str(error)

    def test_with_workflow_definition(self):
        """Test error includes workflow definition."""

        definition = {"workflow_id": "test"}

        error = WorkflowValidationError(

            errors=["Invalid"],

            workflow_definition=definition

        )

        assert error.workflow_definition == definition


class TestWorkflowSchemaResolutionError:
    """Test suite for WorkflowSchemaResolutionError."""

    def test_basic_resolution_error(self):
        """Test basic schema resolution error."""

        error = WorkflowSchemaResolutionError(

            source_type="file",

            source_path="missing_schema.json"

        )

        assert "file" in str(error)

        assert "missing_schema.json" in str(error)

    def test_with_node_id(self):
        """Test error with node ID."""

        error = WorkflowSchemaResolutionError(

            source_type="reference",

            source_path="common/enums.json#/$defs/missing",

            node_id="step_1"

        )

        assert "step_1" in str(error)

    def test_with_original_error(self):
        """Test error with original exception."""

        original = FileNotFoundError("File not found")

        error = WorkflowSchemaResolutionError(

            source_type="file",

            source_path="schema.json",

            original_error=original

        )

        assert error.original_error == original

        assert "File not found" in str(error)


class TestDependencyCycleError:
    """Test suite for DependencyCycleError."""

    def test_cycle_detection(self):
        """Test cycle error message."""

        error = DependencyCycleError(

            cycle_nodes=["node_a", "node_b", "node_c", "node_a"]

        )

        assert "Circular dependency" in str(error)

        assert "node_a -> node_b -> node_c -> node_a" in str(error)

    def test_with_workflow_id(self):
        """Test cycle error with workflow ID."""

        error = DependencyCycleError(

            cycle_nodes=["a", "b"],

            workflow_id="my_workflow"

        )

        assert error.workflow_id == "my_workflow"


class TestNodeNotFoundError:
    """Test suite for NodeNotFoundError."""

    def test_basic_not_found(self):
        """Test basic node not found error."""

        error = NodeNotFoundError(node_id="missing_node")

        assert "missing_node" in str(error)

        assert "not found" in str(error)

    def test_with_referenced_by(self):
        """Test error with reference information."""

        error = NodeNotFoundError(

            node_id="target_node",

            referenced_by="source_node"

        )

        assert "target_node" in str(error)

        assert "source_node" in str(error)

        assert "referenced by" in str(error)


class TestDataRoutingError:
    """Test suite for DataRoutingError."""

    def test_routing_error(self):
        """Test data routing error."""

        error = DataRoutingError(

            field_name="input_data",

            source_path="step_1.output.result",

            node_id="step_2",

            reason="Source node not yet executed"

        )

        assert "input_data" in str(error)

        assert "step_1.output.result" in str(error)

        assert "step_2" in str(error)

        assert "Source node not yet executed" in str(error)


class TestNodeExecutionError:
    """Test suite for NodeExecutionError."""

    def test_basic_execution_error(self):
        """Test basic node execution error."""

        original = ValueError("Invalid input")

        error = NodeExecutionError(

            node_id="failing_node",

            node_type="task",

            original_error=original

        )

        assert "failing_node" in str(error)

        assert "task" in str(error)

        assert "Invalid input" in str(error)

    def test_with_attempts(self):
        """Test error with retry attempts."""

        error = NodeExecutionError(

            node_id="node",

            node_type="task",

            original_error=Exception("Failed"),

            attempts=3

        )

        assert "3 attempts" in str(error)


class TestAggregationError:
    """Test suite for AggregationError."""

    def test_aggregation_error(self):
        """Test aggregation error."""

        error = AggregationError(

            strategy="best_score",

            source_nodes=["node_1", "node_2"],

            reason="No score field found"

        )

        assert "best_score" in str(error)

        assert "No score field found" in str(error)


class TestWorkflowTimeoutError:
    """Test suite for WorkflowTimeoutError."""

    def test_timeout_error(self):
        """Test timeout error."""

        error = WorkflowTimeoutError(

            timeout_seconds=60.0,

            current_node="slow_node"

        )

        assert "60" in str(error)

        assert "timed out" in str(error)

        assert "slow_node" in str(error)


class TestConditionEvaluationError:
    """Test suite for ConditionEvaluationError."""

    def test_condition_error(self):
        """Test condition evaluation error."""

        error = ConditionEvaluationError(

            condition="node_1.output.success == true",

            node_id="conditional_node",

            reason="Cannot compare None with boolean"

        )

        assert "node_1.output.success" in str(error)

        assert "conditional_node" in str(error)


class TestLoopExecutionError:
    """Test suite for LoopExecutionError."""

    def test_loop_error(self):
        """Test loop execution error."""

        error = LoopExecutionError(

            node_id="loop_node",

            iteration=5,

            max_iterations=10,

            reason="Loop body failed"

        )

        assert "loop_node" in str(error)

        assert "5/10" in str(error)

        assert "Loop body failed" in str(error)

